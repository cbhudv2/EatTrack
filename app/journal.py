"""Application operations independent of Telegram."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.ai import PROMPT_VERSION, AIUnavailable, CloudflareClient
from app.config import Settings
from app.models import stored_meals
from app.repository import Repository


@dataclass
class Result:
    kind: str
    document: dict[str, Any] | None = None


class JournalError(Exception):
    """A safe user-visible workflow error."""


class Journal:
    def __init__(self, settings: Settings, repository: Repository, ai: CloudflareClient) -> None:
        self.settings = settings
        self.repository = repository
        self.ai = ai

    @property
    def estimator(self) -> dict[str, Any]:
        return {
            "provider": "cloudflare",
            "model": self.settings.cloudflare_model,
            "prompt_version": PROMPT_VERSION,
        }

    async def ingest(
        self,
        message_id: int,
        text: str,
        received_at: datetime,
        reply_to: int | None,
    ) -> Result:
        existing = await self.repository.by_message(message_id)
        if existing:
            operation = existing.get("operation")
            if (
                operation
                and operation["message_id"] == message_id
                and operation["status"] == "pending"
            ):
                return await self.process(existing)
            return Result("duplicate")

        edit = await self.repository.editing()
        if edit:
            document = await self.repository.prepare_replacement(
                edit["target_log_id"], edit["target_revision"], message_id, text
            )
            await self.repository.cancel_edit()
            if document is None:
                raise JournalError(
                    "That log changed. Tap Fix on its latest confirmation and resend."
                )
        else:
            reference = received_at.astimezone(self.settings.zone).date().isoformat()
            nudge_date = await self.repository.nudge_date(reply_to) if reply_to else None
            context = {
                "reference_date": reference,
                "default_date": nudge_date or reference,
                "replied_nudge_message_id": reply_to if nudge_date else None,
            }
            document = await self.repository.create(
                message_id, text, received_at, self.settings.timezone, context, self.estimator
            )
        return await self.process(document)

    async def process(self, document: dict[str, Any]) -> Result:
        operation = document.get("operation")
        if not operation or operation["status"] != "pending":
            return Result("duplicate")
        await self.repository.cancel_edit(document["_id"])
        try:
            extraction = await self.ai.extract(operation["text"], document["date_context"])
            if extraction.kind != "food" and document["meals"]:
                updated = await self.repository.fail(document, "replacement_not_food")
                return Result("failed", updated)
            meals = stored_meals(extraction, document["date_context"])
            updated = await self.repository.complete(
                document, meals, self.estimator, ignored=extraction.kind != "food"
            )
            if updated is None:
                return Result("stale")
            return Result("logged" if meals else extraction.kind, updated)
        except AIUnavailable as error:
            updated = await self.repository.fail(document, error.code)
            return Result("failed", updated)

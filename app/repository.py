"""MongoDB persistence: atomic submissions, optimistic revisions, no daily caches."""

from datetime import UTC, datetime, timedelta
from typing import Any

from bson import ObjectId
from pymongo import ASCENDING, AsyncMongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.config import Settings
from app.models import SCHEMA_VERSION


def utcnow() -> datetime:
    return datetime.now(UTC)


class Repository:
    def __init__(self, settings: Settings) -> None:
        self.user_id = settings.telegram_user_id
        self.client = AsyncMongoClient(
            settings.mongodb_uri.get_secret_value(),
            tz_aware=True,
            serverSelectionTimeoutMS=8000,
            connectTimeoutMS=8000,
            timeoutMS=12000,
            maxPoolSize=5,
        )
        database = self.client[settings.mongodb_database]
        self.logs = database.nutrition_logs
        self.nudges = database.nudge_deliveries
        self.state = database.bot_state

    async def initialize(self) -> None:
        await self.client.admin.command("ping")
        await self.logs.create_index(
            [("user_id", ASCENDING), ("source_message_ids", ASCENDING)],
            unique=True,
            name="unique_user_source_messages",
        )
        await self.logs.create_index(
            [("user_id", ASCENDING), ("status", ASCENDING), ("meals.date", ASCENDING)],
            name="user_status_meal_date",
        )

    async def close(self) -> None:
        await self.client.close()

    async def get(self, log_id: str | ObjectId) -> dict[str, Any] | None:
        if not ObjectId.is_valid(log_id):
            return None
        return await self.logs.find_one({"_id": ObjectId(log_id), "user_id": self.user_id})

    async def by_message(self, message_id: int) -> dict[str, Any] | None:
        return await self.logs.find_one({"user_id": self.user_id, "source_message_ids": message_id})

    async def create(
        self,
        message_id: int,
        text: str,
        received_at: datetime,
        timezone: str,
        context: dict[str, Any],
        estimator: dict[str, Any],
    ) -> dict[str, Any]:
        document = {
            "schema_version": SCHEMA_VERSION,
            "user_id": self.user_id,
            "chat_id": self.user_id,
            "source_message_ids": [message_id],
            "confirmation_message_id": None,
            "status": "pending",
            "revision": 0,
            "original_text": text,
            "current_text": text,
            "original_description": text,
            "english_description": None,
            "translator": None,
            "received_at": received_at,
            "updated_at": utcnow(),
            "timezone": timezone,
            "date_context": context,
            "estimator": estimator,
            "meals": [],
            "last_error_code": None,
            "deleted_at": None,
            "operation": {
                "message_id": message_id,
                "text": text,
                "english_description": None,
                "expected_revision": 0,
                "status": "pending",
            },
        }
        try:
            result = await self.logs.insert_one(document)
            document["_id"] = result.inserted_id
            return document
        except DuplicateKeyError:
            existing = await self.by_message(message_id)
            if existing is None:
                raise
            return existing

    async def prepare_replacement(
        self,
        log_id: ObjectId,
        revision: int,
        message_id: int,
        text: str,
    ) -> dict[str, Any] | None:
        return await self.logs.find_one_and_update(
            {"_id": log_id, "user_id": self.user_id, "revision": revision, "status": "logged"},
            {
                "$set": {
                    "operation": {
                        "message_id": message_id,
                        "text": text,
                        "english_description": None,
                        "expected_revision": revision,
                        "status": "pending",
                    },
                    "updated_at": utcnow(),
                },
                "$addToSet": {"source_message_ids": message_id},
            },
            return_document=ReturnDocument.AFTER,
        )

    def operation_filter(self, document: dict[str, Any]) -> dict[str, Any]:
        return {
            "_id": document["_id"],
            "user_id": self.user_id,
            "revision": document["revision"],
            "operation.message_id": document["operation"]["message_id"],
            "status": {"$ne": "deleted"},
        }

    async def complete(
        self,
        document: dict[str, Any],
        meals: list[dict[str, Any]],
        estimator: dict[str, Any],
        *,
        ignored: bool = False,
    ) -> dict[str, Any] | None:
        return await self.logs.find_one_and_update(
            self.operation_filter(document),
            {
                "$set": {
                    "schema_version": SCHEMA_VERSION,
                    "meals": meals,
                    "current_text": document["operation"]["text"],
                    "original_description": document["operation"]["text"],
                    "english_description": document["operation"]["english_description"],
                    "translator": document["operation"].get("translator"),
                    "status": "ignored" if ignored else "logged",
                    "operation": None,
                    "estimator": estimator,
                    "last_error_code": None,
                    "updated_at": utcnow(),
                },
                "$inc": {"revision": 1},
            },
            return_document=ReturnDocument.AFTER,
        )

    async def save_translation(
        self,
        document: dict[str, Any],
        english_description: str,
        translator: dict[str, Any],
    ) -> dict[str, Any] | None:
        # A candidate correction stays separate from the currently active description pair.
        return await self.logs.find_one_and_update(
            self.operation_filter(document),
            {
                "$set": {
                    "operation.english_description": english_description,
                    "operation.translator": translator,
                    "updated_at": utcnow(),
                }
            },
            return_document=ReturnDocument.AFTER,
        )

    async def fail(self, document: dict[str, Any], code: str) -> dict[str, Any] | None:
        return await self.logs.find_one_and_update(
            self.operation_filter(document),
            {
                "$set": {
                    "status": "logged" if document["meals"] else "failed",
                    "operation.status": "failed",
                    "last_error_code": code,
                    "updated_at": utcnow(),
                }
            },
            return_document=ReturnDocument.AFTER,
        )

    async def retry(self, log_id: str, revision: int) -> dict[str, Any] | None:
        if not ObjectId.is_valid(log_id):
            return None
        document = await self.get(log_id)
        if not document or document["revision"] != revision or not document.get("operation"):
            return None
        return await self.logs.find_one_and_update(
            {
                "_id": document["_id"],
                "user_id": self.user_id,
                "revision": revision,
                "status": {"$ne": "deleted"},
                "operation.status": "failed",
            },
            {
                "$set": {
                    "operation.status": "pending",
                    "last_error_code": None,
                    "status": "logged" if document["meals"] else "pending",
                }
            },
            return_document=ReturnDocument.AFTER,
        )

    async def undo(self, log_id: str, revision: int) -> bool:
        if not ObjectId.is_valid(log_id):
            return False
        result = await self.logs.update_one(
            {
                "_id": ObjectId(log_id),
                "user_id": self.user_id,
                "revision": revision,
                "status": {"$in": ["logged", "failed", "pending"]},
            },
            {
                "$set": {
                    "status": "deleted",
                    "operation": None,
                    "deleted_at": utcnow(),
                    "updated_at": utcnow(),
                },
                "$inc": {"revision": 1},
            },
        )
        return bool(result.modified_count)

    async def set_confirmation(self, document: dict[str, Any], message_id: int) -> None:
        await self.logs.update_one(
            {"_id": document["_id"], "revision": document["revision"]},
            {"$set": {"confirmation_message_id": message_id}},
        )

    async def begin_edit(self, document: dict[str, Any]) -> None:
        await self.state.update_one(
            {"_id": self.user_id},
            {
                "$set": {
                    "edit": {
                        "target_log_id": document["_id"],
                        "target_revision": document["revision"],
                        "expires_at": utcnow() + timedelta(minutes=15),
                    }
                }
            },
            upsert=True,
        )

    async def editing(self) -> dict[str, Any] | None:
        state = await self.state.find_one({"_id": self.user_id})
        edit = state.get("edit") if state else None
        if edit and edit["expires_at"] > utcnow():
            return edit
        if edit:
            await self.cancel_edit()
        return None

    async def cancel_edit(self, log_id: ObjectId | None = None) -> None:
        query: dict[str, Any] = {"_id": self.user_id}
        if log_id:
            query["edit.target_log_id"] = log_id
        await self.state.update_one(query, {"$set": {"edit": None}})

    async def pending(self) -> list[dict[str, Any]]:
        return (
            await self.logs.find(
                {
                    "user_id": self.user_id,
                    "operation.status": "pending",
                    "status": {"$ne": "deleted"},
                }
            )
            .sort("received_at", 1)
            .to_list()
        )

    async def for_range(self, start: str, end: str) -> list[dict[str, Any]]:
        return (
            await self.logs.find(
                {
                    "user_id": self.user_id,
                    "status": "logged",
                    "meals": {"$elemMatch": {"date": {"$gte": start, "$lte": end}}},
                }
            )
            .sort("received_at", 1)
            .to_list()
        )

    async def nudge_date(self, message_id: int) -> str | None:
        document = await self.nudges.find_one(
            {"user_id": self.user_id, "message_id": message_id, "status": "sent"}
        )
        return document["date"] if document else None

    async def claim_nudge(self, day: str, slot: str) -> str | None:
        key = f"{self.user_id}:{day}:{slot}"
        try:
            await self.nudges.insert_one(
                {
                    "_id": key,
                    "user_id": self.user_id,
                    "date": day,
                    "slot": slot,
                    "status": "attempted",
                    "attempted_at": utcnow(),
                    "sent_at": None,
                    "message_id": None,
                }
            )
        except DuplicateKeyError:
            return None
        return key

    async def finish_nudge(self, key: str, message_id: int | None) -> None:
        await self.nudges.update_one(
            {"_id": key},
            {
                "$set": {
                    "status": "sent" if message_id else "failed",
                    "message_id": message_id,
                    "sent_at": utcnow() if message_id else None,
                }
            },
        )

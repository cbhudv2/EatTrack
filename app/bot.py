"""Private Telegram UX. Commands and buttons stay independent of AI availability."""

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

from aiogram import BaseMiddleware, Bot, Dispatcher, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    TelegramObject,
    Update,
)
from pymongo.errors import PyMongoError

from app.config import Settings
from app.exports import build_export, date_range, monthly_ranges
from app.journal import Journal, JournalError, Result
from app.models import totals
from app.repository import Repository

logger = logging.getLogger(__name__)
HELP = """Send what you ate, however roughly you remember it.
Example: “breakfast was 3 eggs and toast; lunch was a sandwich and coffee.”

I estimate typical portions and save immediately. No portion questions.
Write in any language; I preserve your text and translate it into English before estimating.
Say “afternoon snack” or “late-night dinner” when you remember the approximate time.
Your usual unspecified coffee is assumed to be one ~30ml espresso (~63mg caffeine).
Use “yesterday” or a date when needed. Reply directly to a nudge to use its date.
New messages add food, even if you mention a meal you logged before.

Undo removes a whole submission. Fix asks for a complete replacement of that submission.
Telegram's own message edit/delete does not change the journal.

/today — reported intake so far
/export YYYY-MM-DD YYYY-MM-DD — inclusive date-range JSON
/cancel — leave Fix mode
/help — this guide

Totals are estimates of reported food, not a complete measure of daily intake.
Text only for now. Messages pass through Telegram and Cloudflare; logs stay on your VPS."""


def authorized(update: Update, user_id: int) -> bool:
    message = update.message
    sender = message.from_user if message else None
    if update.callback_query:
        callback = update.callback_query
        if not isinstance(callback.message, Message):
            return False
        message, sender = callback.message, callback.from_user
    return bool(
        message
        and message.chat.type == "private"
        and message.chat.id == user_id
        and sender
        and sender.id == user_id
        and not sender.is_bot
    )


class AuthorizationMiddleware(BaseMiddleware):
    def __init__(self, user_id: int) -> None:
        self.user_id = user_id

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, Update) or not authorized(event, self.user_id):
            return None
        return await handler(event, data)


def keyboard(document: dict[str, Any], *, failed: bool = False) -> InlineKeyboardMarkup:
    suffix = f"{document['_id']}:{document['revision']}"
    buttons = [InlineKeyboardButton(text="Undo", callback_data=f"log:undo:{suffix}")]
    if failed:
        buttons.append(InlineKeyboardButton(text="Retry", callback_data=f"log:retry:{suffix}"))
    if document["status"] == "logged":
        buttons.append(InlineKeyboardButton(text="Fix", callback_data=f"log:fix:{suffix}"))
    return InlineKeyboardMarkup(inline_keyboard=[buttons])


def confirmation(document: dict[str, Any]) -> str:
    meals = document["meals"]
    total = totals(meals)
    slots = ", ".join(dict.fromkeys(meal_label(meal) for meal in meals))
    dates = ", ".join(sorted({meal["date"] for meal in meals}))
    text = f"Logged {slots} · {dates}: ~{total['kcal']} kcal, {total['protein_g']:g}g protein"
    if total["caffeine_mg"]:
        text += f", ~{total['caffeine_mg']:g}mg caffeine"
    return text + "."


def meal_label(meal: dict[str, Any]) -> str:
    slot = meal["meal_slot"] if meal["meal_slot"] != "unknown" else "food"
    period = meal.get("consumption_time", "unknown")
    return slot if period == "unknown" else f"{slot} ({period.replace('_', ' ')})"


def nutrient_text(value: int | float | None, unit: str) -> str:
    return "unknown" if value is None else f"{value:g}{unit}"


def summary_text(day: dict[str, Any]) -> str:
    if not day["has_logs"]:
        return f"{day['date']}: no food logged yet. That doesn’t mean zero intake."
    total = day["totals"]
    lines = [
        f"{day['date']} · reported intake so far",
        f"~{total['kcal']} kcal · {total['protein_g']:g}g protein · "
        f"{total['carbs_g']:g}g carbs · {total['fat_g']:g}g fat",
        f"Fiber: {nutrient_text(total['fiber_g'], 'g')} · "
        f"sugar: {nutrient_text(total['sugar_g'], 'g')} · "
        f"sat. fat: {nutrient_text(total['saturated_fat_g'], 'g')}",
        f"Sodium: {nutrient_text(total['sodium_mg'], 'mg')} · "
        f"caffeine: {nutrient_text(total['caffeine_mg'], 'mg')}",
        "",
    ]
    for meal in day["meals"]:
        names = ", ".join(item["name"] for item in meal["items"])
        if len(names) > 180:
            names = names[:177] + "…"
        lines.append(f"• {meal_label(meal)}: {names} (~{totals([meal])['kcal']} kcal)")
    if day["tags"]:
        lines.append("Tags: " + ", ".join(day["tags"]))
    lines.append("Estimates only; unlogged food isn’t included.")
    if any(value is None for value in total.values()):
        lines.append("Some nutrients weren’t estimated in older logs; their totals are unknown.")
    return "\n".join(lines)


class Controller:
    def __init__(self, bot: Bot, settings: Settings, repository: Repository, journal: Journal):
        self.bot = bot
        self.settings = settings
        self.repository = repository
        self.journal = journal
        self.lock = asyncio.Lock()

    async def send(self, text: str, **kwargs: Any) -> Message:
        return await self.bot.send_message(self.settings.telegram_user_id, text, **kwargs)

    async def send_long(self, text: str) -> None:
        # At most 3600 UTF-16 code units, even if every character is an astral emoji.
        for offset in range(0, len(text), 1800):
            await self.send(text[offset : offset + 1800])

    async def today(self) -> None:
        day = datetime.now(UTC).astimezone(self.settings.zone).date().isoformat()
        logs = await self.repository.for_range(day, day)
        exported = build_export(logs, day, day, self.settings.timezone)
        await self.send_long(summary_text(exported["days"][0]))

    async def export(self, args: list[str]) -> None:
        if len(args) != 2:
            await self.send("Use /export YYYY-MM-DD YYYY-MM-DD (inclusive).")
            return
        try:
            first, last = date_range(*args)
        except ValueError as error:
            await self.send(str(error))
            return
        logs = await self.repository.for_range(*args)
        result = build_export(logs, *args, self.settings.timezone)
        content = json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8")
        if len(content) <= 8_000_000:
            await self.send_export(content, *args)
            return
        await self.send("This export is large; sending it in monthly files.")
        for start, end in monthly_ranges(first, last):
            monthly = build_export(logs, start, end, self.settings.timezone)
            content = json.dumps(monthly, ensure_ascii=False, indent=2).encode("utf-8")
            if len(content) > 45_000_000:
                await self.send(f"{start}–{end} is too large. Export a shorter date range.")
                continue
            await self.send_export(content, start, end)

    async def send_export(self, content: bytes, start: str, end: str) -> None:
        await self.bot.send_document(
            self.settings.telegram_user_id,
            BufferedInputFile(content, filename=f"eattrack_{start}_{end}.json"),
        )

    async def present(self, result: Result) -> None:
        document = result.document
        if result.kind == "logged" and document:
            message = await self.send(confirmation(document), reply_markup=keyboard(document))
            await self.repository.set_confirmation(document, message.message_id)
        elif result.kind == "failed" and document:
            text = (
                "I saved your text, but couldn’t estimate it. It isn’t included in totals."
                if not document["meals"]
                else "Replacement saved, but estimation failed. Your previous log still counts."
            )
            if document["last_error_code"] == "replacement_not_food":
                text = "Send a complete food description using Fix. The previous log still counts."
            message = await self.send(text, reply_markup=keyboard(document, failed=True))
            await self.repository.set_confirmation(document, message.message_id)
        elif result.kind == "summary":
            await self.today()
        elif result.kind == "other":
            await self.send("Send what you ate and I’ll log it. Use /today for your summary.")
        elif result.kind == "stale":
            await self.send("That log changed. Use the buttons on its latest confirmation.")

    async def handle_message(self, message: Message) -> None:
        async with self.lock:
            try:
                await self._message(message)
            except JournalError as error:
                await self.send(str(error))
            except PyMongoError as error:
                logger.error("storage_failed error_class=%s", type(error).__name__)
                await self.send(
                    "Storage is unavailable. I couldn’t confirm this was saved. "
                    "Check /today before resending."
                )
            except TelegramAPIError as error:
                logger.warning("telegram_reply_failed error_class=%s", type(error).__name__)

    async def _message(self, message: Message) -> None:
        if not message.text:
            await self.send("Text only for now — tell me what you ate.")
            return
        text = message.text
        if not text.strip():
            return
        parts = text.split()
        command = parts[0].split("@")[0].lower()
        if command in ("/start", "/help"):
            await self.send_long(HELP)
        elif command == "/today":
            await self.today()
        elif command == "/export":
            await self.export(parts[1:])
        elif command == "/cancel":
            await self.repository.cancel_edit()
            await self.send("Fix mode cancelled. New food messages will add entries.")
        elif command.startswith("/"):
            await self.send("Unknown command. Use /help for the available commands.")
        else:
            with suppress(TelegramAPIError):
                await self.bot.send_chat_action(self.settings.telegram_user_id, "typing")
            result = await self.journal.ingest(
                message.message_id,
                text,
                message.date,
                message.reply_to_message.message_id if message.reply_to_message else None,
            )
            await self.present(result)

    async def handle_callback(self, callback: CallbackQuery) -> None:
        # Acknowledge before a potentially slow AI/storage operation.
        await callback.answer()
        async with self.lock:
            try:
                await self._callback(callback)
            except PyMongoError as error:
                logger.error("storage_failed error_class=%s", type(error).__name__)
                await self.send("Storage is unavailable. Please try the button again shortly.")
            except TelegramAPIError as error:
                logger.warning("telegram_callback_failed error_class=%s", type(error).__name__)

    async def _callback(self, callback: CallbackQuery) -> None:
        match = re.fullmatch(r"log:(undo|fix|retry):([a-f0-9]{24}):(\d{1,9})", callback.data or "")
        if not match:
            return
        action, log_id, revision_string = match.groups()
        revision = int(revision_string)
        document = await self.repository.get(log_id)
        if not document or document["revision"] != revision or document["status"] == "deleted":
            await self.send("That button is no longer current. Use the latest confirmation.")
            return
        if action == "undo":
            if await self.repository.undo(log_id, revision):
                await self.repository.cancel_edit(document["_id"])
                await self.send("Removed that submission from your totals.")
                if isinstance(callback.message, Message):
                    await callback.message.edit_reply_markup(reply_markup=None)
        elif action == "fix" and document["status"] == "logged":
            await self.repository.begin_edit(document)
            await self.send_long(
                "Send one complete replacement for ALL meals in this submission. "
                "Include dates for any meals on different days.\n"
                f"Default date: {document['date_context']['default_date']}. "
                "Relative dates keep the original message’s reference date: "
                f"{document['date_context']['reference_date']}.\n"
                "Fix mode lasts 15 minutes; /cancel exits.\n\nCurrent description:\n"
                + document["current_text"]
            )
        elif action == "retry":
            pending = await self.repository.retry(log_id, revision)
            if pending:
                await self.present(await self.journal.process(pending))
            else:
                await self.send("There’s no failed estimate to retry on that version.")

    async def recover(self) -> None:
        async with self.lock:
            try:
                for document in await self.repository.pending():
                    try:
                        await self.present(await self.journal.process(document))
                    except TelegramAPIError as error:
                        logger.warning("recovery_reply_failed error_class=%s", type(error).__name__)
            except PyMongoError as error:
                logger.error("recovery_storage_failed error_class=%s", type(error).__name__)


def create_dispatcher(controller: Controller) -> Dispatcher:
    dispatcher = Dispatcher(disable_fsm=True)
    dispatcher.update.outer_middleware(
        AuthorizationMiddleware(controller.settings.telegram_user_id)
    )
    router = Router(name="eattrack")
    router.message.register(controller.handle_message)
    router.callback_query.register(controller.handle_callback)
    dispatcher.include_router(router)
    return dispatcher

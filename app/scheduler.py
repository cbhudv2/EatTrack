"""Two local-clock nudges; no catch-up or repeated delivery after uncertain sends."""

import logging
from datetime import UTC, datetime

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from pymongo.errors import PyMongoError

from app.config import Settings
from app.repository import Repository

logger = logging.getLogger(__name__)


class Nudges:
    def __init__(self, settings: Settings, bot: Bot, repository: Repository) -> None:
        self.settings = settings
        self.bot = bot
        self.repository = repository
        self.scheduler = AsyncIOScheduler(timezone=settings.zone)

    async def send(self, slot: str) -> None:
        try:
            day = datetime.now(UTC).astimezone(self.settings.zone).date().isoformat()
            key = await self.repository.claim_nudge(day, slot)
            if key is None:
                return
            message_id = None
            try:
                message = await self.bot.send_message(
                    self.settings.telegram_user_id,
                    f"{day} · Anything else you’ve eaten today that you haven’t logged?",
                )
                message_id = message.message_id
            except TelegramAPIError as error:
                logger.warning("nudge_delivery_failed error_class=%s", type(error).__name__)
            await self.repository.finish_nudge(key, message_id)
        except PyMongoError as error:
            logger.error("nudge_storage_failed error_class=%s", type(error).__name__)

    def start(self) -> None:
        for index, clock in enumerate(self.settings.nudge_times.split(",")):
            hour, minute = map(int, clock.split(":"))
            self.scheduler.add_job(
                self.send,
                CronTrigger(hour=hour, minute=minute, timezone=self.settings.zone),
                args=[str(index)],
                id=f"nudge-{index}",
                coalesce=True,
                max_instances=1,
                misfire_grace_time=30,
            )
        self.scheduler.start()

    def stop(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

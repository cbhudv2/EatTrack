"""Single-process Telegram polling runtime."""

import asyncio
import logging
from contextlib import suppress

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.types import BotCommand
from pydantic import ValidationError

from app.ai import CloudflareClient
from app.bot import Controller, create_dispatcher
from app.config import Settings
from app.health import Health
from app.journal import Journal
from app.repository import Repository
from app.scheduler import Nudges


def configure_logging(level: str) -> None:
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # Transport/debug logs can include URLs (bot tokens), payloads, and database credentials.
    for name in ("httpx", "httpcore", "pymongo", "aiogram", "apscheduler"):
        logging.getLogger(name).setLevel(logging.CRITICAL)


async def run(settings: Settings) -> None:
    configure_logging(settings.log_level)
    repository = Repository(settings)
    ai = CloudflareClient(settings)
    bot = Bot(settings.telegram_bot_token.get_secret_value(), session=AiohttpSession(timeout=15))
    controller = Controller(bot, settings, repository, Journal(settings, repository, ai))
    nudges = Nudges(settings, bot, repository)
    health = Health(settings.health_state_path)
    heartbeat = None
    recovery = None
    try:
        health.clear()
        await repository.initialize()
        await bot.set_my_commands(
            [
                BotCommand(command=command, description=description)
                for command, description in (
                    ("start", "Start your nutrition journal"),
                    ("today", "Reported intake so far"),
                    ("export", "JSON: /export YYYY-MM-DD YYYY-MM-DD"),
                    ("cancel", "Leave Fix mode"),
                    ("help", "Examples and usage"),
                )
            ]
        )
        dispatcher = create_dispatcher(controller)

        async def ready() -> None:
            nonlocal heartbeat, recovery
            heartbeat = asyncio.create_task(health.heartbeat())
            recovery = asyncio.create_task(controller.recover())
            nudges.start()

        dispatcher.startup.register(ready)
        logging.getLogger(__name__).info("eattrack_started")
        await dispatcher.start_polling(
            bot,
            allowed_updates=["message", "callback_query"],
            handle_as_tasks=False,
            close_bot_session=False,
        )
    finally:
        nudges.stop()
        if recovery:
            recovery.cancel()
            with suppress(asyncio.CancelledError):
                await recovery
        if heartbeat:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
        health.clear()
        await ai.close()
        await bot.session.close()
        await repository.close()


def main() -> int:
    try:
        settings = Settings()
        asyncio.run(run(settings))
    except KeyboardInterrupt:
        return 0
    except ValidationError:
        print("Invalid configuration. Check required settings in .env.example.")
        return 1
    except Exception as error:
        # Never print exception bodies: provider/DB/Telegram errors can contain secrets.
        print(f"Startup/runtime failed ({type(error).__name__}). Check configuration/connectivity.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

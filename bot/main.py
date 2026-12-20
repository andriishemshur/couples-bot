"""Точка входа: python -m bot.main"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from .config import load_config
from .db import Database
from .handlers import router, send_events
from .topics import ClaudeTopicGenerator

CHECK_EVERY_SECONDS = 60


async def reminder_loop(bot: Bot, db: Database, tz) -> None:
    """Раз в минуту проверяет, не пора ли напомнить о свидании или попросить оценку."""
    while True:
        try:
            await send_events(bot, db, tz, datetime.now(timezone.utc))
        except Exception:
            logging.exception("Ошибка в цикле напоминаний")
        await asyncio.sleep(CHECK_EVERY_SECONDS)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config = load_config()
    db = Database(config.db_path)
    generator = ClaudeTopicGenerator() if config.use_claude else None
    logging.info("Темы: %s", "Claude API" if generator else "встроенный банк")

    bot = Bot(config.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp["db"] = db
    dp["tz"] = config.tz
    dp["generator"] = generator
    dp.include_router(router)

    reminders = asyncio.create_task(reminder_loop(bot, db, config.tz))
    try:
        await dp.start_polling(bot)
    finally:
        reminders.cancel()
        db.close()


if __name__ == "__main__":
    asyncio.run(main())

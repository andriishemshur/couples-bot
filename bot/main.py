"""Точка входа: python -m bot.main"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand

from .config import load_config
from .db import Database
from .handlers import command_list, router, send_events, send_questions
from .health import Health
from .i18n import DEFAULT_LANG, LANGS, DbI18nMiddleware, i18n
from .logs import setup_logging
from .storage import SQLiteStorage
from .topics import ClaudeTopicGenerator

CHECK_EVERY_SECONDS = 60

log = logging.getLogger(__name__)


async def reminder_loop(bot: Bot, db: Database, health: Health) -> None:
    """Раз в минуту: напоминания о свидании, просьбы об оценке и вопрос дня."""
    while True:
        try:
            now = datetime.now(UTC)
            await send_events(bot, db, now)
            await send_questions(bot, db, now)
            await bot.get_me()  # Telegram отвечает и токен рабочий
            health.beat()
        except Exception:
            log.exception("Ошибка в цикле напоминаний")
        await asyncio.sleep(CHECK_EVERY_SECONDS)


async def set_commands(bot: Bot) -> None:
    """Меню команд на языке пользователя; без языка в Telegram будет русское."""
    for lang in [None, *LANGS]:
        with i18n.use_locale(lang or DEFAULT_LANG):
            commands = [BotCommand(command=c, description=d) for c, d in command_list()]
        await bot.set_my_commands(commands, language_code=lang)


async def main() -> None:
    setup_logging()
    config = load_config()
    db = Database(config.db_path, default_tz=config.tz.key)
    generator = ClaudeTopicGenerator(db=db) if config.use_claude else None
    log.info("Темы: %s", "Claude API" if generator else "встроенный банк")

    bot = Bot(config.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=SQLiteStorage(db))
    dp["db"] = db
    dp["generator"] = generator
    DbI18nMiddleware(i18n).setup(dp)
    dp.include_router(router)
    await set_commands(bot)

    health = Health(db)
    runner = await health.start(config.health_port)
    reminders = asyncio.create_task(reminder_loop(bot, db, health))
    try:
        await dp.start_polling(bot)
    finally:
        reminders.cancel()
        await runner.cleanup()
        db.close()


if __name__ == "__main__":
    asyncio.run(main())

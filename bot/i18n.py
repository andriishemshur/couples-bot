"""Языки бота: русский (исходный текст), украинский, английский, чешский.

Строки в коде пишутся по-русски и оборачиваются в _(). Переводы лежат в bot/locales/<язык>/LC_MESSAGES.
После правки текстов: см. раздел «Переводы» в README.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from aiogram.types import TelegramObject
from aiogram.utils.i18n import I18n, I18nMiddleware

from .db import Database

LANGS = {"ru": "🇷🇺 Русский", "uk": "🇺🇦 Українська", "en": "🇬🇧 English", "cs": "🇨🇿 Čeština"}
DEFAULT_LANG = "ru"

i18n = I18n(path=Path(__file__).parent / "locales", default_locale=DEFAULT_LANG, domain="messages")


def _(text: str, locale: str | None = None) -> str:
    """Перевод на язык текущего пользователя (его выставляет middleware) или на locale."""
    return i18n.gettext(text, locale=locale)


def telegram_lang(code: str | None) -> str:
    """Язык из настроек Telegram -> один из наших."""
    code = (code or "").lower().split("-")[0]
    if code == "uk":
        return "uk"
    if code in ("cs", "sk"):
        return "cs"
    if code in ("ru", "be", "kk") or not code:
        return "ru"
    return "en"


def as_user(db: Database, tg_id: int):
    """Контекст на языке другого человека, например партнёра, которому пишем."""
    return i18n.use_locale(db.get_lang(tg_id) or DEFAULT_LANG)


class DbI18nMiddleware(I18nMiddleware):
    """Язык берётся из базы, а у нового пользователя из Telegram и сразу сохраняется."""

    async def get_locale(self, event: TelegramObject, data: dict[str, Any]) -> str:
        user = data.get("event_from_user")
        db: Database = data["db"]
        if user is None:
            return DEFAULT_LANG
        db.ensure_user(user.id, user.first_name or "", telegram_lang(user.language_code))
        return db.get_lang(user.id) or DEFAULT_LANG

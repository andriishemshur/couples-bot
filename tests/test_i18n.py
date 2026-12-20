"""Переводы: всё переведено, скомпилировано и плейсхолдеры не потеряны."""

import gettext
import re
from pathlib import Path

from babel.messages.pofile import read_po

from bot.i18n import LANGS, telegram_lang

LOCALES = Path(__file__).resolve().parent.parent / "bot" / "locales"
PLACEHOLDER = re.compile(r"\{\w+\}|</?\w+>")


def test_every_language_fully_translated_and_compiled():
    template = {m.id for m in read_po((LOCALES / "messages.pot").open("rb")) if m.id}
    for lang in LANGS:
        if lang == "ru":
            continue  # русский: исходный текст
        po = read_po((LOCALES / lang / "LC_MESSAGES" / "messages.po").open("rb"))
        mo = gettext.GNUTranslations((LOCALES / lang / "LC_MESSAGES" / "messages.mo").open("rb"))
        for m in po:
            if not m.id:
                continue
            assert m.string, f"{lang}: нет перевода для {m.id!r}"
            assert not m.fuzzy, f"{lang}: неточный перевод {m.id!r}"
            assert sorted(PLACEHOLDER.findall(m.id)) == sorted(PLACEHOLDER.findall(m.string)), (lang, m.id)
            assert mo.gettext(m.id) == m.string, f"{lang}: .mo устарел, запусти pybabel compile"
        assert {m.id for m in po if m.id} == template, f"{lang}: .po не совпадает с шаблоном, запусти pybabel update"


def test_telegram_lang_mapping():
    assert telegram_lang("uk") == "uk"
    assert telegram_lang("cs") == telegram_lang("sk") == "cs"
    assert telegram_lang("ru") == telegram_lang(None) == "ru"
    assert telegram_lang("de") == telegram_lang("en-US") == "en"

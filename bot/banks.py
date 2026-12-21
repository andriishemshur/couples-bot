"""Банки тем и вопросов дня на 4 языках из bot/data/*.jsonl.

Проверка: `python -m bot.banks` печатает все ошибки и дубли (код выхода 1, если они есть).
"""

from __future__ import annotations

import json
import re
import sys
from difflib import SequenceMatcher
from functools import cache
from pathlib import Path

from .catalog import AREAS, LEVELS, QUESTION_BANK, SUB_AREA, TOPIC_BANK

DATA = Path(__file__).parent / "data"
LANGS = ("ru", "uk", "en", "cs")
KINDS = ("memory", "dream", "taste", "whatif", "confession", "us")
MAX_TITLE = 100
SIMILAR = 0.85  # с какой похожести две строки считаются почти дублем
# Буквы, которых не бывает в языке: ловят перепутанную раскладку при переводе
# Слово, где латинская буква стоит вплотную к кириллической (например, «Ананcі» с латинской c)
MIXED = r"[a-zA-Z][а-яА-ЯёЁіїєґІЇЄҐ]|[а-яА-ЯёЁіїєґІЇЄҐ][a-zA-Z]"
FOREIGN = {"ru": "[іїєґІЇЄҐ]", "uk": "[ыэъёЫЭЪЁ]", "en": "[А-Яа-яЁё]", "cs": "[А-Яа-яЁё]"}


def _read(name: str) -> list[dict]:
    path = DATA / name
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@cache
def topics() -> list[dict]:
    return _read("topics.jsonl")


@cache
def questions() -> list[dict]:
    return _read("questions.jsonl")


def _norm(text: str) -> str:
    return re.sub(r"[^\w ]+", "", text.lower().replace("ё", "е")).strip()


def _dupes(texts: list[str]) -> list[tuple[int, int]]:
    """Пары индексов точных и почти одинаковых строк. ponytail: O(n²), на тысячах строк ещё секунды."""
    norm = [_norm(t) for t in texts]
    found = []
    m = SequenceMatcher(None)
    for j in range(len(norm)):
        m.set_seq2(norm[j])  # SequenceMatcher кэширует вторую строку, поэтому она во внешнем цикле
        for i in range(j):
            a, b = norm[i], norm[j]
            # по длинам сходство не выше 2·min/(сумма): отсекаем заведомо разные без сравнения
            if a != b and 2 * min(len(a), len(b)) < SIMILAR * (len(a) + len(b)):
                continue
            m.set_seq1(a)
            if a == b or (m.quick_ratio() >= SIMILAR and m.ratio() >= SIMILAR):
                found.append((i, j))
    return sorted(found)


def _check_langs(where: str, value, errors: list[str], limit: int | None = None) -> None:
    if not isinstance(value, dict) or set(value) != set(LANGS):
        errors.append(f"{where}: нужны ровно языки {LANGS}")
        return
    for lang in LANGS:
        text = value[lang]
        if not isinstance(text, str) or not text.strip():
            errors.append(f"{where}.{lang}: пусто")
        elif limit and len(text) > limit:
            errors.append(f"{where}.{lang}: {len(text)} символов, больше {limit}")
        elif FOREIGN.get(lang) and re.search(FOREIGN[lang], text):
            errors.append(f"{where}.{lang}: буквы другого языка: {text!r}")
        elif re.search(MIXED, text):
            errors.append(f"{where}.{lang}: латиница и кириллица в одном слове: {text!r}")


def check_topics(items: list[dict]) -> list[str]:
    errors = []
    for n, t in enumerate(items, 1):
        where = f"topics:{n}"
        if set(t) != {"area", "sub", "level", "title", "teaser"}:
            errors.append(f"{where}: лишние или пропущенные ключи {sorted(t)}")
            continue
        if t["area"] not in AREAS:
            errors.append(f"{where}: неизвестная область {t['area']!r}")
        if SUB_AREA.get(t["sub"]) != t["area"]:
            errors.append(f"{where}: подобласть {t['sub']!r} не из области {t['area']!r}")
        if t["level"] not in LEVELS:
            errors.append(f"{where}: уровень {t['level']!r}")
        _check_langs(f"{where}.title", t["title"], errors, MAX_TITLE)
        _check_langs(f"{where}.teaser", t["teaser"], errors)
    if errors:
        return errors
    old = [title for bank in TOPIC_BANK.values() for title, _ in bank]
    for lang in ("ru", "en"):
        texts = [t["title"][lang] for t in items] + (old if lang == "ru" else [])
        for i, j in _dupes(texts):
            other = f"topics:{j + 1}" if j < len(items) else "запасной банк catalog.py"
            errors.append(f"дубль ({lang}) topics:{i + 1} и {other}: {texts[i]!r} ~ {texts[j]!r}")
    return errors


def check_questions(items: list[dict]) -> list[str]:
    errors = []
    for n, q in enumerate(items, 1):
        where = f"questions:{n}"
        if set(q) != {*LANGS, "kind", "area"}:
            errors.append(f"{where}: лишние или пропущенные ключи {sorted(q)}")
            continue
        if q["kind"] not in KINDS:
            errors.append(f"{where}: тип {q['kind']!r}")
        if q["area"] != "any" and q["area"] not in AREAS:
            errors.append(f"{where}: область {q['area']!r}")
        _check_langs(where, {lang: q[lang] for lang in LANGS}, errors)
    if errors:
        return errors
    for lang in ("ru", "en"):
        texts = [q[lang] for q in items] + [q[lang] for q in QUESTION_BANK]
        for i, j in _dupes(texts):
            other = f"questions:{j + 1}" if j < len(items) else "запасной банк catalog.py"
            errors.append(f"дубль ({lang}) questions:{i + 1} и {other}: {texts[i]!r} ~ {texts[j]!r}")
    return errors


def main() -> int:
    from collections import Counter

    t, q = _read("topics.jsonl"), _read("questions.jsonl")
    errors = check_topics(t) + check_questions(q)
    print("\n".join(errors) or "ошибок и дублей нет")
    print(f"тем: {len(t)}, по уровням {dict(sorted(Counter(x.get('level') for x in t).items()))}")
    print(f"вопросов: {len(q)}, по типам {dict(Counter(x.get('kind') for x in q))}, "
          f"с областью {sum(x.get('area') != 'any' for x in q)}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())

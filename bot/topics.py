"""Генерация кандидатов в темы: через Claude API или из запасного банка."""

from __future__ import annotations

import json
import logging
import random

from .catalog import AREAS, LEVELS, TOPIC_BANK, area_label
from .matching import Profile, Topic, target_areas

log = logging.getLogger(__name__)

MODEL = "claude-opus-5-5"

# Язык, на котором Claude пишет темы: язык рассказчика
PROMPT_LANG = {"ru": "русском", "uk": "украинском", "en": "английском", "cs": "чешском"}

TOPICS_SCHEMA = {
    "type": "object",
    "properties": {
        "topics": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "area": {"type": "string", "enum": list(AREAS)},
                    "level": {"type": "integer", "enum": [1, 2, 3]},
                    "teaser": {"type": "string"},
                },
                "required": ["title", "area", "level", "teaser"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["topics"],
    "additionalProperties": False,
}


def bank_candidates(speaker: Profile, listener: Profile, rng: random.Random | None = None) -> list[Topic]:
    """Темы из банка: сначала нужные области, потом пара случайных для разнообразия."""
    rng = rng or random.Random()
    areas = target_areas(speaker, listener) or list(AREAS)
    result = [
        Topic(title=t, area=a, level=lvl, teaser=f"Это про {area_label(a).split(' ', 1)[-1].lower()}")
        for a in areas
        for t, lvl in TOPIC_BANK.get(a, [])
    ]
    others = [a for a in AREAS if a not in areas]
    for a in rng.sample(others, k=min(2, len(others))):
        t, lvl = rng.choice(TOPIC_BANK[a])
        result.append(Topic(title=t, area=a, level=lvl, teaser=f"Это про {area_label(a).split(' ', 1)[-1].lower()}"))
    rng.shuffle(result)
    return result


def build_prompt(speaker: Profile, listener: Profile, exclude: list[str], lang: str = "ru") -> str:
    areas = target_areas(speaker, listener) or list(AREAS)
    levels = "\n".join(f"{k} = {v[0]}: подготовка {v[1]}, формат: {v[2]}" for k, v in LEVELS.items())
    return (
        "Ты помогаешь паре устраивать свидания-мини-доклады: один рассказывает другому тему, "
        "которую подготовил заранее.\n"
        f"Придумай 10 конкретных тем для рассказчика.\n\n"
        f"Области (ключи): {', '.join(areas)}\n"
        f"Слушателю интересно: {', '.join(area_label(a) for a in listener.want)}\n"
        f"Рассказчик может рассказать: {', '.join(area_label(a) for a in speaker.can)}\n"
        f"Предпочтительный уровень рассказчика: {speaker.prep_level}\n"
        f"Уровни:\n{levels}\n"
        f"Не использовать темы со словами: {', '.join(speaker.taboo + listener.taboo) or 'нет'}\n"
        f"Уже были темы: {'; '.join(exclude) or 'нет'}\n\n"
        "Требования: тема конкретная и с интригой: не широкая область вроде «страна» или «эпоха», "
        "а узкий вопрос или неожиданный факт, на который хочется услышать ответ. Не бери самые "
        "заезженные факты из подборок «удивительное рядом». Тема посильна за время подготовки, "
        f"на {PROMPT_LANG.get(lang, 'русском')} языке. Поле teaser: одна короткая "
        "фраза-интрига для слушателя, которая не выдаёт тему. Поле area: один из ключей областей."
    )


class ClaudeTopicGenerator:
    """Генератор тем через Claude API. Ключ берётся из переменной ANTHROPIC_API_KEY."""

    def __init__(self, client=None, model: str = MODEL):
        if client is None:
            import anthropic  # импорт здесь, чтобы бот работал и без пакета

            client = anthropic.AsyncAnthropic()
        self.client = client
        self.model = model

    async def generate(self, speaker: Profile, listener: Profile, exclude: list[str],
                       lang: str = "ru") -> list[Topic]:
        response = await self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # при отказе модели API сам повторит запрос на запасной модели
            output_config={
                "effort": "low",
                "format": {"type": "json_schema", "schema": TOPICS_SCHEMA},
            },
            messages=[{"role": "user", "content": build_prompt(speaker, listener, exclude, lang)}],
        )
        if response.stop_reason == "refusal":
            log.warning("Claude отказался генерировать темы, беру темы из банка")
            return []
        text = next((b.text for b in response.content if b.type == "text"), "")
        return parse_topics(text)


def parse_topics(text: str) -> list[Topic]:
    """Разбирает JSON ответа и отбрасывает кривые элементы."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    topics = []
    for item in data.get("topics", []):
        try:
            topic = Topic.from_dict(item)
        except (KeyError, TypeError, ValueError):
            continue
        if topic.area in AREAS and topic.level in LEVELS and topic.title.strip():
            topics.append(topic)
    return topics


async def get_candidates(speaker: Profile, listener: Profile, exclude: list[str],
                         generator: ClaudeTopicGenerator | None, lang: str = "ru") -> list[Topic]:
    """Кандидаты для подбора. Если Claude недоступен, работает банк тем.

    ponytail: банк тем пока только на русском, для других языков нужен Claude; банк на 4 языках следующим этапом.
    """
    topics: list[Topic] = []
    if generator is not None:
        try:
            topics = await generator.generate(speaker, listener, exclude, lang)
        except Exception:  # сеть, ключ, лимиты: бот не должен падать
            log.exception("Не удалось получить темы от Claude, беру темы из банка")
    if len(topics) < 6:
        topics += bank_candidates(speaker, listener)
    return topics

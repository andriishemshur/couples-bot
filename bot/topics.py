"""Генерация кандидатов в темы: через Claude API или из запасного банка."""

from __future__ import annotations

import json
import logging
import random

from . import banks
from .catalog import AREAS, LEVELS, SUB_AREA, SUBAREAS, area_label
from .matching import Profile, Topic, target_areas

log = logging.getLogger(__name__)

MODEL = "claude-opus-5-5"

QUESTION_MODEL = "claude-haiku-5-5"  # вопрос дня: простая задача, в 20 раз дешевле Opus

PREP_SCHEMA = {
    "type": "object",
    "properties": {
        "hook": {"type": "string"},
        "points": {"type": "array", "items": {"type": "string"}},
        "sources": {"type": "string"},
        "question": {"type": "string"},
    },
    "required": ["hook", "points", "sources", "question"],
    "additionalProperties": False,
}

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
                    "sub": {"type": "string", "enum": ["", *SUB_AREA]},
                },
                "required": ["title", "area", "level", "teaser", "sub"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["topics"],
    "additionalProperties": False,
}


def bank_candidates(speaker: Profile, listener: Profile, rng: random.Random | None = None,
                    lang: str = "ru", exclude: list[str] | None = None) -> list[Topic]:
    """Темы из банка bot/data/topics.jsonl на языке рассказчика.

    Все темы нужных областей (отбирает pick_top), плюс пара случайных из других областей для разнообразия.
    Тема из exclude не возвращается ни на каком языке: если партнёры пишут на разных языках,
    второй не получит в переводе тему, которую ему уже рассказывали.
    """
    rng = rng or random.Random()
    areas = target_areas(speaker, listener) or list(AREAS)
    used = {t.strip().lower() for t in (exclude or [])}
    bank = [t for t in banks.topics() if not any(v.lower() in used for v in t["title"].values())]

    def make(t: dict) -> Topic:
        return Topic(title=t["title"].get(lang) or t["title"]["ru"], area=t["area"], level=t["level"],
                     teaser=t["teaser"].get(lang) or t["teaser"]["ru"], sub=t["sub"])

    result = [make(t) for t in bank if t["area"] in areas]
    others = [t for t in bank if t["area"] not in areas]
    result += [make(t) for t in rng.sample(others, k=min(2, len(others)))]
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
        f"Слушателю особенно интересно: {', '.join(SUBAREAS[SUB_AREA[s]][s] for s in listener.subs) or 'не уточнял'}\n"
        f"Подобласти (ключи): {'; '.join(f'{a}: ' + ', '.join(SUBAREAS[a]) for a in areas if a in SUBAREAS)}\n"
        f"Предпочтительный уровень рассказчика: {speaker.prep_level}\n"
        f"Уровни:\n{levels}\n"
        f"Не использовать темы со словами: {', '.join(speaker.taboo + listener.taboo) or 'нет'}\n"
        f"Уже были темы: {'; '.join(exclude) or 'нет'}\n\n"
        "Требования: тема конкретная и с интригой: не широкая область вроде «страна» или «эпоха», "
        "а узкий вопрос или неожиданный факт, на который хочется услышать ответ. Не бери самые "
        "заезженные факты из подборок «удивительное рядом». Тема посильна за время подготовки, "
        f"на {PROMPT_LANG.get(lang, 'русском')} языке. Поле teaser: одна короткая "
        "фраза-интрига для слушателя, которая не выдаёт тему. Поле area: один из ключей областей. "
        "Поле sub: ключ подобласти этой области или пустая строка. Примерно половину тем бери из "
        "подобластей, которые особенно интересны слушателю, если он их указал."
    )


def build_prep_prompt(topic: Topic, lang: str) -> str:
    name, prep, fmt = LEVELS.get(topic.level, LEVELS[1])
    return (
        "Человек готовит для партнёра короткий рассказ на свидании. Помоги ему подготовиться.\n\n"
        f"Тема: {topic.title}\n"
        f"Область: {area_label(topic.area)}\n"
        f"Уровень: {name}, подготовка {prep}, формат: {fmt}\n\n"
        "Дай: hook: первая фраза, которой можно начать и сразу заинтриговать; "
        "points: ровно 3 пункта по порядку рассказа, каждый в 1–2 предложения; "
        "sources: 1–2 предложения, где и что поискать (конкретные запросы или типы источников, без выдуманных ссылок); "
        "question: один вопрос или загадка слушателю по ходу рассказа.\n"
        "Если в каком-то факте не уверен, не утверждай его, а предложи проверить. "
        "Пиши живо, коротко, на «ты», без markdown, "
        f"на {PROMPT_LANG.get(lang, 'русском')} языке."
    )


LANG_NAMES = {"ru": "русский", "uk": "украинский", "en": "английский", "cs": "чешский"}


def build_question_prompt(langs: list[str], areas: list[str], taboo: list[str], recent: list[str]) -> str:
    return (
        "Придумай один вопрос дня для пары. Каждый отвечает отдельно, а ответ партнёра виден только после своего, "
        "поэтому вопрос должен быть интересен в обе стороны.\n"
        "Вопрос тёплый, конкретный, на него можно ответить за 1–3 предложения. Чередуй: воспоминания, мечты, "
        "вкусы, забавные «а что если», маленькие признания. Без интимного, без болезненных тем и без "
        "проверки отношений на прочность.\n"
        f"Интересы пары, можно иногда опираться на них: {', '.join(area_label(a) for a in areas) or 'любые'}\n"
        f"Не трогать: {', '.join(taboo) or 'нет'}\n"
        f"Не повторять эти вопросы: {'; '.join(recent[:30]) or 'нет'}\n\n"
        "Верни один и тот же вопрос на языках: "
        + ", ".join(f"{lang} = {LANG_NAMES.get(lang, lang)}" for lang in langs)
        + ". Каждый вариант звучит естественно на своём языке, а не как дословный перевод."
    )


class ClaudeTopicGenerator:
    """Всё, что делает Claude: темы, план подготовки, вопрос дня. Ключ берётся из ANTHROPIC_API_KEY."""

    def __init__(self, client=None, model: str = MODEL, db=None):
        if client is None:
            import anthropic  # импорт здесь, чтобы бот работал и без пакета

            client = anthropic.AsyncAnthropic()
        self.client = client
        self.model = model
        self.db = db  # если есть, каждый запрос пишется в events: по ним считаются расходы и лимит

    async def _ask(self, prompt: str, schema: dict, model: str | None = None,
                   kind: str = "", pair_id: int | None = None) -> dict | None:
        """Один запрос с ответом строго по JSON-схеме. None, если модель отказалась или JSON кривой."""
        response = await self.client.beta.messages.create(
            model=model or self.model,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # при отказе модели API сам повторит запрос на запасной модели
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": prompt}],
        )
        if self.db is not None:
            usage = response.usage
            self.db.log_event("claude_call", pair_id=pair_id, kind=kind, model=response.model,
                              input_tokens=usage.input_tokens, output_tokens=usage.output_tokens)
        if response.stop_reason == "refusal":
            log.warning("Claude отказался отвечать")
            return None
        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None

    async def generate(self, speaker: Profile, listener: Profile, exclude: list[str],
                       lang: str = "ru", pair_id: int | None = None) -> list[Topic]:
        data = await self._ask(build_prompt(speaker, listener, exclude, lang), TOPICS_SCHEMA,
                               kind="topics", pair_id=pair_id)
        return parse_topics(json.dumps(data)) if data else []

    async def prep_plan(self, topic: Topic, lang: str, pair_id: int | None = None) -> dict | None:
        """План рассказа: с чего начать, 3 пункта, где искать, вопрос слушателю."""
        data = await self._ask(build_prep_prompt(topic, lang), PREP_SCHEMA, kind="prep", pair_id=pair_id)
        return data if data and len(data.get("points", [])) >= 2 else None

    async def daily_question(self, langs: list[str], areas: list[str], taboo: list[str],
                             recent: list[str], pair_id: int | None = None) -> dict[str, str] | None:
        """Вопрос дня сразу на всех языках пары: {язык: текст}. Дешёвая модель, задача простая."""
        schema = {
            "type": "object",
            "properties": {lang: {"type": "string"} for lang in langs},
            "required": list(langs),
            "additionalProperties": False,
        }
        data = await self._ask(build_question_prompt(langs, areas, taboo, recent), schema, QUESTION_MODEL,
                               kind="question", pair_id=pair_id)
        if not data or not all(str(data.get(lang, "")).strip() for lang in langs):
            return None
        return {lang: data[lang].strip() for lang in langs}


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
        if topic.sub and SUB_AREA.get(topic.sub) != topic.area:
            topic.sub = ""  # подобласть из чужой области: просто не учитываем
        if topic.area in AREAS and topic.level in LEVELS and topic.title.strip():
            topics.append(topic)
    return topics


async def get_candidates(speaker: Profile, listener: Profile, exclude: list[str],
                         generator: ClaudeTopicGenerator | None, lang: str = "ru",
                         pair_id: int | None = None) -> list[Topic]:
    """Кандидаты для подбора. Если Claude недоступен или дал мало тем, добавляется банк тем."""
    topics: list[Topic] = []
    if generator is not None:
        try:
            topics = await generator.generate(speaker, listener, exclude, lang, pair_id=pair_id)
        except Exception:  # сеть, ключ, лимиты: бот не должен падать
            log.exception("Не удалось получить темы от Claude, беру темы из банка")
    if len(topics) < 6:
        topics += bank_candidates(speaker, listener, lang=lang, exclude=exclude)
    return topics

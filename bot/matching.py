"""Подбор тем: формула баллов и обновление интересов после свидания.

Здесь только чистые функции без базы и Telegram, поэтому их легко тестировать.
Балл темы для рассказчика A:
    интерес слушателя B × любопытство A × новизна × попадание в время подготовки
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Topic:
    title: str
    area: str
    level: int = 1
    teaser: str = ""  # интрига, которую видит слушатель, пока тема скрыта
    sub: str = ""  # подобласть, если известна

    def to_dict(self) -> dict:
        return {"title": self.title, "area": self.area, "level": self.level, "teaser": self.teaser, "sub": self.sub}

    @classmethod
    def from_dict(cls, data: dict) -> "Topic":
        return cls(
            title=data["title"],
            area=data["area"],
            level=int(data.get("level", 1)),
            teaser=data.get("teaser", ""),
            sub=data.get("sub", ""),
        )


@dataclass
class Profile:
    tg_id: int
    name: str = ""
    want: dict[str, float] = field(default_factory=dict)  # «хочу узнать»: область -> вес
    can: list[str] = field(default_factory=list)  # «могу рассказать»
    taboo: list[str] = field(default_factory=list)  # слова-табу
    prep_level: int = 1  # 1 лёгкий, 2 средний, 3 глубокий
    subs: list[str] = field(default_factory=list)  # уточнённые подобласти «хочу узнать»

    @property
    def complete(self) -> bool:
        return bool(self.want) and bool(self.can)


DEFAULT_WANT_WEIGHT = 1.0
MIN_WEIGHT, MAX_WEIGHT = 0.1, 3.0


def target_areas(speaker: Profile, listener: Profile) -> list[str]:
    """Области, где слушателю интересно, а рассказчик может рассказать."""
    both = [a for a in listener.want if a in speaker.can]
    if both:
        return sorted(both, key=lambda a: -listener.want[a])
    return sorted(listener.want, key=lambda a: -listener.want[a])


SUB_BONUS = 1.5  # тема из подобласти, которую слушатель отметил отдельно


def listener_interest(area: str, listener: Profile, sub: str = "") -> float:
    base = listener.want.get(area, 0.2)
    return base * SUB_BONUS if sub and sub in listener.subs else base


def speaker_curiosity(area: str, speaker: Profile) -> float:
    return 1.0 if area in speaker.can else 0.5


def novelty(topic: Topic, used_titles: set[str], recent_areas: set[str]) -> float:
    if topic.title.strip().lower() in used_titles:
        return 0.0
    if topic.area in recent_areas:
        return 0.6
    return 1.0


def prep_fit(topic_level: int, speaker_level: int) -> float:
    diff = abs(topic_level - speaker_level)
    return {0: 1.0, 1: 0.6}.get(diff, 0.25)


def _stem(word: str) -> str:
    """Грубая основа слова, чтобы «алкоголь» ловил и «алкоголя»."""
    word = word.strip().lower()
    return word[:-2] if len(word) > 5 else word


def is_taboo(topic: Topic, taboo: list[str]) -> bool:
    text = f"{topic.title} {topic.teaser}".lower()
    return any(_stem(word) and _stem(word) in text for word in taboo)


def score(topic: Topic, speaker: Profile, listener: Profile,
          used_titles: set[str], recent_areas: set[str]) -> float:
    if is_taboo(topic, speaker.taboo) or is_taboo(topic, listener.taboo):
        return 0.0
    return (
        listener_interest(topic.area, listener, topic.sub)
        * speaker_curiosity(topic.area, speaker)
        * novelty(topic, used_titles, recent_areas)
        * prep_fit(topic.level, speaker.prep_level)
    )


def pick_top(candidates: list[Topic], speaker: Profile, listener: Profile,
             used_titles: set[str] | None = None, recent_areas: set[str] | None = None,
             n: int = 3) -> list[Topic]:
    """Топ-n тем без повторов и тем с нулевым баллом."""
    used = {t.strip().lower() for t in (used_titles or set())}
    recent = recent_areas or set()
    seen: set[str] = set()
    scored: list[tuple[float, int, Topic]] = []
    for i, topic in enumerate(candidates):
        key = topic.title.strip().lower()
        if key in seen:
            continue
        seen.add(key)
        s = score(topic, speaker, listener, used, recent)
        if s > 0:
            scored.append((s, i, topic))
    # при равном балле сохраняем исходный порядок
    scored.sort(key=lambda x: (-x[0], x[1]))
    top: list[Topic] = []
    areas_in_top: set[str] = set()
    best = scored[0][0] if scored else 0
    # сначала берём разные области среди сильных тем, потом добираем лучшими
    for s, _, topic in scored:
        if s >= best * 0.3 and topic.area not in areas_in_top:
            top.append(topic)
            areas_in_top.add(topic.area)
        if len(top) == n:
            return top
    for _, _, topic in scored:
        if topic not in top:
            top.append(topic)
        if len(top) == n:
            break
    return top


def update_want(want: dict[str, float], area: str, rating: int, more: bool) -> dict[str, float]:
    """Новые веса «хочу узнать» слушателя после оценки рассказа (1–5)."""
    new = dict(want)
    base = new.get(area, 0.5 if more else 0.0)
    delta = (rating - 3) * 0.1 + (0.3 if more else 0.0)
    value = min(MAX_WEIGHT, max(MIN_WEIGHT, base + delta))
    if base == 0.0 and not more:
        return new  # область не интересовала и не заинтересовала
    new[area] = round(value, 2)
    return new

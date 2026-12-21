"""Логика свидания без Telegram: раунды, выбор тем, вето, напоминания, оценки.

Обработчики в handlers.py только вызывают эти функции и отправляют сообщения.
"""

from __future__ import annotations

import hashlib
import logging
import random
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import banks
from .catalog import N_, QUESTION_BANK
from .db import Assignment, Database, Pair, Question, Round
from .matching import Profile, Topic, pick_top, update_want
from .topics import ClaudeTopicGenerator, get_candidates

log = logging.getLogger(__name__)

QUESTION_HOUR = 19  # вопрос дня приходит в 19:00 по времени каждого
REMIND_EARLY = timedelta(hours=48)  # «за 2 дня»
REMIND_DAY = timedelta(hours=4)  # «в день свидания»
ASK_RATING_AFTER = timedelta(hours=3)


class ServiceError(Exception):
    """Ошибка, текст которой можно показать человеку. Текст по-русски, переводит его обработчик."""


# ---------- дата свидания ----------
# Слова «сегодня / завтра / послезавтра» на 4 языках -> сдвиг в днях
DAY_WORDS = {
    "сегодня": 0, "завтра": 1, "послезавтра": 2,
    "сьогодні": 0, "післязавтра": 2,
    "today": 0, "tomorrow": 1,
    "dnes": 0, "zítra": 1, "pozítří": 2,
}
_DATE_RE = re.compile(
    r"^\s*(?:(" + "|".join(DAY_WORDS) + r")|(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?)\s+(\d{1,2})[:.](\d{2})\s*$",
    re.IGNORECASE,
)


def parse_date(text: str, now: datetime, tz: ZoneInfo) -> datetime | None:
    """Понимает «27.12 19:00», «27.12.2026 19:00», «завтра 19:00» (и tomorrow, zítra, післязавтра). Время в tz или None."""
    m = _DATE_RE.match(text)
    if not m:
        return None
    word, day, month, year, hour, minute = m.groups()
    local_now = now.astimezone(tz)
    try:
        if word:
            shift = DAY_WORDS[word.lower()]
            d = (local_now + timedelta(days=shift)).date()
            result = datetime(d.year, d.month, d.day, int(hour), int(minute), tzinfo=tz)
        else:
            y = int(year) if year else local_now.year
            if y < 100:
                y += 2000
            result = datetime(y, int(month), int(day), int(hour), int(minute), tzinfo=tz)
            if not year and result <= local_now:
                result = result.replace(year=y + 1)
    except ValueError:
        return None
    if result <= local_now:
        return None
    return result


# ---------- подбор тем ----------
def _profiles(db: Database, speaker_id: int, listener_id: int) -> tuple[Profile, Profile]:
    speaker, listener = db.get_profile(speaker_id), db.get_profile(listener_id)
    if speaker is None or listener is None or not speaker.complete or not listener.complete:
        raise ServiceError(N_("Сначала оба должны заполнить анкету: /profile"))
    return speaker, listener


# Запросов к Claude на пару в сутки (UTC). Свидание с вето и планами берёт ~8, вопрос дня 1.
# Сверх лимита работает банк тем и запасные вопросы, бот не ломается.
CLAUDE_DAILY_LIMIT = 30


def claude_for(db: Database, pair_id: int, generator: ClaudeTopicGenerator | None) -> ClaudeTopicGenerator | None:
    """generator, если пара не выбрала дневной лимит, иначе None."""
    if generator is None:
        return None
    day_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    if db.count_events("claude_call", pair_id, day_start) < CLAUDE_DAILY_LIMIT:
        return generator
    log.warning("Пара %s выбрала дневной лимит Claude", pair_id)
    return None


async def make_top3(db: Database, pair: Pair, speaker_id: int,
                    generator: ClaudeTopicGenerator | None, exclude: set[str] | None = None) -> list[Topic]:
    listener_id = pair.partner_of(speaker_id)
    speaker, listener = _profiles(db, speaker_id, listener_id)
    used = db.used_titles(pair.id) | {t.lower() for t in (exclude or set())}
    lang = db.get_lang(speaker_id) or "ru"
    candidates = await get_candidates(speaker, listener, sorted(used), claude_for(db, pair.id, generator),
                                      lang, pair_id=pair.id)
    top = pick_top(candidates, speaker, listener, used, db.recent_areas(pair.id, speaker_id))
    if not top:
        raise ServiceError(N_("Не нашёл подходящих тем. Попробуй расширить анкету: /profile"))
    return top


async def start_round(db: Database, pair: Pair, mode: str, date_at: datetime,
                      generator: ClaudeTopicGenerator | None) -> tuple[Round, list[Assignment]]:
    """Новое свидание. В режиме gift тему для каждого выбирает партнёр, в self каждый сам."""
    if pair.user_b is None:
        raise ServiceError(N_("Сначала позови партнёра в пару: /pair"))
    if mode not in ("self", "gift"):
        raise ValueError(mode)
    tops = {uid: await make_top3(db, pair, uid, generator) for uid in (pair.user_a, pair.user_b)}
    rnd = db.create_round(pair.id, mode, date_at)
    assignments = []
    for speaker_id, top in tops.items():
        chooser_id = speaker_id if mode == "self" else pair.partner_of(speaker_id)
        assignments.append(db.create_assignment(rnd.id, speaker_id, chooser_id, top))
    db.log_event("date_created", pair_id=pair.id, round_id=rnd.id, mode=mode)
    return rnd, assignments


def topic_key(topic: Topic) -> str:
    """Короткая метка темы для кнопки: по ней видно, что кнопка из актуального списка."""
    return hashlib.md5(topic.title.encode()).hexdigest()[:6]


def choose_topic(db: Database, assignment_id: int, user_id: int, index: int, key: str | None = None) -> Assignment:
    """key: метка темы с кнопки. Если список уже сменился (вето), кнопка из старого сообщения не сработает."""
    a = _open_assignment(db, assignment_id)
    if a.chooser_id != user_id:
        raise ServiceError(N_("Эту тему выбираешь не ты"))
    if a.topic is not None:
        raise ServiceError(N_("Тема уже выбрана"))
    if not 0 <= index < len(a.candidates):
        raise ServiceError(N_("Такой темы нет в списке"))
    if key is not None and topic_key(a.candidates[index]) != key:
        raise ServiceError(N_("Список тем обновился, выбери тему в последнем сообщении"))
    db.set_topic(a.id, a.candidates[index])
    db.log_event("topic_picked", user_id=user_id, round_id=a.round_id, area=a.candidates[index].area)
    return db.get_assignment(a.id)


def set_hint(db: Database, assignment_id: int, user_id: int, hint: str) -> Assignment:
    a = _open_assignment(db, assignment_id)
    if a.chooser_id != user_id:
        raise ServiceError(N_("Подсказку пишет тот, кто выбрал тему"))
    db.set_hint(a.id, hint.strip()[:300])
    return db.get_assignment(a.id)


async def veto(db: Database, assignment_id: int, user_id: int,
               generator: ClaudeTopicGenerator | None) -> Assignment:
    """Одно вето на раунд для рассказчика.

    self: до выбора можно попросить три новые темы.
    gift: подаренную тему можно вернуть, и партнёр выберет из трёх новых.
    """
    a = _open_assignment(db, assignment_id)
    if a.speaker_id != user_id:
        raise ServiceError(N_("Вето может поставить только рассказчик"))
    if a.vetoed:
        raise ServiceError(N_("Вето в этом раунде уже использовано"))
    rnd = db.get_round(a.round_id)
    if rnd.mode == "self" and a.topic is not None:
        raise ServiceError(N_("Тема уже выбрана"))
    if rnd.mode == "gift" and a.topic is None:
        raise ServiceError(N_("Партнёр ещё не подарил тему"))
    pair = db.get_pair(rnd.pair_id)
    exclude = {t.title for t in a.candidates}
    # вето занимаем до запроса к Claude: пока он думает, второе нажатие уже получит отказ
    if not db.claim_veto(a.id):
        raise ServiceError(N_("Вето в этом раунде уже использовано"))
    try:
        top = await make_top3(db, pair, a.speaker_id, generator, exclude)
    except Exception:
        db.release_veto(a.id)  # темы не подобрались: вето не сгорает
        raise
    db.log_event("veto", user_id=user_id, pair_id=pair.id, round_id=rnd.id, mode=rnd.mode)
    db.set_topic(a.id, None)
    db.set_hint(a.id, "")
    db.set_candidates(a.id, top)
    if rnd.status == "ready":
        db.set_round(rnd.id, status="choosing")
    return db.get_assignment(a.id)


def mark_ready_if_complete(db: Database, round_id: int) -> bool:
    """True, если обе темы выбраны (и раунд только что стал готов)."""
    rnd = db.get_round(round_id)
    if rnd.status != "choosing":
        return False
    if all(a.topic is not None for a in db.round_assignments(round_id)):
        db.set_round(round_id, status="ready")
        return True
    return False


def _open_assignment(db: Database, assignment_id: int) -> Assignment:
    a = db.get_assignment(assignment_id)
    if a is None:
        raise ServiceError(N_("Не нашёл эту тему"))
    rnd = db.get_round(a.round_id)
    if rnd.status not in ("choosing", "ready"):
        raise ServiceError(N_("Это свидание уже прошло или отменено"))
    return a


# ---------- напоминания ----------
@dataclass
class Event:
    kind: str  # 'early', 'day', 'rate'
    round: Round


def due_events(db: Database, now: datetime) -> list[Event]:
    """Что пора отправить. Сразу ставит отметки, чтобы не отправить дважды."""
    events = []
    for rnd in db.open_rounds():
        if rnd.status in ("choosing", "ready"):
            if not rnd.reminded_2d and now >= rnd.date_at - REMIND_EARLY:
                db.set_round(rnd.id, reminded_2d=1)
                if now < rnd.date_at - REMIND_DAY:  # если свидание скоро, ранний пропускаем
                    events.append(Event("early", rnd))
            if not rnd.reminded_day and now >= rnd.date_at - REMIND_DAY:
                db.set_round(rnd.id, reminded_day=1)
                if now < rnd.date_at:
                    events.append(Event("day", rnd))
        if not rnd.asked_rating and now >= rnd.date_at + ASK_RATING_AFTER:
            db.set_round(rnd.id, asked_rating=1, status="rating")
            events.append(Event("rate", db.get_round(rnd.id)))
    return events


# ---------- оценки ----------
def rate(db: Database, round_id: int, rater_id: int, score: int, more: bool) -> tuple[bool, bool]:
    """Оценка рассказа партнёра. Возвращает (сохранено, раунд завершён)."""
    rnd = db.get_round(round_id)
    if rnd is None or rnd.status != "rating":
        raise ServiceError(N_("Сейчас нечего оценивать"))
    if not 1 <= score <= 5:
        raise ServiceError(N_("Оценка от 1 до 5"))
    pair = db.get_pair(rnd.pair_id)
    speaker_id = pair.partner_of(rater_id)
    talk = next((a for a in db.round_assignments(round_id) if a.speaker_id == speaker_id), None)
    if talk is None or talk.topic is None:
        raise ServiceError(N_("У партнёра не было темы в этот раз"))
    if not db.save_rating(round_id, rater_id, speaker_id, score, more):
        return False, False
    db.log_event("rated", user_id=rater_id, pair_id=pair.id, round_id=round_id, score=score, more=more)
    profile = db.get_profile(rater_id)
    profile.want = update_want(profile.want, talk.topic.area, score, more)
    db.save_profile(profile)
    talks = sum(1 for a in db.round_assignments(round_id) if a.topic is not None)
    done = db.ratings_count(round_id) >= talks
    if done:
        db.set_round(round_id, status="done")
    return True, done


# ---------- вопрос дня ----------
def local_day(db: Database, uid: int, now: datetime) -> str:
    return now.astimezone(db.get_tz(uid)).date().isoformat()


def due_questions(db: Database, now: datetime) -> list[tuple[Pair, int, str]]:
    """Кому пора прислать вопрос дня: (пара, кому, день). У каждого в 19:00 по его поясу."""
    due = []
    for pair in db.full_pairs():
        for uid in (pair.user_a, pair.user_b):
            if not db.wants_questions(uid) or now.astimezone(db.get_tz(uid)).hour < QUESTION_HOUR:
                continue
            day = local_day(db, uid, now)
            q = db.find_question(pair.id, day)
            if q is None or not db.question_sent(q.id, uid):
                due.append((pair, uid, day))
    return due


def bank_question(langs: list[str], areas: list[str], taboo: list[str], recent: list[str],
                  rng: random.Random | None = None) -> dict[str, str]:
    """Запасной вопрос из банка: свежий, без табу; чаще про интересы пары, иначе общий."""
    rng = rng or random
    seen = set(recent)
    pool = [q for q in banks.questions() + QUESTION_BANK
            if not any(q[lang] in seen for lang in langs)
            and not any(w.lower() in q[lang].lower() for w in taboo for lang in langs)]
    pool = pool or banks.questions()
    themed = [q for q in pool if q.get("area") in areas]
    # ponytail: «интересы пары» с вероятностью 1/2, без учёта типа вопроса; баланс типов добавить, если будут жалобы
    item = rng.choice(themed if themed and rng.random() < 0.5 else pool)
    return {lang: item[lang] for lang in langs}


async def question_for(db: Database, pair: Pair, day: str, generator: ClaudeTopicGenerator | None) -> Question:
    """Вопрос пары на этот день: уже заданный или новый, сразу на языках обоих."""
    q = db.find_question(pair.id, day)
    if q is not None:
        return q
    users = (pair.user_a, pair.user_b)
    langs = sorted({db.get_lang(u) or "ru" for u in users})
    profiles = [p for p in (db.get_profile(u) for u in users) if p]
    areas = sorted({a for p in profiles for a in p.want})
    taboo = sorted({w for p in profiles for w in p.taboo})
    recent = db.recent_questions(pair.id)
    texts = None
    generator = claude_for(db, pair.id, generator)
    if generator is not None:
        try:
            texts = await generator.daily_question(langs, areas, taboo, recent, pair_id=pair.id)
        except Exception:  # сеть, ключ, лимиты: берём запасной вопрос
            log.exception("Не удалось получить вопрос дня от Claude")
    if not texts:
        texts = bank_question(langs, areas, taboo, recent)
    return db.add_question(pair.id, day, texts)


def answer_question(db: Database, question_id: int, uid: int, text: str) -> tuple[Question, int, str | None]:
    """Сохраняет ответ. Возвращает (вопрос, партнёр, ответ партнёра или None, если он ещё не ответил)."""
    q = db.get_question(question_id)
    pair = db.get_pair(q.pair_id) if q else None
    if q is None or pair is None or uid not in (pair.user_a, pair.user_b):
        raise ServiceError(N_("Не нашёл этот вопрос"))
    if db.get_answer(q.id, uid):
        raise ServiceError(N_("Ты уже ответил(а) на этот вопрос"))
    db.save_answer(q.id, uid, text.strip()[:1000])
    partner = pair.partner_of(uid)
    partner_answer = db.get_answer(q.id, partner)
    db.log_event("question_answered", user_id=uid, pair_id=pair.id, question_id=q.id, second=bool(partner_answer))
    return q, partner, partner_answer


# ---------- помощь с подготовкой ----------
async def prep_plan(db: Database, assignment_id: int, uid: int,
                    generator: ClaudeTopicGenerator | None) -> tuple[Assignment, dict | None]:
    """План рассказа от Claude. Сохраняется, чтобы повторное нажатие ничего не стоило.
    None: Claude выключен или не ответил, тогда обработчик даёт общие советы."""
    a = db.get_assignment(assignment_id)
    if a is None or a.speaker_id != uid or a.topic is None:
        raise ServiceError(N_("План можно попросить только для своей выбранной темы"))
    plan = db.get_prep(a.id)
    cached = plan is not None
    pair_id = db.get_round(a.round_id).pair_id
    generator = claude_for(db, pair_id, generator)
    if plan is None and generator is not None:
        try:
            plan = await generator.prep_plan(a.topic, db.get_lang(uid) or "ru", pair_id=pair_id)
        except Exception:
            log.exception("Не удалось получить план подготовки от Claude")
        if plan:
            db.set_prep(a.id, plan)
    db.log_event("prep_requested", user_id=uid, round_id=a.round_id, cached=cached, ok=bool(plan))
    return a, plan


# ---------- архив и серия ----------
def _week(day) -> tuple[int, int]:
    year, week, _ = day.isocalendar()
    return year, week


def week_streak(dates: list[datetime], now: datetime, tz: ZoneInfo) -> int:
    """Сколько календарных недель подряд было свидание. Текущая неделя серию не рвёт, пока не закончилась."""
    weeks = {_week(d.astimezone(tz).date()) for d in dates if d <= now}
    day = now.astimezone(tz).date()
    if _week(day) not in weeks:
        day -= timedelta(weeks=1)
    streak = 0
    while _week(day) in weeks:
        streak += 1
        day -= timedelta(weeks=1)
    return streak


def pair_streak(db: Database, pair: Pair, uid: int, now: datetime) -> int:
    """Серия пары в неделях по часовому поясу uid. Считаются свидания, где была хотя бы одна тема."""
    dates = [r.date_at for r in db.past_rounds(pair.id, now)
             if any(a.topic for a in db.round_assignments(r.id))]
    return week_streak(dates, now, db.get_tz(uid))

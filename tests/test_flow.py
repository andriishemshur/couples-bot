"""Полный сценарий свидания на уровне сервисов, без Telegram."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from bot import services
from bot import banks
from bot.catalog import QUESTION_BANK
from bot.db import Database
from bot.matching import Profile
from bot.services import ServiceError

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / "test.db"))
    d.ensure_user(1, "Андрей")
    d.ensure_user(2, "Аня")
    d.save_profile(Profile(1, want={"space": 1.0, "art": 1.0}, can=["food", "history"], prep_level=1))
    d.save_profile(Profile(2, want={"food": 1.0, "history": 1.0}, can=["space", "art"], prep_level=2))
    yield d
    d.close()


def paired(db, a=1, b=2):
    invite = db.create_invite(a)
    pair, err = db.join_pair(invite.code, b)
    assert err == ""
    return pair


def test_pairing_errors(db):
    invite = db.create_invite(1)
    assert db.join_pair(invite.code, 1) == (None, "own_code")
    assert db.join_pair("ZZZZZZ", 2) == (None, "not_found")
    db.ensure_user(3, "Третий")
    db.join_pair(invite.code, 2)
    assert db.join_pair(invite.code, 3) == (None, "full")


def test_gift_round_full_flow(db):
    pair = paired(db)
    date_at = NOW + timedelta(days=3)
    rnd, assignments = asyncio.run(services.start_round(db, pair, "gift", date_at, None))
    assert len(assignments) == 2
    for a in assignments:
        assert a.chooser_id != a.speaker_id and len(a.candidates) == 3

    talk_1 = next(a for a in assignments if a.speaker_id == 1)
    # Андрей рассказывает Ане, значит темы про то, что интересно Ане
    assert all(t.area in ("food", "history") for t in talk_1.candidates)
    with pytest.raises(ServiceError):
        services.choose_topic(db, talk_1.id, 1, 0)  # выбирать должна Аня
    services.choose_topic(db, talk_1.id, 2, 0)
    services.set_hint(db, talk_1.id, 2, "хочу это услышать")

    # вето Андрея: тема сбрасывается, у Ани три новые
    old = {t.title for t in db.get_assignment(talk_1.id).candidates}
    vetoed = asyncio.run(services.veto(db, talk_1.id, 1, None))
    assert vetoed.topic is None and vetoed.vetoed
    assert not old & {t.title for t in vetoed.candidates}
    services.choose_topic(db, talk_1.id, 2, 1)
    with pytest.raises(ServiceError):
        asyncio.run(services.veto(db, talk_1.id, 1, None))  # второе вето нельзя

    assert not services.mark_ready_if_complete(db, rnd.id)
    talk_2 = next(a for a in assignments if a.speaker_id == 2)
    services.choose_topic(db, talk_2.id, 1, 2)
    assert services.mark_ready_if_complete(db, rnd.id)

    # напоминания
    assert [e.kind for e in services.due_events(db, NOW)] == []
    assert [e.kind for e in services.due_events(db, date_at - timedelta(hours=47))] == ["early"]
    assert [e.kind for e in services.due_events(db, date_at - timedelta(hours=3))] == ["day"]
    assert [e.kind for e in services.due_events(db, date_at + timedelta(hours=4))] == ["rate"]
    assert services.due_events(db, date_at + timedelta(hours=5)) == []

    # оценки обновляют интересы слушателя
    area = db.get_assignment(talk_1.id).topic.area
    before = db.get_profile(2).want.get(area, 0)
    assert services.rate(db, rnd.id, 2, 5, True) == (True, False)
    assert db.get_profile(2).want[area] > before
    assert services.rate(db, rnd.id, 2, 5, True) == (False, False)
    assert services.rate(db, rnd.id, 1, 4, False) == (True, True)
    assert db.get_round(rnd.id).status == "done"

    # в следующий раз выбранные темы не повторяются
    used = db.used_titles(pair.id)
    _, next_round = asyncio.run(services.start_round(db, pair, "self", date_at + timedelta(days=7), None))
    for a in next_round:
        assert not used & {t.title.lower() for t in a.candidates}


def test_self_round_veto_before_pick(db):
    pair = paired(db)
    _, assignments = asyncio.run(services.start_round(db, pair, "self", NOW + timedelta(days=1), None))
    a = assignments[0]
    assert a.chooser_id == a.speaker_id
    new = asyncio.run(services.veto(db, a.id, a.speaker_id, None))
    assert new.vetoed and len(new.candidates) == 3
    services.choose_topic(db, a.id, a.speaker_id, 0)


def test_close_date_skips_early_reminder(db):
    pair = paired(db)
    date_at = NOW + timedelta(hours=2)
    asyncio.run(services.start_round(db, pair, "self", date_at, None))
    assert [e.kind for e in services.due_events(db, NOW)] == ["day"]


def test_round_needs_complete_profiles(db):
    db.ensure_user(3, "Новый")
    invite = db.create_invite(1)
    db.delete_pair(invite.id)
    invite = db.create_invite(3)
    pair, _ = db.join_pair(invite.code, 1)
    with pytest.raises(ServiceError):
        asyncio.run(services.start_round(db, pair, "gift", NOW + timedelta(days=2), None))


def test_old_database_gets_new_columns(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE users (tg_id INTEGER PRIMARY KEY, name TEXT NOT NULL DEFAULT '', "
                "want TEXT NOT NULL DEFAULT '{}', can TEXT NOT NULL DEFAULT '[]', taboo TEXT NOT NULL DEFAULT '[]', "
                "prep_level INTEGER NOT NULL DEFAULT 1, pair_id INTEGER)")
    old.execute("INSERT INTO users (tg_id, name) VALUES (7, 'Старый')")
    old.commit()
    old.close()
    d = Database(path)
    assert d.get_lang(7) == "" and d.get_tz(7).key == "Europe/Prague"
    d.set_tz(7, "Europe/Kyiv")
    assert d.get_tz(7).key == "Europe/Kyiv"
    d.close()


class FakeClaude:
    """Подмена Claude: считает вызовы, отвечает заготовками."""

    def __init__(self):
        self.calls = []

    async def daily_question(self, langs, areas, taboo, recent, pair_id=None):
        self.calls.append(("question", tuple(langs)))
        return {lang: f"Вопрос на {lang}" for lang in langs}

    async def prep_plan(self, topic, lang, pair_id=None):
        self.calls.append(("prep", lang))
        return {"hook": "Начни с загадки", "points": ["раз", "два", "три"], "sources": "книги", "question": "Угадай?"}


def test_daily_question_schedule_and_blind_answers(db):
    pair = paired(db)
    db.set_lang(2, "en")
    evening = datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)  # 19:00 в Праге
    assert services.due_questions(db, evening - timedelta(minutes=1)) == []
    due = services.due_questions(db, evening)
    assert [(uid, day) for _, uid, day in due] == [(1, "2026-12-20"), (2, "2026-12-20")]

    claude = FakeClaude()
    q = asyncio.run(services.question_for(db, pair, "2026-12-20", claude))
    assert q.texts == {"en": "Вопрос на en", "ru": "Вопрос на ru"}  # сразу на языках обоих
    assert asyncio.run(services.question_for(db, pair, "2026-12-20", claude)).id == q.id
    assert len(claude.calls) == 1  # второй раз тот же вопрос из базы
    db.mark_question_sent(q.id, 1)
    db.mark_question_sent(q.id, 2)
    assert services.due_questions(db, evening) == []

    _, partner, partner_answer = services.answer_question(db, q.id, 1, "  мой ответ ")
    assert (partner, partner_answer) == (2, None)  # ответ партнёра ещё скрыт
    with pytest.raises(ServiceError):
        services.answer_question(db, q.id, 1, "ещё раз")
    _, partner, partner_answer = services.answer_question(db, q.id, 2, "my answer")
    assert (partner, partner_answer) == (1, "мой ответ")
    db.ensure_user(3, "Чужой")
    with pytest.raises(ServiceError):
        services.answer_question(db, q.id, 3, "я не из пары")


def test_daily_question_falls_back_to_bank(db):
    pair = paired(db)
    db.set_lang(1, "cs")
    q = asyncio.run(services.question_for(db, pair, "2026-12-21", None))
    assert set(q.texts) == {"cs", "ru"} and all(q.texts.values())
    db.set_wants_questions(2, False)
    late = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)
    assert [uid for _, uid, _ in services.due_questions(db, late)] == [1]


def test_prep_plan_cached_and_only_for_speaker(db):
    pair = paired(db)
    _, assignments = asyncio.run(services.start_round(db, pair, "self", NOW + timedelta(days=1), None))
    a = assignments[0]
    with pytest.raises(ServiceError):
        asyncio.run(services.prep_plan(db, a.id, a.speaker_id, None))  # тема ещё не выбрана
    services.choose_topic(db, a.id, a.speaker_id, 0)
    with pytest.raises(ServiceError):
        asyncio.run(services.prep_plan(db, a.id, pair.partner_of(a.speaker_id), None))
    assert asyncio.run(services.prep_plan(db, a.id, a.speaker_id, None))[1] is None  # без Claude
    claude = FakeClaude()
    plan = asyncio.run(services.prep_plan(db, a.id, a.speaker_id, claude))[1]
    assert plan["points"] == ["раз", "два", "три"]
    asyncio.run(services.prep_plan(db, a.id, a.speaker_id, claude))
    assert claude.calls == [("prep", "ru")]  # второй раз из базы, без запроса


def test_week_streak():
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Europe/Prague")
    now = datetime(2027, 1, 6, 12, 0, tzinfo=tz)  # среда, неделя 1 2027 года
    weekly = [now - timedelta(weeks=w) for w in (0, 1, 2)]  # три недели подряд через Новый год
    assert services.week_streak(weekly, now, tz) == 3
    # на этой неделе свидания ещё не было: серия жива, пока неделя не закончилась
    assert services.week_streak(weekly[1:], now, tz) == 2
    # пропущенная неделя рвёт серию
    assert services.week_streak([now, now - timedelta(weeks=2)], now, tz) == 1
    # будущие свидания не считаются
    assert services.week_streak([now + timedelta(days=2)], now, tz) == 0
    assert services.week_streak([], now, tz) == 0


def test_past_rounds_and_ratings(db):
    pair = paired(db)
    date_at = NOW + timedelta(days=1)
    rnd, assignments = asyncio.run(services.start_round(db, pair, "gift", date_at, None))
    for a in assignments:
        services.choose_topic(db, a.id, a.chooser_id, 0)
    assert db.past_rounds(pair.id, NOW) == []  # ещё не прошло
    later = date_at + timedelta(hours=4)
    services.due_events(db, later)
    services.rate(db, rnd.id, 2, 4, False)  # Аня оценила рассказ Андрея
    assert [r.id for r in db.past_rounds(pair.id, later)] == [rnd.id]
    assert db.round_ratings(rnd.id) == {1: 4}
    assert services.pair_streak(db, pair, 1, later) == 1
    # новое свидание, пока прошлое ждёт второй оценки: прошлое не отменяется
    nxt, _ = asyncio.run(services.start_round(db, pair, "self", datetime.now(timezone.utc) + timedelta(days=2), None))
    assert db.get_round(rnd.id).status == "rating"
    assert services.rate(db, rnd.id, 1, 5, True) == (True, True)
    db.set_round(nxt.id, status="cancelled")
    assert [r.id for r in db.past_rounds(pair.id, later + timedelta(days=30))] == [rnd.id]


class SlowClaude:
    """Отвечает с задержкой, как настоящий Claude: за это время человек успевает нажать кнопку ещё раз."""

    def __init__(self):
        self.n = 0

    async def generate(self, speaker, listener, exclude, lang="ru", pair_id=None):
        from bot.matching import Topic
        self.n += 1
        batch = self.n
        await asyncio.sleep(0.05)
        return [Topic(f"Тема {batch}-{i}", area, 1) for i, area in enumerate(list(listener.want) * 4)]


def test_double_tap_veto_uses_one_veto(db):
    pair = paired(db)
    _, assignments = asyncio.run(services.start_round(db, pair, "self", NOW + timedelta(days=1), None))
    a = assignments[0]
    claude = SlowClaude()

    async def two_taps():
        return await asyncio.gather(services.veto(db, a.id, a.speaker_id, claude),
                                    services.veto(db, a.id, a.speaker_id, claude), return_exceptions=True)

    results = asyncio.run(two_taps())
    assert sum(isinstance(r, ServiceError) for r in results) == 1  # второе нажатие отклонено
    shown = next(r for r in results if not isinstance(r, Exception)).candidates
    assert db.get_assignment(a.id).candidates == shown  # в базе тот же список, что увидел человек
    assert claude.n == 1


def test_pick_from_outdated_list_is_rejected(db):
    pair = paired(db)
    _, assignments = asyncio.run(services.start_round(db, pair, "self", NOW + timedelta(days=1), None))
    a = assignments[0]
    old_key = services.topic_key(a.candidates[0])
    asyncio.run(services.veto(db, a.id, a.speaker_id, None))
    with pytest.raises(ServiceError):
        services.choose_topic(db, a.id, a.speaker_id, 0, old_key)  # кнопка из старого сообщения
    fresh = db.get_assignment(a.id).candidates[0]
    assert services.choose_topic(db, a.id, a.speaker_id, 0, services.topic_key(fresh)).topic == fresh


def test_claude_daily_limit_falls_back(db):
    pair = paired(db)
    for _ in range(services.CLAUDE_DAILY_LIMIT):
        db.log_event("claude_call", pair_id=pair.id, kind="topics")
    claude = FakeClaude()
    q = asyncio.run(services.question_for(db, pair, "2026-12-21", claude))
    assert claude.calls == []  # лимит выбран: Claude не зовём
    assert q.text("ru") in [item["ru"] for item in QUESTION_BANK + banks.questions()]
    other = paired(db, 3, 4)
    assert services.claude_for(db, other.id, claude) is claude  # у другой пары лимит свой

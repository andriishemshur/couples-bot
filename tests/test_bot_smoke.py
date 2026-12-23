"""Прогон бота целиком без интернета: подменяем сессию Telegram и кормим боту апдейты."""

import asyncio
import datetime as dt

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.methods import EditMessageText, GetMe, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from bot.db import Database
from bot.handlers import router, send_events
from bot.i18n import DbI18nMiddleware, i18n
from bot.storage import SQLiteStorage


class FakeSession(BaseSession):
    """Вместо запросов к Telegram складывает их в список sent."""

    def __init__(self):
        super().__init__()
        self.sent = []

    async def close(self):
        pass

    async def stream_content(self, *args, **kwargs):
        raise NotImplementedError

    async def make_request(self, bot, method, timeout=None):
        self.sent.append(method)
        if isinstance(method, GetMe):
            return User(id=999, is_bot=True, first_name="Bot", username="couples_test_bot")
        if isinstance(method, (SendMessage, EditMessageText)):
            chat = Chat(id=getattr(method, "chat_id", 0) or 0, type="private")
            return Message(message_id=len(self.sent), date=dt.datetime.now(), chat=chat, text=method.text)
        return True

    def last_text(self, chat_id):
        for m in reversed(self.sent):
            if isinstance(m, SendMessage) and m.chat_id == chat_id:
                return m.text
        return ""


class Harness:
    def __init__(self, path=":memory:"):
        self.session = FakeSession()
        self.bot = Bot("123:ABC", session=self.session, default=DefaultBotProperties(parse_mode="HTML"))
        self.db = Database(path)
        self.dp = Dispatcher(storage=SQLiteStorage(self.db))
        self.dp["db"], self.dp["generator"] = self.db, None
        DbI18nMiddleware(i18n).setup(self.dp)
        router._parent_router = None  # router общий на модуль, а Harness в тестах создаётся заново
        self.dp.include_router(router)
        self.n = 0
        self.langs = {}  # uid -> language_code из Telegram

    def user(self, uid):
        return User(id=uid, is_bot=False, first_name=f"U{uid}", language_code=self.langs.get(uid, "ru"))

    async def text(self, uid, text):
        self.n += 1
        user = self.user(uid)
        msg = Message(message_id=self.n, date=dt.datetime.now(), chat=Chat(id=uid, type="private"),
                      from_user=user, text=text)
        await self.dp.feed_update(self.bot, Update(update_id=self.n, message=msg))

    async def press(self, uid, data):
        self.n += 1
        user = self.user(uid)
        msg = Message(message_id=self.n, date=dt.datetime.now(), chat=Chat(id=uid, type="private"), text="x")
        query = CallbackQuery(id=str(self.n), from_user=user, chat_instance="c", message=msg, data=data)
        await self.dp.feed_update(self.bot, Update(update_id=self.n, callback_query=query))


async def scenario():
    h = Harness()
    for uid, want, can in [(1, ["space", "art"], ["food", "history"]), (2, ["food", "history"], ["space", "art"])]:
        await h.text(uid, "/start")
        for a in want:
            await h.press(uid, f"w:{a}")
        await h.press(uid, "w:done")
        await h.press(uid, "sa:done")  # уточнение подобластей пропускаем
        for a in can:
            await h.press(uid, f"c:{a}")
        await h.press(uid, "c:done")
        await h.press(uid, "tb:skip")
        await h.press(uid, "lvl:1")
        assert h.db.get_profile(uid).complete

    await h.text(1, "/pair")
    code = h.db.get_pair_for_user(1).code
    assert code in h.session.last_text(1)
    await h.text(2, f"/start {code}")
    assert h.db.get_pair_for_user(2).user_b == 2

    await h.text(1, "/date")
    await h.text(1, "завтра 19:00")
    await h.press(1, "mode:gift")
    pair = h.db.get_pair_for_user(1)
    rnd = h.db.get_open_round(pair.id)
    assert rnd is not None
    for a in h.db.round_assignments(rnd.id):
        await h.press(a.chooser_id, f"pick:{a.id}:0")
        await h.text(a.chooser_id, "подсказка")
    assert h.db.get_round(rnd.id).status == "ready"
    assert "Обе темы выбраны" in h.session.last_text(1)

    await h.text(1, "/status")
    assert "Твоя тема" in h.session.last_text(1)

    await send_events(h.bot, h.db, rnd.date_at + dt.timedelta(hours=4))
    assert "Как прошло свидание" in h.session.last_text(2)
    for uid in (1, 2):
        await h.press(uid, f"rate:{rnd.id}:5")
        await h.press(uid, f"more:{rnd.id}:5:1")
    assert h.db.get_round(rnd.id).status == "done"
    assert "🔥" in h.session.last_text(1)  # строка серии; число зависит от реального дня недели

    await h.text(1, "/history")
    history = h.session.last_text(1)
    assert "Последние свидания" in history and "⭐⭐⭐⭐⭐" in history
    assert history.index("Ты:") < history.index("U2:")  # своя тема первой


def test_full_bot_scenario():
    asyncio.run(scenario())


async def fill_survey(h, uid, want, can, subs=()):
    await h.text(uid, "/start")
    for a in want:
        await h.press(uid, f"w:{a}")
    await h.press(uid, "w:done")
    for sub in subs:
        await h.press(uid, f"ss:{sub}")
    await h.press(uid, "sa:done")
    for a in can:
        await h.press(uid, f"c:{a}")
    await h.press(uid, "c:done")
    await h.press(uid, "tb:skip")
    await h.press(uid, "lvl:1")


async def languages_and_timezones():
    h = Harness()
    h.langs = {1: "uk", 2: "en"}
    await h.text(1, "/start")
    assert "1 з 4" in h.session.last_text(1)  # язык взят из Telegram
    await fill_survey(h, 1, ["space"], ["food"])
    await fill_survey(h, 2, ["food"], ["space"])
    await h.text(2, "/language")
    await h.press(2, "lang:cs")  # язык можно сменить командой
    assert h.db.get_lang(2) == "cs" and "Hotovo" in h.session.last_text(2)

    await h.text(2, "/timezone")
    await h.text(2, "Europe/London")
    assert h.db.get_tz(2).key == "Europe/London"
    await h.text(2, "/timezone")
    await h.text(2, "Mars/Base")
    assert "neznám" in h.session.last_text(2)

    await h.text(1, "/pair")
    await h.text(2, f"/join {h.db.get_pair_for_user(1).code}")
    assert "приєднався" in h.session.last_text(1)  # партнёру на его языке

    await h.text(1, "/date")
    await h.text(1, "завтра 19:00")  # по Праге: у партнёра в Лондоне это 18:00
    await h.press(1, "mode:self")
    assert "18:00" in next(m.text for m in h.session.sent
                           if isinstance(m, SendMessage) and m.chat_id == 2 and "naplánoval" in m.text)
    names = [e["name"] for e in h.db.conn.execute("SELECT name FROM events")]
    for event in ("start", "survey_done", "lang_set", "tz_set", "invite_created", "pair_joined", "date_created"):
        assert event in names


def test_languages_and_timezones():
    asyncio.run(languages_and_timezones())


async def survey_survives_restart(path):
    h = Harness(path)
    await h.text(1, "/start")
    await h.press(1, "w:space")
    h.db.close()
    h2 = Harness(path)  # перезапуск бота: анкета продолжается с того же места
    await h2.press(1, "w:done")
    assert "уточнить" in h2.session.last_text(1)
    assert (await h2.dp.storage.get_data(_key(h2, 1)))["want"] == ["space"]


def _key(h, uid):
    from aiogram.fsm.storage.base import StorageKey
    return StorageKey(bot_id=h.bot.id, chat_id=uid, user_id=uid)


def test_survey_survives_restart(tmp_path):
    asyncio.run(survey_survives_restart(str(tmp_path / "bot.db")))


async def question_and_prep():
    h = Harness()
    h.langs = {2: "en"}
    await fill_survey(h, 1, ["space"], ["food"])
    await fill_survey(h, 2, ["food"], ["space"])
    await h.text(1, "/pair")
    await h.text(2, f"/join {h.db.get_pair_for_user(1).code}")

    await h.text(1, "/question")
    assert "Вопрос дня" in h.session.last_text(1)
    qid = h.db.find_question(h.db.get_pair_for_user(1).id, h.db.conn.execute(
        "SELECT day FROM questions").fetchone()["day"]).id
    await h.text(2, "/question")  # партнёр получает тот же вопрос, на английском
    assert "Question of the day" in h.session.last_text(2)
    await h.press(1, f"qa:{qid}")
    await h.text(1, "Запах мандаринов")
    assert "Ответ сохранён" in h.session.last_text(1)
    assert "already answered" in h.session.last_text(2)
    await h.press(2, f"qa:{qid}")
    await h.text(2, "Fresh bread")
    assert "Запах мандаринов" in h.session.last_text(2)
    assert "Fresh bread" in h.session.last_text(1)

    await h.text(1, "/question off")
    assert not h.db.wants_questions(1)

    await h.text(1, "/date")
    await h.text(1, "завтра 19:00")
    await h.press(1, "mode:self")
    rnd = h.db.get_open_round(h.db.get_pair_for_user(1).id)
    mine = next(a for a in h.db.round_assignments(rnd.id) if a.speaker_id == 1)
    await h.press(1, f"pick:{mine.id}:0")
    await h.press(1, f"hint:skip:{mine.id}")
    await h.press(1, f"prep:{mine.id}")
    assert "Как подготовиться" in h.session.last_text(1)  # без Claude: общие советы


def test_question_and_prep():
    asyncio.run(question_and_prep())


async def privacy_and_delete():
    h = Harness()
    await h.text(1, "/start src_brno_chat")  # метка канала, а не код пары
    assert "Анкета" in h.session.last_text(1)
    start = h.db.conn.execute("SELECT data FROM events WHERE name = 'start' AND user_id = 1").fetchone()
    assert '"source": "brno_chat"' in start["data"]

    await fill_survey(h, 1, ["space"], ["food"])
    await fill_survey(h, 2, ["food"], ["space"])
    await h.text(1, "/pair")
    await h.text(2, f"/join {h.db.get_pair_for_user(1).code}")
    await h.text(1, "/question")
    await h.text(1, "/privacy")
    assert "Claude" in h.session.last_text(1) and "/delete_me" in h.session.last_text(1)

    await h.text(2, "/delete_me")
    await h.press(2, "delete_me:no")
    assert h.db.get_profile(2) is not None
    await h.text(2, "/delete_me")
    await h.press(2, "delete_me:yes")
    assert "удалены" in h.session.last_text(2)
    assert "пара распалась" in h.session.last_text(1)
    db = h.db
    assert db.conn.execute("SELECT COUNT(*) FROM users WHERE tg_id = 2").fetchone()[0] == 0
    for table in ("pairs", "questions", "answers", "rounds"):
        assert db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
    assert db.conn.execute("SELECT COUNT(*) FROM events WHERE user_id = 2").fetchone()[0] == 0
    assert db.conn.execute("SELECT COUNT(*) FROM fsm WHERE key LIKE '%:2'").fetchone()[0] == 0
    assert db.get_pair_for_user(1) is None and db.get_profile(1).complete  # у партнёра осталась анкета


def test_privacy_and_delete():
    asyncio.run(privacy_and_delete())


async def survey_subareas():
    h = Harness()
    await h.text(1, "/start")
    await h.press(1, "w:space")
    await h.press(1, "w:myth")
    await h.press(1, "w:done")
    assert "уточнить" in h.session.last_text(1)
    await h.press(1, "sa:space")
    await h.press(1, "ss:planets")
    await h.press(1, "ss:alien")
    await h.press(1, "ss:alien")  # передумал
    await h.press(1, "sa:back")
    await h.press(1, "sa:done")
    assert "2 из 4" in h.session.last_text(1)
    await h.press(1, "c:food")
    await h.press(1, "c:done")
    await h.press(1, "tb:skip")
    await h.press(1, "lvl:2")
    p = h.db.get_profile(1)
    assert set(p.want) == {"space", "myth"} and p.subs == ["planets"]


def test_survey_subareas():
    asyncio.run(survey_subareas())

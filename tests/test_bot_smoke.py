"""Прогон бота целиком без интернета: подменяем сессию Telegram и кормим боту апдейты."""

import asyncio
import datetime as dt
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import EditMessageText, GetMe, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from bot.db import Database
from bot.handlers import router, send_events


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
    def __init__(self):
        self.session = FakeSession()
        self.bot = Bot("123:ABC", session=self.session, default=DefaultBotProperties(parse_mode="HTML"))
        self.db = Database(":memory:")
        self.tz = ZoneInfo("Europe/Prague")
        self.dp = Dispatcher(storage=MemoryStorage())
        self.dp["db"], self.dp["tz"], self.dp["generator"] = self.db, self.tz, None
        self.dp.include_router(router)
        self.n = 0

    async def text(self, uid, text):
        self.n += 1
        user = User(id=uid, is_bot=False, first_name=f"U{uid}")
        msg = Message(message_id=self.n, date=dt.datetime.now(), chat=Chat(id=uid, type="private"),
                      from_user=user, text=text)
        await self.dp.feed_update(self.bot, Update(update_id=self.n, message=msg))

    async def press(self, uid, data):
        self.n += 1
        user = User(id=uid, is_bot=False, first_name=f"U{uid}")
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

    await send_events(h.bot, h.db, h.tz, rnd.date_at + dt.timedelta(hours=4))
    assert "Как прошло свидание" in h.session.last_text(2)
    for uid in (1, 2):
        await h.press(uid, f"rate:{rnd.id}:5")
        await h.press(uid, f"more:{rnd.id}:5:1")
    assert h.db.get_round(rnd.id).status == "done"


def test_full_bot_scenario():
    asyncio.run(scenario())

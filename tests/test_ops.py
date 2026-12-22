"""Логи без личных данных и проверка здоровья."""

import asyncio
import json
import logging
import sys

from aiohttp import ClientSession

from bot.db import Database
from bot.health import STALE_AFTER, Health
from bot.logs import JsonFormatter


def test_json_log_hides_personal_data(caplog):
    try:
        raise ValueError("секрет от Маши")
    except ValueError:
        record = logging.LogRecord("bot", logging.ERROR, "", 0, "chat %s\nValueError: секрет от Маши",
                                   (123456789,), sys.exc_info())
    line = JsonFormatter().format(record)
    entry = json.loads(line)
    assert "\n" not in line and "Маши" not in line and "123456789" not in line
    assert entry["error"] == "ValueError" and entry["where"] and entry["msg"] == "chat ***"

    token = logging.LogRecord("bot", logging.ERROR, "", 0, "bot123456789:AA-bb_CC/getMe", (), None)
    assert "AA-bb_CC" not in JsonFormatter().format(token)

    with caplog.at_level(logging.INFO, logger="bot.db"):
        Database(":memory:").log_event("rated", user_id=42, pair_id=7, score=5, mode="gift")
    entry = json.loads(JsonFormatter().format(caplog.records[-1]))
    assert entry["event"] == "rated" and entry["mode"] == "gift"
    assert not {"user_id", "pair_id", "score"} & entry.keys()


def test_health_endpoint():
    async def run():
        db = Database(":memory:")
        health = Health(db)
        runner = await health.start(0)  # 0: любой свободный порт
        url = f"http://127.0.0.1:{runner.addresses[0][1]}/health"

        async def status():
            async with ClientSession() as session, session.get(url) as response:
                return response.status, await response.json()

        try:
            assert await status() == (200, {"ok": True, "db": True, "last_loop_seconds_ago": 0})
            health.last_ok -= STALE_AFTER
            assert (await status())[0] == 503
            health.beat()
            assert (await status())[0] == 200
            db.close()
            code, body = await status()
            assert code == 503 and body["db"] is False
        finally:
            await runner.cleanup()

    asyncio.run(run())

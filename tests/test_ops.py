"""Логи без личных данных и проверка здоровья."""

import asyncio
import json
import logging
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from aiohttp import ClientSession

from bot import alert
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


def test_alert_only_on_state_change(tmp_path, monkeypatch):
    marker, sent = tmp_path / "health-alert", []
    state = {"reason": ""}
    monkeypatch.setattr(alert, "problem", lambda url: state["reason"])

    def run(notify=sent.append):
        alert.check("url", marker, notify, retry_after=0)

    run()
    assert sent == []
    state["reason"] = "HTTP 503"

    def broken(text):
        raise OSError("Telegram недоступен")

    with pytest.raises(OSError):
        run(broken)
    run()  # прошлое сообщение не ушло, повторяем
    run()  # сбой продолжается, второй раз не пишем
    assert len(sent) == 1 and "HTTP 503" in sent[0]
    state["reason"] = ""
    run()
    run()
    assert len(sent) == 2 and "снова" in sent[1]


def test_alert_reads_health_over_http():
    class Handler(BaseHTTPRequestHandler):
        code = 200

        def do_GET(self):
            self.send_response(self.code)
            self.end_headers()
            self.wfile.write(b'{"db": false}')

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/health"
    assert alert.problem(url) == ""
    Handler.code = 503
    assert "503" in alert.problem(url) and "db" in alert.problem(url)
    server.shutdown()
    server.server_close()
    assert "нет ответа" in alert.problem(url)

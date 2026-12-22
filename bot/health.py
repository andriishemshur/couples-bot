"""Проверка здоровья: GET http://127.0.0.1:8081/health отвечает 200 или 503. Наружу порт не открыт."""

from __future__ import annotations

import logging
import sqlite3
import time

from aiohttp import web

from .db import Database

STALE_AFTER = 300  # секунд без удачного прохода цикла: бот завис или Telegram недоступен

log = logging.getLogger(__name__)


class Health:
    def __init__(self, db: Database):
        self.db = db
        self.last_ok = time.monotonic()  # при старте даём циклу время на первый проход

    def beat(self) -> None:
        self.last_ok = time.monotonic()

    def report(self) -> dict:
        try:
            self.db.conn.execute("SELECT 1 FROM users LIMIT 1").fetchone()
            db_ok = True
        except sqlite3.Error:
            db_ok = False
        age = round(time.monotonic() - self.last_ok)
        return {"ok": db_ok and age < STALE_AFTER, "db": db_ok, "last_loop_seconds_ago": age}

    async def handle(self, request: web.Request) -> web.Response:
        report = self.report()
        return web.json_response(report, status=200 if report["ok"] else 503)

    async def start(self, port: int) -> web.AppRunner:
        app = web.Application()
        app.router.add_get("/health", self.handle)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", port).start()
        except OSError:  # порт занят: бот важнее проверки
            log.exception("Проверка здоровья не запустилась, порт занят")
        return runner

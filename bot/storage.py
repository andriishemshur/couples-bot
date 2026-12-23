"""Хранилище состояний aiogram в SQLite: анкета и ввод даты переживают перезапуск бота."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from aiogram.fsm.storage.base import (
    BaseStorage,
    DefaultKeyBuilder,
    StateType,
    StorageKey,
)

from .db import Database


class SQLiteStorage(BaseStorage):
    """Состояние диалогов aiogram (анкета, ввод даты) в той же базе: переживает перезапуск бота."""

    def __init__(self, db: Database):
        self.db = db
        self.keys = DefaultKeyBuilder()

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        value = state.state if hasattr(state, "state") else state
        self.db._exec(
            "INSERT INTO fsm (key, state) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET state = excluded.state",
            (self.keys.build(key), value),
        )

    async def get_state(self, key: StorageKey) -> str | None:
        row = self.db.conn.execute("SELECT state FROM fsm WHERE key = ?", (self.keys.build(key),)).fetchone()
        return row["state"] if row else None

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        self.db._exec(
            "INSERT INTO fsm (key, data) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET data = excluded.data",
            (self.keys.build(key), json.dumps(dict(data), ensure_ascii=False)),
        )
        # state.clear() сначала сбрасывает состояние, потом данные: пустую строку с id человека не храним
        self.db._exec("DELETE FROM fsm WHERE key = ? AND state IS NULL AND data = '{}'", (self.keys.build(key),))

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        row = self.db.conn.execute("SELECT data FROM fsm WHERE key = ?", (self.keys.build(key),)).fetchone()
        return json.loads(row["data"]) if row else {}

    async def close(self) -> None:
        pass  # соединение закрывает Database

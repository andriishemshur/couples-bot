"""Хранилище на SQLite. Один файл базы, без ORM, чтобы код было легко читать."""

from __future__ import annotations

import json
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .matching import Profile, Topic

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    tg_id       INTEGER PRIMARY KEY,
    name        TEXT NOT NULL DEFAULT '',
    want        TEXT NOT NULL DEFAULT '{}',   -- JSON: область -> вес
    can         TEXT NOT NULL DEFAULT '[]',   -- JSON: список областей
    taboo       TEXT NOT NULL DEFAULT '[]',   -- JSON: список слов
    prep_level  INTEGER NOT NULL DEFAULT 1,
    pair_id     INTEGER,
    lang        TEXT NOT NULL DEFAULT '',   -- пусто: язык из Telegram
    tz          TEXT NOT NULL DEFAULT ''    -- пусто: часовой пояс по умолчанию (TZ_NAME)
);
CREATE TABLE IF NOT EXISTS pairs (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    code    TEXT UNIQUE NOT NULL,
    user_a  INTEGER NOT NULL,
    user_b  INTEGER
);
CREATE TABLE IF NOT EXISTS rounds (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    pair_id       INTEGER NOT NULL,
    mode          TEXT NOT NULL,            -- 'self' или 'gift'
    date_at       TEXT NOT NULL,            -- ISO, UTC
    status        TEXT NOT NULL DEFAULT 'choosing', -- choosing, ready, rating, done, cancelled
    reminded_2d   INTEGER NOT NULL DEFAULT 0,
    reminded_day  INTEGER NOT NULL DEFAULT 0,
    asked_rating  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS assignments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    round_id    INTEGER NOT NULL,
    speaker_id  INTEGER NOT NULL,           -- кто рассказывает
    chooser_id  INTEGER NOT NULL,           -- кто выбирает тему (сам рассказчик или партнёр)
    candidates  TEXT NOT NULL DEFAULT '[]', -- JSON: топ-3 темы
    topic       TEXT,                       -- JSON выбранной темы
    hint        TEXT NOT NULL DEFAULT '',
    vetoed      INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS ratings (
    round_id    INTEGER NOT NULL,
    rater_id    INTEGER NOT NULL,
    speaker_id  INTEGER NOT NULL,
    score       INTEGER NOT NULL,
    more        INTEGER NOT NULL,
    PRIMARY KEY (round_id, rater_id)
);
CREATE TABLE IF NOT EXISTS fsm (
    key    TEXT PRIMARY KEY,                -- чат и пользователь, см. storage.py
    state  TEXT,
    data   TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       TEXT NOT NULL,                 -- ISO, UTC
    name     TEXT NOT NULL,                 -- start, survey_done, pair_joined, date_created, ...
    user_id  INTEGER,
    pair_id  INTEGER,
    data     TEXT NOT NULL DEFAULT '{}'
);
"""

# Колонки, которых не было в первой версии: старые базы получают их при запуске
MIGRATIONS = [
    "ALTER TABLE users ADD COLUMN lang TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE users ADD COLUMN tz TEXT NOT NULL DEFAULT ''",
]

OPEN_STATUSES = ("choosing", "ready", "rating")


@dataclass
class Pair:
    id: int
    code: str
    user_a: int
    user_b: int | None

    def partner_of(self, tg_id: int) -> int | None:
        return self.user_b if tg_id == self.user_a else self.user_a


@dataclass
class Round:
    id: int
    pair_id: int
    mode: str
    date_at: datetime
    status: str
    reminded_2d: bool
    reminded_day: bool
    asked_rating: bool


@dataclass
class Assignment:
    id: int
    round_id: int
    speaker_id: int
    chooser_id: int
    candidates: list[Topic]
    topic: Topic | None
    hint: str
    vetoed: bool


class Database:
    def __init__(self, path: str = "couples.db", default_tz: str = "Europe/Prague"):
        self.default_tz = ZoneInfo(default_tz)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        columns = {r["name"] for r in self.conn.execute("PRAGMA table_info(users)")}
        if columns:  # старая база: сначала добавляем недостающие колонки
            for sql in MIGRATIONS:
                if sql.split(" ADD COLUMN ")[1].split()[0] not in columns:
                    self.conn.execute(sql)
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def _exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        cur = self.conn.execute(sql, params)
        self.conn.commit()
        return cur

    # ---------- пользователи ----------
    def ensure_user(self, tg_id: int, name: str, lang: str = "") -> None:
        """Создаёт пользователя или обновляет имя. Язык ставится, только если ещё не выбран."""
        self._exec(
            "INSERT INTO users (tg_id, name, lang) VALUES (?, ?, ?) "
            "ON CONFLICT(tg_id) DO UPDATE SET name = excluded.name, "
            "lang = CASE WHEN users.lang = '' THEN excluded.lang ELSE users.lang END",
            (tg_id, name, lang),
        )

    def get_profile(self, tg_id: int) -> Profile | None:
        row = self.conn.execute("SELECT * FROM users WHERE tg_id = ?", (tg_id,)).fetchone()
        if row is None:
            return None
        return Profile(
            tg_id=row["tg_id"],
            name=row["name"],
            want=json.loads(row["want"]),
            can=json.loads(row["can"]),
            taboo=json.loads(row["taboo"]),
            prep_level=row["prep_level"],
        )

    def save_profile(self, p: Profile) -> None:
        self._exec(
            "UPDATE users SET want = ?, can = ?, taboo = ?, prep_level = ? WHERE tg_id = ?",
            (json.dumps(p.want, ensure_ascii=False), json.dumps(p.can), json.dumps(p.taboo, ensure_ascii=False),
             p.prep_level, p.tg_id),
        )

    def get_lang(self, tg_id: int) -> str:
        row = self.conn.execute("SELECT lang FROM users WHERE tg_id = ?", (tg_id,)).fetchone()
        return row["lang"] if row else ""

    def set_lang(self, tg_id: int, lang: str) -> None:
        self._exec("UPDATE users SET lang = ? WHERE tg_id = ?", (lang, tg_id))

    def get_tz(self, tg_id: int) -> ZoneInfo:
        """Часовой пояс пользователя, а если не задан, то общий по умолчанию."""
        row = self.conn.execute("SELECT tz FROM users WHERE tg_id = ?", (tg_id,)).fetchone()
        if row and row["tz"]:
            try:
                return ZoneInfo(row["tz"])
            except (ZoneInfoNotFoundError, ValueError):
                pass
        return self.default_tz

    def set_tz(self, tg_id: int, tz: str) -> None:
        self._exec("UPDATE users SET tz = ? WHERE tg_id = ?", (tz, tg_id))

    # ---------- аналитика ----------
    def log_event(self, name: str, user_id: int | None = None, pair_id: int | None = None, **data) -> None:
        """Одна строка на шаг пары: по ним видно, где люди отваливаются."""
        self._exec(
            "INSERT INTO events (ts, name, user_id, pair_id, data) VALUES (?, ?, ?, ?, ?)",
            (datetime.now(timezone.utc).isoformat(timespec="seconds"), name, user_id, pair_id,
             json.dumps(data, ensure_ascii=False)),
        )

    # ---------- пары ----------
    def _pair_from_row(self, row) -> Pair | None:
        return Pair(row["id"], row["code"], row["user_a"], row["user_b"]) if row else None

    def get_pair_for_user(self, tg_id: int) -> Pair | None:
        row = self.conn.execute(
            "SELECT * FROM pairs WHERE user_a = ? OR user_b = ? ORDER BY id DESC LIMIT 1", (tg_id, tg_id)
        ).fetchone()
        return self._pair_from_row(row)

    def get_pair(self, pair_id: int) -> Pair | None:
        return self._pair_from_row(self.conn.execute("SELECT * FROM pairs WHERE id = ?", (pair_id,)).fetchone())

    def create_invite(self, tg_id: int) -> Pair:
        """Код-приглашение. Если пара или приглашение уже есть, возвращает их."""
        existing = self.get_pair_for_user(tg_id)
        if existing:
            return existing
        code = secrets.token_hex(3).upper()
        cur = self._exec("INSERT INTO pairs (code, user_a) VALUES (?, ?)", (code, tg_id))
        self._exec("UPDATE users SET pair_id = ? WHERE tg_id = ?", (cur.lastrowid, tg_id))
        return self.get_pair(cur.lastrowid)

    def join_pair(self, code: str, tg_id: int) -> tuple[Pair | None, str]:
        """Присоединяет к паре по коду. Возвращает (пара, ошибка)."""
        row = self.conn.execute("SELECT * FROM pairs WHERE code = ?", (code.strip().upper(),)).fetchone()
        pair = self._pair_from_row(row)
        if pair is None:
            return None, "not_found"
        if pair.user_a == tg_id:
            return None, "own_code"
        if pair.user_b is not None and pair.user_b != tg_id:
            return None, "full"
        current = self.get_pair_for_user(tg_id)
        if current and current.id != pair.id:
            if current.user_b is None:
                self.delete_pair(current.id)  # бросаем своё неиспользованное приглашение
            else:
                return None, "already_paired"
        self._exec("UPDATE pairs SET user_b = ? WHERE id = ?", (tg_id, pair.id))
        self._exec("UPDATE users SET pair_id = ? WHERE tg_id = ?", (pair.id, tg_id))
        return self.get_pair(pair.id), ""

    def delete_pair(self, pair_id: int) -> None:
        self._exec("UPDATE rounds SET status = 'cancelled' WHERE pair_id = ?", (pair_id,))
        self._exec("UPDATE users SET pair_id = NULL WHERE pair_id = ?", (pair_id,))
        self._exec("DELETE FROM pairs WHERE id = ?", (pair_id,))

    # ---------- раунды (одно свидание) ----------
    def _round_from_row(self, row) -> Round | None:
        if row is None:
            return None
        return Round(
            id=row["id"], pair_id=row["pair_id"], mode=row["mode"],
            date_at=datetime.fromisoformat(row["date_at"]), status=row["status"],
            reminded_2d=bool(row["reminded_2d"]), reminded_day=bool(row["reminded_day"]),
            asked_rating=bool(row["asked_rating"]),
        )

    def create_round(self, pair_id: int, mode: str, date_at: datetime) -> Round:
        self._exec(
            f"UPDATE rounds SET status = 'cancelled' WHERE pair_id = ? AND status IN {OPEN_STATUSES}",
            (pair_id,),
        )
        cur = self._exec(
            "INSERT INTO rounds (pair_id, mode, date_at) VALUES (?, ?, ?)",
            (pair_id, mode, date_at.astimezone(timezone.utc).isoformat()),
        )
        return self.get_round(cur.lastrowid)

    def get_round(self, round_id: int) -> Round | None:
        return self._round_from_row(self.conn.execute("SELECT * FROM rounds WHERE id = ?", (round_id,)).fetchone())

    def get_open_round(self, pair_id: int) -> Round | None:
        row = self.conn.execute(
            f"SELECT * FROM rounds WHERE pair_id = ? AND status IN {OPEN_STATUSES} ORDER BY id DESC LIMIT 1",
            (pair_id,),
        ).fetchone()
        return self._round_from_row(row)

    def open_rounds(self) -> list[Round]:
        rows = self.conn.execute(f"SELECT * FROM rounds WHERE status IN {OPEN_STATUSES}").fetchall()
        return [self._round_from_row(r) for r in rows]

    def set_round(self, round_id: int, **fields) -> None:
        allowed = {"status", "reminded_2d", "reminded_day", "asked_rating"}
        for key, value in fields.items():
            if key not in allowed:
                raise ValueError(key)
            self._exec(f"UPDATE rounds SET {key} = ? WHERE id = ?", (value, round_id))

    # ---------- темы раунда ----------
    def _assignment_from_row(self, row) -> Assignment | None:
        if row is None:
            return None
        return Assignment(
            id=row["id"], round_id=row["round_id"], speaker_id=row["speaker_id"], chooser_id=row["chooser_id"],
            candidates=[Topic.from_dict(d) for d in json.loads(row["candidates"])],
            topic=Topic.from_dict(json.loads(row["topic"])) if row["topic"] else None,
            hint=row["hint"], vetoed=bool(row["vetoed"]),
        )

    def create_assignment(self, round_id: int, speaker_id: int, chooser_id: int, candidates: list[Topic]) -> Assignment:
        cur = self._exec(
            "INSERT INTO assignments (round_id, speaker_id, chooser_id, candidates) VALUES (?, ?, ?, ?)",
            (round_id, speaker_id, chooser_id, _dump_topics(candidates)),
        )
        return self.get_assignment(cur.lastrowid)

    def get_assignment(self, assignment_id: int) -> Assignment | None:
        row = self.conn.execute("SELECT * FROM assignments WHERE id = ?", (assignment_id,)).fetchone()
        return self._assignment_from_row(row)

    def round_assignments(self, round_id: int) -> list[Assignment]:
        rows = self.conn.execute("SELECT * FROM assignments WHERE round_id = ? ORDER BY id", (round_id,)).fetchall()
        return [self._assignment_from_row(r) for r in rows]

    def set_topic(self, assignment_id: int, topic: Topic | None) -> None:
        value = json.dumps(topic.to_dict(), ensure_ascii=False) if topic else None
        self._exec("UPDATE assignments SET topic = ? WHERE id = ?", (value, assignment_id))

    def set_hint(self, assignment_id: int, hint: str) -> None:
        self._exec("UPDATE assignments SET hint = ? WHERE id = ?", (hint, assignment_id))

    def set_candidates(self, assignment_id: int, candidates: list[Topic]) -> None:
        self._exec("UPDATE assignments SET candidates = ? WHERE id = ?", (_dump_topics(candidates), assignment_id))

    def mark_vetoed(self, assignment_id: int) -> None:
        self._exec("UPDATE assignments SET vetoed = 1 WHERE id = ?", (assignment_id,))

    def used_titles(self, pair_id: int) -> set[str]:
        """Все темы, которые уже были у пары, чтобы не повторяться."""
        rows = self.conn.execute(
            "SELECT a.topic FROM assignments a JOIN rounds r ON r.id = a.round_id "
            "WHERE r.pair_id = ? AND a.topic IS NOT NULL",
            (pair_id,),
        ).fetchall()
        return {json.loads(r["topic"])["title"].strip().lower() for r in rows}

    def recent_areas(self, pair_id: int, speaker_id: int, limit: int = 2) -> set[str]:
        rows = self.conn.execute(
            "SELECT a.topic FROM assignments a JOIN rounds r ON r.id = a.round_id "
            "WHERE r.pair_id = ? AND a.speaker_id = ? AND a.topic IS NOT NULL ORDER BY a.id DESC LIMIT ?",
            (pair_id, speaker_id, limit),
        ).fetchall()
        return {json.loads(r["topic"])["area"] for r in rows}

    # ---------- оценки ----------
    def save_rating(self, round_id: int, rater_id: int, speaker_id: int, score: int, more: bool) -> bool:
        """Сохраняет оценку. Возвращает False, если человек уже оценивал."""
        try:
            self._exec(
                "INSERT INTO ratings (round_id, rater_id, speaker_id, score, more) VALUES (?, ?, ?, ?, ?)",
                (round_id, rater_id, speaker_id, score, int(more)),
            )
        except sqlite3.IntegrityError:
            return False
        return True

    def ratings_count(self, round_id: int) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM ratings WHERE round_id = ?", (round_id,)).fetchone()[0]


def _dump_topics(topics: list[Topic]) -> str:
    return json.dumps([t.to_dict() for t in topics], ensure_ascii=False)

"""Хранилище на SQLite. Один файл базы, без ORM, чтобы код было легко читать."""

from __future__ import annotations

import json
import logging
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .matching import Profile, Topic

log = logging.getLogger(__name__)
LOG_FIELDS = {"kind", "model", "input_tokens", "output_tokens", "mode", "cached", "ok"}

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
    tz          TEXT NOT NULL DEFAULT '',   -- пусто: часовой пояс по умолчанию (TZ_NAME)
    daily_q     INTEGER NOT NULL DEFAULT 1, -- присылать вопрос дня
    subs        TEXT NOT NULL DEFAULT '[]'  -- JSON: уточнённые подобласти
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
    vetoed      INTEGER NOT NULL DEFAULT 0,
    prep        TEXT                        -- JSON плана подготовки от Claude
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
CREATE TABLE IF NOT EXISTS questions (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    pair_id  INTEGER NOT NULL,
    day      TEXT NOT NULL,                 -- YYYY-MM-DD по времени того, кому вопрос пришёл первым
    texts    TEXT NOT NULL,                 -- JSON: язык -> текст вопроса
    UNIQUE (pair_id, day)
);
CREATE TABLE IF NOT EXISTS answers (
    question_id  INTEGER NOT NULL,
    user_id      INTEGER NOT NULL,
    sent         INTEGER NOT NULL DEFAULT 0, -- вопрос уже отправлен человеку
    answer       TEXT,
    PRIMARY KEY (question_id, user_id)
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
    "ALTER TABLE users ADD COLUMN daily_q INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE users ADD COLUMN subs TEXT NOT NULL DEFAULT '[]'",
    "ALTER TABLE assignments ADD COLUMN prep TEXT",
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
class Question:
    id: int
    pair_id: int
    day: str
    texts: dict[str, str]  # язык -> текст

    def text(self, lang: str) -> str:
        return self.texts.get(lang) or self.texts.get("ru") or next(iter(self.texts.values()), "")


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
        for sql in MIGRATIONS:  # старая база: сначала добавляем недостающие колонки
            table, column = sql.split()[2], sql.split(" ADD COLUMN ")[1].split()[0]
            columns = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            if columns and column not in columns:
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
            subs=json.loads(row["subs"]),
        )

    def save_profile(self, p: Profile) -> None:
        self._exec(
            "UPDATE users SET want = ?, can = ?, taboo = ?, prep_level = ?, subs = ? WHERE tg_id = ?",
            (json.dumps(p.want, ensure_ascii=False), json.dumps(p.can), json.dumps(p.taboo, ensure_ascii=False),
             p.prep_level, json.dumps(p.subs), p.tg_id),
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

    def wants_questions(self, tg_id: int) -> bool:
        row = self.conn.execute("SELECT daily_q FROM users WHERE tg_id = ?", (tg_id,)).fetchone()
        return bool(row and row["daily_q"])

    def set_wants_questions(self, tg_id: int, on: bool) -> None:
        self._exec("UPDATE users SET daily_q = ? WHERE tg_id = ?", (int(on), tg_id))

    # ---------- аналитика ----------
    def log_event(self, name: str, user_id: int | None = None, pair_id: int | None = None, **data) -> None:
        """Одна строка на шаг пары: по ним видно, где люди отваливаются."""
        self._exec(
            "INSERT INTO events (ts, name, user_id, pair_id, data) VALUES (?, ?, ?, ?, ?)",
            (datetime.now(timezone.utc).isoformat(timespec="seconds"), name, user_id, pair_id,
             json.dumps(data, ensure_ascii=False)),
        )
        # В лог идут только безобидные поля: ни id, ни интересов, ни оценок
        fields = {k: v for k, v in data.items() if k in LOG_FIELDS}
        log.info("Событие %s", name, extra={"event": name, "fields": fields})

    def count_events(self, name: str, pair_id: int, since: datetime) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM events WHERE name = ? AND pair_id = ? AND ts >= ?",
            (name, pair_id, since.astimezone(timezone.utc).isoformat(timespec="seconds")),
        ).fetchone()[0]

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
        """Пара распалась: вся её общая история удаляется сразу (свидания, темы, оценки, вопросы, ответы)."""
        rounds = "SELECT id FROM rounds WHERE pair_id = ?"
        questions = "SELECT id FROM questions WHERE pair_id = ?"
        for sql in (f"DELETE FROM ratings WHERE round_id IN ({rounds})",
                    f"DELETE FROM assignments WHERE round_id IN ({rounds})",
                    "DELETE FROM rounds WHERE pair_id = ?",
                    f"DELETE FROM answers WHERE question_id IN ({questions})",
                    "DELETE FROM questions WHERE pair_id = ?",
                    "UPDATE users SET pair_id = NULL WHERE pair_id = ?",
                    "DELETE FROM pairs WHERE id = ?"):
            self._exec(sql, (pair_id,))

    def delete_user(self, tg_id: int) -> None:
        """Удаляет человека целиком: пару с историей, анкету, ответы, события."""
        pair = self.get_pair_for_user(tg_id)
        if pair is not None:
            self.delete_pair(pair.id)
        self._exec("DELETE FROM pairs WHERE user_a = ? OR user_b = ?", (tg_id, tg_id))  # брошенные приглашения
        self._exec("DELETE FROM answers WHERE user_id = ?", (tg_id,))
        self._exec("DELETE FROM events WHERE user_id = ?", (tg_id,))
        self._exec("DELETE FROM users WHERE tg_id = ?", (tg_id,))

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
        # отменяем только ещё не наступившее свидание; прошедшее ждёт оценок и остаётся в архиве
        self._exec(
            "UPDATE rounds SET status = 'cancelled' "
            "WHERE pair_id = ? AND status IN ('choosing', 'ready') AND date_at > ?",
            (pair_id, datetime.now(timezone.utc).isoformat()),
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

    def claim_veto(self, assignment_id: int) -> bool:
        """Занимает вето одним запросом. False, если его уже заняли (например, двойное нажатие)."""
        return self._exec("UPDATE assignments SET vetoed = 1 WHERE id = ? AND vetoed = 0", (assignment_id,)).rowcount == 1

    def release_veto(self, assignment_id: int) -> None:
        self._exec("UPDATE assignments SET vetoed = 0 WHERE id = ?", (assignment_id,))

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

    def set_prep(self, assignment_id: int, prep: dict) -> None:
        self._exec("UPDATE assignments SET prep = ? WHERE id = ?",
                   (json.dumps(prep, ensure_ascii=False), assignment_id))

    def get_prep(self, assignment_id: int) -> dict | None:
        row = self.conn.execute("SELECT prep FROM assignments WHERE id = ?", (assignment_id,)).fetchone()
        return json.loads(row["prep"]) if row and row["prep"] else None

    # ---------- вопрос дня ----------
    def full_pairs(self) -> list[Pair]:
        rows = self.conn.execute("SELECT * FROM pairs WHERE user_b IS NOT NULL").fetchall()
        return [self._pair_from_row(r) for r in rows]

    def _question_from_row(self, row) -> Question | None:
        return Question(row["id"], row["pair_id"], row["day"], json.loads(row["texts"])) if row else None

    def get_question(self, question_id: int) -> Question | None:
        row = self.conn.execute("SELECT * FROM questions WHERE id = ?", (question_id,)).fetchone()
        return self._question_from_row(row)

    def find_question(self, pair_id: int, day: str) -> Question | None:
        row = self.conn.execute("SELECT * FROM questions WHERE pair_id = ? AND day = ?", (pair_id, day)).fetchone()
        return self._question_from_row(row)

    def add_question(self, pair_id: int, day: str, texts: dict[str, str]) -> Question:
        self._exec("INSERT OR IGNORE INTO questions (pair_id, day, texts) VALUES (?, ?, ?)",
                   (pair_id, day, json.dumps(texts, ensure_ascii=False)))
        return self.find_question(pair_id, day)

    def recent_questions(self, pair_id: int, limit: int = 500) -> list[str]:
        """Прошлые вопросы пары (на любом языке), чтобы не повторяться."""
        rows = self.conn.execute("SELECT texts FROM questions WHERE pair_id = ? ORDER BY id DESC LIMIT ?",
                                 (pair_id, limit)).fetchall()
        return [t for r in rows for t in json.loads(r["texts"]).values()]

    def question_sent(self, question_id: int, user_id: int) -> bool:
        row = self.conn.execute("SELECT sent FROM answers WHERE question_id = ? AND user_id = ?",
                                (question_id, user_id)).fetchone()
        return bool(row and row["sent"])

    def mark_question_sent(self, question_id: int, user_id: int) -> None:
        self._exec("INSERT INTO answers (question_id, user_id, sent) VALUES (?, ?, 1) "
                   "ON CONFLICT(question_id, user_id) DO UPDATE SET sent = 1", (question_id, user_id))

    def get_answer(self, question_id: int, user_id: int) -> str | None:
        row = self.conn.execute("SELECT answer FROM answers WHERE question_id = ? AND user_id = ?",
                                (question_id, user_id)).fetchone()
        return row["answer"] if row else None

    def save_answer(self, question_id: int, user_id: int, answer: str) -> None:
        self._exec("INSERT INTO answers (question_id, user_id, sent, answer) VALUES (?, ?, 1, ?) "
                   "ON CONFLICT(question_id, user_id) DO UPDATE SET answer = excluded.answer",
                   (question_id, user_id, answer))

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

    def round_ratings(self, round_id: int) -> dict[int, int]:
        """Оценки свидания: рассказчик -> оценка, которую ему поставил партнёр."""
        rows = self.conn.execute("SELECT speaker_id, score FROM ratings WHERE round_id = ?", (round_id,)).fetchall()
        return {r["speaker_id"]: r["score"] for r in rows}

    def past_rounds(self, pair_id: int, now: datetime, limit: int | None = None) -> list[Round]:
        """Прошедшие свидания пары, новые сначала. Оценённое считается прошедшим, отменённое нет."""
        rows = self.conn.execute(
            "SELECT * FROM rounds WHERE pair_id = ? AND (status IN ('rating', 'done') "
            "OR (status IN ('choosing', 'ready') AND date_at <= ?)) ORDER BY date_at DESC LIMIT ?",
            (pair_id, now.astimezone(timezone.utc).isoformat(), limit if limit is not None else -1),
        ).fetchall()
        return [self._round_from_row(r) for r in rows]

    def ratings_count(self, round_id: int) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM ratings WHERE round_id = ?", (round_id,)).fetchone()[0]


def _dump_topics(topics: list[Topic]) -> str:
    return json.dumps([t.to_dict() for t in topics], ensure_ascii=False)

"""Логи в JSON, одна строка на запись, без личных данных: id, текст ошибки и ответы людей в лог не идут."""

from __future__ import annotations

import json
import logging
import re
import traceback
from datetime import datetime, timezone

LONG_NUMBER = re.compile(r"\d{6,}(:[\w-]+)?")  # Telegram id или токен бота целиком


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        msg = record.getMessage()
        entry = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
        }
        if record.exc_info and record.exc_info[0]:
            # Текст исключения может содержать слова пользователя, поэтому только тип и место.
            # aiogram дописывает его второй строкой сообщения, её тоже отбрасываем.
            msg = msg.split("\n", 1)[0]
            entry["error"] = record.exc_info[0].__name__
            entry["where"] = [f"{f.filename}:{f.lineno} {f.name}"
                              for f in traceback.extract_tb(record.exc_info[2])[-5:]]
        entry["msg"] = LONG_NUMBER.sub("***", msg)
        if hasattr(record, "event"):
            entry["event"] = record.event
            entry.update(record.fields)
        return json.dumps(entry, ensure_ascii=False)


def setup_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)

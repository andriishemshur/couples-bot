"""Настройки из переменных окружения или файла .env рядом с проектом."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo


def load_dotenv(path: Path) -> None:
    """Простейший разбор .env: строки KEY=VALUE. Уже заданные переменные не перезаписывает."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        if value:  # пустые строки пропускаем, чтобы пустой ключ не мешал входу через `ant auth login`
            os.environ.setdefault(key.strip(), value)


@dataclass
class Config:
    bot_token: str
    db_path: str
    tz: ZoneInfo
    use_claude: bool
    health_port: int
    admin_chat_id: str


def _use_claude() -> bool:
    """USE_CLAUDE=1 включает Claude (например, после `ant auth login`), 0 выключает.
    По умолчанию Claude включается, если задан ANTHROPIC_API_KEY."""
    flag = os.environ.get("USE_CLAUDE", "auto").strip().lower()
    if flag in ("1", "true", "yes"):
        return True
    if flag in ("0", "false", "no"):
        return False
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())


def load_config() -> Config:
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Нет BOT_TOKEN. Скопируй .env.example в .env и вставь токен от BotFather.")
    return Config(
        bot_token=token,
        db_path=os.environ.get("DB_PATH", "couples.db"),
        tz=ZoneInfo(os.environ.get("TZ_NAME", "Europe/Prague")),
        use_claude=_use_claude(),
        health_port=int(os.environ.get("HEALTH_PORT", "8081")),
        admin_chat_id=os.environ.get("ADMIN_CHAT_ID", "").strip(),
    )

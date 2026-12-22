"""Оповещение о сбое: python -m bot.alert (запускает systemd-таймер раз в 5 минут).

Отдельный процесс, чтобы сообщение пришло и тогда, когда сам бот упал. Пишет только при смене
состояния: один раз о сбое и один раз о восстановлении."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .config import load_config

RETRY_AFTER = 20  # секунд: обычный перезапуск при обновлении не считаем сбоем


def problem(url: str) -> str:
    """Пустая строка, если бот здоров, иначе короткая причина."""
    try:
        with urlopen(url, timeout=10):
            return ""
    except HTTPError as e:  # 503 и отчёт в теле ответа
        return f"HTTP {e.code} {e.read(300).decode(errors='replace')}"
    except OSError as e:  # порт закрыт или нет ответа
        return f"нет ответа ({type(e).__name__})"


def send(token: str, chat_id: str, text: str) -> None:
    body = json.dumps({"chat_id": chat_id, "text": text}).encode()
    request = Request(f"https://api.telegram.org/bot{token}/sendMessage", body,
                      {"Content-Type": "application/json"})
    with urlopen(request, timeout=20):
        pass


def check(url: str, marker: Path, notify, retry_after: float = RETRY_AFTER) -> str:
    """marker лежит на диске, пока идёт сбой. Если сообщение не ушло, следующий запуск повторит."""
    reason = problem(url)
    if reason and not marker.exists():
        time.sleep(retry_after)
        reason = problem(url)
    if reason and not marker.exists():
        notify(f"🔴 Бот не в порядке: {reason}")
        marker.touch()
    elif not reason and marker.exists():
        notify("🟢 Бот снова работает")
        marker.unlink()
    return reason


def main() -> None:
    config = load_config()
    if not config.admin_chat_id:
        raise SystemExit("Нет ADMIN_CHAT_ID в .env: некому слать оповещения.")
    marker = Path(os.environ.get("STATE_DIRECTORY", ".")) / "health-alert"
    reason = check(f"http://127.0.0.1:{config.health_port}/health", marker,
                   lambda text: send(config.bot_token, config.admin_chat_id, text))
    print(reason or "ok")


if __name__ == "__main__":
    main()

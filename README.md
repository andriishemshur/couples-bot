# Topics for Two

[![CI](https://github.com/andriishemshur/couples-bot/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/andriishemshur/couples-bot/actions/workflows/ci.yml)

A Telegram bot for couples. It picks each partner a topic the other one wants to hear about, and on the date
they tell each other their topics: a mini-TED for two.

**At a glance**

- Python 3.11+, aiogram 3, SQLite, Claude API. No web framework, ORM or message broker.
- 4 languages: Russian, Ukrainian, English, Czech. Each user has their own language and time zone.
- Built-in content: 840 topics and 400 daily questions, each in all 4 languages. The bot also works without the Claude API.
- 47 automated tests, 82% line coverage, no network needed.
- Runs on an Azure VM (Ubuntu 24.04) under systemd, with JSON logs and health checks that alert the owner in Telegram.

## What it does

1. **Survey**: what you want to hear about (14 areas, 56 optional subareas), what you can talk about, what to avoid, how much time you have to prepare.
2. **Pairing** by invite link or code.
3. **`/date`**: set a date and a mode. In "each for themselves" you pick your own topic out of three and your partner only sees a teaser. In "topic as a gift" you pick a topic for your partner.
4. **One veto** per date, and topics are never repeated for a pair.
5. **Preparation plan** for the chosen topic, written by Claude.
6. **Reminders** 2 days and 4 hours before the date. 3 hours after it the bot asks for a rating, which adjusts the interest weights for the next pick.
7. **Question of the day** at 19:00 local time. You see your partner's answer only after giving your own.
8. **`/history`** with past dates and a weekly streak.
9. **`/privacy` and `/delete_me`**: what is stored, and full deletion.

## Architecture

```mermaid
flowchart LR
    U[Two partners in Telegram] <-->|long polling| H[handlers.py<br/>commands, buttons, survey]
    M[main.py<br/>loop every 60 s] -->|reminders, daily question| H
    H --> S[services.py<br/>dates, veto, ratings, streak]
    S --> R[matching.py<br/>topic scoring]
    S --> T[topics.py<br/>topic generation]
    T -->|interests only, no names| C[Claude API]
    T -->|fallback| B[banks.py<br/>840 topics, 400 questions]
    S --> B
    S --> D[(SQLite)]
    M --> E[health.py<br/>127.0.0.1:8081/health]
```

- **No Telegram in the core.** `services.py` and `matching.py` do not import aiogram, so the logic can be tested and reused without it.
- **Scoring**: listener's interest × speaker's curiosity × novelty × fit to the preparation level.
- **Claude is optional.** Answers follow a JSON schema. On an error, a refusal or after 30 calls per pair per day, topics come from the built-in bank.
- **State survives restarts**: unfinished dialogs are stored in SQLite too.

| File | Contents |
|---|---|
| `bot/main.py` | Entry point and the once-a-minute loop |
| `bot/handlers.py` | Commands, buttons, survey |
| `bot/services.py` | Date logic: picking, veto, reminders, ratings, questions |
| `bot/matching.py` | Topic scoring |
| `bot/topics.py`, `bot/banks.py` | Claude requests; the topic and question banks and their checker |
| `bot/catalog.py` | Areas, subareas, preparation levels |
| `bot/db.py`, `bot/storage.py` | SQLite tables and migrations; dialog state |
| `bot/i18n.py`, `bot/locales/` | Language choice and gettext translations |
| `bot/logs.py`, `bot/health.py`, `bot/alert.py` | JSON logs, the health check, Telegram alerts |

## Run it

You need Python 3.11+ and a bot token: send `/newbot` to [@BotFather](https://t.me/BotFather).

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env             # then put the token into BOT_TOKEN=
python -m bot.main
```

The log shows `Start polling` when the bot is up. Run only one instance per token.

To have Claude generate topics, set `ANTHROPIC_API_KEY` in `.env`. All settings are described in `.env.example`; secrets live only in `.env`, which git ignores.

## Tests

```bash
ruff check .            # linter
pytest                  # everything, a few seconds, no network
pytest --cov=bot        # the same with a coverage report
python -m bot.banks     # check the topic and question banks
```

GitHub Actions runs ruff and pytest with coverage on every push and pull request to `main`.

The tests cover:

- the whole path of a date through a fake Telegram session, from survey to rating;
- topic scoring, date parsing in 4 languages, reminders, streaks;
- edge cases: double-tapped veto, outdated buttons, restart in the middle of the survey, Claude failure and daily limit;
- migration of an old database, data deletion;
- complete translations and valid banks (keys, languages, length, duplicates);
- no personal data in logs, the health check and its alerts.

`main.py` and `config.py` are not covered by the tests.

## Deployment

The bot runs on one Azure VM as a systemd service under its own system user. It uses long polling, so it needs no domain, HTTPS or open port besides SSH.

First-time setup on the server:

```bash
sudo apt install -y python3 python3-venv rsync
sudo useradd --system --create-home --home-dir /opt/couples-bot bot
# copy the code and .env, then:
cd /opt/couples-bot
sudo python3 -m venv .venv && sudo .venv/bin/pip install -r requirements.txt
sudo chown -R bot:bot /opt/couples-bot && sudo chmod 600 .env
sudo cp deploy/couples-bot* /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now couples-bot couples-bot-health.timer couples-bot-cleanup.timer
```

Updating is manual: run the tests, back up the database, sync, restart. If `requirements.txt` changed, run `pip install` on the server before the restart.

```bash
H=user@server
ssh $H 'sudo cp /opt/couples-bot/couples.db /opt/couples-bot/couples.db.bak-$(date +%Y%m%d%H%M)'
rsync -a --rsync-path="sudo rsync" --exclude .venv --exclude '*.db' --exclude '*.bak-*' --exclude '*.before-reset-*' \
  --exclude .git --exclude __pycache__ --exclude .pytest_cache ./ $H:/opt/couples-bot/
ssh $H 'sudo chown -R bot:bot /opt/couples-bot && sudo systemctl restart couples-bot'
```

## Logs and health

Logs go to journald, one JSON object per line. They contain no Telegram ids, names, answers or exception texts: for an error the log keeps only its type and place in the code.

```bash
journalctl -u couples-bot -o cat -f
curl -i http://127.0.0.1:8081/health     # on the server
```

```json
{"ts": "2026-12-22T10:00:00.000+00:00", "level": "INFO", "logger": "bot.db", "msg": "Событие claude_call", "event": "claude_call", "kind": "topics", "model": "claude-opus-5-5", "input_tokens": 1200, "output_tokens": 900}
```

`/health` answers 200 if the database is readable and the main loop has reached Telegram within the last 5 minutes, otherwise 503. systemd restarts the bot if the process dies.

A systemd timer runs `python -m bot.alert` every 5 minutes. It sends one Telegram message to `ADMIN_CHAT_ID` when the bot becomes unhealthy and one when it recovers.

Steps of each pair (survey done, date created, topic picked, rated and so on) are stored in the `events` table for the funnel.

## Translations

Bot texts are written in Russian inside `_()`. After changing them:

```bash
pybabel extract -k N_ -o bot/locales/messages.pot --no-location --sort-output --omit-header bot/
pybabel update -i bot/locales/messages.pot -d bot/locales -D messages
# fill in bot/locales/{uk,en,cs}/LC_MESSAGES/messages.po
pybabel compile -d bot/locales -D messages
```

`pytest` fails if a translation is missing or not compiled.

## Known limitations

- Alerts are sent from the same VM through Telegram, so an outage of the VM or of Telegram itself is not reported.
- Deployment is started by hand; CI only runs the checks.
- Database backups are made before each update and stay on the same VM. A daily timer deletes old ones, so data removed with `/delete_me` is gone from backups within 14 days.
- If partners use different languages, the teaser is shown in the speaker's language.
- No payments.

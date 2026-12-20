# Темы для двоих: Telegram-бот для свиданий-мини-докладов

Бот подбирает каждому в паре тему, которую интересно послушать партнёру и посильно рассказать тебе.
На свидании вы рассказываете их друг другу. Это MVP, где соединены два концепта:

- **Мини-TED для двоих**: каждый выбирает себе тему из трёх, партнёр до свидания видит только интригу.
- **Тема в подарок**: ты выбираешь тему партнёру из трёх и пишешь пару слов к подарку, он тебе.

## Что умеет

1. Анкета: «хочу узнать», «могу рассказать», «не трогать», время на подготовку.
2. Пара по коду-приглашению или по ссылке.
3. `/date`: дата свидания и режим (подарок или каждый себе), каждому по три темы.
4. Одно вето за свидание: в режиме «себе» три новые темы, в режиме «подарок» вернуть подаренную тему.
5. Напоминания за 2 дня и за 4 часа до свидания.
6. Через 3 часа после свидания оценка рассказа партнёра и «хочу ещё в эту сторону». Это меняет веса интересов, и следующие темы точнее.
7. Темы не повторяются: бот помнит, какие уже были.

Темы генерирует Claude API, если он включён. Без него бот берёт темы из встроенного банка (60 тем в 12 областях), так что запустить можно сразу.

## Как получить токен бота в BotFather

1. Открой в Telegram [@BotFather](https://t.me/BotFather) и нажми Start.
2. Отправь `/newbot`.
3. Введи имя бота, например «Темы для двоих».
4. Введи username, он должен заканчиваться на `bot`, например `temy_dlya_dvoih_bot`.
5. BotFather пришлёт токен вида `123456789:AA...`. Это пароль от бота: никому его не показывай и не вставляй в код.
6. Необязательно: `/setcommands`, выбери бота и вставь список:
   ```
   date - назначить свидание и получить темы
   status - что сейчас с темами
   profile - анкета интересов
   pair - позвать партнёра
   cancel - отменить свидание
   help - помощь
   ```

## Запуск на своём компьютере

Нужен Python 3.11 или новее.

```bash
cd couples-bot
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS / Linux:
source .venv/bin/activate

pip install -r requirements-dev.txt
cp .env.example .env      # на Windows: copy .env.example .env
```

Открой `.env` и вставь токен в `BOT_TOKEN=`. Потом:

```bash
python -m bot.main
```

В логе появится `Start polling`. Напиши своему боту `/start` в Telegram, пройди анкету, отправь `/pair` и перешли ссылку партнёру.

Бот работает, пока запущен скрипт. База лежит в файле `couples.db` рядом с проектом.

## Генерация тем через Claude (необязательно)

Без этого шага всё работает на встроенном банке тем. Чтобы темы придумывал Claude:

- Проще всего войти через браузер: `ant auth login` (аккаунт Claude Console, это не claude.ai), потом в `.env` поставить `USE_CLAUDE=1`.
- Или создать API-ключ в Claude Console и вписать его в `.env` как `ANTHROPIC_API_KEY=...`.

Если работаешь в Claude Code и он предупреждает, что его собственный `/login` истекает, сначала выполни `/login`. Иначе Claude Code может переключиться на вход из `ant auth login` и списывать оплату с организации Console.

Модель: `claude-opus-5-5`. Запрос просит JSON по схеме, а при ошибке сети или ключа бот молча берёт темы из банка. Учти, что в Claude уходят области интересов из анкет и уже использованные темы, имена туда не отправляются.

## Запуск на сервере

Подойдёт любой Linux-VPS (Ubuntu/Debian) с Python 3.11+. Бот сам опрашивает Telegram (polling),
поэтому домен, HTTPS и открытые порты не нужны. Запускай ровно **один** экземпляр: два бота с одним токеном мешают друг другу.

Один раз на сервере (под root или через `sudo`):

```bash
apt install -y python3 python3-venv rsync
useradd --system --create-home --home-dir /opt/couples-bot bot
```

С твоего компьютера, из папки проекта, скопируй код и `.env` (база и `.venv` не копируются, чтобы не затереть данные на сервере):

```bash
rsync -av --exclude .venv --exclude '*.db' --exclude .git --exclude __pycache__ ./ root@СЕРВЕР:/opt/couples-bot/
```

Снова на сервере:

```bash
cd /opt/couples-bot
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
chown -R bot:bot /opt/couples-bot && chmod 600 .env
cp deploy/couples-bot.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now couples-bot
journalctl -u couples-bot -f      # лог, ждём «Start polling»
```

Обновление: тот же `rsync`, потом на сервере `chown -R bot:bot /opt/couples-bot && systemctl restart couples-bot`
(если менялся `requirements.txt`, перед рестартом ещё раз `pip install`).

Сейчас бот живёт на Azure (пользователь `<user>` с `sudo`). Обновление оттуда одной командой с Mac:

```bash
rsync -a --rsync-path="sudo rsync" --exclude .venv --exclude '*.db' --exclude .git --exclude __pycache__ --exclude .pytest_cache ./ <user>@<server>:/opt/couples-bot/ && ssh <user>@<server> 'sudo chown -R bot:bot /opt/couples-bot && sudo systemctl restart couples-bot'
```

Перед первым запуском на сервере останови бота на своём компьютере. Резервная копия базы: `/opt/couples-bot/couples.db`.

## Языки и часовые пояса

Бот говорит по-русски, по-украински, по-английски и по-чешски. Язык берётся из настроек Telegram, сменить его можно командой `/language`. Часовой пояс у каждого свой (`/timezone`), по умолчанию `TZ_NAME`. Сообщения партнёру уходят на его языке и в его времени.

Тексты в коде пишутся по-русски внутри `_()`. После правки текстов (нужен `pip install -r requirements-dev.txt`):

```bash
pybabel extract -k N_ -o bot/locales/messages.pot --no-location --sort-output --omit-header bot/
pybabel update -i bot/locales/messages.pot -d bot/locales -D messages
# впиши переводы в bot/locales/{uk,en,cs}/LC_MESSAGES/messages.po
pybabel compile -d bot/locales -D messages
```

`pytest` упадёт, если какой-то строки нет в переводе или `.mo` не перекомпилирован.

Анкета и другие незаконченные диалоги хранятся в той же базе, поэтому перезапуск бота их не сбрасывает. Шаги пар пишутся в таблицу `events` (start, survey_done, pair_joined, date_created, topic_picked, veto, rated и др.).

## Тесты

```bash
pytest
```

Тесты проверяют формулу подбора, разбор дат, базу, весь сценарий свидания и прогон бота без интернета (подменённая сессия Telegram).

## Как устроен код

| Файл | Что внутри |
|---|---|
| `bot/main.py` | Запуск: бот, база, цикл напоминаний раз в минуту |
| `bot/handlers.py` | Команды, кнопки и анкета (aiogram 3) |
| `bot/services.py` | Логика свидания без Telegram: раунд, выбор, вето, напоминания, оценки, разбор даты |
| `bot/matching.py` | Формула: интерес слушателя × любопытство рассказчика × новизна × попадание в уровень |
| `bot/topics.py` | Генерация тем через Claude и запасной банк |
| `bot/catalog.py` | Области, уровни и банк тем |
| `bot/db.py` | SQLite: пользователи, пары, свидания, темы, оценки |

Сроки напоминаний настраиваются в начале `bot/services.py` (`REMIND_EARLY`, `REMIND_DAY`, `ASK_RATING_AFTER`).

## Что пока не сделано

- Состояние анкеты хранится в памяти: если перезапустить бота посреди анкеты, её надо начать заново (`/profile`).
- Нет оплаты, тематических паков и связи с девайсом для пар: это следующие шаги после проверки на себе.

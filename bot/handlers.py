"""Обработчики Telegram: команды, кнопки, анкета.

Логика свидания живёт в services.py, здесь только диалог с человеком.
Зависимости db и generator передаются из main.py через Dispatcher.
Тексты по-русски в _(): язык текущего человека ставит middleware, а сообщение партнёру
собирается внутри as_user(db, partner_id), чтобы ушло на его языке.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from html import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from . import services
from .catalog import AREAS, LEVELS, N_, SUBAREAS, area_label
from .db import Assignment, Database, Question, Round
from .i18n import LANGS, _, as_user, i18n
from .matching import DEFAULT_WANT_WEIGHT, Profile
from .services import ServiceError
from .topics import ClaudeTopicGenerator

log = logging.getLogger(__name__)
router = Router()

# Часовые пояса на кнопках /timezone; любой другой можно написать текстом
TIMEZONES = {
    "Europe/Prague": N_("Прага"),
    "Europe/Kyiv": N_("Киев"),
    "Europe/Warsaw": N_("Варшава"),
    "Europe/Berlin": N_("Берлин"),
    "Europe/London": N_("Лондон"),
    "Europe/Moscow": N_("Москва"),
}


def help_text() -> str:
    return _(
        "Я подбираю каждому из вас тему, которую интересно послушать партнёру, "
        "а на свидании вы рассказываете их друг другу.\n\n"
        "/profile — анкета интересов\n"
        "/pair — позвать партнёра (код-приглашение)\n"
        "/join КОД — войти в пару по коду\n"
        "/date — назначить свидание и получить темы\n"
        "/status — что сейчас с темами\n"
        "/history — прошлые свидания и серия недель\n"
        "/cancel — отменить текущее свидание\n"
        "/unpair — выйти из пары\n"
        "/privacy — какие данные хранятся и как их удалить\n"
        "/question — вопрос дня (<code>/question off</code> — не присылать)\n"
        "/language — язык\n"
        "/timezone — часовой пояс"
    )


def command_list() -> list[tuple[str, str]]:
    """Меню команд Telegram на текущем языке (main.py ставит его для каждого языка)."""
    return [
        ("date", _("назначить свидание и получить темы")),
        ("status", _("что сейчас с темами")),
        ("history", _("прошлые свидания")),
        ("privacy", _("данные и удаление")),
        ("profile", _("анкета интересов")),
        ("pair", _("позвать партнёра")),
        ("question", _("вопрос дня")),
        ("cancel", _("отменить свидание")),
        ("language", _("язык")),
        ("timezone", _("часовой пояс")),
        ("help", _("помощь")),
    ]


class Survey(StatesGroup):
    want = State()
    subs = State()
    can = State()
    taboo = State()
    level = State()


class DateFlow(StatesGroup):
    when = State()
    mode = State()


class HintFlow(StatesGroup):
    text = State()


class TzFlow(StatesGroup):
    name = State()


class QuestionFlow(StatesGroup):
    answer = State()


# ---------- вспомогательное ----------
def fmt_date(dt: datetime, tz: ZoneInfo) -> str:
    local = dt.astimezone(tz)
    return _("{date} в {time}").format(date=local.strftime("%d.%m"), time=local.strftime("%H:%M"))


def date_for(db: Database, uid: int, dt: datetime) -> str:
    """Дата свидания в часовом поясе человека, которому пишем."""
    return fmt_date(dt, db.get_tz(uid))


def name_of(db: Database, tg_id: int) -> str:
    p = db.get_profile(tg_id)
    return escape(p.name) if p and p.name else _("партнёр")


def area_name(area: str) -> str:
    return _(area_label(area))


def level_name(level: int) -> str:
    return _(LEVELS.get(level, LEVELS[1])[0])


def level_text(level: int) -> str:
    name, prep, fmt = (_(x) for x in LEVELS.get(level, LEVELS[1]))
    return _("{name} (подготовка {prep}). Формат: {fmt}").format(name=name, prep=prep, fmt=fmt)


def areas_keyboard(prefix: str, selected: list[str]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key in AREAS:
        mark = "✅ " if key in selected else ""
        kb.button(text=f"{mark}{area_name(key)}", callback_data=f"{prefix}:{key}")
    kb.button(text=_("Готово ➡️"), callback_data=f"{prefix}:done")
    kb.adjust(2)
    return kb.as_markup()


def topic_line(t) -> str:
    return _("<b>{title}</b>\n<i>{area} · {level} уровень</i>").format(
        title=escape(t.title), area=area_name(t.area), level=level_name(t.level).lower())


def prep_button(kb: InlineKeyboardBuilder, a: Assignment) -> InlineKeyboardBuilder:
    kb.button(text=_("🧭 Помоги подготовиться"), callback_data=f"prep:{a.id}")
    return kb


# ---------- старт и анкета ----------
SOURCE_PREFIX = "src_"  # ссылка для канала: t.me/<бот>?start=src_brno_chat


@router.message(CommandStart(deep_link=True))
async def start_with_code(message: Message, command: CommandObject, state: FSMContext, db: Database, bot: Bot):
    args = command.args or ""
    if args.startswith(SOURCE_PREFIX):  # метка канала, откуда пришёл человек, а не код пары
        await greet(message, state, db, source=args[len(SOURCE_PREFIX):][:40])
        return
    db.log_event("start", user_id=message.from_user.id, via="link")
    await join_by_code(message, args, db, bot)
    await maybe_start_survey(message, state, db)


@router.message(CommandStart())
async def start(message: Message, state: FSMContext, db: Database):
    await greet(message, state, db)


async def greet(message: Message, state: FSMContext, db: Database, source: str = ""):
    db.log_event("start", user_id=message.from_user.id, **({"source": source} if source else {}))
    profile = db.get_profile(message.from_user.id)
    if profile is None or not profile.complete:
        await maybe_start_survey(message, state, db)  # новичку: объяснение и анкета
    else:
        await message.answer(_("Привет! ") + help_text())


@router.message(Command("help"))
async def help_cmd(message: Message):
    await message.answer(help_text())


def welcome_text() -> str:
    return _(
        "Привет! Я помогаю парам устраивать свидания, на которых вы рассказываете друг другу что-то интересное.\n\n"
        "<b>Как это работает</b>\n"
        "1️⃣ Анкета на минуту: что тебе интересно послушать и что можешь рассказать сам(а).\n"
        "2️⃣ Зовёшь партнёра ссылкой: /pair\n"
        "3️⃣ Назначаете свидание: /date. Каждому достаётся тема, которую интересно послушать другому.\n"
        "4️⃣ Готовишься заранее, от 30 минут до выходных, как выберешь. На свидании рассказываете "
        "друг другу, потом ставите оценки, и я лучше подбираю темы.\n\n"
        "А каждый вечер приходит вопрос дня: ответ партнёра откроется, когда ответишь сам(а).\n\n"
        "Все команды: /help. Начнём с анкеты 👇"
    )


async def maybe_start_survey(message: Message, state: FSMContext, db: Database):
    profile = db.get_profile(message.from_user.id)
    if profile is None or not profile.complete:
        await message.answer(welcome_text())
        await begin_survey(message, state, db)


@router.message(Command("profile"))
async def profile_cmd(message: Message, state: FSMContext, db: Database):
    await begin_survey(message, state, db)


async def begin_survey(message: Message, state: FSMContext, db: Database):
    profile = db.get_profile(message.from_user.id)
    want = list(profile.want) if profile else []
    await state.set_state(Survey.want)
    await state.update_data(want=want, can=list(profile.can) if profile else [],
                            subs=list(profile.subs) if profile else [])
    await message.answer(
        _("Анкета, 1 из 4. <b>Что тебе интересно послушать?</b>\n"
          "Отметь сколько угодно областей и нажми «Готово». Из них партнёр будет готовить темы для тебя."),
        reply_markup=areas_keyboard("w", want),
    )


@router.callback_query(Survey.want, F.data.startswith("w:"))
async def survey_want(cb: CallbackQuery, state: FSMContext):
    await toggle_area(cb, state, "want", "w", Survey.subs, SUBS_TEXT, None, None)


# ---------- необязательное уточнение подобластей ----------
SUBS_TEXT = N_("Хочешь уточнить? Нажми область, чтобы отметить, что в ней интересно больше всего. "
               "Можно пропустить: тогда подойдёт вся область.")


def subs_overview(want: list[str], subs: list[str]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for area in want:
        n = sum(1 for s in subs if s in SUBAREAS.get(area, {}))
        kb.button(text=area_name(area) + (f" ({n})" if n else ""), callback_data=f"sa:{area}")
    kb.button(text=_("Дальше ➡️"), callback_data="sa:done")
    kb.adjust(2)
    return kb.as_markup()


def subs_keyboard(area: str, subs: list[str]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key, label in SUBAREAS[area].items():
        kb.button(text=("✅ " if key in subs else "") + _(label), callback_data=f"ss:{key}")
    kb.button(text=_("⬅️ Назад"), callback_data="sa:back")
    kb.adjust(1)
    return kb.as_markup()


@router.callback_query(Survey.subs, F.data.startswith("sa:"))
async def survey_subs_area(cb: CallbackQuery, state: FSMContext):
    value = cb.data.split(":", 1)[1]
    data = await state.get_data()
    subs = data.get("subs", [])
    if value == "done":
        await state.set_state(Survey.can)
        await cb.message.edit_reply_markup(reply_markup=None)
        await cb.message.answer(_("Анкета, 2 из 4. <b>Что ты можешь рассказать</b> или готов(а) изучить?\n"
                                  "Из этих областей я буду подбирать темы для твоих рассказов."),
                                reply_markup=areas_keyboard("c", data.get("can", [])))
    elif value == "back":
        await cb.message.edit_reply_markup(reply_markup=subs_overview(data["want"], subs))
    elif value in SUBAREAS:
        await cb.message.edit_reply_markup(reply_markup=subs_keyboard(value, subs))
    await cb.answer()


@router.callback_query(Survey.subs, F.data.startswith("ss:"))
async def survey_subs_toggle(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":", 1)[1]
    area = next((a for a, subs in SUBAREAS.items() if key in subs), None)
    if area is None:
        await cb.answer()
        return
    subs = (await state.get_data()).get("subs", [])
    subs = [s for s in subs if s != key] if key in subs else subs + [key]
    await state.update_data(subs=subs)
    await cb.message.edit_reply_markup(reply_markup=subs_keyboard(area, subs))
    await cb.answer()


@router.callback_query(Survey.can, F.data.startswith("c:"))
async def survey_can(cb: CallbackQuery, state: FSMContext):
    await toggle_area(cb, state, "can", "c", Survey.taboo, None, None, None)


async def toggle_area(cb: CallbackQuery, state: FSMContext, field: str, prefix: str,
                      next_state: State, next_text: str | None, next_field: str | None, next_prefix: str | None):
    value = cb.data.split(":", 1)[1]
    data = await state.get_data()
    selected: list[str] = data.get(field, [])
    if value == "done":
        if not selected:
            await cb.answer(_("Отметь хотя бы одну область"), show_alert=True)
            return
        await state.set_state(next_state)
        await cb.message.edit_reply_markup(reply_markup=None)
        if next_state == Survey.subs:
            await cb.message.answer(_(next_text), reply_markup=subs_overview(selected, data.get("subs", [])))
        elif next_text:
            await cb.message.answer(next_text, reply_markup=areas_keyboard(next_prefix, data.get(next_field, [])))
        else:
            kb = InlineKeyboardBuilder()
            kb.button(text=_("Пропустить"), callback_data="tb:skip")
            await cb.message.answer(
                _("Анкета, 3 из 4. <b>Какие темы не трогать?</b>\n"
                  "Напиши слова через запятую (например: политика, болезни) или пропусти."),
                reply_markup=kb.as_markup(),
            )
        await cb.answer()
        return
    if value not in AREAS:
        await cb.answer()
        return
    selected = [a for a in selected if a != value] if value in selected else selected + [value]
    await state.update_data(**{field: selected})
    await cb.message.edit_reply_markup(reply_markup=areas_keyboard(prefix, selected))
    await cb.answer()


@router.message(Survey.taboo, F.text, ~F.text.startswith("/"))
async def survey_taboo_text(message: Message, state: FSMContext):
    words = [w.strip() for w in message.text.split(",") if w.strip()]
    await state.update_data(taboo=words[:20])
    await ask_level(message, state)


@router.callback_query(Survey.taboo, F.data == "tb:skip")
async def survey_taboo_skip(cb: CallbackQuery, state: FSMContext):
    await state.update_data(taboo=[])
    await cb.message.edit_reply_markup(reply_markup=None)
    await ask_level(cb.message, state)
    await cb.answer()


async def ask_level(message: Message, state: FSMContext):
    await state.set_state(Survey.level)
    kb = InlineKeyboardBuilder()
    for lvl, (name, prep, _fmt) in LEVELS.items():
        kb.button(text=f"{_(name)}: {_(prep)}", callback_data=f"lvl:{lvl}")
    kb.adjust(1)
    await message.answer(_("Анкета, 4 из 4. <b>Сколько времени обычно готов потратить на подготовку?</b>"),
                         reply_markup=kb.as_markup())


@router.callback_query(Survey.level, F.data.startswith("lvl:"))
async def survey_level(cb: CallbackQuery, state: FSMContext, db: Database, bot: Bot):
    level = int(cb.data.split(":")[1])
    data = await state.get_data()
    old = db.get_profile(cb.from_user.id)
    want = {a: (old.want.get(a, DEFAULT_WANT_WEIGHT) if old else DEFAULT_WANT_WEIGHT) for a in data["want"]}
    subs = [s for s in data.get("subs", []) if any(s in SUBAREAS.get(a, {}) for a in want)]
    profile = Profile(tg_id=cb.from_user.id, name=cb.from_user.first_name or "", want=want,
                      can=data["can"], taboo=data.get("taboo", []), prep_level=level, subs=subs)
    db.save_profile(profile)
    db.log_event("survey_done", user_id=cb.from_user.id, want=list(want), can=profile.can, level=level, subs=subs)
    await state.clear()
    await cb.message.edit_reply_markup(reply_markup=None)
    pair = db.get_pair_for_user(cb.from_user.id)
    if pair and pair.user_b:
        await cb.message.answer(_("Анкета сохранена ✅ Можно назначать свидание: /date"))
        partner = pair.partner_of(cb.from_user.id)
        with as_user(db, partner):
            await bot.send_message(partner, _("{name} заполнил(а) анкету. Можно назначать свидание: /date").format(
                name=name_of(db, cb.from_user.id)))
    else:
        await cb.message.answer(_("Анкета сохранена ✅ Теперь позови партнёра: /pair"))
    await cb.answer()


# ---------- язык и часовой пояс ----------
@router.message(Command("language"))
async def language_cmd(message: Message):
    kb = InlineKeyboardBuilder()
    for code, label in LANGS.items():
        kb.button(text=label, callback_data=f"lang:{code}")
    kb.adjust(2)
    await message.answer(_("Выбери язык:"), reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("lang:"))
async def language_set(cb: CallbackQuery, db: Database):
    code = cb.data.split(":")[1]
    if code not in LANGS:
        await cb.answer()
        return
    db.set_lang(cb.from_user.id, code)
    db.log_event("lang_set", user_id=cb.from_user.id, lang=code)
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.answer()
    with i18n.use_locale(code):
        await cb.message.answer(_("Готово, теперь говорю на этом языке.") + "\n\n" + help_text())


@router.message(Command("timezone"))
async def timezone_cmd(message: Message, state: FSMContext, db: Database):
    current = db.get_tz(message.from_user.id).key
    kb = InlineKeyboardBuilder()
    for key, city in TIMEZONES.items():
        kb.button(text=_(city), callback_data=f"tz:{key}")
    kb.adjust(2)
    await state.set_state(TzFlow.name)
    await message.answer(
        _("Сейчас часовой пояс: <code>{tz}</code>.\nВыбери город или напиши название пояса, "
          "например <code>Europe/Paris</code>.").format(tz=current),
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("tz:"))
async def timezone_pick(cb: CallbackQuery, state: FSMContext, db: Database):
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.answer()
    await save_tz(cb.message, state, db, cb.from_user.id, cb.data.split(":", 1)[1])


@router.message(TzFlow.name, F.text, ~F.text.startswith("/"))
async def timezone_text(message: Message, state: FSMContext, db: Database):
    await save_tz(message, state, db, message.from_user.id, message.text.strip())


async def save_tz(message: Message, state: FSMContext, db: Database, uid: int, name: str):
    try:
        tz = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        await message.answer(_("Не знаю такого пояса. Пример: <code>Europe/Paris</code>"))
        return
    await state.clear()
    db.set_tz(uid, tz.key)
    db.log_event("tz_set", user_id=uid, tz=tz.key)
    now = datetime.now(timezone.utc).astimezone(tz).strftime("%H:%M")
    await message.answer(_("Готово: <code>{tz}</code>, у тебя сейчас {now}.").format(tz=tz.key, now=now))


# ---------- пара ----------
@router.message(Command("pair"))
async def pair_cmd(message: Message, db: Database, bot: Bot):
    pair = db.create_invite(message.from_user.id)
    if pair.user_b:
        await message.answer(_("Ты уже в паре с {name}. Выйти: /unpair").format(
            name=name_of(db, pair.partner_of(message.from_user.id))))
        return
    db.log_event("invite_created", user_id=message.from_user.id, pair_id=pair.id)
    me = await bot.me()
    link = f"https://t.me/{me.username}?start={pair.code}"
    await message.answer(
        _("Перешли партнёру эту ссылку:\n{link}\n\nИли пусть напишет мне: <code>/join {code}</code>\n\n"
          "Как только партнёр откроет ссылку и нажмёт «Старт», вы станете парой, и я напишу вам обоим.").format(
            link=link, code=pair.code)
    )


@router.message(Command("join"))
async def join_cmd(message: Message, command: CommandObject, state: FSMContext, db: Database, bot: Bot):
    await join_by_code(message, command.args or "", db, bot)
    await maybe_start_survey(message, state, db)


async def join_by_code(message: Message, code: str, db: Database, bot: Bot):
    if not code.strip():
        await message.answer(_("Напиши код так: <code>/join КОД</code>"))
        return
    pair, error = db.join_pair(code, message.from_user.id)
    errors = {
        "not_found": N_("Не нашёл такой код. Проверь его или попроси новый."),
        "own_code": N_("Это твой собственный код, его нужно отправить партнёру 🙂"),
        "full": N_("В этой паре уже двое."),
        "already_paired": N_("Ты уже в паре. Сначала выйди из неё: /unpair"),
    }
    if error:
        await message.answer(_(errors[error]))
        return
    db.log_event("pair_joined", user_id=message.from_user.id, pair_id=pair.id)
    partner = pair.partner_of(message.from_user.id)
    await message.answer(_("Готово, теперь вы пара: ты и {name} 💞").format(name=name_of(db, partner)))
    with as_user(db, partner):
        await bot.send_message(partner, _("{name} присоединился(ась) к паре 💞 "
                                       "Когда оба заполните анкету, назначайте свидание: /date").format(
            name=name_of(db, message.from_user.id)))


@router.message(Command("unpair"))
async def unpair_cmd(message: Message, db: Database, bot: Bot):
    pair = db.get_pair_for_user(message.from_user.id)
    if pair is None:
        await message.answer(_("Ты сейчас не в паре."))
        return
    partner = pair.partner_of(message.from_user.id)
    db.delete_pair(pair.id)
    db.log_event("unpair", user_id=message.from_user.id, pair_id=pair.id)
    await message.answer(_("Вы больше не в паре."))
    if partner:
        with as_user(db, partner):
            await bot.send_message(partner, _("{name} вышел(вышла) из пары.").format(name=name_of(db, message.from_user.id)))


# ---------- данные и удаление ----------
@router.message(Command("privacy"))
async def privacy_cmd(message: Message):
    await message.answer(_(
        "🔒 <b>Что я храню</b>\n"
        "• Имя из Telegram, язык, часовой пояс и анкету: чтобы подбирать темы.\n"
        "• Пару, свидания, темы, интриги, оценки и ответы на вопрос дня: чтобы показывать их вам двоим.\n"
        "• Шаги вроде «назначено свидание» без текстов: чтобы понимать, где боту неудобно.\n\n"
        "<b>Кому это уходит</b>\n"
        "Для тем, вопросов и планов подготовки Claude (Anthropic) получает только области интересов, "
        "уровень, язык, слова-табу и названия тем. Имена, интриги и ответы туда не уходят. "
        "Больше никому данные не передаются.\n\n"
        "Сервер находится в ЕС.\n\n"
        "<b>Удаление</b>\n"
        "/unpair: выйти из пары, общая история пары удаляется сразу.\n"
        "/delete_me: удалить все свои данные."
    ))


@router.message(Command("delete_me"))
async def delete_me_cmd(message: Message):
    kb = InlineKeyboardBuilder()
    kb.button(text=_("Да, удалить всё"), callback_data="delete_me:yes")
    kb.button(text=_("Отмена"), callback_data="delete_me:no")
    await message.answer(_("Удалить анкету, пару и всю историю свиданий и ответов? "
                           "Партнёр тоже потеряет общую историю. Это нельзя отменить."),
                         reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("delete_me:"))
async def delete_me_cb(cb: CallbackQuery, state: FSMContext, db: Database, bot: Bot):
    await cb.message.edit_reply_markup(reply_markup=None)
    if cb.data != "delete_me:yes":
        await cb.answer(_("Ничего не удалил"))
        return
    uid = cb.from_user.id
    pair = db.get_pair_for_user(uid)
    partner = pair.partner_of(uid) if pair else None
    name = name_of(db, uid)
    db.delete_user(uid)
    await state.clear()
    db.log_event("user_deleted")  # без id: только счётчик
    await cb.answer()
    await cb.message.answer(_("Готово, все твои данные удалены. Если захочешь вернуться: /start"))
    if partner:
        with as_user(db, partner):
            await bot.send_message(partner, _("{name} удалил(а) свои данные, пара распалась. "
                                              "Позвать нового партнёра: /pair").format(name=name))


# ---------- свидание ----------
@router.message(Command("date"))
async def date_cmd(message: Message, state: FSMContext, db: Database):
    pair = db.get_pair_for_user(message.from_user.id)
    if pair is None or pair.user_b is None:
        await message.answer(_("Сначала позови партнёра: /pair"))
        return
    await state.set_state(DateFlow.when)
    await message.answer(
        _("Когда свидание? Напиши дату и время, например <code>27.12 19:00</code> "
          "или <code>завтра 19:00</code>.\nВремя по поясу <code>{tz}</code>, сменить: /timezone").format(
            tz=db.get_tz(message.from_user.id).key))


@router.message(DateFlow.when, F.text, ~F.text.startswith("/"))
async def date_when(message: Message, state: FSMContext, db: Database):
    tz = db.get_tz(message.from_user.id)
    when = services.parse_date(message.text, datetime.now(timezone.utc), tz)
    if when is None:
        await message.answer(_("Не понял дату, или она уже прошла. Пример: <code>27.12 19:00</code>"))
        return
    await state.update_data(when=when.isoformat())
    await state.set_state(DateFlow.mode)
    kb = InlineKeyboardBuilder()
    kb.button(text=_("🎁 Тема в подарок"), callback_data="mode:gift")
    kb.button(text=_("🎤 Каждый выбирает себе"), callback_data="mode:self")
    kb.adjust(1)
    await message.answer(
        _("Свидание {date}. Как выбираем темы?\n\n"
          "🎁 <b>В подарок</b>: ты выбираешь тему партнёру из трёх, он тебе.\n"
          "🎤 <b>Себе</b>: каждый выбирает себе из трёх, партнёр видит только интригу.").format(
            date=fmt_date(when, tz)),
        reply_markup=kb.as_markup(),
    )


@router.callback_query(DateFlow.mode, F.data.startswith("mode:"))
async def date_mode(cb: CallbackQuery, state: FSMContext, db: Database, bot: Bot,
                    generator: ClaudeTopicGenerator | None):
    mode = cb.data.split(":")[1]
    data = await state.get_data()
    await state.clear()
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.answer()
    pair = db.get_pair_for_user(cb.from_user.id)
    when = datetime.fromisoformat(data["when"])
    await cb.message.answer(_("Подбираю темы, это займёт несколько секунд…"))
    try:
        rnd, assignments = await services.start_round(db, pair, mode, when, generator)
    except ServiceError as e:
        await cb.message.answer(_(str(e)))
        return
    partner = pair.partner_of(cb.from_user.id)
    with as_user(db, partner):
        await bot.send_message(partner, _("{name} назначил(а) свидание на {date} 🗓").format(
            name=name_of(db, cb.from_user.id), date=date_for(db, partner, when)))
    for a in assignments:
        await send_choice(bot, db, a, rnd)


async def send_choice(bot: Bot, db: Database, a: Assignment, rnd: Round, note: str = ""):
    """Сообщение с тремя темами тому, кто выбирает. note уже на его языке."""
    with as_user(db, a.chooser_id):
        if rnd.mode == "gift":
            head = _("🎁 Выбери тему в подарок. Её расскажет {name}, "
                     "а слушать будешь ты, так что бери ту, что хочешь услышать.").format(name=name_of(db, a.speaker_id))
        else:
            head = _("🎤 Выбери тему, которую расскажешь. Партнёр увидит только интригу.")
        lines = [f"{i + 1}. {topic_line(t)}" for i, t in enumerate(a.candidates)]
        kb = InlineKeyboardBuilder()
        for i, t in enumerate(a.candidates):
            kb.button(text=_("Тема {n}").format(n=i + 1), callback_data=f"pick:{a.id}:{i}:{services.topic_key(t)}")
        if rnd.mode == "self" and not a.vetoed:
            kb.button(text=_("🔄 Вето: другие три"), callback_data=f"veto:{a.id}")
        kb.adjust(3, 1)
        text = (note + "\n\n" if note else "") + head + "\n\n" + "\n\n".join(lines)
        await bot.send_message(a.chooser_id, text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("pick:"))
async def pick_topic(cb: CallbackQuery, state: FSMContext, db: Database):
    _p, aid, idx, *key = cb.data.split(":")  # в старых сообщениях кнопки без метки
    try:
        a = services.choose_topic(db, int(aid), cb.from_user.id, int(idx), key[0] if key else None)
    except ServiceError as e:
        await cb.answer(_(str(e)), show_alert=True)
        return
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.answer()
    rnd = db.get_round(a.round_id)
    await state.set_state(HintFlow.text)
    await state.update_data(assignment_id=a.id)
    kb = InlineKeyboardBuilder()
    kb.button(text=_("Пропустить"), callback_data=f"hint:skip:{a.id}")
    if rnd.mode == "gift":
        ask = _("Напиши пару слов к подарку: почему хочешь это услышать или подсказку, с чего начать.")
    else:
        ask = _("Напиши интригу для партнёра, он увидит только её. Например: "
                "«это про еду, которую ты ел на этой неделе».")
    await cb.message.answer(_("Выбрано: {topic}").format(topic=topic_line(a.topic)) + "\n\n" + ask,
                            reply_markup=kb.as_markup())


@router.message(HintFlow.text, F.text, ~F.text.startswith("/"))
async def hint_text(message: Message, state: FSMContext, db: Database, bot: Bot):
    data = await state.get_data()
    await state.clear()
    try:
        a = services.set_hint(db, data["assignment_id"], message.from_user.id, message.text)
    except ServiceError as e:
        await message.answer(_(str(e)))
        return
    await finish_choice(bot, db, a)


@router.callback_query(F.data.startswith("hint:skip:"))
async def hint_skip(cb: CallbackQuery, state: FSMContext, db: Database, bot: Bot):
    await state.clear()
    a = db.get_assignment(int(cb.data.split(":")[2]))
    if a is None or a.chooser_id != cb.from_user.id:
        await cb.answer()
        return
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.answer()
    await finish_choice(bot, db, a)


async def finish_choice(bot: Bot, db: Database, a: Assignment):
    rnd = db.get_round(a.round_id)
    t = a.topic
    if rnd.mode == "gift":
        with as_user(db, a.speaker_id):
            kb = prep_button(InlineKeyboardBuilder(), a)
            if not a.vetoed:
                kb.button(text=_("🙅 Вето: попросить другую"), callback_data=f"veto:{a.id}")
            kb.adjust(1)
            note = f"\n\n💬 {escape(a.hint)}" if a.hint else ""
            await bot.send_message(a.speaker_id,
                _("🎁 {name} подарил(а) тебе тему:").format(name=name_of(db, a.chooser_id))
                + f"\n\n{topic_line(t)}\n\n{level_text(t.level)}{note}\n\n"
                + _("Свидание {date}.").format(date=date_for(db, a.speaker_id, rnd.date_at)),
                reply_markup=kb.as_markup(),
            )
        with as_user(db, a.chooser_id):
            await bot.send_message(a.chooser_id, _("Подарок отправлен 🎁"))
    else:
        listener = db.get_pair(rnd.pair_id).partner_of(a.speaker_id)
        with as_user(db, listener):
            teaser = a.hint or t.teaser or area_name(t.area)
            await bot.send_message(listener, _("🎤 {name} выбрал(а) тему. Интрига: «{teaser}»").format(
                name=name_of(db, a.speaker_id), teaser=escape(teaser)))
        with as_user(db, a.speaker_id):
            await bot.send_message(a.speaker_id,
                                   _("Твоя тема: {topic}").format(topic=topic_line(t)) + f"\n\n{level_text(t.level)}",
                                   reply_markup=prep_button(InlineKeyboardBuilder(), a).as_markup())
    if services.mark_ready_if_complete(db, rnd.id):
        for uid in {x.speaker_id for x in db.round_assignments(rnd.id)}:
            with as_user(db, uid):
                await bot.send_message(uid, _(
                    "Обе темы выбраны ✅ Свидание {date}.\n\n"
                    "<b>Что дальше</b>\n"
                    "• Подготовь свою тему. Кнопка «🧭 Помоги подготовиться» под темой даст план рассказа.\n"
                    "• За 2 дня и в день свидания я напомню.\n"
                    "• На свидании расскажите темы по очереди, а потом я попрошу оценить рассказ партнёра.\n"
                    "Посмотреть темы ещё раз: /status").format(date=date_for(db, uid, rnd.date_at)))


@router.callback_query(F.data.startswith("veto:"))
async def veto_cb(cb: CallbackQuery, db: Database, bot: Bot, generator: ClaudeTopicGenerator | None):
    aid = int(cb.data.split(":")[1])
    await cb.answer(_("Подбираю новые темы…"))
    before = db.get_assignment(aid)
    self_mode = before is not None and db.get_round(before.round_id).mode == "self"
    if self_mode:  # убираем старые кнопки сразу, чтобы пока Claude думает, тему из старого списка не выбрали
        await cb.message.edit_reply_markup(reply_markup=None)
    try:
        a = await services.veto(db, aid, cb.from_user.id, generator)
    except ServiceError as e:
        await cb.message.answer(_(str(e)))
        current = db.get_assignment(aid)
        if self_mode and current.topic is None and current.chooser_id == cb.from_user.id and not current.vetoed:
            await send_choice(bot, db, current, db.get_round(current.round_id))  # вето не прошло: вернуть выбор
        return
    if not self_mode:
        await cb.message.edit_reply_markup(reply_markup=None)
    rnd = db.get_round(a.round_id)
    if rnd.mode == "gift":
        await cb.message.answer(_("Вето принято, партнёр выберет другую тему."))
        with as_user(db, a.chooser_id):
            note = _("{name} использовал(а) вето. Выбери другую тему, пожалуйста.").format(name=name_of(db, a.speaker_id))
        await send_choice(bot, db, a, rnd, note=note)
    else:
        await send_choice(bot, db, a, rnd, note=_("Вот три новые темы. Вето в этом раунде использовано."))


@router.message(Command("status"))
async def status_cmd(message: Message, db: Database):
    pair = db.get_pair_for_user(message.from_user.id)
    rnd = db.get_open_round(pair.id) if pair else None
    if rnd is None:
        await message.answer(_("Сейчас свидание не назначено. Назначить: /date"))
        return
    mode = _("тема в подарок") if rnd.mode == "gift" else _("каждый себе")
    lines = [_("Свидание {date}, режим: {mode}.").format(date=date_for(db, message.from_user.id, rnd.date_at), mode=mode)]
    kb = InlineKeyboardBuilder()
    for a in db.round_assignments(rnd.id):
        if a.speaker_id == message.from_user.id and a.topic:
            prep_button(kb, a)
        if a.speaker_id == message.from_user.id:
            lines.append(_("Твоя тема: {topic}").format(topic=topic_line(a.topic)) if a.topic
                         else _("Твоя тема ещё не выбрана."))
        else:
            lines.append(_("Тема партнёра выбрана ✅") if a.topic else _("Тема партнёра ещё не выбрана."))
    await message.answer("\n\n".join(lines), reply_markup=kb.as_markup())


@router.message(Command("cancel"))
async def cancel_cmd(message: Message, state: FSMContext, db: Database, bot: Bot):
    await state.clear()
    pair = db.get_pair_for_user(message.from_user.id)
    rnd = db.get_open_round(pair.id) if pair else None
    if rnd is None:
        await message.answer(_("Отменять нечего."))
        return
    db.set_round(rnd.id, status="cancelled")
    db.log_event("round_cancelled", user_id=message.from_user.id, pair_id=pair.id, round_id=rnd.id)
    await message.answer(_("Свидание отменено."))
    partner = pair.partner_of(message.from_user.id)
    if partner:
        with as_user(db, partner):
            await bot.send_message(partner, _("{name} отменил(а) свидание.").format(name=name_of(db, message.from_user.id)))


# ---------- оценки ----------
@router.callback_query(F.data.startswith("rate:"))
async def rate_score(cb: CallbackQuery):
    _p, rid, score = cb.data.split(":")
    kb = InlineKeyboardBuilder()
    kb.button(text=_("Да, хочу ещё про это"), callback_data=f"more:{rid}:{score}:1")
    kb.button(text=_("Нет, хватит"), callback_data=f"more:{rid}:{score}:0")
    kb.adjust(1)
    await cb.message.edit_text(
        _("Оценка: {stars}\nХочешь ещё темы в эту сторону?").format(stars="⭐" * int(score)),
        reply_markup=kb.as_markup())
    await cb.answer()


@router.callback_query(F.data.startswith("more:"))
async def rate_more(cb: CallbackQuery, db: Database, bot: Bot):
    _p, rid, score, more = cb.data.split(":")
    try:
        saved, done = services.rate(db, int(rid), cb.from_user.id, int(score), more == "1")
    except ServiceError as e:
        await cb.answer(_(str(e)), show_alert=True)
        return
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.answer()
    if not saved:
        await cb.message.answer(_("Ты уже оценил(а) это свидание."))
        return
    await cb.message.answer(_("Спасибо! Учту это, когда буду подбирать следующие темы."))
    if done:
        rnd = db.get_round(int(rid))
        pair = db.get_pair(rnd.pair_id)
        now = datetime.now(timezone.utc)
        for uid in (pair.user_a, pair.user_b):
            with as_user(db, uid):
                await bot.send_message(uid, _("Оба оценили свидание 💞 Следующее можно назначить командой /date")
                                       + "\n\n" + streak_line(services.pair_streak(db, pair, uid, now)))


# ---------- напоминания (вызывается из main.py) ----------
async def send_events(bot: Bot, db: Database, now: datetime):
    for event in services.due_events(db, now):
        rnd = event.round
        pair = db.get_pair(rnd.pair_id)
        if pair is None or pair.user_b is None:
            continue
        assignments = db.round_assignments(rnd.id)
        for uid in (pair.user_a, pair.user_b):
            try:
                with as_user(db, uid):
                    await send_event_to(bot, db, event.kind, rnd, assignments, uid)
            except Exception:  # человек мог заблокировать бота
                log.exception("Не удалось отправить напоминание %s пользователю %s", event.kind, uid)
        if event.kind == "rate" and not any(a.topic for a in assignments):
            db.set_round(rnd.id, status="done")


async def send_event_to(bot: Bot, db: Database, kind: str, rnd: Round, assignments: list[Assignment], uid: int):
    mine = next((a for a in assignments if a.speaker_id == uid), None)
    to_choose = [a for a in assignments if a.chooser_id == uid and a.topic is None]
    if kind in ("early", "day"):
        if kind == "early":
            head = _("⏰ Свидание {date}.").format(date=date_for(db, uid, rnd.date_at))
        else:
            time = rnd.date_at.astimezone(db.get_tz(uid)).strftime("%H:%M")
            head = _("💞 Сегодня свидание, {time}.").format(time=time)
        parts = [head]
        if mine and mine.topic:
            parts.append(_("Твоя тема: {topic}").format(topic=topic_line(mine.topic)) + f"\n{level_text(mine.topic.level)}")
        if to_choose:
            parts.append(_("Ты ещё не выбрал(а) тему, она ждёт в сообщениях выше. Посмотреть: /status"))
        kb = prep_button(InlineKeyboardBuilder(), mine) if mine and mine.topic else None
        await bot.send_message(uid, "\n\n".join(parts), reply_markup=kb.as_markup() if kb else None)
    elif kind == "rate":
        partner_talk = next((a for a in assignments if a.speaker_id != uid), None)
        if partner_talk is None or partner_talk.topic is None:
            return
        kb = InlineKeyboardBuilder()
        for s in range(1, 6):
            kb.button(text="⭐" * s, callback_data=f"rate:{rnd.id}:{s}")
        kb.adjust(5)
        await bot.send_message(uid,
            _("Как прошло свидание? Оцени, как {name} рассказал(а) тему:").format(name=name_of(db, partner_talk.speaker_id))
            + f"\n{topic_line(partner_talk.topic)}",
            reply_markup=kb.as_markup(),
        )


# ---------- архив и серия ----------
HISTORY_LIMIT = 10


def streak_line(weeks: int) -> str:
    if weeks == 0:
        return _("Серия недель пока не началась: назначьте свидание на этой неделе 🔥")
    return _("🔥 Недель подряд со свиданием: {n}").format(n=weeks)


@router.message(Command("history"))
async def history_cmd(message: Message, db: Database):
    uid = message.from_user.id
    pair = db.get_pair_for_user(uid)
    if pair is None or pair.user_b is None:
        await message.answer(_("Сначала позови партнёра: /pair"))
        return
    now = datetime.now(timezone.utc)
    db.log_event("history_viewed", user_id=uid, pair_id=pair.id)
    rounds = db.past_rounds(pair.id, now, HISTORY_LIMIT)
    head = streak_line(services.pair_streak(db, pair, uid, now))
    if not rounds:
        await message.answer(head + "\n\n" + _("Прошедших свиданий пока нет. Назначить: /date"))
        return
    partner = pair.partner_of(uid)
    blocks = []
    for rnd in rounds:
        mode = _("🎁 в подарок") if rnd.mode == "gift" else _("🎤 каждый себе")
        lines = [f"🗓 <b>{rnd.date_at.astimezone(db.get_tz(uid)).strftime('%d.%m.%Y')}</b> · {mode}"]
        ratings = db.round_ratings(rnd.id)
        for a in sorted(db.round_assignments(rnd.id), key=lambda x: x.speaker_id != uid):
            who = _("Ты") if a.speaker_id == uid else name_of(db, partner)
            topic = escape(a.topic.title) if a.topic else _("без темы")
            stars = " · " + "⭐" * ratings[a.speaker_id] if a.speaker_id in ratings else ""
            lines.append(f"{who}: {topic}{stars}")
        blocks.append("\n".join(lines))
    await message.answer(head + "\n\n" + _("Последние свидания:") + "\n\n" + "\n\n".join(blocks))


# ---------- помощь с подготовкой ----------
@router.callback_query(F.data.startswith("prep:"))
async def prep_cb(cb: CallbackQuery, db: Database, generator: ClaudeTopicGenerator | None):
    aid = int(cb.data.split(":")[1])
    await cb.answer(_("Готовлю план…"))
    if db.get_prep(aid) is None and generator is not None:
        await cb.message.answer(_("Готовлю план, это займёт несколько секунд…"))
    try:
        a, plan = await services.prep_plan(db, aid, cb.from_user.id, generator)
    except ServiceError as e:
        await cb.message.answer(_(str(e)))
        return
    title = escape(a.topic.title)
    if plan:
        points = "\n".join(f"{i + 1}. {escape(p)}" for i, p in enumerate(plan["points"][:3]))
        text = (_("🧭 <b>Как рассказать «{title}»</b>").format(title=title) + "\n\n"
                + _("<b>Начни так:</b> {hook}").format(hook=escape(plan["hook"])) + f"\n\n{points}\n\n"
                + _("<b>Где искать:</b> {sources}").format(sources=escape(plan["sources"])) + "\n\n"
                + _("<b>Спроси слушателя:</b> {question}").format(question=escape(plan["question"])))
    else:
        text = _("🧭 Как подготовиться к «{title}»:\n\n"
                 "1. Найди одну неожиданную деталь и начни рассказ с неё.\n"
                 "2. Разбей рассказ на три части: что это, почему так вышло, что из этого следует.\n"
                 "3. Придумай вопрос-загадку для партнёра на середину рассказа.\n\n"
                 "Подробный план от Claude сейчас недоступен.").format(title=title)
    await cb.message.answer(text)


# ---------- вопрос дня ----------
async def send_question(bot: Bot, db: Database, q: Question, uid: int):
    """Вопрос дня одному человеку, на его языке. Отметка ставится до отправки, чтобы не слать дважды."""
    db.mark_question_sent(q.id, uid)
    with as_user(db, uid):
        kb = InlineKeyboardBuilder()
        kb.button(text=_("✍️ Ответить"), callback_data=f"qa:{q.id}")
        text = (_("💬 <b>Вопрос дня</b>") + f"\n\n{escape(q.text(db.get_lang(uid) or 'ru'))}\n\n"
                + _("Ответ партнёра откроется, когда ответишь ты."))
        await bot.send_message(uid, text, reply_markup=kb.as_markup())


async def send_questions(bot: Bot, db: Database, generator: ClaudeTopicGenerator | None, now: datetime):
    """Вызывается из main.py раз в минуту: рассылает вопрос дня тем, у кого наступило 19:00."""
    for pair, uid, day in services.due_questions(db, now):
        q = await services.question_for(db, pair, day, generator)
        try:
            await send_question(bot, db, q, uid)
            db.log_event("question_sent", user_id=uid, pair_id=pair.id, question_id=q.id)
        except Exception:  # человек мог заблокировать бота
            log.exception("Не удалось отправить вопрос дня пользователю %s", uid)


@router.message(Command("question"))
async def question_cmd(message: Message, command: CommandObject, db: Database, bot: Bot,
                       generator: ClaudeTopicGenerator | None):
    uid = message.from_user.id
    arg = (command.args or "").strip().lower()
    if arg in ("off", "on"):
        db.set_wants_questions(uid, arg == "on")
        db.log_event("questions_toggled", user_id=uid, on=arg == "on")
        await message.answer(_("Буду присылать вопрос дня в 19:00 ✅") if arg == "on"
                             else _("Больше не присылаю вопрос дня. Включить: <code>/question on</code>"))
        return
    pair = db.get_pair_for_user(uid)
    if pair is None or pair.user_b is None:
        await message.answer(_("Вопрос дня приходит паре. Сначала позови партнёра: /pair"))
        return
    q = await services.question_for(db, pair, services.local_day(db, uid, datetime.now(timezone.utc)), generator)
    await send_question(bot, db, q, uid)


@router.callback_query(F.data.startswith("qa:"))
async def question_answer_cb(cb: CallbackQuery, state: FSMContext, db: Database):
    qid = int(cb.data.split(":")[1])
    if db.get_answer(qid, cb.from_user.id):
        await cb.answer(_("Ты уже ответил(а) на этот вопрос"), show_alert=True)
        return
    await state.set_state(QuestionFlow.answer)
    await state.update_data(question_id=qid)
    await cb.answer()
    await cb.message.answer(_("Напиши ответ одним сообщением ✍️"))


@router.message(QuestionFlow.answer, F.text, ~F.text.startswith("/"))
async def question_answer_text(message: Message, state: FSMContext, db: Database, bot: Bot):
    data = await state.get_data()
    await state.clear()
    uid = message.from_user.id
    try:
        q, partner, partner_answer = services.answer_question(db, data["question_id"], uid, message.text)
    except ServiceError as e:
        await message.answer(_(str(e)))
        return
    if partner_answer is None:
        await message.answer(_("Ответ сохранён ✅ Покажу ответ {name}, когда он(а) ответит.").format(
            name=name_of(db, partner)))
        if db.question_sent(q.id, partner):
            with as_user(db, partner):
                await bot.send_message(partner, _("{name} уже ответил(а) на вопрос дня. Ответь, чтобы увидеть ответ 👀").format(
                    name=name_of(db, uid)))
        return
    await message.answer(_("Ответ {name}:").format(name=name_of(db, partner)) + f"\n\n«{escape(partner_answer)}»")
    with as_user(db, partner):
        await bot.send_message(partner, _("{name} тоже ответил(а) на вопрос дня:").format(name=name_of(db, uid))
                               + f"\n\n«{escape(message.text.strip()[:1000])}»")


@router.message()
async def fallback(message: Message):
    await message.answer(_("Не понял 🙂 ") + help_text())

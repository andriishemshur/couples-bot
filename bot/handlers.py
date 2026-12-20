"""Обработчики Telegram: команды, кнопки, анкета.

Логика свидания живёт в services.py, здесь только диалог с человеком.
Зависимости db, tz и generator передаются из main.py через Dispatcher.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from html import escape
from zoneinfo import ZoneInfo

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from . import services
from .catalog import AREAS, LEVELS, area_label, level_text
from .db import Assignment, Database, Round
from .matching import DEFAULT_WANT_WEIGHT, Profile
from .services import ServiceError
from .topics import ClaudeTopicGenerator

log = logging.getLogger(__name__)
router = Router()

HELP = (
    "Я подбираю каждому из вас тему, которую интересно послушать партнёру, "
    "а на свидании вы рассказываете их друг другу.\n\n"
    "/profile — анкета интересов\n"
    "/pair — позвать партнёра (код-приглашение)\n"
    "/join КОД — войти в пару по коду\n"
    "/date — назначить свидание и получить темы\n"
    "/status — что сейчас с темами\n"
    "/cancel — отменить текущее свидание\n"
    "/unpair — выйти из пары"
)


class Survey(StatesGroup):
    want = State()
    can = State()
    taboo = State()
    level = State()


class DateFlow(StatesGroup):
    when = State()
    mode = State()


class HintFlow(StatesGroup):
    text = State()


# ---------- вспомогательное ----------
def fmt_date(dt: datetime, tz: ZoneInfo) -> str:
    return dt.astimezone(tz).strftime("%d.%m в %H:%M")


def name_of(db: Database, tg_id: int) -> str:
    p = db.get_profile(tg_id)
    return escape(p.name) if p and p.name else "партнёр"


def areas_keyboard(prefix: str, selected: list[str]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key, label in AREAS.items():
        mark = "✅ " if key in selected else ""
        kb.button(text=f"{mark}{label}", callback_data=f"{prefix}:{key}")
    kb.button(text="Готово ➡️", callback_data=f"{prefix}:done")
    kb.adjust(2)
    return kb.as_markup()


def topic_line(t) -> str:
    return f"<b>{escape(t.title)}</b>\n<i>{area_label(t.area)} · {LEVELS[t.level][0].lower()} уровень</i>"


# ---------- старт и анкета ----------
@router.message(CommandStart(deep_link=True))
async def start_with_code(message: Message, command: CommandObject, state: FSMContext, db: Database, bot: Bot):
    db.ensure_user(message.from_user.id, message.from_user.first_name or "")
    await join_by_code(message, command.args or "", db, bot)
    await maybe_start_survey(message, state, db)


@router.message(CommandStart())
async def start(message: Message, state: FSMContext, db: Database):
    db.ensure_user(message.from_user.id, message.from_user.first_name or "")
    await message.answer("Привет! " + HELP)
    await maybe_start_survey(message, state, db)


@router.message(Command("help"))
async def help_cmd(message: Message):
    await message.answer(HELP)


async def maybe_start_survey(message: Message, state: FSMContext, db: Database):
    profile = db.get_profile(message.from_user.id)
    if profile is None or not profile.complete:
        await begin_survey(message, state, db)


@router.message(Command("profile"))
async def profile_cmd(message: Message, state: FSMContext, db: Database):
    db.ensure_user(message.from_user.id, message.from_user.first_name or "")
    await begin_survey(message, state, db)


async def begin_survey(message: Message, state: FSMContext, db: Database):
    profile = db.get_profile(message.from_user.id)
    want = list(profile.want) if profile else []
    await state.set_state(Survey.want)
    await state.update_data(want=want, can=list(profile.can) if profile else [])
    await message.answer(
        "Анкета, 1 из 4. <b>Что тебе интересно послушать?</b>\nОтметь несколько областей.",
        reply_markup=areas_keyboard("w", want),
    )


@router.callback_query(Survey.want, F.data.startswith("w:"))
async def survey_want(cb: CallbackQuery, state: FSMContext):
    await toggle_area(cb, state, "want", "w", Survey.can,
                      "Анкета, 2 из 4. <b>Что ты можешь рассказать</b> или готов изучить?", "can", "c")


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
            await cb.answer("Отметь хотя бы одну область", show_alert=True)
            return
        await state.set_state(next_state)
        await cb.message.edit_reply_markup(reply_markup=None)
        if next_text:
            await cb.message.answer(next_text, reply_markup=areas_keyboard(next_prefix, data.get(next_field, [])))
        else:
            kb = InlineKeyboardBuilder()
            kb.button(text="Пропустить", callback_data="tb:skip")
            await cb.message.answer(
                "Анкета, 3 из 4. <b>Какие темы не трогать?</b>\n"
                "Напиши слова через запятую (например: политика, болезни) или пропусти.",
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
    for lvl, (name, prep, _) in LEVELS.items():
        kb.button(text=f"{name}: {prep}", callback_data=f"lvl:{lvl}")
    kb.adjust(1)
    await message.answer("Анкета, 4 из 4. <b>Сколько времени обычно готов потратить на подготовку?</b>",
                         reply_markup=kb.as_markup())


@router.callback_query(Survey.level, F.data.startswith("lvl:"))
async def survey_level(cb: CallbackQuery, state: FSMContext, db: Database, bot: Bot):
    level = int(cb.data.split(":")[1])
    data = await state.get_data()
    old = db.get_profile(cb.from_user.id)
    want = {a: (old.want.get(a, DEFAULT_WANT_WEIGHT) if old else DEFAULT_WANT_WEIGHT) for a in data["want"]}
    profile = Profile(tg_id=cb.from_user.id, name=cb.from_user.first_name or "", want=want,
                      can=data["can"], taboo=data.get("taboo", []), prep_level=level)
    db.save_profile(profile)
    await state.clear()
    await cb.message.edit_reply_markup(reply_markup=None)
    pair = db.get_pair_for_user(cb.from_user.id)
    if pair and pair.user_b:
        await cb.message.answer("Анкета сохранена ✅ Можно назначать свидание: /date")
        partner = pair.partner_of(cb.from_user.id)
        await bot.send_message(partner, f"{name_of(db, cb.from_user.id)} заполнил(а) анкету. Можно назначать свидание: /date")
    else:
        await cb.message.answer("Анкета сохранена ✅ Теперь позови партнёра: /pair")
    await cb.answer()


# ---------- пара ----------
@router.message(Command("pair"))
async def pair_cmd(message: Message, db: Database, bot: Bot):
    db.ensure_user(message.from_user.id, message.from_user.first_name or "")
    pair = db.create_invite(message.from_user.id)
    if pair.user_b:
        await message.answer(f"Ты уже в паре с {name_of(db, pair.partner_of(message.from_user.id))}. Выйти: /unpair")
        return
    me = await bot.me()
    link = f"https://t.me/{me.username}?start={pair.code}"
    await message.answer(
        f"Перешли партнёру эту ссылку:\n{link}\n\nИли пусть напишет мне: <code>/join {pair.code}</code>"
    )


@router.message(Command("join"))
async def join_cmd(message: Message, command: CommandObject, state: FSMContext, db: Database, bot: Bot):
    db.ensure_user(message.from_user.id, message.from_user.first_name or "")
    await join_by_code(message, command.args or "", db, bot)
    await maybe_start_survey(message, state, db)


async def join_by_code(message: Message, code: str, db: Database, bot: Bot):
    if not code.strip():
        await message.answer("Напиши код так: <code>/join КОД</code>")
        return
    pair, error = db.join_pair(code, message.from_user.id)
    errors = {
        "not_found": "Не нашёл такой код. Проверь его или попроси новый.",
        "own_code": "Это твой собственный код, его нужно отправить партнёру 🙂",
        "full": "В этой паре уже двое.",
        "already_paired": "Ты уже в паре. Сначала выйди из неё: /unpair",
    }
    if error:
        await message.answer(errors[error])
        return
    partner = pair.partner_of(message.from_user.id)
    await message.answer(f"Готово, теперь вы пара: ты и {name_of(db, partner)} 💞")
    await bot.send_message(partner, f"{name_of(db, message.from_user.id)} присоединился(ась) к паре 💞 "
                                    "Когда оба заполните анкету, назначайте свидание: /date")


@router.message(Command("unpair"))
async def unpair_cmd(message: Message, db: Database, bot: Bot):
    pair = db.get_pair_for_user(message.from_user.id)
    if pair is None:
        await message.answer("Ты сейчас не в паре.")
        return
    partner = pair.partner_of(message.from_user.id)
    db.delete_pair(pair.id)
    await message.answer("Вы больше не в паре.")
    if partner:
        await bot.send_message(partner, f"{name_of(db, message.from_user.id)} вышел(вышла) из пары.")


# ---------- свидание ----------
@router.message(Command("date"))
async def date_cmd(message: Message, state: FSMContext, db: Database):
    pair = db.get_pair_for_user(message.from_user.id)
    if pair is None or pair.user_b is None:
        await message.answer("Сначала позови партнёра: /pair")
        return
    await state.set_state(DateFlow.when)
    await message.answer("Когда свидание? Напиши дату и время, например <code>27.12 19:00</code> "
                         "или <code>завтра 19:00</code>.")


@router.message(DateFlow.when, F.text, ~F.text.startswith("/"))
async def date_when(message: Message, state: FSMContext, tz: ZoneInfo):
    when = services.parse_date(message.text, datetime.now(timezone.utc), tz)
    if when is None:
        await message.answer("Не понял дату, или она уже прошла. Пример: <code>27.12 19:00</code>")
        return
    await state.update_data(when=when.isoformat())
    await state.set_state(DateFlow.mode)
    kb = InlineKeyboardBuilder()
    kb.button(text="🎁 Тема в подарок", callback_data="mode:gift")
    kb.button(text="🎤 Каждый выбирает себе", callback_data="mode:self")
    kb.adjust(1)
    await message.answer(
        f"Свидание {fmt_date(when, tz)}. Как выбираем темы?\n\n"
        "🎁 <b>В подарок</b>: ты выбираешь тему партнёру из трёх, он тебе.\n"
        "🎤 <b>Себе</b>: каждый выбирает себе из трёх, партнёр видит только интригу.",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(DateFlow.mode, F.data.startswith("mode:"))
async def date_mode(cb: CallbackQuery, state: FSMContext, db: Database, bot: Bot, tz: ZoneInfo,
                    generator: ClaudeTopicGenerator | None):
    mode = cb.data.split(":")[1]
    data = await state.get_data()
    await state.clear()
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.answer()
    pair = db.get_pair_for_user(cb.from_user.id)
    when = datetime.fromisoformat(data["when"])
    await cb.message.answer("Подбираю темы, это займёт несколько секунд…")
    try:
        rnd, assignments = await services.start_round(db, pair, mode, when, generator)
    except ServiceError as e:
        await cb.message.answer(str(e))
        return
    partner = pair.partner_of(cb.from_user.id)
    await bot.send_message(partner, f"{name_of(db, cb.from_user.id)} назначил(а) свидание на {fmt_date(when, tz)} 🗓")
    for a in assignments:
        await send_choice(bot, db, a, rnd)


async def send_choice(bot: Bot, db: Database, a: Assignment, rnd: Round, note: str = ""):
    """Сообщение с тремя темами тому, кто выбирает."""
    if rnd.mode == "gift":
        head = (f"🎁 Выбери тему в подарок. Её расскажет {name_of(db, a.speaker_id)}, "
                "а слушать будешь ты, так что бери ту, что хочешь услышать.")
    else:
        head = "🎤 Выбери тему, которую расскажешь. Партнёр увидит только интригу."
    lines = [f"{i + 1}. {topic_line(t)}" for i, t in enumerate(a.candidates)]
    kb = InlineKeyboardBuilder()
    for i in range(len(a.candidates)):
        kb.button(text=f"Тема {i + 1}", callback_data=f"pick:{a.id}:{i}")
    if rnd.mode == "self" and not a.vetoed:
        kb.button(text="🔄 Вето: другие три", callback_data=f"veto:{a.id}")
    kb.adjust(3, 1)
    text = (note + "\n\n" if note else "") + head + "\n\n" + "\n\n".join(lines)
    await bot.send_message(a.chooser_id, text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("pick:"))
async def pick_topic(cb: CallbackQuery, state: FSMContext, db: Database):
    _, aid, idx = cb.data.split(":")
    try:
        a = services.choose_topic(db, int(aid), cb.from_user.id, int(idx))
    except ServiceError as e:
        await cb.answer(str(e), show_alert=True)
        return
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.answer()
    rnd = db.get_round(a.round_id)
    await state.set_state(HintFlow.text)
    await state.update_data(assignment_id=a.id)
    kb = InlineKeyboardBuilder()
    kb.button(text="Пропустить", callback_data=f"hint:skip:{a.id}")
    if rnd.mode == "gift":
        ask = "Напиши пару слов к подарку: почему хочешь это услышать или подсказку, с чего начать."
    else:
        ask = ("Напиши интригу для партнёра, он увидит только её. Например: "
               "«это про еду, которую ты ел на этой неделе».")
    await cb.message.answer(f"Выбрано: {topic_line(a.topic)}\n\n{ask}", reply_markup=kb.as_markup())


@router.message(HintFlow.text, F.text, ~F.text.startswith("/"))
async def hint_text(message: Message, state: FSMContext, db: Database, bot: Bot, tz: ZoneInfo):
    data = await state.get_data()
    await state.clear()
    try:
        a = services.set_hint(db, data["assignment_id"], message.from_user.id, message.text)
    except ServiceError as e:
        await message.answer(str(e))
        return
    await finish_choice(bot, db, a, tz)


@router.callback_query(F.data.startswith("hint:skip:"))
async def hint_skip(cb: CallbackQuery, state: FSMContext, db: Database, bot: Bot, tz: ZoneInfo):
    await state.clear()
    a = db.get_assignment(int(cb.data.split(":")[2]))
    if a is None or a.chooser_id != cb.from_user.id:
        await cb.answer()
        return
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.answer()
    await finish_choice(bot, db, a, tz)


async def finish_choice(bot: Bot, db: Database, a: Assignment, tz: ZoneInfo):
    rnd = db.get_round(a.round_id)
    t = a.topic
    if rnd.mode == "gift":
        kb = InlineKeyboardBuilder()
        if not a.vetoed:
            kb.button(text="🙅 Вето: попросить другую", callback_data=f"veto:{a.id}")
        note = f"\n\n💬 {escape(a.hint)}" if a.hint else ""
        await bot.send_message(
            a.speaker_id,
            f"🎁 {name_of(db, a.chooser_id)} подарил(а) тебе тему:\n\n{topic_line(t)}\n\n"
            f"{level_text(t.level)}{note}\n\nСвидание {fmt_date(rnd.date_at, tz)}.",
            reply_markup=kb.as_markup() if not a.vetoed else None,
        )
        await bot.send_message(a.chooser_id, "Подарок отправлен 🎁")
    else:
        listener = db.get_pair(rnd.pair_id).partner_of(a.speaker_id)
        teaser = a.hint or t.teaser or area_label(t.area)
        await bot.send_message(listener, f"🎤 {name_of(db, a.speaker_id)} выбрал(а) тему. Интрига: «{escape(teaser)}»")
        await bot.send_message(a.speaker_id, f"Твоя тема: {topic_line(t)}\n\n{level_text(t.level)}")
    if services.mark_ready_if_complete(db, rnd.id):
        for uid in {x.speaker_id for x in db.round_assignments(rnd.id)}:
            await bot.send_message(uid, f"Обе темы выбраны ✅ Свидание {fmt_date(rnd.date_at, tz)}. Удачной подготовки!")


@router.callback_query(F.data.startswith("veto:"))
async def veto_cb(cb: CallbackQuery, db: Database, bot: Bot, generator: ClaudeTopicGenerator | None):
    aid = int(cb.data.split(":")[1])
    await cb.answer("Подбираю новые темы…")
    try:
        a = await services.veto(db, aid, cb.from_user.id, generator)
    except ServiceError as e:
        await cb.message.answer(str(e))
        return
    await cb.message.edit_reply_markup(reply_markup=None)
    rnd = db.get_round(a.round_id)
    if rnd.mode == "gift":
        await cb.message.answer("Вето принято, партнёр выберет другую тему.")
        await send_choice(bot, db, a, rnd, note=f"{name_of(db, a.speaker_id)} использовал(а) вето. Выбери другую тему, пожалуйста.")
    else:
        await send_choice(bot, db, a, rnd, note="Вот три новые темы. Вето в этом раунде использовано.")


@router.message(Command("status"))
async def status_cmd(message: Message, db: Database, tz: ZoneInfo):
    pair = db.get_pair_for_user(message.from_user.id)
    rnd = db.get_open_round(pair.id) if pair else None
    if rnd is None:
        await message.answer("Сейчас свидание не назначено. Назначить: /date")
        return
    lines = [f"Свидание {fmt_date(rnd.date_at, tz)}, режим: {'тема в подарок' if rnd.mode == 'gift' else 'каждый себе'}."]
    for a in db.round_assignments(rnd.id):
        if a.speaker_id == message.from_user.id:
            lines.append(f"Твоя тема: {topic_line(a.topic)}" if a.topic else "Твоя тема ещё не выбрана.")
        else:
            lines.append("Тема партнёра выбрана ✅" if a.topic else "Тема партнёра ещё не выбрана.")
    await message.answer("\n\n".join(lines))


@router.message(Command("cancel"))
async def cancel_cmd(message: Message, state: FSMContext, db: Database, bot: Bot):
    await state.clear()
    pair = db.get_pair_for_user(message.from_user.id)
    rnd = db.get_open_round(pair.id) if pair else None
    if rnd is None:
        await message.answer("Отменять нечего.")
        return
    db.set_round(rnd.id, status="cancelled")
    await message.answer("Свидание отменено.")
    partner = pair.partner_of(message.from_user.id)
    if partner:
        await bot.send_message(partner, f"{name_of(db, message.from_user.id)} отменил(а) свидание.")


# ---------- оценки ----------
@router.callback_query(F.data.startswith("rate:"))
async def rate_score(cb: CallbackQuery):
    _, rid, score = cb.data.split(":")
    kb = InlineKeyboardBuilder()
    kb.button(text="Да, хочу ещё про это", callback_data=f"more:{rid}:{score}:1")
    kb.button(text="Нет, хватит", callback_data=f"more:{rid}:{score}:0")
    kb.adjust(1)
    await cb.message.edit_text(f"Оценка: {'⭐' * int(score)}\nХочешь ещё темы в эту сторону?", reply_markup=kb.as_markup())
    await cb.answer()


@router.callback_query(F.data.startswith("more:"))
async def rate_more(cb: CallbackQuery, db: Database, bot: Bot):
    _, rid, score, more = cb.data.split(":")
    try:
        saved, done = services.rate(db, int(rid), cb.from_user.id, int(score), more == "1")
    except ServiceError as e:
        await cb.answer(str(e), show_alert=True)
        return
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.answer()
    if not saved:
        await cb.message.answer("Ты уже оценил(а) это свидание.")
        return
    await cb.message.answer("Спасибо! Учту это, когда буду подбирать следующие темы.")
    if done:
        rnd = db.get_round(int(rid))
        pair = db.get_pair(rnd.pair_id)
        for uid in (pair.user_a, pair.user_b):
            await bot.send_message(uid, "Оба оценили свидание 💞 Следующее можно назначить командой /date")


# ---------- напоминания (вызывается из main.py) ----------
async def send_events(bot: Bot, db: Database, tz: ZoneInfo, now: datetime):
    for event in services.due_events(db, now):
        rnd = event.round
        pair = db.get_pair(rnd.pair_id)
        if pair is None or pair.user_b is None:
            continue
        assignments = db.round_assignments(rnd.id)
        for uid in (pair.user_a, pair.user_b):
            try:
                await send_event_to(bot, db, tz, event.kind, rnd, assignments, uid)
            except Exception:  # человек мог заблокировать бота
                log.exception("Не удалось отправить напоминание %s пользователю %s", event.kind, uid)
        if event.kind == "rate" and not any(a.topic for a in assignments):
            db.set_round(rnd.id, status="done")


async def send_event_to(bot: Bot, db: Database, tz: ZoneInfo, kind: str, rnd: Round,
                        assignments: list[Assignment], uid: int):
    mine = next((a for a in assignments if a.speaker_id == uid), None)
    to_choose = [a for a in assignments if a.chooser_id == uid and a.topic is None]
    when = fmt_date(rnd.date_at, tz)
    if kind in ("early", "day"):
        head = f"⏰ Свидание {when}." if kind == "early" else f"💞 Сегодня свидание, {when.split(' в ')[1]}."
        parts = [head]
        if mine and mine.topic:
            parts.append(f"Твоя тема: {topic_line(mine.topic)}\n{level_text(mine.topic.level)}")
        if to_choose:
            parts.append("Ты ещё не выбрал(а) тему, она ждёт в сообщениях выше. Посмотреть: /status")
        await bot.send_message(uid, "\n\n".join(parts))
    elif kind == "rate":
        partner_talk = next((a for a in assignments if a.speaker_id != uid), None)
        if partner_talk is None or partner_talk.topic is None:
            return
        kb = InlineKeyboardBuilder()
        for s in range(1, 6):
            kb.button(text="⭐" * s, callback_data=f"rate:{rnd.id}:{s}")
        kb.adjust(5)
        await bot.send_message(
            uid,
            f"Как прошло свидание? Оцени, как {name_of(db, partner_talk.speaker_id)} рассказал(а) тему:\n{topic_line(partner_talk.topic)}",
            reply_markup=kb.as_markup(),
        )


@router.message()
async def fallback(message: Message):
    await message.answer("Не понял 🙂 " + HELP)

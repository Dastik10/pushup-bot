import os
import asyncio
import logging

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    filters,
    ContextTypes,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
import pytz

from database import (
    init_db, get_program_day, increment_program_day,
    save_workout, save_extra_workout,
    get_stats_last_7_days, get_total_stats,
    is_today_completed, get_today_reps,
    get_state, set_state,
)
from workout_plan import get_day_plan, get_day_note, get_total_reps
from messages import get_morning_greeting, get_motivation

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ─── Настройки из env (дефолты) ───────────────────────────────
BOT_TOKEN    = os.environ.get("BOT_TOKEN", "")
CHAT_ID      = int(os.environ.get("CHAT_ID", "0"))
DEFAULT_HOUR = int(os.environ.get("SEND_HOUR", "7"))
DEFAULT_MIN  = int(os.environ.get("SEND_MIN", "0"))
TIMEZONE     = os.environ.get("TIMEZONE", "Europe/Vilnius")
# ──────────────────────────────────────────────────────────────

session: dict = {}
scheduler: AsyncIOScheduler = None


# ══════════════════════════════════════════════════════════════
#  ВРЕМЯ УВЕДОМЛЕНИЯ (хранится в БД, перекрывает env)
# ══════════════════════════════════════════════════════════════
def get_notify_hour() -> int:
    return int(get_state("notify_hour", str(DEFAULT_HOUR)))

def get_notify_min() -> int:
    return int(get_state("notify_min", str(DEFAULT_MIN)))

def set_notify_time(hour: int, minute: int):
    set_state("notify_hour", str(hour))
    set_state("notify_min", str(minute))

def reschedule(app: Application):
    """Перезапускает задание планировщика с новым временем."""
    scheduler.remove_all_jobs()
    tz = pytz.timezone(TIMEZONE)
    scheduler.add_job(
        send_morning_message,
        trigger="cron",
        hour=get_notify_hour(),
        minute=get_notify_min(),
        timezone=tz,
        args=[app],
    )
    logger.info(f"Расписание обновлено: {get_notify_hour():02d}:{get_notify_min():02d}")


# ══════════════════════════════════════════════════════════════
#  УТРЕННЕЕ / РУЧНОЕ СООБЩЕНИЕ С ТРЕНИРОВКОЙ
# ══════════════════════════════════════════════════════════════
async def send_morning_message(app: Application):
    await _send_workout_message(app.bot, CHAT_ID)

async def _send_workout_message(bot, chat_id: int):
    program_day = get_program_day()
    sets, reps_list = get_day_plan(program_day)
    total = get_total_reps(reps_list)
    note = get_day_note(program_day)
    greeting = get_morning_greeting()
    display_day = ((program_day - 1) % 180) + 1
    progress_bar = _make_progress_bar(display_day, 180)

    sets_description = "\n".join(
        [f"   Подход {i+1}: *{r}* отжиманий" for i, r in enumerate(reps_list)]
    )
    note_block = f"\n\n📌 _{note}_" if note else ""

    text = (
        f"{greeting}\n\n"
        f"📅 День *{display_day}* из 180\n"
        f"{progress_bar}\n\n"
        f"📋 *План на сегодня:*\n"
        f"{sets_description}\n"
        f"━━━━━━━━━━━━━━━\n"
        f"💯 Итого: *{total} отжиманий* в {sets} подхода(-ов)"
        f"{note_block}\n\n"
        f"Готов? Нажми кнопку, когда будешь!"
    )
    keyboard = [[InlineKeyboardButton("💪 Начинаем упражнение!", callback_data="start_workout")]]

    session["program_day"] = program_day
    session["reps_list"] = reps_list
    session["current_set"] = 0
    session["completed_sets"] = 0
    session.pop("is_repeat", None)

    await bot.send_message(
        chat_id=chat_id,
        text=text,
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


def _make_progress_bar(current: int, total: int, length: int = 10) -> str:
    filled = round(current / total * length)
    bar = "▓" * filled + "░" * (length - filled)
    pct = round(current / total * 100)
    return f"`[{bar}]` {pct}%"


# ══════════════════════════════════════════════════════════════
#  ОБРАБОТЧИКИ КНОПОК
# ══════════════════════════════════════════════════════════════
async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    if data == "start_workout":
        await start_next_set(query)
    elif data == "set_done":
        await handle_set_done(query, context)
    elif data == "repeat_workout":
        await start_repeat_workout(query)

    # ── Настройки ──
    elif data == "settings":
        await show_settings(query, context)
    elif data == "settings_time":
        await show_time_picker(query, context)
    elif data == "start_manual":
        await start_manual_workout(query, context)
    elif data.startswith("set_hour_"):
        hour = int(data.split("_")[2])
        context.user_data["pending_hour"] = hour
        await show_minute_picker(query, context, hour)
    elif data.startswith("set_min_"):
        minute = int(data.split("_")[2])
        hour = context.user_data.get("pending_hour", get_notify_hour())
        set_notify_time(hour, minute)
        reschedule(context.application)
        await query.edit_message_text(
            f"✅ *Время уведомления обновлено!*\n\n"
            f"⏰ Теперь бот будет писать в *{hour:02d}:{minute:02d}*\n\n"
            f"Изменение вступило в силу немедленно.",
            parse_mode="Markdown",
        )


# ══════════════════════════════════════════════════════════════
#  ТРЕНИРОВКА — ПОДХОДЫ
# ══════════════════════════════════════════════════════════════
async def start_next_set(query):
    reps_list = session.get("reps_list", [])
    current = session.get("current_set", 0)
    total_sets = len(reps_list)
    reps = reps_list[current]
    text = (
        f"🏋️ *Подход {current + 1} из {total_sets}*\n\n"
        f"Сделай *{reps} отжиманий*!\n\n"
        f"Как будешь готов — жми кнопку 👇"
    )
    keyboard = [[InlineKeyboardButton("✅ Сделано!", callback_data="set_done")]]
    await query.message.reply_text(text, parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(keyboard))


async def handle_set_done(query, context):
    session["completed_sets"] = session.get("completed_sets", 0) + 1
    session["current_set"] = session.get("current_set", 0) + 1

    reps_list = session.get("reps_list", [])
    current = session["current_set"]
    total_sets = len(reps_list)

    if current >= total_sets:
        await query.message.reply_text("✅ Последний подход засчитан! Записываю результат...")

        program_day = session.get("program_day", get_program_day())
        is_repeat = session.get("is_repeat", False)

        if is_repeat:
            save_extra_workout(sets=total_sets, reps_per_set=reps_list)
        else:
            save_workout(program_day=program_day, sets=total_sets,
                         reps_per_set=reps_list, completed=True)
            increment_program_day()

        total = get_total_reps(reps_list)
        display_day = ((program_day - 1) % 180) + 1
        motivation = get_motivation()
        today_total = get_today_reps()
        repeat_note = f"\n➕ _Повторная тренировка! Итого за день: {today_total} отжиманий_" if is_repeat else ""

        final_text = (
            f"{motivation}\n\n"
            f"📊 *Результат дня {display_day}:*\n"
            f"   Подходов выполнено: {total_sets}\n"
            f"   Отжиманий в этой серии: {total}"
            f"{repeat_note}\n\n"
            f"Увидимся завтра утром! 🌙"
        )
        keyboard = [[InlineKeyboardButton("🔁 Повторить тренировку", callback_data="repeat_workout")]]
        await query.message.reply_text(final_text, parse_mode="Markdown",
                                       reply_markup=InlineKeyboardMarkup(keyboard))
        session.clear()
    else:
        rest_msg = await query.message.reply_text(
            "💤 Отлично, теперь отдохнём!\n\n⏱ *60 секунд...*",
            parse_mode="Markdown",
        )
        for seconds_left in range(50, 0, -10):
            await asyncio.sleep(10)
            try:
                await rest_msg.edit_text(
                    f"💤 Отдыхаем...\n\n⏱ *{seconds_left} секунд...*",
                    parse_mode="Markdown",
                )
            except Exception:
                pass
        await asyncio.sleep(10)

        reps_next = reps_list[current]
        text = (
            f"🏋️ *Подход {current + 1} из {total_sets}*\n\n"
            f"Сделай *{reps_next} отжиманий*!\n\n"
            f"Как будешь готов — жми кнопку 👇"
        )
        keyboard = [[InlineKeyboardButton("✅ Сделано!", callback_data="set_done")]]
        await query.message.reply_text(text, parse_mode="Markdown",
                                       reply_markup=InlineKeyboardMarkup(keyboard))


async def start_repeat_workout(query):
    program_day = get_program_day() - 1
    if program_day < 1:
        program_day = 1
    sets, reps_list = get_day_plan(program_day)
    total = get_total_reps(reps_list)
    today_done = get_today_reps()

    session["program_day"] = program_day
    session["reps_list"] = reps_list
    session["current_set"] = 0
    session["completed_sets"] = 0
    session["is_repeat"] = True

    sets_description = "\n".join(
        [f"   Подход {i+1}: *{r}* отжиманий" for i, r in enumerate(reps_list)]
    )
    text = (
        f"🔁 *Повторная тренировка!*\n\n"
        f"Уже сделано сегодня: {today_done} отжиманий\n\n"
        f"📋 *Повторяем план дня:*\n"
        f"{sets_description}\n"
        f"━━━━━━━━━━━━━━━\n"
        f"💯 Ещё *{total} отжиманий*\n\n"
        f"Готов? Поехали! 💪"
    )
    keyboard = [[InlineKeyboardButton("💪 Начинаем!", callback_data="start_workout")]]
    await query.message.reply_text(text, parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(keyboard))


# ══════════════════════════════════════════════════════════════
#  НАСТРОЙКИ — меню
# ══════════════════════════════════════════════════════════════
async def show_settings(query, context):
    h = get_notify_hour()
    m = get_notify_min()
    program_day = get_program_day()
    display_day = ((program_day - 1) % 180) + 1
    today_status = "✅ выполнена" if is_today_completed() else "⏳ не выполнена"

    text = (
        f"⚙️ *Настройки бота*\n\n"
        f"⏰ Время уведомления: *{h:02d}:{m:02d}*\n"
        f"🕐 Часовой пояс: `{TIMEZONE}`\n\n"
        f"📅 Текущий день программы: *{display_day}* из 180\n"
        f"💪 Тренировка сегодня: {today_status}"
    )
    keyboard = [
        [InlineKeyboardButton("⏰ Изменить время уведомления", callback_data="settings_time")],
        [InlineKeyboardButton("▶️ Запустить тренировку сейчас", callback_data="start_manual")],
    ]
    await query.edit_message_text(text, parse_mode="Markdown",
                                  reply_markup=InlineKeyboardMarkup(keyboard))


async def show_time_picker(query, context, selected_hour: int = None):
    if selected_hour is None:
        selected_hour = get_notify_hour()

    text = "⏰ *Выбери час отправки утреннего сообщения:*"
    # 4 ряда по 6 кнопок = 24 часа
    rows = []
    for row_start in range(0, 24, 6):
        row = []
        for h in range(row_start, row_start + 6):
            mark = "●" if h == selected_hour else ""
            row.append(InlineKeyboardButton(f"{mark}{h:02d}", callback_data=f"set_hour_{h}"))
        rows.append(row)

    await query.edit_message_text(text, parse_mode="Markdown",
                                  reply_markup=InlineKeyboardMarkup(rows))


async def show_minute_picker(query, context, hour: int):
    text = f"⏰ *Час выбран: {hour:02d}*\n\nТеперь выбери минуты:"
    cur_min = get_notify_min()
    minutes = [0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55]
    rows = []
    for row_start in range(0, len(minutes), 6):
        row = []
        for m in minutes[row_start:row_start + 6]:
            mark = "●" if m == cur_min else ""
            row.append(InlineKeyboardButton(f"{mark}{m:02d}", callback_data=f"set_min_{m}"))
        rows.append(row)

    await query.edit_message_text(text, parse_mode="Markdown",
                                  reply_markup=InlineKeyboardMarkup(rows))


async def start_manual_workout(query, context):
    """Ручной запуск тренировки из меню настроек."""
    if is_today_completed():
        # Предлагаем повтор
        program_day = get_program_day() - 1
        if program_day < 1:
            program_day = 1
        sets, reps_list = get_day_plan(program_day)
        total = get_total_reps(reps_list)
        today_done = get_today_reps()

        session["program_day"] = program_day
        session["reps_list"] = reps_list
        session["current_set"] = 0
        session["completed_sets"] = 0
        session["is_repeat"] = True

        sets_description = "\n".join(
            [f"   Подход {i+1}: *{r}* отжиманий" for i, r in enumerate(reps_list)]
        )
        text = (
            f"✅ Тренировка сегодня уже выполнена!\n\n"
            f"Уже сделано: *{today_done}* отжиманий\n\n"
            f"Хочешь повторить?\n"
            f"{sets_description}\n"
            f"━━━━━━━━━━━━━━━\n"
            f"💯 Ещё *{total} отжиманий*"
        )
        keyboard = [[InlineKeyboardButton("🔁 Да, повторить!", callback_data="start_workout")]]
    else:
        # Обычный запуск текущего дня
        program_day = get_program_day()
        sets, reps_list = get_day_plan(program_day)
        total = get_total_reps(reps_list)
        display_day = ((program_day - 1) % 180) + 1
        note = get_day_note(program_day)
        note_block = f"\n\n📌 _{note}_" if note else ""

        session["program_day"] = program_day
        session["reps_list"] = reps_list
        session["current_set"] = 0
        session["completed_sets"] = 0
        session.pop("is_repeat", None)

        sets_description = "\n".join(
            [f"   Подход {i+1}: *{r}* отжиманий" for i, r in enumerate(reps_list)]
        )
        text = (
            f"▶️ *Запускаем тренировку дня {display_day}!*\n\n"
            f"📋 *План:*\n"
            f"{sets_description}\n"
            f"━━━━━━━━━━━━━━━\n"
            f"💯 Итого: *{total} отжиманий*"
            f"{note_block}\n\n"
            f"Готов? Поехали! 💪"
        )
        keyboard = [[InlineKeyboardButton("💪 Начинаем!", callback_data="start_workout")]]

    await query.edit_message_text(text, parse_mode="Markdown",
                                  reply_markup=InlineKeyboardMarkup(keyboard))


# ══════════════════════════════════════════════════════════════
#  КОМАНДЫ
# ══════════════════════════════════════════════════════════════
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    h = get_notify_hour()
    m = get_notify_min()
    keyboard = [[InlineKeyboardButton("⚙️ Настройки бота", callback_data="settings")]]
    text = (
        "👋 Привет, Александр!\n\n"
        "Я твой персональный тренер по отжиманиям 💪\n\n"
        "Программа: *180 дней* от 0 до 100 отжиманий!\n"
        f"Утреннее сообщение каждый день в *{h:02d}:{m:02d}* ⏰\n\n"
        "📌 *Команды:*\n"
        "/today — план на сегодня\n"
        "/train — запустить тренировку вручную\n"
        "/repeat — повторить тренировку дня\n"
        "/stats — статистика за 7 дней\n"
        "/progress — общий прогресс\n"
        "/settings — настройки\n"
        "/help — справка"
    )
    await update.message.reply_text(text, parse_mode="Markdown",
                                    reply_markup=InlineKeyboardMarkup(keyboard))


async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    h = get_notify_hour()
    m = get_notify_min()
    program_day = get_program_day()
    display_day = ((program_day - 1) % 180) + 1
    today_status = "✅ выполнена" if is_today_completed() else "⏳ не выполнена"

    text = (
        f"⚙️ *Настройки бота*\n\n"
        f"⏰ Время уведомления: *{h:02d}:{m:02d}*\n"
        f"🕐 Часовой пояс: `{TIMEZONE}`\n\n"
        f"📅 Текущий день программы: *{display_day}* из 180\n"
        f"💪 Тренировка сегодня: {today_status}"
    )
    keyboard = [
        [InlineKeyboardButton("⏰ Изменить время уведомления", callback_data="settings_time")],
        [InlineKeyboardButton("▶️ Запустить тренировку сейчас", callback_data="start_manual")],
    ]
    await update.message.reply_text(text, parse_mode="Markdown",
                                    reply_markup=InlineKeyboardMarkup(keyboard))


async def cmd_train(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ручной запуск тренировки текущего дня."""
    if is_today_completed():
        today_done = get_today_reps()
        program_day = get_program_day() - 1
        if program_day < 1:
            program_day = 1
        sets, reps_list = get_day_plan(program_day)
        total = get_total_reps(reps_list)

        session["program_day"] = program_day
        session["reps_list"] = reps_list
        session["current_set"] = 0
        session["completed_sets"] = 0
        session["is_repeat"] = True

        sets_description = "\n".join(
            [f"   Подход {i+1}: *{r}* отжиманий" for i, r in enumerate(reps_list)]
        )
        text = (
            f"✅ Тренировка сегодня уже выполнена!\n\n"
            f"Сделано: *{today_done}* отжиманий\n\n"
            f"Повторяем?\n{sets_description}\n"
            f"━━━━━━━━━━━━━━━\n💯 Ещё *{total} отжиманий*"
        )
        keyboard = [[InlineKeyboardButton("🔁 Повторить!", callback_data="start_workout")]]
    else:
        program_day = get_program_day()
        sets, reps_list = get_day_plan(program_day)
        total = get_total_reps(reps_list)
        display_day = ((program_day - 1) % 180) + 1
        note = get_day_note(program_day)
        note_block = f"\n\n📌 _{note}_" if note else ""

        session["program_day"] = program_day
        session["reps_list"] = reps_list
        session["current_set"] = 0
        session["completed_sets"] = 0
        session.pop("is_repeat", None)

        sets_description = "\n".join(
            [f"   Подход {i+1}: *{r}* отжиманий" for i, r in enumerate(reps_list)]
        )
        text = (
            f"▶️ *Тренировка дня {display_day}*\n\n"
            f"📋 *План:*\n{sets_description}\n"
            f"━━━━━━━━━━━━━━━\n"
            f"💯 Итого: *{total} отжиманий*"
            f"{note_block}\n\n"
            f"Готов? Поехали! 💪"
        )
        keyboard = [[InlineKeyboardButton("💪 Начинаем!", callback_data="start_workout")]]

    await update.message.reply_text(text, parse_mode="Markdown",
                                    reply_markup=InlineKeyboardMarkup(keyboard))


async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE):
    program_day = get_program_day()
    sets, reps_list = get_day_plan(program_day)
    total = get_total_reps(reps_list)
    note = get_day_note(program_day)
    display_day = ((program_day - 1) % 180) + 1
    progress_bar = _make_progress_bar(display_day, 180)
    h = get_notify_hour()
    m = get_notify_min()

    sets_description = "\n".join(
        [f"   Подход {i+1}: *{r}* отжиманий" for i, r in enumerate(reps_list)]
    )
    note_block = f"\n\n📌 _{note}_" if note else ""
    today_status = "✅ уже выполнена!" if is_today_completed() else f"⏳ ждёт тебя в {h:02d}:{m:02d}"

    text = (
        f"📅 *День {display_day} из 180*\n"
        f"{progress_bar}\n\n"
        f"📋 *План на сегодня:*\n{sets_description}\n"
        f"━━━━━━━━━━━━━━━\n"
        f"💯 Итого: *{total} отжиманий*"
        f"{note_block}\n\n"
        f"Статус: {today_status}"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = get_stats_last_7_days()
    total_days, total_reps_all = get_total_stats()

    if not rows:
        await update.message.reply_text("📊 Пока нет данных. Начни первую тренировку!")
        return

    lines = []
    for row in rows:
        d, reps, completed = row
        status = "✅" if completed else "❌"
        lines.append(f"{status} {d}: {reps} отжиманий")

    text = (
        f"📊 *Статистика за 7 дней:*\n\n"
        + "\n".join(lines)
        + f"\n\n━━━━━━━━━━━━━━━\n"
        f"🏆 Тренировок выполнено: {total_days}\n"
        f"💪 Всего отжиманий: {total_reps_all}"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def cmd_progress(update: Update, context: ContextTypes.DEFAULT_TYPE):
    program_day = get_program_day()
    display_day = ((program_day - 1) % 180) + 1
    total_days, total_reps_all = get_total_stats()
    progress_bar = _make_progress_bar(display_day, 180)
    pct = round(display_day / 180 * 100)

    milestones = {28: "конец 1 месяца", 56: "конец 2 месяца",
                  84: "конец 3 месяца", 112: "конец 4 месяца",
                  140: "конец 5 месяца", 161: "3 подхода",
                  176: "2 подхода", 180: "ФИНАЛ 100 отжиманий!"}
    next_ms = next(((d, n) for d, n in milestones.items() if d >= display_day), None)
    ms_text = f"\n🎯 До следующей цели ({next_ms[1]}): *{next_ms[0] - display_day} дней*" if next_ms else ""

    text = (
        f"📈 *Твой прогресс:*\n\n"
        f"День программы: *{display_day} из 180* ({pct}%)\n"
        f"{progress_bar}\n"
        f"{ms_text}\n\n"
        f"━━━━━━━━━━━━━━━\n"
        f"✅ Тренировок завершено: {total_days}\n"
        f"💪 Суммарно отжиманий: {total_reps_all}"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def cmd_repeat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_today_completed():
        await update.message.reply_text(
            "ℹ️ Сегодняшняя тренировка ещё не выполнена.\n\n"
            "Используй /train чтобы запустить её."
        )
        return

    program_day = get_program_day() - 1
    if program_day < 1:
        program_day = 1
    sets, reps_list = get_day_plan(program_day)
    total = get_total_reps(reps_list)
    today_done = get_today_reps()

    session["program_day"] = program_day
    session["reps_list"] = reps_list
    session["current_set"] = 0
    session["completed_sets"] = 0
    session["is_repeat"] = True

    sets_description = "\n".join(
        [f"   Подход {i+1}: *{r}* отжиманий" for i, r in enumerate(reps_list)]
    )
    text = (
        f"🔁 *Повторная тренировка!*\n\n"
        f"Уже сделано сегодня: *{today_done}* отжиманий\n\n"
        f"📋 *Повторяем план дня:*\n"
        f"{sets_description}\n"
        f"━━━━━━━━━━━━━━━\n"
        f"💯 Ещё *{total} отжиманий*\n\n"
        f"Готов? Поехали! 💪"
    )
    keyboard = [[InlineKeyboardButton("💪 Начинаем!", callback_data="start_workout")]]
    await update.message.reply_text(text, parse_mode="Markdown",
                                    reply_markup=InlineKeyboardMarkup(keyboard))


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    h = get_notify_hour()
    m = get_notify_min()
    text = (
        "📌 *Команды бота:*\n\n"
        "/start — приветствие\n"
        "/today — план на сегодня\n"
        "/train — 🆕 запустить тренировку вручную\n"
        "/repeat — повторить тренировку дня\n"
        "/stats — статистика за 7 дней\n"
        "/progress — общий прогресс по программе\n"
        "/settings — 🆕 настройки бота\n"
        "/help — эта справка\n\n"
        f"Бот пишет тебе каждое утро в *{h:02d}:{m:02d}* ⏰\n\n"
        "Программа: 180 дней, от 1 до 100 отжиманий 💪"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


# ══════════════════════════════════════════════════════════════
#  ЗАПУСК
# ══════════════════════════════════════════════════════════════
def main():
    global scheduler

    init_db()

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start",    cmd_start))
    app.add_handler(CommandHandler("today",    cmd_today))
    app.add_handler(CommandHandler("train",    cmd_train))
    app.add_handler(CommandHandler("repeat",   cmd_repeat))
    app.add_handler(CommandHandler("stats",    cmd_stats))
    app.add_handler(CommandHandler("progress", cmd_progress))
    app.add_handler(CommandHandler("settings", cmd_settings))
    app.add_handler(CommandHandler("help",     cmd_help))
    app.add_handler(CallbackQueryHandler(button_handler))

    tz = pytz.timezone(TIMEZONE)
    scheduler = AsyncIOScheduler(timezone=tz)
    scheduler.add_job(
        send_morning_message,
        trigger="cron",
        hour=get_notify_hour(),
        minute=get_notify_min(),
        args=[app],
    )
    scheduler.start()

    logger.info(f"Бот запущен. Уведомление в {get_notify_hour():02d}:{get_notify_min():02d} ({TIMEZONE})")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()

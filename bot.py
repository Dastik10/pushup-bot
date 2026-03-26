import os
import asyncio
import logging

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
import pytz

from database import (
    init_db, get_program_day, increment_program_day,
    save_workout, save_extra_workout,
    get_stats_last_7_days, get_total_stats,
    is_today_completed, get_today_reps,
)
from workout_plan import get_day_plan, get_day_note, get_total_reps
from messages import get_morning_greeting, get_motivation

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ─── Настройки ────────────────────────────────────────────────
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID   = int(os.environ.get("CHAT_ID", "0"))
SEND_HOUR = int(os.environ.get("SEND_HOUR", "7"))
SEND_MIN  = int(os.environ.get("SEND_MIN", "0"))
TIMEZONE  = os.environ.get("TIMEZONE", "Europe/Vilnius")
# ──────────────────────────────────────────────────────────────

session: dict = {}


# ══════════════════════════════════════════════════════════════
#  УТРЕННЕЕ СООБЩЕНИЕ
# ══════════════════════════════════════════════════════════════
async def send_morning_message(app: Application):
    program_day = get_program_day()
    sets, reps_list = get_day_plan(program_day)
    total = get_total_reps(reps_list)
    note = get_day_note(program_day)

    greeting = get_morning_greeting()

    # Прогресс: день из 180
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
    reply_markup = InlineKeyboardMarkup(keyboard)

    session["program_day"] = program_day
    session["reps_list"] = reps_list
    session["current_set"] = 0
    session["completed_sets"] = 0

    await app.bot.send_message(
        chat_id=CHAT_ID,
        text=text,
        parse_mode="Markdown",
        reply_markup=reply_markup,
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

    if query.data == "start_workout":
        await start_next_set(query)
    elif query.data == "set_done":
        await handle_set_done(query)
    elif query.data == "repeat_workout":
        await start_repeat_workout(query)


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


async def handle_set_done(query):
    session["completed_sets"] = session.get("completed_sets", 0) + 1
    session["current_set"] = session.get("current_set", 0) + 1

    reps_list = session.get("reps_list", [])
    current = session["current_set"]
    total_sets = len(reps_list)

    if current >= total_sets:
        # Все подходы выполнены
        await query.message.reply_text("✅ Последний подход засчитан! Записываю результат...")

        program_day = session.get("program_day", get_program_day())
        is_repeat = session.get("is_repeat", False)

        if is_repeat:
            save_extra_workout(sets=total_sets, reps_per_set=reps_list)
        else:
            save_workout(
                program_day=program_day,
                sets=total_sets,
                reps_per_set=reps_list,
                completed=True,
            )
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
        await query.message.reply_text(
            final_text, parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        session.clear()
    else:
        # Отдых перед следующим подходом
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
    """Запускает повторную тренировку текущего дня."""
    # День уже сдвинулся, берём предыдущий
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
    await query.message.reply_text(
        text, parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


# ══════════════════════════════════════════════════════════════
#  КОМАНДЫ
# ══════════════════════════════════════════════════════════════
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "👋 Привет, Александр!\n\n"
        "Я твой персональный тренер по отжиманиям 💪\n\n"
        "Программа: *180 дней* от 0 до 100 отжиманий!\n\n"
        "📌 *Команды:*\n"
        "/today — план на сегодня\n"
        "/stats — статистика за 7 дней\n"
        "/progress — общий прогресс\n"
        "/help — справка"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE):
    program_day = get_program_day()
    sets, reps_list = get_day_plan(program_day)
    total = get_total_reps(reps_list)
    note = get_day_note(program_day)
    display_day = ((program_day - 1) % 180) + 1
    progress_bar = _make_progress_bar(display_day, 180)

    sets_description = "\n".join(
        [f"   Подход {i+1}: *{r}* отжиманий" for i, r in enumerate(reps_list)]
    )
    note_block = f"\n\n📌 _{note}_" if note else ""

    text = (
        f"📅 *День {display_day} из 180*\n"
        f"{progress_bar}\n\n"
        f"📋 *План на сегодня:*\n{sets_description}\n"
        f"━━━━━━━━━━━━━━━\n"
        f"💯 Итого: *{total} отжиманий*"
        f"{note_block}\n\n"
        f"Жди утреннего сообщения в {SEND_HOUR:02d}:{SEND_MIN:02d} ⏰"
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

    # Следующий milestone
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
    """Команда /repeat — запускает повторную тренировку текущего дня."""
    if not is_today_completed():
        await update.message.reply_text(
            "ℹ️ Сегодняшняя тренировка ещё не выполнена.\n\n"
            "Дождись утреннего сообщения или напиши /today чтобы увидеть план дня."
        )
        return

    # День уже сдвинулся — берём предыдущий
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
    await update.message.reply_text(
        text, parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "📌 *Команды бота:*\n\n"
        "/start — приветствие\n"
        "/today — план на сегодня\n"
        "/repeat — повторить тренировку дня 🔁\n"
        "/stats — статистика за 7 дней\n"
        "/progress — общий прогресс по программе\n"
        "/help — эта справка\n\n"
        "Бот пишет тебе утром в запланированное время ⏰\n\n"
        "Программа: 180 дней, от 1 до 100 отжиманий 💪"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


# ══════════════════════════════════════════════════════════════
#  ЗАПУСК
# ══════════════════════════════════════════════════════════════
def main():
    init_db()

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("today", cmd_today))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("progress", cmd_progress))
    app.add_handler(CommandHandler("repeat", cmd_repeat))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CallbackQueryHandler(button_handler))

    tz = pytz.timezone(TIMEZONE)
    scheduler = AsyncIOScheduler(timezone=tz)
    scheduler.add_job(
        send_morning_message,
        trigger="cron",
        hour=SEND_HOUR,
        minute=SEND_MIN,
        args=[app],
    )
    scheduler.start()

    logger.info(f"Бот запущен. Утреннее сообщение в {SEND_HOUR:02d}:{SEND_MIN:02d} ({TIMEZONE})")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()

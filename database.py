import sqlite3
import json
from datetime import date

DB_PATH = "pushups.db"

def init_db():
    """Создаёт таблицы при первом запуске."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS workouts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            program_day INTEGER NOT NULL,
            sets INTEGER NOT NULL,
            reps_per_set TEXT NOT NULL,
            total_reps INTEGER NOT NULL,
            completed INTEGER DEFAULT 0
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS user_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)
    conn.commit()
    conn.close()

def get_state(key: str, default=None):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT value FROM user_state WHERE key = ?", (key,))
    row = c.fetchone()
    conn.close()
    if row:
        return row[0]
    return default

def set_state(key: str, value: str):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("INSERT OR REPLACE INTO user_state (key, value) VALUES (?, ?)", (key, value))
    conn.commit()
    conn.close()

def get_program_day() -> int:
    """Возвращает текущий день программы (начиная с 1)."""
    val = get_state("program_day", "1")
    return int(val)

def increment_program_day():
    day = get_program_day()
    set_state("program_day", str(day + 1))

def save_workout(program_day: int, sets: int, reps_per_set: list, completed: bool):
    today = str(date.today())
    total = sum(reps_per_set)
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    # Удалить запись за сегодня если есть (перезапись)
    c.execute("DELETE FROM workouts WHERE date = ?", (today,))
    c.execute("""
        INSERT INTO workouts (date, program_day, sets, reps_per_set, total_reps, completed)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (today, program_day, sets, json.dumps(reps_per_set), total, 1 if completed else 0))
    conn.commit()
    conn.close()

def get_stats_last_7_days():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        SELECT date, total_reps, completed FROM workouts
        ORDER BY date DESC LIMIT 7
    """)
    rows = c.fetchall()
    conn.close()
    return rows

def is_today_completed() -> bool:
    """Проверяет, выполнена ли тренировка сегодня."""
    today = str(date.today())
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT completed FROM workouts WHERE date = ? AND completed = 1", (today,))
    row = c.fetchone()
    conn.close()
    return row is not None

def get_today_reps() -> int:
    """Возвращает количество отжиманий за сегодня (0 если не было)."""
    today = str(date.today())
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT total_reps FROM workouts WHERE date = ?", (today,))
    row = c.fetchone()
    conn.close()
    return row[0] if row else 0

def save_extra_workout(sets: int, reps_per_set: list):
    """Сохраняет повторную тренировку за сегодня — суммирует к уже выполненным."""
    today = str(date.today())
    extra_total = sum(reps_per_set)
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    # Обновляем существующую запись — прибавляем повторения
    c.execute("""
        UPDATE workouts SET total_reps = total_reps + ?
        WHERE date = ?
    """, (extra_total, today))
    # Если записи не было — создаём новую
    if conn.execute("SELECT changes()").fetchone()[0] == 0:
        program_day = get_program_day() - 1
        c.execute("""
            INSERT INTO workouts (date, program_day, sets, reps_per_set, total_reps, completed)
            VALUES (?, ?, ?, ?, ?, 1)
        """, (today, program_day, sets, json.dumps(reps_per_set), extra_total))
    conn.commit()
    conn.close()

def get_total_stats():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT COUNT(*), SUM(total_reps) FROM workouts WHERE completed = 1")
    row = c.fetchone()
    conn.close()
    return row[0] or 0, row[1] or 0

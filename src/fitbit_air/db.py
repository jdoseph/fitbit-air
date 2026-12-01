"""SQLite schema, connection helper and repository queries/upserts."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

from fitbit_air.migrations.slice_04_google_health import apply_slice_04_migration
from fitbit_air.models import SleepRecord, UserProfile, WorkoutRecord

DateLike = date | str

DDL = """
CREATE TABLE IF NOT EXISTS user_profile (
    id                     INTEGER PRIMARY KEY CHECK (id = 1),
    name                   TEXT    NOT NULL DEFAULT 'Joseph Do',
    max_hr_bpm             INTEGER NOT NULL DEFAULT 190  CHECK (max_hr_bpm > 0),
    default_rhr_bpm        REAL    NOT NULL DEFAULT 55.0 CHECK (default_rhr_bpm > 0 AND default_rhr_bpm < max_hr_bpm),
    default_sleep_need_min INTEGER NOT NULL DEFAULT 480  CHECK (default_sleep_need_min > 0)
);

CREATE TABLE IF NOT EXISTS daily_sleep (
    date             TEXT    PRIMARY KEY CHECK (length(date) = 10),
    time_in_bed_min  INTEGER NOT NULL CHECK (time_in_bed_min >= 0),
    time_asleep_min  INTEGER NOT NULL CHECK (time_asleep_min >= 0),
    sleep_need_min   INTEGER NULL     CHECK (sleep_need_min IS NULL OR sleep_need_min > 0)
);

CREATE TABLE IF NOT EXISTS daily_rhr (
    date     TEXT PRIMARY KEY CHECK (length(date) = 10),
    rhr_bpm  REAL NOT NULL CHECK (rhr_bpm > 0)
);

CREATE TABLE IF NOT EXISTS daily_hrv (
    date      TEXT PRIMARY KEY CHECK (length(date) = 10),
    rmssd_ms  REAL NOT NULL CHECK (rmssd_ms > 0)
);

CREATE TABLE IF NOT EXISTS workouts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    date          TEXT    NOT NULL CHECK (length(date) = 10),
    start_time    TEXT    NOT NULL,
    duration_min  REAL    NOT NULL CHECK (duration_min >= 0),
    avg_hr_bpm    REAL    NOT NULL CHECK (avg_hr_bpm > 0),
    max_hr_bpm    REAL    NOT NULL CHECK (max_hr_bpm > 0),
    sport         TEXT    NULL
);

CREATE INDEX IF NOT EXISTS idx_workouts_date ON workouts (date);

INSERT OR IGNORE INTO user_profile (id) VALUES (1);
"""

DATA_TABLES = ("daily_sleep", "daily_rhr", "daily_hrv", "workouts")
RECOVERY_BASELINE_DAYS = 30


def _iso(d: DateLike) -> str:
    return d.isoformat() if isinstance(d, date) else str(d)


def recovery_baseline_bounds(target: date) -> tuple[date, date]:
    """Inclusive bounds ``[D - 30d, D - 1d]`` of the recovery baseline window."""
    return target - timedelta(days=RECOVERY_BASELINE_DAYS), target - timedelta(days=1)


# --- Connection & schema -----------------------------------------------------------


def init_db(conn: sqlite3.Connection) -> None:
    """Idempotently create the schema and the default single-row user profile."""
    conn.executescript(DDL)
    apply_slice_04_migration(conn)
    conn.commit()


def get_connection(db_path: Path | str) -> sqlite3.Connection:
    """Open (creating parent dirs if needed) and initialize a SQLite database."""
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    init_db(conn)
    return conn


# --- User profile --------------------------------------------------------------------


def get_user_profile(conn: sqlite3.Connection) -> UserProfile:
    row = conn.execute(
        "SELECT id, name, max_hr_bpm, default_rhr_bpm, default_sleep_need_min "
        "FROM user_profile WHERE id = 1"
    ).fetchone()
    return UserProfile(
        id=row["id"],
        name=row["name"],
        max_hr_bpm=row["max_hr_bpm"],
        default_rhr_bpm=row["default_rhr_bpm"],
        default_sleep_need_min=row["default_sleep_need_min"],
    )


def upsert_user_profile(
    conn: sqlite3.Connection,
    *,
    name: str = "Joseph Do",
    max_hr_bpm: int = 190,
    default_rhr_bpm: float = 55.0,
    default_sleep_need_min: int = 480,
    commit: bool = True,
) -> None:
    conn.execute(
        """
        INSERT INTO user_profile (id, name, max_hr_bpm, default_rhr_bpm, default_sleep_need_min)
        VALUES (1, ?, ?, ?, ?)
        ON CONFLICT (id) DO UPDATE SET
            name = excluded.name,
            max_hr_bpm = excluded.max_hr_bpm,
            default_rhr_bpm = excluded.default_rhr_bpm,
            default_sleep_need_min = excluded.default_sleep_need_min
        """,
        (name, max_hr_bpm, default_rhr_bpm, default_sleep_need_min),
    )
    if commit:
        conn.commit()


# --- Upserts / inserts ---------------------------------------------------------------


def upsert_sleep(
    conn: sqlite3.Connection,
    day: DateLike,
    time_in_bed_min: int,
    time_asleep_min: int,
    sleep_need_min: int | None = None,
    *,
    commit: bool = True,
) -> None:
    conn.execute(
        """
        INSERT INTO daily_sleep (date, time_in_bed_min, time_asleep_min, sleep_need_min)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (date) DO UPDATE SET
            time_in_bed_min = excluded.time_in_bed_min,
            time_asleep_min = excluded.time_asleep_min,
            sleep_need_min = excluded.sleep_need_min
        """,
        (_iso(day), time_in_bed_min, time_asleep_min, sleep_need_min),
    )
    if commit:
        conn.commit()


def upsert_rhr(
    conn: sqlite3.Connection, day: DateLike, rhr_bpm: float, *, commit: bool = True
) -> None:
    conn.execute(
        "INSERT INTO daily_rhr (date, rhr_bpm) VALUES (?, ?) "
        "ON CONFLICT (date) DO UPDATE SET rhr_bpm = excluded.rhr_bpm",
        (_iso(day), rhr_bpm),
    )
    if commit:
        conn.commit()


def upsert_hrv(
    conn: sqlite3.Connection, day: DateLike, rmssd_ms: float, *, commit: bool = True
) -> None:
    conn.execute(
        "INSERT INTO daily_hrv (date, rmssd_ms) VALUES (?, ?) "
        "ON CONFLICT (date) DO UPDATE SET rmssd_ms = excluded.rmssd_ms",
        (_iso(day), rmssd_ms),
    )
    if commit:
        conn.commit()


def insert_workout(
    conn: sqlite3.Connection,
    day: DateLike,
    start_time: str,
    duration_min: float,
    avg_hr_bpm: float,
    max_hr_bpm: float,
    sport: str | None = None,
    *,
    commit: bool = True,
) -> int:
    cur = conn.execute(
        "INSERT INTO workouts (date, start_time, duration_min, avg_hr_bpm, max_hr_bpm, sport) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (_iso(day), start_time, duration_min, avg_hr_bpm, max_hr_bpm, sport),
    )
    if commit:
        conn.commit()
    return int(cur.lastrowid or 0)


# --- Point reads -----------------------------------------------------------------------


def get_sleep(conn: sqlite3.Connection, day: DateLike) -> SleepRecord | None:
    row = conn.execute(
        "SELECT date, time_in_bed_min, time_asleep_min, sleep_need_min "
        "FROM daily_sleep WHERE date = ?",
        (_iso(day),),
    ).fetchone()
    if row is None:
        return None
    return SleepRecord(
        date=row["date"],
        time_in_bed_min=row["time_in_bed_min"],
        time_asleep_min=row["time_asleep_min"],
        sleep_need_min=row["sleep_need_min"],
    )


def get_rhr(conn: sqlite3.Connection, day: DateLike) -> float | None:
    row = conn.execute("SELECT rhr_bpm FROM daily_rhr WHERE date = ?", (_iso(day),)).fetchone()
    return None if row is None else float(row["rhr_bpm"])


def get_hrv(conn: sqlite3.Connection, day: DateLike) -> float | None:
    row = conn.execute("SELECT rmssd_ms FROM daily_hrv WHERE date = ?", (_iso(day),)).fetchone()
    return None if row is None else float(row["rmssd_ms"])


def _workout(row: sqlite3.Row) -> WorkoutRecord:
    return WorkoutRecord(
        id=row["id"],
        date=row["date"],
        start_time=row["start_time"],
        duration_min=float(row["duration_min"]),
        avg_hr_bpm=float(row["avg_hr_bpm"]),
        max_hr_bpm=float(row["max_hr_bpm"]),
        sport=row["sport"],
        external_id=row["external_id"],
        trimp=None if row["trimp"] is None else float(row["trimp"]),
        strain=None if row["strain"] is None else float(row["strain"]),
    )


_WORKOUT_COLS = (
    "id, date, start_time, duration_min, avg_hr_bpm, max_hr_bpm, sport, external_id, trimp, strain"
)


def get_workouts(conn: sqlite3.Connection, day: DateLike) -> list[WorkoutRecord]:
    rows = conn.execute(
        f"SELECT {_WORKOUT_COLS} FROM workouts WHERE date = ? ORDER BY start_time, id",
        (_iso(day),),
    ).fetchall()
    return [_workout(r) for r in rows]


# --- Window reads (inclusive bounds, ordered oldest -> newest) --------------------------


def get_rhr_window(
    conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike
) -> list[float]:
    rows = conn.execute(
        "SELECT rhr_bpm FROM daily_rhr WHERE date BETWEEN ? AND ? ORDER BY date",
        (_iso(start_date), _iso(end_date)),
    ).fetchall()
    return [float(r["rhr_bpm"]) for r in rows]


def get_hrv_window(
    conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike
) -> list[float]:
    rows = conn.execute(
        "SELECT rmssd_ms FROM daily_hrv WHERE date BETWEEN ? AND ? ORDER BY date",
        (_iso(start_date), _iso(end_date)),
    ).fetchall()
    return [float(r["rmssd_ms"]) for r in rows]


def get_workouts_window(
    conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike
) -> list[WorkoutRecord]:
    rows = conn.execute(
        f"SELECT {_WORKOUT_COLS} FROM workouts WHERE date BETWEEN ? AND ? "
        "ORDER BY date, start_time, id",
        (_iso(start_date), _iso(end_date)),
    ).fetchall()
    return [_workout(r) for r in rows]


def get_rhr_by_date_window(
    conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike
) -> dict[str, float]:
    """Map of ``date -> rhr_bpm`` for the inclusive window."""
    rows = conn.execute(
        "SELECT date, rhr_bpm FROM daily_rhr WHERE date BETWEEN ? AND ?",
        (_iso(start_date), _iso(end_date)),
    ).fetchall()
    return {r["date"]: float(r["rhr_bpm"]) for r in rows}


def get_earliest_data_date(conn: sqlite3.Connection) -> date | None:
    """Earliest ``date`` across all daily data tables, or ``None`` if all are empty."""
    union = " UNION ALL ".join(f"SELECT MIN(date) AS d FROM {t}" for t in DATA_TABLES)
    row = conn.execute(f"SELECT MIN(d) AS earliest FROM ({union})").fetchone()
    earliest = row["earliest"]
    return None if earliest is None else date.fromisoformat(earliest)

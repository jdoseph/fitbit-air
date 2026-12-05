"""Deterministic 60-day sample data generator and ``fitbit-air-seed`` CLI."""

from __future__ import annotations

import argparse
import random
from collections.abc import Sequence
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from fitbit_air import config, db, journal_db, sleep_vitals_db
from fitbit_air.models import SeedSummary
from fitbit_air.timeutil import today_chicago

DEFAULT_DB_PATH = config.DEFAULT_DB_PATH
DEFAULT_DAYS = 60
DEFAULT_SEED = 42
DEFAULT_END_DATE = date(2026, 3, 1)

SPORTS = ("running", "cycling", "strength", "walking")
REST_DAY_PROBABILITY = 0.35  # ~4.5 active days / week
DOUBLE_WORKOUT_PROBABILITY = 0.15
NULL_SLEEP_NEED_PROBABILITY = 0.10


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _start_time(day: date, hour: int, minute: int) -> str:
    return f"{day.isoformat()}T{hour:02d}:{minute:02d}:00"


def seed_database(
    db_path: Path | str,
    days: int = DEFAULT_DAYS,
    seed: int = DEFAULT_SEED,
    end_date: date = DEFAULT_END_DATE,
) -> SeedSummary:
    """(Re)populate ``db_path`` with ``days`` days of sample data ending ``end_date``.

    Uses an isolated ``random.Random(seed)``; re-seeding is idempotent.
    """
    if days < 1:
        raise ValueError("days must be >= 1")

    rng = random.Random(seed)
    start_date = end_date - timedelta(days=days - 1)

    # Clear + all inserts run in one transaction: ``with conn`` commits on success
    # and rolls back on any exception, so a failed re-seed leaves the old data intact.
    with closing(db.get_connection(db_path)) as conn, conn:
        for table in db.DATA_TABLES:
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM sqlite_sequence WHERE name = 'workouts'")
        db.upsert_user_profile(
            conn,
            name="Joseph Do",
            max_hr_bpm=190,
            default_rhr_bpm=55.0,
            default_sleep_need_min=480,
            commit=False,
        )

        workout_rows = 0
        seeded_nights: list[tuple[date, int, int]] = []
        for offset in range(days):
            day = start_date + timedelta(days=offset)

            # Sleep
            time_in_bed = rng.randint(420, 540)
            time_asleep = min(time_in_bed, round(time_in_bed * rng.uniform(0.82, 0.96)))
            sleep_need = None if rng.random() < NULL_SLEEP_NEED_PROBABILITY else 480
            db.upsert_sleep(conn, day, time_in_bed, time_asleep, sleep_need, commit=False)
            seeded_nights.append((day, time_in_bed, time_asleep))

            # Resting HR and HRV
            rhr = round(_clamp(rng.gauss(55.0, 2.5), 49.0, 62.0), 1)
            hrv = round(_clamp(rng.gauss(60.0, 8.0), 42.0, 82.0), 1)
            db.upsert_rhr(conn, day, rhr, commit=False)
            db.upsert_hrv(conn, day, hrv, commit=False)

            # Workouts
            if rng.random() < REST_DAY_PROBABILITY:
                n_workouts = 0
            elif rng.random() < DOUBLE_WORKOUT_PROBABILITY:
                n_workouts = 2
            else:
                n_workouts = 1

            for i in range(n_workouts):
                hour = rng.randint(6, 9) if i == 0 else rng.randint(16, 19)
                minute = rng.choice((0, 15, 30, 45))
                sport = rng.choice(SPORTS)
                duration = rng.randint(25, 90)
                avg_hr = rng.randint(110, 172)
                max_hr = rng.randint(avg_hr, 190)
                db.insert_workout(
                    conn,
                    day,
                    _start_time(day, hour, minute),
                    float(duration),
                    float(avg_hr),
                    float(max_hr),
                    sport,
                    commit=False,
                )
                workout_rows += 1

        # Slice 5: stages + nightly vitals from an isolated RNG (Slice 1 rows unchanged).
        sleep_vitals_db.clear_sleep_vitals_tables(conn, commit=False)
        sleep_vitals_db.seed_sleep_vitals(conn, seeded_nights, seed=seed, commit=False)

        # Slice 7: deterministic journal check-ins (no rng draws; same transaction).
        journal_db.seed_journal(conn, start_date=start_date, days=days, commit=False)

    return SeedSummary(
        db_path=Path(db_path),
        start_date=start_date.isoformat(),
        end_date=end_date.isoformat(),
        days=days,
        seed=seed,
        sleep_rows=days,
        rhr_rows=days,
        hrv_rows=days,
        workout_rows=workout_rows,
    )


def _today() -> date:
    """CLI "today" in America/Chicago, the same day ``GET /today`` defaults to."""
    return today_chicago()


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:  # pragma: no cover - argparse formats the message
        raise argparse.ArgumentTypeError(f"invalid date {value!r}; expected YYYY-MM-DD") from exc


def _positive_int(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return n


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fitbit-air-seed",
        description="Seed a Fitbit Air SQLite database with deterministic sample data.",
    )
    # No baked-in default: ``main()`` resolves it after loading the env file.
    parser.add_argument(
        "--db",
        default=None,
        help=(
            "SQLite path (default: $FITBIT_AIR_DB from the environment or the env file, "
            f"else {DEFAULT_DB_PATH} -- the same DB fitbit-air-serve uses)"
        ),
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="env file to load (default: $FITBIT_AIR_ENV_FILE or ~/.config/fitbit-air/env)",
    )
    parser.add_argument("--days", type=_positive_int, default=DEFAULT_DAYS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument(
        "--end-date",
        type=_parse_date,
        default=None,
        help="last seeded day, YYYY-MM-DD (default: today in America/Chicago)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # Same env file as ``fitbit-air-serve`` so a bare ``fitbit-air-seed`` writes to the
    # DB the server reads. Loaded here, never on import.
    config.load_env_file(config.env_file_path(args.env_file))
    db_path = args.db or config.db_path()
    end_date = _today() if args.end_date is None else args.end_date
    summary = seed_database(db_path, days=args.days, seed=args.seed, end_date=end_date)
    print(
        f"Seeded {summary.db_path}: {summary.days} days "
        f"({summary.start_date} .. {summary.end_date}), seed={summary.seed}, "
        f"{summary.workout_rows} workouts."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

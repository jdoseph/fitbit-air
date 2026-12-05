"""Google Health v4 sync engine, payload parsers, and the ``fitbit-air-sync`` CLI.

``run_google_health_sync(...)`` is the callable entry point (Slice 3's scheduler
will call it). It pulls daily vitals, sleep, steps/AZM rollups, exercise and
heart-rate samples for an ``America/Chicago`` date window and idempotently
upserts them into SQLite, computing per-workout Banister TRIMP / Strain with
:mod:`fitbit_air.scoring`.
"""

from __future__ import annotations

import argparse
import datetime as dt_module
import fcntl
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from statistics import fmean
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from fitbit_air import db, jobs, scoring
from fitbit_air import google_health_db as ghdb
from fitbit_air import config
from fitbit_air.google_auth import (
    NOT_CONFIGURED_CLI_HINT,
    REAUTH_INSTRUCTIONS,
    GoogleAuthError,
    GoogleOAuthNotConfiguredError,
    resolve_token_path,
)
from fitbit_air.timeutil import Clock, now_utc
from fitbit_air.google_health_client import (
    DAILY_PAGE_SIZE,
    HEART_RATE_PAGE_SIZE,
    SESSION_PAGE_SIZE,
    GoogleHealthClient,
    GoogleHealthForbiddenError,
    daily_date_filter,
    exercise_filter,
    format_utc,
    heart_rate_filter,
    sleep_filter,
)

LOCAL_TZ = ZoneInfo("America/Chicago")
DEFAULT_DB_PATH = config.DEFAULT_DB_PATH
DEFAULT_INITIAL_LOOKBACK_DAYS = 14
DEFAULT_CATCHUP_OVERLAP_DAYS = 1
SYNC_STATE_ALL = "all"
SYNC_JOB_NAME = "google_health_sync"
SYNC_SCHEDULE_START = dt_module.time(7, 0)
SYNC_SCHEDULE_END = dt_module.time(21, 0)
DEFAULT_CLI_LOCK_WAIT_SECONDS = 10.0
LOCK_POLL_INTERVAL_SECONDS = 0.05

DAILY_VITAL_TYPES: tuple[str, ...] = (
    "daily-resting-heart-rate",
    "daily-heart-rate-variability",
    "daily-respiratory-rate",
    "daily-oxygen-saturation",
    "daily-sleep-temperature-derivations",
)
ROLLUP_TYPES: tuple[str, ...] = ("steps", "active-zone-minutes")
ALL_DATA_TYPES: tuple[str, ...] = (
    *DAILY_VITAL_TYPES,
    "sleep",
    *ROLLUP_TYPES,
    "exercise",
    "heart-rate",
)

SPORT_MAP = {
    "RUNNING": "running",
    "WALKING": "walking",
    "BIKING": "cycling",
    "CYCLING": "cycling",
    "WEIGHTLIFTING": "strength",
    "STRENGTH_TRAINING": "strength",
    "SWIMMING": "swimming",
    "HIKING": "hiking",
}


# --- Result types ---------------------------------------------------------------------------


@dataclass(slots=True)
class DataTypeSyncSummary:
    data_type: str
    status: str = "ok"  # ok | forbidden
    fetched: int = 0
    written: int = 0
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class SleepSession:
    date: str
    external_id: str | None
    start_utc: datetime
    end_utc: datetime
    time_in_bed_min: int
    time_asleep_min: int
    awake_min: int
    light_min: int
    deep_min: int
    rem_min: int
    to_fall_asleep_min: int | None
    after_wake_up_min: int | None
    main_sleep: bool


@dataclass(frozen=True, slots=True)
class ExerciseSession:
    external_id: str
    start_utc: datetime
    end_utc: datetime
    date: str
    start_time: str
    duration_min: float
    summary_avg_hr_bpm: float | None
    sport: str | None


@dataclass(frozen=True, slots=True)
class WorkoutImport:
    external_id: str
    date: str
    start_time: str
    duration_min: float
    avg_hr_bpm: float
    max_hr_bpm: float
    sport: str | None
    trimp: float | None
    strain: float | None


@dataclass(slots=True)
class GoogleHealthSyncResult:
    db_path: str
    start_date: date
    end_date: date
    dry_run: bool
    status: str = "ok"  # ok | partial
    data_types: dict[str, DataTypeSyncSummary] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    workouts: list[WorkoutImport] = field(default_factory=list)
    # Per-data-type inclusive fetch window (start_date/end_date above span all of them).
    windows: dict[str, tuple[date, date]] = field(default_factory=dict)


# --- Value / time helpers ---------------------------------------------------------------------


def _num(value: Any) -> float | None:
    """Parse JSON numbers or protobuf int64-as-string values; ``None`` if absent/invalid."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any, default: int | None = 0) -> int | None:
    n = _num(value)
    return default if n is None else int(round(n))


def _point_id(item: dict[str, Any]) -> str | None:
    return item.get("dataPointName") or item.get("name") or None


def parse_rfc3339(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).astimezone(UTC)


def parse_duration_s(value: Any) -> float | None:
    """Protobuf ``Duration`` JSON (``"2700s"``, ``"12.5s"``) -> seconds."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str) and value.endswith("s"):
        return _num(value[:-1])
    return None


def parse_civil_date(value: Any) -> date | None:
    """``google.type.Date`` (``{year, month, day}``) -> ``date``."""
    if not isinstance(value, dict):
        return None
    try:
        return date(int(value["year"]), int(value["month"]), int(value["day"]))
    except (KeyError, TypeError, ValueError):
        return None


def local_date(dt: datetime) -> str:
    return dt.astimezone(LOCAL_TZ).date().isoformat()


def local_midnight_utc(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=LOCAL_TZ).astimezone(UTC)


def local_window_utc(start: date, end: date) -> tuple[datetime, datetime]:
    """Half-open UTC bounds for inclusive ``America/Chicago`` dates (DST-aware)."""
    return local_midnight_utc(start), local_midnight_utc(end + timedelta(days=1))


def _today_chicago() -> date:
    return datetime.now(LOCAL_TZ).date()


def _utc_now_iso(clock: Clock | None = None) -> str:
    return now_utc(clock).replace(microsecond=0).isoformat()


# --- Payload parsers ---------------------------------------------------------------------------


def _daily_values(points: Sequence[dict[str, Any]], payload_field: str) -> Iterator[tuple[str, dict[str, Any]]]:
    for item in points:
        payload = item.get(payload_field)
        if not isinstance(payload, dict):
            continue
        d = parse_civil_date(payload.get("date"))
        if d is not None:
            yield d.isoformat(), payload


def parse_daily_rhr(points: Sequence[dict[str, Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for day, p in _daily_values(points, "dailyRestingHeartRate"):
        bpm = _num(p.get("beatsPerMinute"))
        if bpm is not None and bpm > 0:
            out[day] = bpm
    return out


def parse_daily_hrv(points: Sequence[dict[str, Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for day, p in _daily_values(points, "dailyHeartRateVariability"):
        rmssd = _num(p.get("averageHeartRateVariabilityMilliseconds"))
        if rmssd is None:
            rmssd = _num(p.get("deepSleepRootMeanSquareOfSuccessiveDifferencesMilliseconds"))
        if rmssd is not None and rmssd > 0:
            out[day] = rmssd
    return out


def parse_daily_respiratory_rate(points: Sequence[dict[str, Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for day, p in _daily_values(points, "dailyRespiratoryRate"):
        brpm = _num(p.get("breathsPerMinute"))
        if brpm is not None and brpm > 0:
            out[day] = brpm
    return out


def parse_daily_spo2(
    points: Sequence[dict[str, Any]],
) -> dict[str, tuple[float, float | None, float | None, float | None]]:
    def pct(v: Any) -> float | None:
        n = _num(v)
        return n if n is not None and 0 < n <= 100 else None

    out: dict[str, tuple[float, float | None, float | None, float | None]] = {}
    for day, p in _daily_values(points, "dailyOxygenSaturation"):
        avg = _num(p.get("averagePercentage"))
        if avg is None or avg <= 0 or avg > 100:
            continue
        sd = _num(p.get("standardDeviationPercentage"))
        out[day] = (
            avg,
            pct(p.get("lowerBoundPercentage")),
            pct(p.get("upperBoundPercentage")),
            sd if sd is not None and sd >= 0 else None,
        )
    return out


def parse_daily_skin_temp(
    points: Sequence[dict[str, Any]],
) -> dict[str, tuple[float, float | None, float | None, float | None]]:
    out: dict[str, tuple[float, float | None, float | None, float | None]] = {}
    for day, p in _daily_values(points, "dailySleepTemperatureDerivations"):
        nightly = _num(p.get("nightlyTemperatureCelsius"))
        if nightly is None:
            continue
        baseline = _num(p.get("baselineTemperatureCelsius"))
        sd = _num(p.get("relativeNightlyStddev30dCelsius"))
        delta = round(nightly - baseline, 4) if baseline is not None else None
        out[day] = (nightly, baseline, delta, sd if sd is not None and sd >= 0 else None)
    return out


def parse_civil_date_time_date(value: Any) -> date | None:
    """Local date of an official ``CivilDateTime`` (``{"date": {...}, "time": {...}}``).

    https://developers.google.com/health/reference/rest/v4/users.dataTypes.dataPoints
    A flat ``Date`` is accepted as a lenient fallback.
    """
    if not isinstance(value, dict):
        return None
    if "date" in value:
        return parse_civil_date(value.get("date"))
    return parse_civil_date(value)


def _rollup_date(item: dict[str, Any]) -> str | None:
    d = parse_civil_date_time_date(item.get("civilStartTime"))
    return None if d is None else d.isoformat()


def parse_steps_rollup(points: Sequence[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in points:
        day = _rollup_date(item)
        steps = item.get("steps")
        if day is None or not isinstance(steps, dict):
            continue
        n = _int(steps.get("countSum", 0)) or 0
        if n >= 0:
            out[day] = n
    return out


def parse_azm_rollup(points: Sequence[dict[str, Any]]) -> dict[str, tuple[int, int, int, int]]:
    """``date -> (total, fat_burn, cardio, peak)``; omitted zero-valued zones default to 0.

    The zone sums are already credit-weighted, so ``total = fat_burn + cardio + peak`` with
    no extra 2x. Per the Google Health API v4 reference
    (https://developers.google.com/health/reference/rpc/google.devicesandservices.health.v4):
    ``ActiveZoneMinutes.active_zone_minutes`` "equals to 1 for low intensity (fat burn) zones
    or 2 for high intensity zones (cardio, peak)", and
    ``ActiveZoneMinutesRollupValue.sum_in_*_heart_zone`` is the "Active zone minutes in" each
    zone, i.e. the sum of those weighted values. Example: fat 24 + cardio 18 + peak 6 = 48
    AZM (9 high-intensity wall-clock minutes already count as 18 + 6); doubling again would
    wrongly give 72.
    """
    out: dict[str, tuple[int, int, int, int]] = {}
    for item in points:
        day = _rollup_date(item)
        azm = item.get("activeZoneMinutes")
        if day is None or not isinstance(azm, dict):
            continue
        fat_burn = max(_int(azm.get("sumInFatBurnHeartZone", 0)) or 0, 0)
        cardio = max(_int(azm.get("sumInCardioHeartZone", 0)) or 0, 0)
        peak = max(_int(azm.get("sumInPeakHeartZone", 0)) or 0, 0)
        out[day] = (fat_burn + cardio + peak, fat_burn, cardio, peak)
    return out


def parse_heart_rate(points: Sequence[dict[str, Any]]) -> list[tuple[str, str, int]]:
    """``[(sample_time_utc_Z, local_date, bpm)]``; skips bpm outside ``(0, 300]``."""
    out: list[tuple[str, str, int]] = []
    for item in points:
        hr = item.get("heartRate")
        if not isinstance(hr, dict):
            continue
        sample_time = hr.get("sampleTime") or {}
        ts = parse_rfc3339(sample_time.get("physicalTime") if isinstance(sample_time, dict) else None)
        bpm = _int(hr.get("beatsPerMinute"), None)
        if ts is None or bpm is None or bpm <= 0 or bpm > 300:
            continue
        out.append((format_utc(ts), local_date(ts), bpm))
    return out


_STAGE_COLUMNS = {"AWAKE": "awake", "LIGHT": "light", "DEEP": "deep", "REM": "rem"}


def _stage_minutes(sleep: dict[str, Any]) -> tuple[dict[str, int], int | None]:
    """Per-stage minutes (AWAKE/LIGHT/DEEP/REM) and total non-AWAKE minutes (or None)."""
    totals = {"awake": 0, "light": 0, "deep": 0, "rem": 0}
    summary = sleep.get("summary") or {}
    stages_summary = summary.get("stagesSummary") if isinstance(summary, dict) else None
    asleep_total: int | None = None
    if isinstance(stages_summary, list) and stages_summary:
        asleep_total = 0
        for s in stages_summary:
            if not isinstance(s, dict):
                continue
            minutes = max(_int(s.get("minutes", 0)) or 0, 0)
            kind = str(s.get("type", "")).upper()
            if kind in _STAGE_COLUMNS:
                totals[_STAGE_COLUMNS[kind]] += minutes
            if kind != "AWAKE":
                asleep_total += minutes
        return totals, asleep_total

    segments = sleep.get("stages")
    if isinstance(segments, list) and segments:
        asleep_total = 0
        for s in segments:
            if not isinstance(s, dict):
                continue
            start, end = parse_rfc3339(s.get("startTime")), parse_rfc3339(s.get("endTime"))
            if start is None or end is None or end <= start:
                continue
            minutes = int(round((end - start).total_seconds() / 60.0))
            kind = str(s.get("type", "")).upper()
            if kind in _STAGE_COLUMNS:
                totals[_STAGE_COLUMNS[kind]] += minutes
            if kind != "AWAKE":
                asleep_total += minutes
    return totals, asleep_total


def parse_sleep_session(item: dict[str, Any]) -> SleepSession | None:
    sleep = item.get("sleep")
    if not isinstance(sleep, dict):
        return None
    interval = sleep.get("interval") or {}
    start = parse_rfc3339(interval.get("startTime"))
    end = parse_rfc3339(interval.get("endTime"))
    if start is None or end is None:
        return None
    summary = sleep.get("summary") if isinstance(sleep.get("summary"), dict) else {}
    metadata = sleep.get("metadata") if isinstance(sleep.get("metadata"), dict) else {}
    stages, stage_asleep = _stage_minutes(sleep)

    asleep = _int(summary.get("minutesAsleep"), None)
    if asleep is None:
        asleep = stage_asleep
    in_bed = _int(summary.get("minutesInSleepPeriod"), None)
    if in_bed is None:
        if asleep is not None and summary.get("minutesAsleep") is not None:
            in_bed = asleep + (_int(summary.get("minutesAwake"), 0) or 0)
        else:
            in_bed = int(round((end - start).total_seconds() / 60.0))
    if asleep is None or in_bed <= 0 or asleep < 0:
        return None

    return SleepSession(
        date=local_date(end),
        external_id=_point_id(item),
        start_utc=start,
        end_utc=end,
        time_in_bed_min=in_bed,
        time_asleep_min=asleep,
        awake_min=stages["awake"],
        light_min=stages["light"],
        deep_min=stages["deep"],
        rem_min=stages["rem"],
        to_fall_asleep_min=_int(summary.get("minutesToFallAsleep"), None),
        after_wake_up_min=_int(summary.get("minutesAfterWakeUp"), None),
        main_sleep=bool(metadata.get("mainSleep", False)),
    )


def select_primary_sleep(points: Sequence[dict[str, Any]]) -> dict[str, SleepSession]:
    """One session per wake-up date: mainSleep first, then longest asleep, then latest end."""
    best: dict[str, SleepSession] = {}
    for item in points:
        session = parse_sleep_session(item)
        if session is None:
            continue
        current = best.get(session.date)
        key = (session.main_sleep, session.time_asleep_min, session.end_utc)
        if current is None or key > (current.main_sleep, current.time_asleep_min, current.end_utc):
            best[session.date] = session
    return best


def map_sport(exercise_type: Any, display_name: Any) -> str | None:
    kind = str(exercise_type or "").upper()
    if kind in SPORT_MAP:
        return SPORT_MAP[kind]
    if kind in ("", "OTHER", "EXERCISE_TYPE_UNSPECIFIED"):
        return str(display_name).strip().lower() if display_name else (kind.lower() or None)
    return kind.lower()


def parse_exercise_session(item: dict[str, Any]) -> ExerciseSession | None:
    ex = item.get("exercise")
    if not isinstance(ex, dict):
        return None
    interval = ex.get("interval") or {}
    start = parse_rfc3339(interval.get("startTime"))
    end = parse_rfc3339(interval.get("endTime"))
    if start is None or end is None or end < start:
        return None
    exercise_type = ex.get("exerciseType")
    external_id = _point_id(item) or f"google-health:exercise:{format_utc(start)}:{exercise_type}"
    active_s = parse_duration_s(ex.get("activeDuration"))
    if active_s is not None and active_s > 0:
        duration = active_s / 60.0
    else:
        duration = (end - start).total_seconds() / 60.0
    summary = ex.get("metricsSummary") if isinstance(ex.get("metricsSummary"), dict) else {}
    avg = _num(summary.get("averageHeartRateBeatsPerMinute"))
    local_start = start.astimezone(LOCAL_TZ)
    return ExerciseSession(
        external_id=external_id,
        start_utc=start,
        end_utc=end,
        date=local_start.date().isoformat(),
        start_time=local_start.strftime("%Y-%m-%dT%H:%M:%S"),
        duration_min=round(duration, 2),
        summary_avg_hr_bpm=avg if avg is not None and avg > 0 else None,
        sport=map_sport(exercise_type, ex.get("displayName")),
    )


def build_workout(
    session: ExerciseSession, hr_bpms: Sequence[int], *, rhr_bpm: float, max_hr_bpm: float
) -> WorkoutImport | None:
    """Derive avg/max HR and per-activity TRIMP/Strain; ``None`` if no positive HR exists."""
    samples = [b for b in hr_bpms if b > 0]
    if session.summary_avg_hr_bpm is not None:
        avg = session.summary_avg_hr_bpm
    elif samples:
        avg = round(fmean(samples), 1)
    else:
        return None
    max_hr = max(float(max(samples)), avg) if samples else avg
    res = scoring.score_strain(
        [scoring.WorkoutLoadInput(duration_min=session.duration_min, avg_hr_bpm=avg)],
        rhr_bpm=rhr_bpm,
        max_hr_bpm=max_hr_bpm,
    )
    ok = res.status == "ok"
    return WorkoutImport(
        external_id=session.external_id,
        date=session.date,
        start_time=session.start_time,
        duration_min=session.duration_min,
        avg_hr_bpm=avg,
        max_hr_bpm=max_hr,
        sport=session.sport,
        trimp=res.total_trimp if ok else None,
        strain=res.value if ok else None,
    )


# --- Sync engine ---------------------------------------------------------------------------------


def _resolve_db_path(db_path: Path | str | None) -> str:
    return str(db_path) if db_path else config.db_path()


def _open_connection(db_path: str, dry_run: bool) -> sqlite3.Connection:
    """Read-write (migrated) connection, or a read-only one for dry runs (never mutates SQLite)."""
    if not dry_run:
        return db.get_connection(db_path)
    if db_path != ":memory:" and Path(db_path).exists():
        conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.init_db(conn)
    return conn


DateWindow = tuple[date, date]


def resolve_type_windows(
    conn: sqlite3.Connection,
    types: Sequence[str],
    start_date: date | None,
    end_date: date | None,
    *,
    clock: Clock | None = None,
) -> dict[str, DateWindow]:
    """Inclusive ``America/Chicago`` fetch window per data type.

    An explicit ``start_date`` applies to every type. Otherwise each type catches up from
    its **own** ``last_synced_date`` (minus the overlap day), which only advances when that
    type synced ``ok``; a type that has never succeeded (e.g. 403 until the scope was
    granted) starts at the 14-day initial lookback. The ``"all"`` row is status-only and is
    never used as a cursor, so a partial 403 cannot skip that type's history.

    ``exercise`` and ``heart-rate`` share the earlier of their two starts: workouts are
    built from HR samples, so backfilling either one must re-fetch both.

    With a ``clock``, "today" is that clock's ``America/Chicago`` date (deterministic
    scheduled runs); otherwise the real current date.
    """
    resolved_end = end_date or (now_utc(clock).astimezone(LOCAL_TZ).date() if clock is not None else _today_chicago())
    if start_date is not None:
        if start_date > resolved_end:
            raise ValueError(
                f"start date {start_date.isoformat()} is after end date {resolved_end.isoformat()}"
            )
        return {t: (start_date, resolved_end) for t in types}

    initial_start = resolved_end - timedelta(days=DEFAULT_INITIAL_LOOKBACK_DAYS - 1)
    starts: dict[str, date] = {}
    for data_type in types:
        state = ghdb.get_sync_state(conn, data_type)
        last = state.get("last_synced_date") if state else None
        if last:
            overlap_start = date.fromisoformat(last) - timedelta(days=DEFAULT_CATCHUP_OVERLAP_DAYS)
            starts[data_type] = min(overlap_start, resolved_end)
        else:
            starts[data_type] = initial_start
    if "exercise" in starts and "heart-rate" in starts:
        coupled = min(starts["exercise"], starts["heart-rate"])
        starts["exercise"] = starts["heart-rate"] = coupled
    return {t: (starts[t], resolved_end) for t in types}


def _resolve_types(data_types: Sequence[str] | None) -> tuple[str, ...]:
    if data_types is None:
        return ALL_DATA_TYPES
    requested = set(data_types)
    unknown = requested - set(ALL_DATA_TYPES)
    if unknown:
        raise ValueError(f"unknown Google Health data types: {', '.join(sorted(unknown))}")
    if not requested:
        raise ValueError("data_types must not be empty")
    return tuple(t for t in ALL_DATA_TYPES if t in requested)


class _Sync:
    def __init__(
        self,
        conn: sqlite3.Connection,
        client: GoogleHealthClient,
        result: GoogleHealthSyncResult,
        windows: dict[str, DateWindow],
    ) -> None:
        self.conn = conn
        self.client = client
        self.result = result
        self.types = tuple(windows)
        self.windows = windows
        self.dry_run = result.dry_run
        self.start, self.end = result.start_date, result.end_date
        self.utc_end = local_window_utc(self.start, self.end)[1]
        self.profile = db.get_user_profile(conn)
        self.rhr_by_date: dict[str, float] = {}
        self.hr_memory: dict[str, int] = {}
        self.failed: str | None = None

    # -- bookkeeping --
    def _summary(self, data_type: str) -> DataTypeSyncSummary:
        return self.result.data_types.setdefault(data_type, DataTypeSyncSummary(data_type))

    def _guard(self, data_type: str, fn: Callable[[DataTypeSyncSummary], None]) -> bool:
        summary = self._summary(data_type)
        try:
            fn(summary)
        except GoogleHealthForbiddenError as exc:
            summary.status, summary.detail = "forbidden", str(exc)
            self.result.warnings.append(f"{data_type}: {exc}")
            return False
        except Exception:
            self.failed = data_type
            raise
        return True

    def _write(self, fn: Callable[[], int]) -> int:
        """Run writes in one transaction (no-op in dry runs); returns rows written."""
        if self.dry_run:
            return 0
        with self.conn:
            return fn()

    # -- steps --
    def _write_each(self, values: dict[str, Any], fn: Callable[[str, Any], None]) -> int:
        def write() -> int:
            for day, value in values.items():
                fn(day, value)
            return len(values)

        return self._write(write)

    def _utc_window(self, data_type: str) -> tuple[datetime, datetime]:
        return local_window_utc(*self.windows[data_type])

    def daily_vitals(self, data_type: str, summary: DataTypeSyncSummary) -> None:
        start, end = self.windows[data_type]
        points = self.client.reconcile(
            data_type, filter=daily_date_filter(data_type, start, end), page_size=DAILY_PAGE_SIZE
        )
        summary.fetched = len(points)
        c = self.conn
        if data_type == "daily-resting-heart-rate":
            rhr = parse_daily_rhr(points)
            self.rhr_by_date.update(rhr)
            summary.written = self._write_each(rhr, lambda d, v: db.upsert_rhr(c, d, v, commit=False))
        elif data_type == "daily-heart-rate-variability":
            hrv = parse_daily_hrv(points)
            summary.written = self._write_each(hrv, lambda d, v: db.upsert_hrv(c, d, v, commit=False))
        elif data_type == "daily-respiratory-rate":
            rr = parse_daily_respiratory_rate(points)
            summary.written = self._write_each(
                rr, lambda d, v: ghdb.upsert_respiratory_rate(c, d, v, commit=False)
            )
        elif data_type == "daily-oxygen-saturation":
            spo2 = parse_daily_spo2(points)
            summary.written = self._write_each(spo2, lambda d, v: ghdb.upsert_spo2(c, d, *v, commit=False))
        elif data_type == "daily-sleep-temperature-derivations":
            temps = parse_daily_skin_temp(points)
            summary.written = self._write_each(
                temps, lambda d, v: ghdb.upsert_skin_temp(c, d, *v, commit=False)
            )

    def sleep(self, summary: DataTypeSyncSummary) -> None:
        points = self.client.reconcile(
            "sleep", filter=sleep_filter(*self._utc_window("sleep")), page_size=SESSION_PAGE_SIZE
        )
        summary.fetched = len(points)
        sessions = select_primary_sleep(points)

        def write() -> int:
            for day, s in sessions.items():
                db.upsert_sleep(self.conn, day, s.time_in_bed_min, s.time_asleep_min, None, commit=False)
                ghdb.upsert_sleep_stages(
                    self.conn,
                    day,
                    external_id=s.external_id,
                    start_time=format_utc(s.start_utc),
                    end_time=format_utc(s.end_utc),
                    awake_min=s.awake_min,
                    light_min=s.light_min,
                    deep_min=s.deep_min,
                    rem_min=s.rem_min,
                    to_fall_asleep_min=s.to_fall_asleep_min,
                    after_wake_up_min=s.after_wake_up_min,
                    commit=False,
                )
            return len(sessions)

        summary.written = self._write(write)

    def steps(self, summary: DataTypeSyncSummary) -> None:
        points = self.client.daily_rollup("steps", *self.windows["steps"])
        summary.fetched = len(points)
        values = parse_steps_rollup(points)
        c = self.conn
        summary.written = self._write_each(values, lambda d, v: ghdb.upsert_daily_steps(c, d, v, commit=False))

    def azm(self, summary: DataTypeSyncSummary) -> None:
        points = self.client.daily_rollup("active-zone-minutes", *self.windows["active-zone-minutes"])
        summary.fetched = len(points)
        values = parse_azm_rollup(points)

        def write() -> int:
            for d, (total, fat_burn, cardio, peak) in values.items():
                ghdb.upsert_daily_azm(
                    self.conn, d, total=total, fat_burn=fat_burn, cardio=cardio, peak=peak, commit=False
                )
            return len(values)

        summary.written = self._write(write)

    def heart_rate(self, summary: DataTypeSyncSummary, hr_end_utc: datetime) -> None:
        chunks: list[tuple[datetime, datetime]] = []
        day, last_day = self.windows["heart-rate"]
        while day <= last_day:
            chunks.append((local_midnight_utc(day), local_midnight_utc(day + timedelta(days=1))))
            day += timedelta(days=1)
        if hr_end_utc > self.utc_end:  # a workout crosses the window's final midnight
            chunks.append((self.utc_end, hr_end_utc))
        for chunk_start, chunk_end in chunks:
            points = self.client.reconcile(
                "heart-rate", filter=heart_rate_filter(chunk_start, chunk_end), page_size=HEART_RATE_PAGE_SIZE
            )
            summary.fetched += len(points)
            rows = parse_heart_rate(points)
            if self.dry_run:
                self.hr_memory.update({ts: bpm for ts, _d, bpm in rows})
            else:
                summary.written += self._write(lambda rows=rows: ghdb.upsert_hr_samples(self.conn, rows, commit=False))

    def _hr_between(self, start: datetime, end: datetime) -> list[int]:
        if self.dry_run:
            matched = [
                (ts, bpm)
                for ts_str, bpm in self.hr_memory.items()
                if (ts := parse_rfc3339(ts_str)) is not None and start <= ts <= end
            ]
            matched.sort(key=lambda item: item[0])
            return [bpm for _ts, bpm in matched]
        return ghdb.get_hr_samples_between(self.conn, format_utc(start), format_utc(end))

    def _rhr_for(self, day: str) -> float:
        if day in self.rhr_by_date:
            return self.rhr_by_date[day]
        stored = db.get_rhr(self.conn, day)
        return stored if stored is not None else float(self.profile.default_rhr_bpm)

    def exercise_and_heart_rate(self) -> None:
        sessions: list[ExerciseSession] | None = None
        if "exercise" in self.types:
            ex_summary = self._summary("exercise")

            def fetch(summary: DataTypeSyncSummary) -> None:
                nonlocal sessions
                points = self.client.reconcile(
                    "exercise",
                    filter=exercise_filter(*self.windows["exercise"]),
                    page_size=SESSION_PAGE_SIZE,
                )
                summary.fetched = len(points)
                sessions = [s for s in (parse_exercise_session(p) for p in points) if s is not None]

            self._guard("exercise", fetch)
        else:
            ex_summary = None

        if "heart-rate" in self.types:
            hr_end = max([self.utc_end, *(s.end_utc + timedelta(seconds=1) for s in sessions or [])])
            self._guard("heart-rate", lambda summary: self.heart_rate(summary, hr_end))

        if sessions is None or ex_summary is None:
            return

        def build_and_write(summary: DataTypeSyncSummary) -> None:
            workouts: list[WorkoutImport] = []
            for s in sessions or []:
                w = build_workout(
                    s,
                    self._hr_between(s.start_utc, s.end_utc),
                    rhr_bpm=self._rhr_for(s.date),
                    max_hr_bpm=float(self.profile.max_hr_bpm),
                )
                if w is None:
                    self.result.warnings.append(
                        f"exercise: skipped {s.external_id} ({s.start_time}) - no heart-rate data"
                    )
                    continue
                workouts.append(w)
            self.result.workouts.extend(workouts)

            def write() -> int:
                for w in workouts:
                    ghdb.upsert_workout(
                        self.conn,
                        external_id=w.external_id,
                        day=w.date,
                        start_time=w.start_time,
                        duration_min=w.duration_min,
                        avg_hr_bpm=w.avg_hr_bpm,
                        max_hr_bpm=w.max_hr_bpm,
                        sport=w.sport,
                        trimp=w.trimp,
                        strain=w.strain,
                        commit=False,
                    )
                return len(workouts)

            summary.written = self._write(write)

        self._guard("exercise", build_and_write)

    def run(self) -> None:
        for data_type in DAILY_VITAL_TYPES:
            if data_type in self.types:
                self._guard(data_type, lambda s, dt=data_type: self.daily_vitals(dt, s))
        if "sleep" in self.types:
            self._guard("sleep", self.sleep)
        if "steps" in self.types:
            self._guard("steps", self.steps)
        if "active-zone-minutes" in self.types:
            self._guard("active-zone-minutes", self.azm)
        if "exercise" in self.types or "heart-rate" in self.types:
            self.exercise_and_heart_rate()

    def record_state(self, clock: Clock | None = None) -> None:
        if self.dry_run:
            return
        now = _utc_now_iso(clock)
        end_iso = self.end.isoformat()
        with self.conn:
            for data_type, summary in self.result.data_types.items():
                ok = summary.status == "ok"
                ghdb.update_sync_state(
                    self.conn,
                    data_type,
                    last_status=summary.status,
                    last_synced_date=end_iso if ok else None,
                    last_synced_at=now if ok else None,
                    last_error=None if ok else summary.detail,
                    commit=False,
                )
            # Status-only summary row; catch-up never uses its date (see resolve_type_windows).
            ghdb.update_sync_state(
                self.conn,
                SYNC_STATE_ALL,
                last_status=self.result.status,
                last_synced_date=end_iso,
                last_synced_at=now,
                last_error="; ".join(self.result.warnings) or None,
                commit=False,
            )

    def record_failure(self, exc: BaseException) -> None:
        if self.dry_run or self.failed is None:
            return
        try:
            ghdb.update_sync_state(
                self.conn, self.failed, last_status="error", last_error=str(exc)[:500], commit=True
            )
        except sqlite3.Error:  # pragma: no cover - best effort
            pass


# --- Concurrency guard -----------------------------------------------------------------------------


class SyncInProgressError(RuntimeError):
    """Another Google Health sync (this process or another one) holds the sync lock."""


_SYNC_LOCK = threading.Lock()


def sync_lock_path(db_path: Path | str) -> Path | None:
    """Cross-process lock file next to the database (``None`` for ``:memory:``)."""
    if str(db_path) == ":memory:":
        return None
    resolved = Path(db_path).expanduser().resolve()
    return resolved.parent / f"{resolved.name}.sync.lock"


@contextmanager
def acquire_sync_lock(
    db_path: Path | str,
    *,
    wait_seconds: float = 0.0,
    poll_interval: float = LOCK_POLL_INTERVAL_SECONDS,
) -> Iterator[Path | None]:
    """Hold the in-process lock and an ``fcntl.flock`` on ``<db>.sync.lock`` for one sync.

    Waits up to ``wait_seconds`` (``0`` = fail fast) and raises :class:`SyncInProgressError`
    otherwise. The lock file is never unlinked; the OS releases ``flock`` if the process dies.
    """
    deadline = time.monotonic() + max(wait_seconds, 0.0)
    if wait_seconds <= 0:
        acquired = _SYNC_LOCK.acquire(blocking=False)
    else:
        acquired = _SYNC_LOCK.acquire(timeout=max(deadline - time.monotonic(), 0.0))
    if not acquired:
        raise SyncInProgressError("Another Google Health sync is already in progress.")
    lock_file = None
    locked = False
    try:
        lock_path = sync_lock_path(db_path)
        if lock_path is not None:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_file = open(lock_path, "a+", encoding="utf-8")  # noqa: SIM115 - closed in finally
            while True:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        lock_file.close()
                        lock_file = None
                        raise SyncInProgressError(
                            f"Another Google Health sync is already in progress (lock: {lock_path})."
                        ) from None
                    time.sleep(min(poll_interval, remaining))
                else:
                    locked = True
                    break
        yield lock_path
    finally:
        if lock_file is not None:
            try:
                if locked:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            finally:
                lock_file.close()
        _SYNC_LOCK.release()


def _format_sync_detail(result: GoogleHealthSyncResult) -> str:
    """``job_runs.detail`` shared by manual and scheduled runs."""
    forbidden = sum(1 for s in result.data_types.values() if s.status == "forbidden")
    status = f"partial ({forbidden} forbidden)" if forbidden else "ok"
    return (
        f"{result.start_date.isoformat()}..{result.end_date.isoformat()}: "
        f"status={status}, workouts={len(result.workouts)}"
    )


def _record_sync_job(
    conn: sqlite3.Connection,
    started_at: datetime,
    clock: Clock | None,
    *,
    detail: str | None = None,
    error: str | None = None,
) -> None:
    jobs.record_job_run(
        conn,
        job_name=SYNC_JOB_NAME,
        category="sync",
        trigger="manual",
        started_at=started_at,
        finished_at=now_utc(clock),
        status="ok" if error is None else "error",
        error=error,
        detail=detail,
    )


def run_google_health_sync(
    db_path: Path | str | None = None,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    dry_run: bool = False,
    token_path: Path | str | None = None,
    http_client: httpx.Client | None = None,
    data_types: Sequence[str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    record_job: bool = True,
    clock: Clock | None = None,
    lock_wait_seconds: float = 0.0,
) -> GoogleHealthSyncResult:
    """Sync Google Health v4 data for an inclusive ``America/Chicago`` date window.

    Unless ``dry_run`` or ``record_job=False``, the run is recorded as a manual
    ``google_health_sync`` job in ``job_state`` / ``job_runs`` so "Last synced" updates.

    Non-dry runs hold :func:`acquire_sync_lock` (waiting up to ``lock_wait_seconds``) so
    syncs never overlap; contention raises :class:`SyncInProgressError` without recording
    anything. Dry runs take no lock and never touch disk.

    Raises :class:`~fitbit_air.google_auth.GoogleAuthError` (or subclasses) when
    re-authorization is needed or every requested data type is forbidden, and
    ``ValueError`` for an invalid window / data-type list.
    """
    types = _resolve_types(data_types)
    if start_date is not None and end_date is not None and start_date > end_date:
        raise ValueError(f"start date {start_date.isoformat()} is after end date {end_date.isoformat()}")
    resolved_db = _resolve_db_path(db_path)
    if dry_run:
        return _run_sync(
            resolved_db, types, start_date=start_date, end_date=end_date, dry_run=True, token_path=token_path,
            http_client=http_client, sleep_fn=sleep_fn, record_job=record_job, clock=clock,
        )
    with acquire_sync_lock(resolved_db, wait_seconds=lock_wait_seconds):
        return _run_sync(
            resolved_db, types, start_date=start_date, end_date=end_date, dry_run=False, token_path=token_path,
            http_client=http_client, sleep_fn=sleep_fn, record_job=record_job, clock=clock,
        )


def _run_sync(
    resolved_db: str,
    types: tuple[str, ...],
    *,
    start_date: date | None,
    end_date: date | None,
    dry_run: bool,
    token_path: Path | str | None,
    http_client: httpx.Client | None,
    sleep_fn: Callable[[float], None],
    record_job: bool,
    clock: Clock | None,
) -> GoogleHealthSyncResult:
    own_client = http_client is None
    http = http_client or httpx.Client(timeout=30.0)
    try:
        with closing(_open_connection(resolved_db, dry_run)) as conn:
            windows = resolve_type_windows(conn, types, start_date, end_date, clock=clock)
            start = min(w[0] for w in windows.values())
            end = max(w[1] for w in windows.values())
            result = GoogleHealthSyncResult(
                db_path=resolved_db, start_date=start, end_date=end, dry_run=dry_run, windows=dict(windows)
            )
            record = record_job and not dry_run
            started_at = now_utc(clock)
            try:
                client = GoogleHealthClient(http, token_path=token_path, sleep_fn=sleep_fn)
                client.authenticate()
                sync = _Sync(conn, client, result, windows)
                try:
                    sync.run()
                except Exception as exc:
                    sync.record_failure(exc)
                    raise
                forbidden = [s.data_type for s in result.data_types.values() if s.status == "forbidden"]
                if forbidden and len(forbidden) == len(result.data_types):
                    raise GoogleAuthError(
                        "Google Health denied access (HTTP 403) to every requested data type; the "
                        f"required scopes were not granted. {REAUTH_INSTRUCTIONS} and approve all permissions."
                    )
                result.status = "partial" if forbidden else "ok"
                sync.record_state(clock)
            except Exception as exc:
                if record:
                    try:
                        _record_sync_job(conn, started_at, clock, error=f"{type(exc).__name__}: {exc}"[:500])
                    except sqlite3.Error:  # best effort: never mask the real failure
                        pass
                raise
            if record:
                _record_sync_job(conn, started_at, clock, detail=_format_sync_detail(result))
            return result
    finally:
        if own_client:
            http.close()


# --- Scheduled job ---------------------------------------------------------------------------------


def build_sync_schedule(interval_hours: int | None = None) -> jobs.ChicagoSchedule | None:
    """Daytime ``America/Chicago`` slots 07:00..21:00 every ``interval_hours`` (``None`` if disabled)."""
    hours = config.sync_interval_hours() if interval_hours is None else interval_hours
    if hours <= 0:
        return None
    return jobs.ChicagoSchedule.every_n_hours(
        start=SYNC_SCHEDULE_START, end=SYNC_SCHEDULE_END, step_hours=hours
    )


def build_google_health_sync_job(
    *,
    interval_hours: int | None = None,
    token_path: Path | str | None = None,
    http_client: httpx.Client | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> jobs.JobDefinition:
    """``google_health_sync`` job: incremental sync; ``JobRunner`` records the run."""
    schedule = build_sync_schedule(interval_hours)
    if schedule is None:
        raise ValueError("scheduled Google Health sync is disabled (interval_hours <= 0)")

    def _handler(ctx: jobs.JobContext) -> str:
        try:
            result = run_google_health_sync(
                ctx.db_path,
                start_date=None,
                end_date=None,
                dry_run=False,
                token_path=token_path,
                http_client=http_client,
                sleep_fn=sleep_fn,
                record_job=False,
                clock=lambda: ctx.now,
                lock_wait_seconds=0.0,
            )
        except SyncInProgressError as exc:
            raise jobs.JobSkipped(str(exc)) from exc
        return _format_sync_detail(result)

    return jobs.JobDefinition(name=SYNC_JOB_NAME, schedule=schedule, handler=_handler, category="sync")


# --- CLI ------------------------------------------------------------------------------------------


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid date {value!r}; expected YYYY-MM-DD") from exc


def _positive_int(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"invalid day count {value!r}; expected a positive integer")
    return n


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fitbit-air-sync",
        description="Import Google Health API v4 data into the Fitbit Air SQLite database.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="SQLite path (default: $FITBIT_AIR_DB from the env file, else ~/.local/share/fitbit-air/fitbit_air.db)",
    )
    window = parser.add_mutually_exclusive_group()
    window.add_argument(
        "--days",
        type=_positive_int,
        default=None,
        help="inclusive America/Chicago lookback in days ending --to (mutually exclusive with --from)",
    )
    window.add_argument(
        "--from",
        dest="start_date",
        type=_parse_date,
        default=None,
        help="inclusive start date YYYY-MM-DD, America/Chicago "
        "(default: catch up from last sync, or 14-day initial lookback)",
    )
    parser.add_argument(
        "--to",
        dest="end_date",
        type=_parse_date,
        default=None,
        help="inclusive end date YYYY-MM-DD, America/Chicago (default: today)",
    )
    parser.add_argument("--dry-run", action="store_true", help="fetch and parse without writing to SQLite")
    parser.add_argument(
        "--token-path",
        default=None,
        help="OAuth token file (default: $FITBIT_AIR_GOOGLE_TOKEN_PATH, else "
        "~/.config/fitbit-air/google_tokens.json)",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Env file to load (default: $FITBIT_AIR_ENV_FILE, else ~/.config/fitbit-air/env)",
    )
    return parser


def report_sync_error(prog: str, exc: BaseException | None, token_path: str | None, what: str = "sync") -> int:
    """Print ``exc`` with the matching hint to stderr; return the CLI exit code."""
    if isinstance(exc, SyncInProgressError):
        print(f"{prog}: another Google Health sync is already in progress; try again in a moment.", file=sys.stderr)
        return 4
    if isinstance(exc, GoogleOAuthNotConfiguredError):
        # Re-authorizing cannot fix this: /auth/google/start needs the same client env vars.
        print(f"{prog}: Google OAuth client is not configured: {exc}", file=sys.stderr)
        print(f"{prog}: {NOT_CONFIGURED_CLI_HINT}", file=sys.stderr)
        return 3
    if isinstance(exc, GoogleAuthError):
        print(f"{prog}: Google authorization required: {exc}", file=sys.stderr)
        print(
            f"{prog}: token file: {resolve_token_path(token_path)}. "
            "Open /auth/google/start to re-authorize (needed weekly in GCP Testing mode).",
            file=sys.stderr,
        )
        return 3
    if isinstance(exc, ValueError):
        print(f"{prog}: error: {exc}", file=sys.stderr)
        return 2
    # API / network / unexpected runtime error
    print(f"{prog}: {what} failed: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 1


def _print_summary(result: GoogleHealthSyncResult) -> None:
    mode = " (dry run, nothing written)" if result.dry_run else ""
    print(
        f"Google Health sync {result.start_date.isoformat()} .. {result.end_date.isoformat()} "
        f"-> {result.db_path}: status={result.status}{mode}"
    )
    for data_type in ALL_DATA_TYPES:
        s = result.data_types.get(data_type)
        if s is not None:
            print(f"  {data_type:<36} {s.status:<9} fetched={s.fetched} written={s.written}")
    print(f"  workouts imported: {len(result.workouts)}")


def main(
    argv: Sequence[str] | None = None,
    *,
    http_client: httpx.Client | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    lock_wait_seconds: float = DEFAULT_CLI_LOCK_WAIT_SECONDS,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config.load_env_file(config.env_file_path(args.env_file))
    if args.start_date and args.end_date and args.start_date > args.end_date:
        parser.error("--from must be on or before --to")
    start_date = args.start_date
    if args.days is not None:
        start_date = (args.end_date or _today_chicago()) - timedelta(days=args.days - 1)
    try:
        result = run_google_health_sync(
            args.db,
            start_date=start_date,
            end_date=args.end_date,
            dry_run=args.dry_run,
            token_path=args.token_path,
            http_client=http_client,
            sleep_fn=sleep_fn,
            lock_wait_seconds=lock_wait_seconds,
        )
    except Exception as exc:
        return report_sync_error("fitbit-air-sync", exc, args.token_path)
    for warning in result.warnings:
        print(f"fitbit-air-sync: warning: {warning}", file=sys.stderr)
    _print_summary(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

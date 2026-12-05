"""FastAPI app exposing ``GET /today``."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import asdict
from datetime import date, datetime, timedelta
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query

from fitbit_air import config, db, google_auth, scoring
from fitbit_air.auth import BearerAuthMiddleware, require_bearer_token
from fitbit_air.coach_api import router as coach_router
from fitbit_air.jobs import compute_freshness, job_status_out, list_job_states
from fitbit_air.journal_api import router as journal_router
from fitbit_air.sleep_vitals_api import router as sleep_vitals_router
from fitbit_air.trends_api import router as trends_router
from fitbit_air.models import (
    AcwrOut,
    ProfileOut,
    ProfileUpdate,
    RecoveryOut,
    SleepOut,
    StatusResponse,
    StrainOut,
    TodayResponse,
)
from fitbit_air.timeutil import APP_TIMEZONE_NAME, format_utc_iso, now_utc, today_chicago

DEFAULT_DB_PATH = config.DEFAULT_DB_PATH
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Fail-closed: ASGI middleware enforces bearer auth before routing/redirects on
# every path except ``GET``/``HEAD`` on ``/health`` and ``/health/``; built-in docs are disabled.
app = FastAPI(
    title="Fitbit Air",
    version="0.1.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    dependencies=[Depends(require_bearer_token)],
)
app.add_middleware(BearerAuthMiddleware)
app.include_router(google_auth.router)
app.include_router(coach_router)
app.include_router(journal_router)
app.include_router(sleep_vitals_router)
app.include_router(trends_router)


def get_db_path() -> str:
    """Resolve the SQLite path per request from ``FITBIT_AIR_DB``.

    An empty value is treated as unset (so we never open SQLite's unnamed temp DB) and
    falls back to the shared :data:`fitbit_air.config.DEFAULT_DB_PATH`, the same file
    ``fitbit-air-seed`` writes by default.
    """
    return config.db_path()


def _now_utc() -> datetime:
    """Server clock (aware UTC); monkeypatch in tests to freeze time."""
    return now_utc()


def _today() -> date:
    """Server "today" in America/Chicago, never the host's local TZ."""
    return today_chicago(_now_utc)


def _parse_target_date(value: str | None) -> date:
    if value is None:
        return _today()
    if not _DATE_RE.fullmatch(value):
        raise HTTPException(status_code=422, detail="date must be formatted YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"invalid date: {value}") from exc


# --- Assembly from SQLite ----------------------------------------------------------


def compute_sleep(conn: sqlite3.Connection, target: date) -> scoring.SleepScoreResult:
    record = db.get_sleep(conn, target)
    if record is None:
        return scoring.score_sleep(None, None)
    need = record.sleep_need_min
    if need is None:
        need = db.get_user_profile(conn).default_sleep_need_min
    return scoring.score_sleep(record.time_in_bed_min, record.time_asleep_min, need)


def compute_strain(conn: sqlite3.Connection, target: date) -> scoring.StrainResult:
    profile = db.get_user_profile(conn)
    rhr = db.get_rhr(conn, target)
    return scoring.score_strain(
        db.get_workouts(conn, target),
        rhr_bpm=profile.default_rhr_bpm if rhr is None else rhr,
        max_hr_bpm=float(profile.max_hr_bpm),
    )


def compute_recovery(
    conn: sqlite3.Connection, target: date, sleep_score: int | None
) -> scoring.RecoveryResult:
    start, end = db.recovery_baseline_bounds(target)
    return scoring.score_recovery(
        hrv_today=db.get_hrv(conn, target),
        rhr_today=db.get_rhr(conn, target),
        sleep_score=sleep_score,
        hrv_baseline=db.get_hrv_window(conn, start, end),
        rhr_baseline=db.get_rhr_window(conn, start, end),
    )


def daily_loads(conn: sqlite3.Connection, target: date) -> list[float]:
    """Raw daily TRIMP, oldest -> newest, ending on ``target``.

    Returns 28 entries once >= 28 days of history exist; otherwise only the
    available days since the earliest data date (so ACWR reports
    ``insufficient_baseline`` rather than padding pre-onboarding zeros).
    """
    window = scoring.CHRONIC_WINDOW_DAYS
    earliest = db.get_earliest_data_date(conn)
    history_days = 0 if earliest is None else (target - earliest).days + 1
    n_days = window if history_days >= window else max(history_days, 0)
    if n_days == 0:
        return []

    start = target - timedelta(days=n_days - 1)
    profile = db.get_user_profile(conn)
    rhr_by_date = db.get_rhr_by_date_window(conn, start, target)
    by_date: dict[str, list[scoring.WorkoutLike]] = {}
    for w in db.get_workouts_window(conn, start, target):
        by_date.setdefault(w.date, []).append(w)

    loads: list[float] = []
    for offset in range(n_days):
        day = (start + timedelta(days=offset)).isoformat()
        rhr = rhr_by_date.get(day, profile.default_rhr_bpm)
        loads.append(scoring.daily_trimp(by_date.get(day, []), rhr, float(profile.max_hr_bpm)))
    return loads


def compute_acwr(conn: sqlite3.Connection, target: date) -> scoring.AcwrResult:
    return scoring.score_acwr(daily_loads(conn, target))


def build_today(conn: sqlite3.Connection, target: date) -> TodayResponse:
    sleep = compute_sleep(conn, target)
    strain = compute_strain(conn, target)
    recovery = compute_recovery(conn, target, sleep.value)
    acwr = compute_acwr(conn, target)
    return TodayResponse(
        date=target.isoformat(),
        recovery=RecoveryOut(**asdict(recovery)),
        strain=StrainOut(**asdict(strain)),
        sleep=SleepOut(**asdict(sleep)),
        acwr=AcwrOut(**asdict(acwr)),
    )


# --- Routes ---------------------------------------------------------------------------


# HEAD is accepted (and public) for liveness probes; Starlette drops the body.
@app.api_route("/health", methods=["GET", "HEAD"])
@app.api_route("/health/", methods=["GET", "HEAD"], include_in_schema=False)
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/today", response_model=TodayResponse)
def today(
    db_path: Annotated[str, Depends(get_db_path)],
    date_param: Annotated[
        str | None,
        Query(alias="date", description="Target date, YYYY-MM-DD (default: today in America/Chicago)"),
    ] = None,
) -> TodayResponse:
    target = _parse_target_date(date_param)
    with closing(db.get_connection(db_path)) as conn:
        response = build_today(conn, target)
        response.freshness = compute_freshness(conn, now=_now_utc())
        return response


def _profile_out(conn: sqlite3.Connection) -> ProfileOut:
    p = db.get_user_profile(conn)
    return ProfileOut(
        name=p.name,
        max_hr_bpm=p.max_hr_bpm,
        default_rhr_bpm=p.default_rhr_bpm,
        default_sleep_need_min=p.default_sleep_need_min,
    )


@app.get("/profile", response_model=ProfileOut)
def get_profile(db_path: Annotated[str, Depends(get_db_path)]) -> ProfileOut:
    with closing(db.get_connection(db_path)) as conn:
        return _profile_out(conn)


@app.put("/profile", response_model=ProfileOut)
def put_profile(update: ProfileUpdate, db_path: Annotated[str, Depends(get_db_path)]) -> ProfileOut:
    with closing(db.get_connection(db_path)) as conn:
        name = update.name if update.name is not None else db.get_user_profile(conn).name
        db.upsert_user_profile(
            conn,
            name=name,
            max_hr_bpm=update.max_hr_bpm,
            default_rhr_bpm=update.default_rhr_bpm,
            default_sleep_need_min=update.default_sleep_need_min,
        )
        return _profile_out(conn)


@app.get("/status", response_model=StatusResponse)
def status(db_path: Annotated[str, Depends(get_db_path)]) -> StatusResponse:
    now = _now_utc()
    with closing(db.get_connection(db_path)) as conn:
        return StatusResponse(
            status="ok",
            timezone=APP_TIMEZONE_NAME,
            server_time=format_utc_iso(now),
            freshness=compute_freshness(conn, now=now),
            jobs=[job_status_out(s) for s in list_job_states(conn)],
        )

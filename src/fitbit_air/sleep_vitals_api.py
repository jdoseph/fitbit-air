"""Bearer-authenticated ``GET /sleep``, ``GET /vitals`` and ``GET /readiness`` routes."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import asdict
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from fitbit_air import db
from fitbit_air import sleep_vitals_db as svdb
from fitbit_air.auth import require_bearer_token
from fitbit_air.models import SleepOut
from fitbit_air.scoring import clamp
from fitbit_air.sleep_detail import (
    SleepConsistencyResult,
    SleepNeedDebtResult,
    SleepNightInput,
    VitalMetricResult,
    score_readiness,
    score_sleep_consistency,
    score_sleep_need_and_debt,
    score_sleep_stages,
    score_vitals,
    suggest_bedtime,
)
from fitbit_air.sleep_vitals_models import (
    BedtimeCoachOut,
    ReadinessOut,
    ReadinessResponse,
    SkinTempMetricOut,
    SleepConsistencyOut,
    SleepDetailResponse,
    SleepDurationOut,
    SleepNeedDebtOut,
    SleepStagesOut,
    Spo2MetricOut,
    VitalMetricOut,
    VitalsAlertOut,
    VitalsResponse,
)

router = APIRouter(dependencies=[Depends(require_bearer_token)])

DateQuery = Annotated[
    str | None,
    Query(alias="date", description="Target date, YYYY-MM-DD (default: today in America/Chicago)"),
]


def _api():  # noqa: ANN202
    """Lazy import: ``api.py`` includes this router at import time (avoid a cycle)."""
    from fitbit_air import api

    return api


def _db_path() -> str:
    return _api().get_db_path()


# --- Assembly -----------------------------------------------------------------------------


def compute_need_and_debt(conn: sqlite3.Connection, target: date) -> SleepNeedDebtResult:
    start, end = svdb.sleep_window_bounds(target)
    profile = db.get_user_profile(conn)
    today_sleep = db.get_sleep(conn, target)
    return score_sleep_need_and_debt(
        [SleepNightInput(r.time_asleep_min, r.sleep_need_min) for r in svdb.get_sleep_window(conn, start, end)],
        default_sleep_need_min=float(profile.default_sleep_need_min),
        today_sleep_need_min=None if today_sleep is None else today_sleep.sleep_need_min,
        today_strain=_api().compute_strain(conn, target).value,
    )


def compute_consistency(conn: sqlite3.Connection, target: date) -> SleepConsistencyResult:
    start, end = svdb.sleep_window_bounds(target)
    return score_sleep_consistency(
        [(r.start_time, r.end_time) for r in svdb.get_sleep_stages_window(conn, start, end)]
    )


def _duration(conn: sqlite3.Connection, target: date) -> SleepDurationOut:
    record = db.get_sleep(conn, target)
    if record is None:
        return SleepDurationOut(
            time_in_bed_min=None,
            time_asleep_min=None,
            efficiency_pct=None,
            start_time=None,
            end_time=None,
            status="missing_data",
            detail="No sleep record for this date.",
        )
    stages = svdb.get_sleep_stages(conn, target)
    start_time = None if stages is None else stages.start_time
    end_time = None if stages is None else stages.end_time
    if record.time_in_bed_min <= 0:
        return SleepDurationOut(
            time_in_bed_min=record.time_in_bed_min,
            time_asleep_min=record.time_asleep_min,
            efficiency_pct=None,
            start_time=start_time,
            end_time=end_time,
            status="invalid_data",
            detail="Time in bed must be > 0.",
        )
    efficiency = round(
        100.0 * clamp(record.time_asleep_min / record.time_in_bed_min, 0.0, 1.0), 1
    )
    return SleepDurationOut(
        time_in_bed_min=record.time_in_bed_min,
        time_asleep_min=record.time_asleep_min,
        efficiency_pct=efficiency,
        start_time=start_time,
        end_time=end_time,
        status="ok",
        detail=None,
    )


def build_sleep_detail(conn: sqlite3.Connection, target: date) -> SleepDetailResponse:
    sleep_score = _api().compute_sleep(conn, target)
    rec = svdb.get_sleep_stages(conn, target)
    if rec is None:
        stages = score_sleep_stages(None, None, None, None)
    else:
        stages = score_sleep_stages(
            rec.awake_min,
            rec.light_min,
            rec.deep_min,
            rec.rem_min,
            rec.to_fall_asleep_min,
            rec.after_wake_up_min,
        )
    need = compute_need_and_debt(conn, target)
    consistency = compute_consistency(conn, target)
    base_need = need.base_need_min
    if base_need is None:
        base_need = db.get_user_profile(conn).default_sleep_need_min
    coach = suggest_bedtime(
        base_need_min=base_need,
        recommended_need_min=need.recommended_need_min,
        typical_wake_min=consistency.typical_wake_min,
        nights_with_times=consistency.nights_counted,
        consistency_score=consistency.value,
        sleep_debt_min=need.debt_min,
    )
    consistency_fields = asdict(consistency)
    consistency_fields.pop("typical_wake_min")
    return SleepDetailResponse(
        date=target.isoformat(),
        sleep_score=SleepOut(**asdict(sleep_score)),
        duration=_duration(conn, target),
        stages=SleepStagesOut(**asdict(stages)),
        need_and_debt=SleepNeedDebtOut(**asdict(need)),
        consistency=SleepConsistencyOut(**consistency_fields),
        bedtime_coach=BedtimeCoachOut(**asdict(coach)),
    )


def build_readiness(conn: sqlite3.Connection, target: date) -> ReadinessResponse:
    sleep = _api().compute_sleep(conn, target)
    recovery = _api().compute_recovery(conn, target, sleep.value)
    need = compute_need_and_debt(conn, target)
    readiness = score_readiness(recovery, need.debt_min)
    return ReadinessResponse(date=target.isoformat(), readiness=ReadinessOut(**asdict(readiness)))


def _metric_fields(result: VitalMetricResult) -> dict[str, object]:
    fields = asdict(result)
    fields.pop("floor_severity")
    return fields


def build_vitals(conn: sqlite3.Connection, target: date) -> VitalsResponse:
    start, end = svdb.vitals_baseline_bounds(target)
    rr = svdb.get_respiratory_rate(conn, target)
    spo2 = svdb.get_spo2(conn, target)
    skin = svdb.get_skin_temp(conn, target)
    result = score_vitals(
        None if rr is None else rr.breaths_per_min,
        svdb.get_respiratory_rate_window(conn, start, end),
        None if spo2 is None else spo2.avg_pct,
        svdb.get_spo2_window(conn, start, end),
        svdb.effective_skin_temp_delta(skin),
        svdb.get_skin_temp_delta_window(conn, start, end),
    )
    return VitalsResponse(
        date=target.isoformat(),
        respiratory_rate=VitalMetricOut(**_metric_fields(result.respiratory_rate)),
        spo2=Spo2MetricOut(
            **_metric_fields(result.spo2),
            lower_bound_pct=None if spo2 is None else spo2.lower_bound_pct,
            upper_bound_pct=None if spo2 is None else spo2.upper_bound_pct,
        ),
        skin_temp=SkinTempMetricOut(
            **_metric_fields(result.skin_temp),
            nightly_c=None if skin is None else skin.nightly_c,
            baseline_c=None if skin is None else skin.baseline_c,
        ),
        alerts=[VitalsAlertOut(**asdict(a)) for a in result.alerts],
    )


# --- Routes -----------------------------------------------------------------------------------


@router.get("/sleep", response_model=SleepDetailResponse)
def get_sleep_detail(
    db_path: Annotated[str, Depends(_db_path)], date_param: DateQuery = None
) -> SleepDetailResponse:
    target = _api()._parse_target_date(date_param)
    with closing(db.get_connection(db_path)) as conn:
        return build_sleep_detail(conn, target)


@router.get("/vitals", response_model=VitalsResponse)
def get_vitals(
    db_path: Annotated[str, Depends(_db_path)], date_param: DateQuery = None
) -> VitalsResponse:
    target = _api()._parse_target_date(date_param)
    with closing(db.get_connection(db_path)) as conn:
        return build_vitals(conn, target)


@router.get("/readiness", response_model=ReadinessResponse)
def get_readiness(
    db_path: Annotated[str, Depends(_db_path)], date_param: DateQuery = None
) -> ReadinessResponse:
    target = _api()._parse_target_date(date_param)
    with closing(db.get_connection(db_path)) as conn:
        return build_readiness(conn, target)

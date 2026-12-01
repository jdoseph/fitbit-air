"""Slice 5 record dataclasses and Pydantic response schemas for /sleep, /vitals, /readiness."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel

from fitbit_air.models import SleepOut

# --- Repository records ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SleepStagesRecord:
    date: str
    external_id: str | None
    start_time: str | None
    end_time: str | None
    awake_min: int
    light_min: int
    deep_min: int
    rem_min: int
    to_fall_asleep_min: int | None
    after_wake_up_min: int | None


@dataclass(frozen=True, slots=True)
class RespiratoryRateRecord:
    date: str
    breaths_per_min: float


@dataclass(frozen=True, slots=True)
class Spo2Record:
    date: str
    avg_pct: float
    lower_bound_pct: float | None
    upper_bound_pct: float | None
    stddev_pct: float | None


@dataclass(frozen=True, slots=True)
class SkinTempRecord:
    date: str
    nightly_c: float
    baseline_c: float | None
    delta_c: float | None
    relative_stddev_30d: float | None


# --- GET /sleep ------------------------------------------------------------------------


class SleepDurationOut(BaseModel):
    time_in_bed_min: int | None
    time_asleep_min: int | None
    efficiency_pct: float | None
    start_time: str | None
    end_time: str | None
    status: str
    detail: str | None


class SleepStagesOut(BaseModel):
    awake_min: int | None
    light_min: int | None
    deep_min: int | None
    rem_min: int | None
    total_stage_min: int | None
    total_asleep_stage_min: int | None
    restorative_min: int | None
    awake_pct: float | None
    light_pct: float | None
    deep_pct: float | None
    rem_pct: float | None
    restorative_pct: float | None
    to_fall_asleep_min: int | None
    after_wake_up_min: int | None
    status: str
    detail: str | None


class SleepNeedDebtOut(BaseModel):
    base_need_min: int | None
    debt_min: int | None
    debt_contribution_min: int | None
    strain_contribution_min: int | None
    recommended_need_min: int | None
    nights_counted: int
    window_days: int
    status: str
    detail: str | None


class SleepConsistencyOut(BaseModel):
    value: int | None
    bedtime_sd_min: float | None
    wake_sd_min: float | None
    typical_bedtime: str | None
    typical_wake_time: str | None
    nights_counted: int
    window_days: int
    status: str
    detail: str | None


class BedtimeCoachOut(BaseModel):
    suggested_bedtime: str | None
    target_wake_time: str | None
    target_sleep_min: int | None
    target_in_bed_min: int | None
    basis: str | None
    rationale: str | None
    status: str
    detail: str | None


class SleepDetailResponse(BaseModel):
    date: str
    sleep_score: SleepOut
    duration: SleepDurationOut
    stages: SleepStagesOut
    need_and_debt: SleepNeedDebtOut
    consistency: SleepConsistencyOut
    bedtime_coach: BedtimeCoachOut


# --- GET /readiness ---------------------------------------------------------------------


class ReadinessOut(BaseModel):
    value: int | None
    zone: str | None
    recovery_score: int | None
    recovery_zone: str | None
    sleep_debt_min: int | None
    debt_penalty: int | None
    status: str
    detail: str | None


class ReadinessResponse(BaseModel):
    date: str
    readiness: ReadinessOut


# --- GET /vitals ---------------------------------------------------------------------------


class VitalMetricOut(BaseModel):
    metric: str
    value: float | None
    unit: str
    baseline_mean: float | None
    baseline_sd: float | None
    baseline_days: int
    normal_low: float | None
    normal_high: float | None
    z_score: float | None
    alert_severity: str
    alert_direction: str | None
    status: str
    detail: str | None


class Spo2MetricOut(VitalMetricOut):
    lower_bound_pct: float | None = None
    upper_bound_pct: float | None = None


class SkinTempMetricOut(VitalMetricOut):
    nightly_c: float | None = None
    baseline_c: float | None = None


class VitalsAlertOut(BaseModel):
    metric: str
    severity: str
    direction: str | None
    value: float | None
    unit: str
    baseline_mean: float | None
    baseline_sd: float | None
    z_score: float | None
    message: str


class VitalsResponse(BaseModel):
    date: str
    respiratory_rate: VitalMetricOut
    spo2: Spo2MetricOut
    skin_temp: SkinTempMetricOut
    alerts: list[VitalsAlertOut]

"""Slice 9 record dataclasses and Pydantic schemas for ``GET /trends`` and ``GET /reports/*``."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel

# --- Repository records ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Vo2MaxRecord:
    date: str
    vo2_max: float
    cardio_fitness_level: str | None
    estimated: bool | None
    vo2_max_covariance: float | None


@dataclass(frozen=True, slots=True)
class ReportSummaryRecord:
    period_type: str
    period_start: str
    period_end: str
    summary_text: str
    model: str
    created_at: str


# --- GET /trends -------------------------------------------------------------------------------


class TrendPointOut(BaseModel):
    bucket_start: str
    bucket_end: str
    value: float | None
    sample_days: int


class TrendSummaryOut(BaseModel):
    average: float | None
    min: float | None
    max: float | None
    latest: float | None
    latest_date: str | None
    non_null_days: int
    total_days: int


class TrendResponse(BaseModel):
    metric: str
    label: str
    unit: str
    chart_type: str
    range: str
    granularity: str
    start_date: str
    end_date: str
    status: str
    detail: str | None
    summary: TrendSummaryOut
    points: list[TrendPointOut]


# --- GET /reports/weekly & /reports/monthly ----------------------------------------------------


class CardioLoadTargetOut(BaseModel):
    status: str
    unit: str
    actual_load: float | None
    target_low: float | None
    target_high: float | None
    baseline_weekly_load: float | None
    prior_weeks_counted: int
    current_week_days: int
    detail: str | None


class ReportMetricSummaryOut(BaseModel):
    average: float | None
    previous_average: float | None
    change: float | None
    unit: str
    days_with_data: int
    previous_days_with_data: int
    status: str


class ReportMetricsOut(BaseModel):
    recovery: ReportMetricSummaryOut
    readiness: ReportMetricSummaryOut
    strain: ReportMetricSummaryOut
    sleep_score: ReportMetricSummaryOut
    sleep_duration: ReportMetricSummaryOut
    hrv: ReportMetricSummaryOut
    rhr: ReportMetricSummaryOut
    azm: ReportMetricSummaryOut
    steps: ReportMetricSummaryOut


class ReportWorkoutsOut(BaseModel):
    count: int | None
    previous_count: int | None
    count_change: int | None
    total_minutes: float | None
    previous_total_minutes: float | None
    minutes_change: float | None
    tracked_days: int
    previous_tracked_days: int
    status: str


class ReportVo2MaxOut(BaseModel):
    latest: float | None
    latest_date: str | None
    cardio_fitness_level: str | None
    previous_latest: float | None
    previous_latest_date: str | None
    change: float | None
    status: str
    detail: str | None


class ReportResponse(BaseModel):
    period_type: str
    period_start: str
    period_end: str
    previous_period_start: str
    previous_period_end: str
    metrics: ReportMetricsOut
    workouts: ReportWorkoutsOut
    cardio_load: CardioLoadTargetOut | None
    vo2max: ReportVo2MaxOut
    summary: str | None
    summary_status: str
    summary_detail: str | None
    summary_created_at: str | None

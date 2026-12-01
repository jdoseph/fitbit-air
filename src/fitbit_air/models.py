"""Shared record dataclasses and Pydantic API response schemas."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field, field_validator, model_validator


# --- Repository records ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UserProfile:
    id: int
    name: str
    max_hr_bpm: int
    default_rhr_bpm: float
    default_sleep_need_min: int


@dataclass(frozen=True, slots=True)
class SleepRecord:
    date: str
    time_in_bed_min: int
    time_asleep_min: int
    sleep_need_min: int | None


@dataclass(frozen=True, slots=True)
class WorkoutRecord:
    id: int
    date: str
    start_time: str
    duration_min: float
    avg_hr_bpm: float
    max_hr_bpm: float
    sport: str | None
    external_id: str | None = None
    trimp: float | None = None
    strain: float | None = None


@dataclass(frozen=True, slots=True)
class SeedSummary:
    db_path: Path
    start_date: str
    end_date: str
    days: int
    seed: int
    sleep_rows: int
    rhr_rows: int
    hrv_rows: int
    workout_rows: int


# --- API response schemas -----------------------------------------------------------


class SleepOut(BaseModel):
    value: int | None
    status: str
    detail: str | None


class StrainOut(BaseModel):
    value: float | None
    total_trimp: float | None
    status: str
    detail: str | None


class RecoveryOut(BaseModel):
    value: int | None
    zone: str | None
    status: str
    detail: str | None


class AcwrOut(BaseModel):
    value: float | None
    zone: str | None
    acute_load: float | None
    chronic_load: float | None
    status: str
    detail: str | None


class TodayResponse(BaseModel):
    date: str
    recovery: RecoveryOut
    strain: StrainOut
    sleep: SleepOut
    acwr: AcwrOut
    freshness: FreshnessOut | None = None


# --- Slice 3: freshness, profile & status schemas -------------------------------------


class FreshnessOut(BaseModel):
    last_synced_at: str | None
    is_stale: bool
    stale_reason: str | None
    stale_threshold_hours: int


class ProfileOut(BaseModel):
    name: str
    max_hr_bpm: int
    default_rhr_bpm: float
    default_sleep_need_min: int


class ProfileUpdate(BaseModel):
    max_hr_bpm: int = Field(gt=0)
    default_rhr_bpm: float = Field(gt=0, allow_inf_nan=False)
    default_sleep_need_min: int = Field(gt=0)
    name: str | None = None

    @field_validator("max_hr_bpm", "default_rhr_bpm", "default_sleep_need_min", mode="before")
    @classmethod
    def _reject_non_finite(cls, value: object) -> object:
        # Starlette parses NaN/Infinity; map them to None so the 422 body (which echoes
        # the input) stays JSON-serializable instead of crashing the error handler.
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("name must not be blank")
        return stripped

    @model_validator(mode="after")
    def _rhr_below_max(self) -> ProfileUpdate:
        if self.default_rhr_bpm >= self.max_hr_bpm:
            raise ValueError("default_rhr_bpm must be less than max_hr_bpm")
        return self


class JobStatusOut(BaseModel):
    job_name: str
    category: str
    last_attempt_at: str | None
    last_success_at: str | None
    last_error_at: str | None
    last_error: str | None
    last_status: str | None
    next_scheduled_at: str | None


class StatusResponse(BaseModel):
    status: str
    timezone: str
    server_time: str
    freshness: FreshnessOut
    jobs: list[JobStatusOut]


TodayResponse.model_rebuild()  # resolve the forward reference to FreshnessOut

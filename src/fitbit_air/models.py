"""Shared record dataclasses and Pydantic API response schemas."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel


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

"""Pure, deterministic scoring functions for Fitbit Air.

This module is intentionally stdlib-only and performs zero I/O: no database,
filesystem, clock, environment, or network access. Every scorer returns a
typed result with ``value``, ``status`` and ``detail`` (``None`` when
``status == "ok"``) and never raises on missing or degenerate inputs.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import fmean, pstdev
from typing import Literal, Protocol

Status = Literal[
    "ok",
    "missing_data",
    "insufficient_baseline",
    "zero_chronic_load",
    "invalid_data",
]
RecoveryZone = Literal["green", "yellow", "red"]
AcwrZone = Literal["undertraining", "sweet_spot", "caution", "high_risk"]

# --- Constants -------------------------------------------------------------

DEFAULT_SLEEP_NEED_MIN = 480.0
DEFAULT_RHR_BPM = 55.0
DEFAULT_MAX_HR_BPM = 190.0

SLEEP_DURATION_WEIGHT = 0.70
SLEEP_EFFICIENCY_WEIGHT = 0.30

TRIMP_EXP_CONSTANT = 1.92  # Banister male exponential constant
TRIMP_SCALE = 0.64
STRAIN_MULTIPLIER = 6.0
STRAIN_TRIMP_DIVISOR = 15.0
STRAIN_MAX = 21.0

BASELINE_WINDOW_DAYS = 30
MIN_BASELINE_DAYS = 7
HRV_STD_FLOOR = 5.0
RHR_STD_FLOOR = 2.0
Z_CLAMP = 2.5

ACUTE_WINDOW_DAYS = 7
CHRONIC_WINDOW_DAYS = 28


# --- Result types ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SleepScoreResult:
    value: int | None
    status: Status
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class StrainResult:
    value: float | None
    total_trimp: float | None
    status: Status
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class RecoveryResult:
    value: int | None
    zone: RecoveryZone | None
    status: Status
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class AcwrResult:
    value: float | None
    zone: AcwrZone | None
    acute_load: float | None
    chronic_load: float | None
    status: Status
    detail: str | None = None


class WorkoutLike(Protocol):
    @property
    def duration_min(self) -> float: ...

    @property
    def avg_hr_bpm(self) -> float: ...


@dataclass(frozen=True, slots=True)
class WorkoutLoadInput:
    """Minimal workout description needed to compute training load."""

    duration_min: float
    avg_hr_bpm: float


# --- Helpers -----------------------------------------------------------------


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _all_finite(*values: float) -> bool:
    """True iff every value is a finite number (no NaN / +-Inf)."""
    return all(math.isfinite(v) for v in values)


NON_FINITE_DETAIL = "Inputs must be finite numbers (no NaN or infinity)."


# --- 1. Sleep ------------------------------------------------------------------


def score_sleep(
    time_in_bed_min: float | None,
    time_asleep_min: float | None,
    sleep_need_min: float = DEFAULT_SLEEP_NEED_MIN,
) -> SleepScoreResult:
    """Sleep score 0-100 from duration vs. need (70%) and efficiency (30%)."""
    if time_in_bed_min is None or time_asleep_min is None:
        return SleepScoreResult(None, "missing_data", "No sleep record for this date.")
    if not _all_finite(time_in_bed_min, time_asleep_min, sleep_need_min):
        return SleepScoreResult(None, "invalid_data", NON_FINITE_DETAIL)
    if time_in_bed_min <= 0 or sleep_need_min <= 0 or time_asleep_min < 0:
        return SleepScoreResult(
            None,
            "invalid_data",
            "Sleep data invalid: time in bed and sleep need must be > 0 "
            "and time asleep must be >= 0.",
        )

    duration_ratio = clamp(time_asleep_min / sleep_need_min, 0.0, 1.0)
    efficiency = clamp(time_asleep_min / time_in_bed_min, 0.0, 1.0)
    raw = 100.0 * (
        SLEEP_DURATION_WEIGHT * duration_ratio + SLEEP_EFFICIENCY_WEIGHT * efficiency
    )
    return SleepScoreResult(round(clamp(raw, 0.0, 100.0)), "ok", None)


# --- 2. Strain -----------------------------------------------------------------


def workout_trimp(
    duration_min: float, avg_hr_bpm: float, rhr_bpm: float, max_hr_bpm: float
) -> float:
    """Banister TRIMP for a single workout.

    Returns ``0.0`` for zero/negative duration, average HR at or below resting
    HR, or a degenerate heart-rate reserve (``max_hr_bpm <= rhr_bpm``) rather
    than raising. Use :func:`score_strain` for validated scoring.
    """
    reserve = max_hr_bpm - rhr_bpm
    if duration_min <= 0 or reserve <= 0 or avg_hr_bpm <= rhr_bpm:
        return 0.0
    hr_ratio = clamp((avg_hr_bpm - rhr_bpm) / reserve, 0.0, 1.0)
    return duration_min * hr_ratio * TRIMP_SCALE * math.exp(TRIMP_EXP_CONSTANT * hr_ratio)


def daily_trimp(
    workouts: Sequence[WorkoutLike],
    rhr_bpm: float = DEFAULT_RHR_BPM,
    max_hr_bpm: float = DEFAULT_MAX_HR_BPM,
) -> float:
    """Raw (unrounded) summed TRIMP for one day's workouts (``0.0`` if none)."""
    return sum(
        (workout_trimp(w.duration_min, w.avg_hr_bpm, rhr_bpm, max_hr_bpm) for w in workouts),
        0.0,
    )


def score_strain(
    workouts: Sequence[WorkoutLike],
    rhr_bpm: float = DEFAULT_RHR_BPM,
    max_hr_bpm: float = DEFAULT_MAX_HR_BPM,
) -> StrainResult:
    """Day strain 0.0-21.0 from log-mapped summed Banister TRIMP."""
    if not _all_finite(
        rhr_bpm, max_hr_bpm, *(v for w in workouts for v in (w.duration_min, w.avg_hr_bpm))
    ):
        return StrainResult(None, None, "invalid_data", NON_FINITE_DETAIL)
    if max_hr_bpm <= rhr_bpm or rhr_bpm <= 0:
        return StrainResult(
            None,
            None,
            "invalid_data",
            "Heart-rate bounds invalid: require 0 < resting HR < max HR.",
        )
    for w in workouts:
        if w.duration_min < 0 or w.avg_hr_bpm <= 0:
            return StrainResult(
                None,
                None,
                "invalid_data",
                "Workout invalid: duration must be >= 0 and average HR must be > 0.",
            )

    raw_total_trimp = daily_trimp(workouts, rhr_bpm, max_hr_bpm)
    raw_strain = STRAIN_MULTIPLIER * math.log(1.0 + raw_total_trimp / STRAIN_TRIMP_DIVISOR)
    return StrainResult(
        value=round(clamp(raw_strain, 0.0, STRAIN_MAX), 1),
        total_trimp=round(raw_total_trimp, 2),
        status="ok",
        detail=None,
    )


# --- 3. Recovery -----------------------------------------------------------------


def recovery_zone(value: int) -> RecoveryZone:
    if value >= 67:
        return "green"
    if value >= 34:
        return "yellow"
    return "red"


def score_recovery(
    hrv_today: float | None,
    rhr_today: float | None,
    sleep_score: float | None,
    hrv_baseline: Sequence[float],
    rhr_baseline: Sequence[float],
) -> RecoveryResult:
    """Recovery 0-100 from HRV/RHR z-scores vs. a 30-day prior baseline and sleep."""
    if hrv_today is None or rhr_today is None or sleep_score is None:
        missing = [
            name
            for name, v in (("HRV", hrv_today), ("resting HR", rhr_today), ("sleep score", sleep_score))
            if v is None
        ]
        return RecoveryResult(
            None, None, "missing_data", f"Missing for this date: {', '.join(missing)}."
        )
    if not _all_finite(hrv_today, rhr_today, sleep_score, *hrv_baseline, *rhr_baseline):
        return RecoveryResult(None, None, "invalid_data", NON_FINITE_DETAIL)
    if (
        hrv_today <= 0
        or rhr_today <= 0
        or any(v <= 0 for v in hrv_baseline)
        or any(v <= 0 for v in rhr_baseline)
    ):
        return RecoveryResult(
            None, None, "invalid_data", "HRV and resting HR values must be > 0."
        )
    if len(hrv_baseline) < MIN_BASELINE_DAYS or len(rhr_baseline) < MIN_BASELINE_DAYS:
        return RecoveryResult(
            None,
            None,
            "insufficient_baseline",
            f"Need at least {MIN_BASELINE_DAYS} baseline days in the prior "
            f"{BASELINE_WINDOW_DAYS} days (have HRV={len(hrv_baseline)}, "
            f"RHR={len(rhr_baseline)}).",
        )

    hrv_mean = fmean(hrv_baseline)
    hrv_sd = max(pstdev(hrv_baseline), HRV_STD_FLOOR)
    rhr_mean = fmean(rhr_baseline)
    rhr_sd = max(pstdev(rhr_baseline), RHR_STD_FLOOR)

    z_hrv = clamp((hrv_today - hrv_mean) / hrv_sd, -Z_CLAMP, Z_CLAMP)
    z_rhr = clamp((rhr_mean - rhr_today) / rhr_sd, -Z_CLAMP, Z_CLAMP)

    hrv_sub = clamp(50.0 + 20.0 * z_hrv, 0.0, 100.0)
    rhr_sub = clamp(50.0 + 20.0 * z_rhr, 0.0, 100.0)
    sleep_sub = clamp(float(sleep_score), 0.0, 100.0)

    raw = 0.50 * hrv_sub + 0.25 * rhr_sub + 0.25 * sleep_sub
    value = round(clamp(raw, 0.0, 100.0))
    return RecoveryResult(value, recovery_zone(value), "ok", None)


# --- 4. ACWR -------------------------------------------------------------------


def acwr_zone(value: float) -> AcwrZone:
    if value < 0.80:
        return "undertraining"
    if value <= 1.30:
        return "sweet_spot"
    if value <= 1.50:
        return "caution"
    return "high_risk"


def score_acwr(daily_loads: Sequence[float]) -> AcwrResult:
    """Coupled rolling-average ACWR: 7-day mean / 28-day mean of daily TRIMP.

    ``daily_loads`` is ordered oldest -> newest and ends on the target date.
    """
    if not _all_finite(*daily_loads):
        return AcwrResult(None, None, None, None, "invalid_data", NON_FINITE_DETAIL)
    if any(load < 0 for load in daily_loads):
        return AcwrResult(
            None, None, None, None, "invalid_data", "Daily loads must be >= 0."
        )
    if len(daily_loads) < CHRONIC_WINDOW_DAYS:
        return AcwrResult(
            None,
            None,
            None,
            None,
            "insufficient_baseline",
            f"Need {CHRONIC_WINDOW_DAYS} days of history (have {len(daily_loads)}).",
        )

    acute = sum(daily_loads[-ACUTE_WINDOW_DAYS:]) / float(ACUTE_WINDOW_DAYS)
    chronic = sum(daily_loads[-CHRONIC_WINDOW_DAYS:]) / float(CHRONIC_WINDOW_DAYS)
    if chronic == 0.0:
        return AcwrResult(
            None,
            None,
            round(acute, 2),
            0.0,
            "zero_chronic_load",
            f"No training load in the last {CHRONIC_WINDOW_DAYS} days.",
        )

    value = round(acute / chronic, 2)
    return AcwrResult(
        value=value,
        zone=acwr_zone(value),
        acute_load=round(acute, 2),
        chronic_load=round(chronic, 2),
        status="ok",
        detail=None,
    )

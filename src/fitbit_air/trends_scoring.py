"""Pure trend bucketing, Weekly Target Cardio Load and period-comparison helpers (Slice 9).

Like :mod:`fitbit_air.scoring`, this module is stdlib-only (plus ``fitbit_air.scoring``) and
performs zero I/O: no database, filesystem, clock, environment, or network access. Every
helper is deterministic and never raises on missing, non-finite, or degenerate inputs.
Missing days are always ``None`` -- never a fake ``0``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import fmean
from typing import Literal

from fitbit_air import scoring

TrendMetricKey = Literal[
    "recovery",
    "readiness",
    "strain",
    "sleep_score",
    "sleep_duration",
    "hrv",
    "rhr",
    "azm",
    "steps",
    "workouts_count",
    "workouts_minutes",
    "vo2max",
]
TrendRangeKey = Literal["week", "month", "6m"]
ChartType = Literal["line", "bar"]
Granularity = Literal["daily", "weekly"]
TrendStatus = Literal["ok", "missing_data"]
PeriodType = Literal["weekly", "monthly"]
CardioLoadStatus = Literal["below", "in", "above", "insufficient_data", "invalid_data"]

# --- A. Metric catalog -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TrendMetricSpec:
    key: TrendMetricKey
    label: str
    unit: str
    chart_type: ChartType
    decimals: int


TREND_METRICS: dict[str, TrendMetricSpec] = {
    spec.key: spec
    for spec in (
        TrendMetricSpec("recovery", "Recovery", "score", "line", 1),
        TrendMetricSpec("readiness", "Readiness", "score", "line", 1),
        TrendMetricSpec("strain", "Strain", "strain", "bar", 1),
        TrendMetricSpec("sleep_score", "Sleep Score", "score", "line", 1),
        TrendMetricSpec("sleep_duration", "Sleep Duration", "hr", "bar", 2),
        TrendMetricSpec("hrv", "HRV", "ms", "line", 1),
        TrendMetricSpec("rhr", "Resting HR", "bpm", "line", 1),
        TrendMetricSpec("azm", "Active Zone Minutes", "min", "bar", 1),
        TrendMetricSpec("steps", "Steps", "steps", "bar", 0),
        TrendMetricSpec("workouts_count", "Workouts", "workouts", "bar", 1),
        TrendMetricSpec("workouts_minutes", "Workout Minutes", "min", "bar", 1),
        TrendMetricSpec("vo2max", "VO2 Max", "mL/kg/min", "line", 1),
    )
}
TREND_METRIC_KEYS: tuple[str, ...] = tuple(TREND_METRICS)
TREND_RANGE_KEYS: tuple[str, ...] = ("week", "month", "6m")

VO2MAX_MISSING_DETAIL = (
    "No VO2 max data recorded in this window (requires synced GPS runs or daily-vo2-max permission)."
)


def missing_data_detail(metric: str) -> str:
    """Plain-language ``detail`` for a ``missing_data`` trend."""
    if metric == "vo2max":
        return VO2MAX_MISSING_DETAIL
    spec = TREND_METRICS.get(metric)
    label = spec.label if spec is not None else metric
    return f"No {label} data recorded in this window."


# --- B. Window bounds & trend bucketing ------------------------------------------------------

WEEK_DAYS = 7
MONTH_DAYS = 30
SIX_MONTH_WEEKS = 26
SIX_MONTH_DAYS = SIX_MONTH_WEEKS * WEEK_DAYS  # 182

_RANGE_DAYS: dict[str, int] = {"week": WEEK_DAYS, "month": MONTH_DAYS, "6m": SIX_MONTH_DAYS}


@dataclass(frozen=True, slots=True)
class TrendBucket:
    bucket_start: str
    bucket_end: str
    value: float | None
    sample_days: int


@dataclass(frozen=True, slots=True)
class TrendSummary:
    average: float | None
    min: float | None
    max: float | None
    latest: float | None
    latest_date: str | None
    non_null_days: int
    total_days: int


@dataclass(frozen=True, slots=True)
class TrendSeriesResult:
    range: TrendRangeKey
    granularity: Granularity
    start_date: str
    end_date: str
    status: TrendStatus
    summary: TrendSummary
    points: list[TrendBucket]


def _round_val(x: float, decimals: int) -> float:
    """``round(x, decimals)`` with ``-0.0`` normalized to ``0.0``."""
    v = round(float(x), decimals)
    return 0.0 if v == 0 else float(v)


def _finite_or_none(value: float | None) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def trend_window_bounds(end_date: date, range_key: TrendRangeKey) -> tuple[date, date]:
    """Inclusive ``(start, end)`` for ``week`` (7d), ``month`` (30d) or ``6m`` (182d)."""
    days = _RANGE_DAYS.get(range_key, WEEK_DAYS)
    return end_date - timedelta(days=days - 1), end_date


def build_trend_series(
    start_date: date,
    end_date: date,
    range_key: TrendRangeKey,
    daily_values: Mapping[date, float | None],
    *,
    decimals: int,
) -> TrendSeriesResult:
    """Bucket daily values into 7/30 daily points or 26 weekly (non-null mean) points."""
    total_days = max((end_date - start_date).days + 1, 0)
    days = [start_date + timedelta(days=i) for i in range(total_days)]
    values = [_finite_or_none(daily_values.get(d)) for d in days]

    observed = [(d, v) for d, v in zip(days, values, strict=True) if v is not None]
    non_null = [v for _, v in observed]
    if not non_null:
        summary = TrendSummary(None, None, None, None, None, 0, total_days)
        status: TrendStatus = "missing_data"
    else:
        last_date, last_val = observed[-1]
        summary = TrendSummary(
            average=_round_val(fmean(non_null), decimals),
            min=_round_val(min(non_null), decimals),
            max=_round_val(max(non_null), decimals),
            latest=_round_val(last_val, decimals),
            latest_date=last_date.isoformat(),
            non_null_days=len(non_null),
            total_days=total_days,
        )
        status = "ok"

    points: list[TrendBucket] = []
    if range_key == "6m":
        granularity: Granularity = "weekly"
        by_day = dict(zip(days, values, strict=True))
        for i in range(SIX_MONTH_WEEKS):
            b_start = start_date + timedelta(days=WEEK_DAYS * i)
            b_end = b_start + timedelta(days=WEEK_DAYS - 1)
            vals = [
                v
                for k in range(WEEK_DAYS)
                if (v := by_day.get(b_start + timedelta(days=k))) is not None
            ]
            if not vals:
                points.append(TrendBucket(b_start.isoformat(), b_end.isoformat(), None, 0))
            else:
                points.append(
                    TrendBucket(
                        b_start.isoformat(),
                        b_end.isoformat(),
                        _round_val(fmean(vals), decimals),
                        len(vals),
                    )
                )
    else:
        granularity = "daily"
        for d, v in zip(days, values, strict=True):
            iso = d.isoformat()
            if v is None:
                points.append(TrendBucket(iso, iso, None, 0))
            else:
                points.append(TrendBucket(iso, iso, _round_val(v, decimals), 1))

    return TrendSeriesResult(
        range=range_key,
        granularity=granularity,
        start_date=start_date.isoformat(),
        end_date=end_date.isoformat(),
        status=status,
        summary=summary,
        points=points,
    )


# --- C. Weekly Target Cardio Load ---------------------------------------------------------------

CARDIO_LOAD_BASELINE_WEEKS = 4
CARDIO_LOAD_MIN_PRIOR_WEEKS = 2
CARDIO_LOAD_MIN_WEEK_TRACKED_DAYS = 4
CARDIO_LOAD_BAND_LOW_RATIO = 0.85
CARDIO_LOAD_BAND_HIGH_RATIO = 1.15
CARDIO_LOAD_WINDOW_DAYS = (CARDIO_LOAD_BASELINE_WEEKS + 1) * WEEK_DAYS  # 35
CARDIO_LOAD_UNIT = "trimp"


@dataclass(frozen=True, slots=True)
class CardioLoadTargetResult:
    status: CardioLoadStatus
    actual_load: float | None
    target_low: float | None
    target_high: float | None
    baseline_weekly_load: float | None
    prior_weeks_counted: int
    current_week_days: int
    detail: str | None = None
    unit: str = CARDIO_LOAD_UNIT


def score_weekly_cardio_load(daily_loads: Sequence[float | None]) -> CardioLoadTargetResult:
    """Current-week summed Banister TRIMP vs. an 85-115% band of the prior 4-week weekly mean.

    ``daily_loads`` is ordered oldest -> newest ending on the target date (standard length 35):
    ``None`` = untracked day, ``0.0`` = tracked rest day, ``> 0`` = daily TRIMP
    (:func:`fitbit_air.scoring.daily_trimp`).
    """
    loads = list(daily_loads)
    for v in loads:
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v) or v < 0.0:
            return CardioLoadTargetResult(
                status="invalid_data",
                actual_load=None,
                target_low=None,
                target_high=None,
                baseline_weekly_load=None,
                prior_weeks_counted=0,
                current_week_days=0,
                detail="Daily cardio loads must be finite numbers >= 0.",
            )

    current_slice = loads[-WEEK_DAYS:]
    current_vals = [float(v) for v in current_slice if v is not None]
    current_week_days = len(current_vals)
    actual_load = None if current_week_days == 0 else round(sum(current_vals), 1)

    prior_all = loads[:-WEEK_DAYS] if len(loads) > WEEK_DAYS else []
    valid_prior_weeks: list[float] = []
    for k in range(1, CARDIO_LOAD_BASELINE_WEEKS + 1):
        hi = len(prior_all) - WEEK_DAYS * (k - 1)
        if hi <= 0:
            break
        lo = max(0, hi - WEEK_DAYS)
        tracked = [float(v) for v in prior_all[lo:hi] if v is not None]
        if len(tracked) >= CARDIO_LOAD_MIN_WEEK_TRACKED_DAYS:
            valid_prior_weeks.append(sum(tracked) * (float(WEEK_DAYS) / len(tracked)))
    prior_weeks_counted = len(valid_prior_weeks)

    if current_week_days == 0:
        return CardioLoadTargetResult(
            status="insufficient_data",
            actual_load=None,
            target_low=None,
            target_high=None,
            baseline_weekly_load=None,
            prior_weeks_counted=prior_weeks_counted,
            current_week_days=0,
            detail="No tracked days in the current week.",
        )
    if prior_weeks_counted < CARDIO_LOAD_MIN_PRIOR_WEEKS:
        return CardioLoadTargetResult(
            status="insufficient_data",
            actual_load=actual_load,
            target_low=None,
            target_high=None,
            baseline_weekly_load=None,
            prior_weeks_counted=prior_weeks_counted,
            current_week_days=current_week_days,
            detail=(
                f"Need at least {CARDIO_LOAD_MIN_PRIOR_WEEKS} prior weeks of tracked history "
                f"(with >= {CARDIO_LOAD_MIN_WEEK_TRACKED_DAYS} tracked days each) to compute a "
                f"cardio load target (have {prior_weeks_counted})."
            ),
        )

    baseline = fmean(valid_prior_weeks)
    if baseline <= 0.0:
        return CardioLoadTargetResult(
            status="insufficient_data",
            actual_load=actual_load,
            target_low=None,
            target_high=None,
            baseline_weekly_load=0.0,
            prior_weeks_counted=prior_weeks_counted,
            current_week_days=current_week_days,
            detail="No training load recorded in the prior 4 weeks to establish a target band.",
        )

    baseline_weekly_load = round(baseline, 1)
    target_low = round(baseline * CARDIO_LOAD_BAND_LOW_RATIO, 1)
    target_high = round(baseline * CARDIO_LOAD_BAND_HIGH_RATIO, 1)
    assert actual_load is not None  # current_week_days > 0
    status: CardioLoadStatus
    if actual_load < target_low:
        status = "below"
    elif actual_load > target_high:
        status = "above"
    else:
        status = "in"
    return CardioLoadTargetResult(
        status=status,
        actual_load=actual_load,
        target_low=target_low,
        target_high=target_high,
        baseline_weekly_load=baseline_weekly_load,
        prior_weeks_counted=prior_weeks_counted,
        current_week_days=current_week_days,
        detail=None,
    )


# --- D. Period rollup & comparison -------------------------------------------------------------

REPORT_WEEK_DAYS = WEEK_DAYS
REPORT_MONTH_DAYS = MONTH_DAYS


@dataclass(frozen=True, slots=True)
class PeriodMetricComparison:
    average: float | None
    previous_average: float | None
    change: float | None
    unit: str
    days_with_data: int
    previous_days_with_data: int
    status: TrendStatus


def report_period_bounds(
    end_date: date, period_type: PeriodType
) -> tuple[date, date, date, date]:
    """``(start, end, previous_start, previous_end)``: 7d vs prior 7d, or 30d vs prior 30d."""
    days = REPORT_MONTH_DAYS if period_type == "monthly" else REPORT_WEEK_DAYS
    start = end_date - timedelta(days=days - 1)
    previous_end = start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=days - 1)
    return start, end_date, previous_start, previous_end


def summarize_period_comparison(
    current_values: Sequence[float | None],
    previous_values: Sequence[float | None],
    *,
    unit: str,
    decimals: int,
) -> PeriodMetricComparison:
    """Non-null means of each period and their signed rounded change (``None`` when one-sided)."""
    cur = [v for v in (_finite_or_none(x) for x in current_values) if v is not None]
    prev = [v for v in (_finite_or_none(x) for x in previous_values) if v is not None]
    average = None if not cur else _round_val(fmean(cur), decimals)
    previous_average = None if not prev else _round_val(fmean(prev), decimals)
    change = (
        _round_val(average - previous_average, decimals)
        if average is not None and previous_average is not None
        else None
    )
    return PeriodMetricComparison(
        average=average,
        previous_average=previous_average,
        change=change,
        unit=unit,
        days_with_data=len(cur),
        previous_days_with_data=len(prev),
        status="ok" if average is not None else "missing_data",
    )


def daily_trimp_or_none(
    workouts: Sequence[scoring.WorkoutLike],
    rhr_bpm: float,
    max_hr_bpm: float,
    *,
    tracked: bool,
) -> float | None:
    """Raw daily Banister TRIMP (same as ``score_strain``/``score_acwr``) or ``None`` if untracked."""
    if not tracked:
        return None
    return scoring.daily_trimp(workouts, rhr_bpm, max_hr_bpm)

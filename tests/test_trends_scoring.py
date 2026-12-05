"""Pure Slice 9 trend bucketing, Weekly Target Cardio Load and period comparison (AC-3)."""

from __future__ import annotations

import ast
import math
from datetime import date, timedelta
from pathlib import Path

import pytest

from fitbit_air import trends_scoring as ts
from fitbit_air.trends_scoring import (
    TrendBucket,
    build_trend_series,
    report_period_bounds,
    score_weekly_cardio_load,
    summarize_period_comparison,
    trend_window_bounds,
)

MODULE_PATH = Path(ts.__file__)
ALLOWED_IMPORTS = {
    "__future__",
    "math",
    "collections.abc",
    "dataclasses",
    "datetime",
    "statistics",
    "typing",
    "fitbit_air",
    "fitbit_air.scoring",
}


# --- Pure-module guard ------------------------------------------------------------------------


def test_module_imports_only_stdlib_and_scoring() -> None:
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module is not None
            imported.add(node.module)
            if node.module == "fitbit_air":
                assert [a.name for a in node.names] == ["scoring"]
    assert imported <= ALLOWED_IMPORTS, imported - ALLOWED_IMPORTS


def test_module_has_no_io_or_clock_calls() -> None:
    source = MODULE_PATH.read_text(encoding="utf-8")
    for forbidden in (
        "sqlite3",
        "fastapi",
        "httpx",
        "import os",
        "os.environ",
        "date.today",
        "datetime.now",
        "open(",
        "Path(",
        "time.time",
    ):
        assert forbidden not in source, forbidden


# --- Window bounds ---------------------------------------------------------------------------------


def test_trend_window_bounds() -> None:
    end = date(2026, 3, 1)
    assert trend_window_bounds(end, "week") == (date(2026, 2, 23), end)
    assert trend_window_bounds(end, "month") == (date(2026, 1, 31), end)
    assert trend_window_bounds(end, "6m") == (date(2025, 9, 1), end)
    assert ts.SIX_MONTH_DAYS == 182 and ts.SIX_MONTH_WEEKS == 26


# --- build_trend_series ----------------------------------------------------------------------------


def test_week_series_keeps_missing_days_none_never_zero() -> None:
    start, end = trend_window_bounds(date(2026, 3, 1), "week")
    values = {start: 72.0, start + timedelta(days=2): 62.0, end: 80.0}
    series = build_trend_series(start, end, "week", values, decimals=1)
    assert series.granularity == "daily"
    assert series.status == "ok"
    assert len(series.points) == 7
    assert series.points[0] == TrendBucket("2026-02-23", "2026-02-23", 72.0, 1)
    assert series.points[1] == TrendBucket("2026-02-24", "2026-02-24", None, 0)
    assert [p.value for p in series.points] == [72.0, None, 62.0, None, None, None, 80.0]
    assert series.summary.non_null_days == 3
    assert series.summary.total_days == 7
    assert series.summary.average == 71.3
    assert series.summary.min == 62.0
    assert series.summary.max == 80.0
    assert series.summary.latest == 80.0
    assert series.summary.latest_date == "2026-03-01"


def test_month_series_has_30_daily_points_and_latest_is_last_non_null() -> None:
    start, end = trend_window_bounds(date(2026, 3, 1), "month")
    values = {start + timedelta(days=i): float(i) for i in range(0, 25)}
    values[end] = None
    series = build_trend_series(start, end, "month", values, decimals=1)
    assert len(series.points) == 30
    assert all(p.bucket_start == p.bucket_end for p in series.points)
    assert series.summary.latest == 24.0
    assert series.summary.latest_date == (start + timedelta(days=24)).isoformat()
    assert series.summary.non_null_days == 25
    assert series.summary.total_days == 30
    assert series.points[-1].value is None and series.points[-1].sample_days == 0


def test_six_month_series_26_weekly_buckets_worked_example() -> None:
    start, end = trend_window_bounds(date(2026, 3, 1), "6m")
    assert start == date(2025, 9, 1)
    week0 = [70.0, None, 80.0, None, None, 90.0, None]
    values = {start + timedelta(days=i): v for i, v in enumerate(week0)}
    # Week 1 entirely missing; week 25 fully tracked.
    for k in range(7):
        values[start + timedelta(days=175 + k)] = 10.0 + k
    series = build_trend_series(start, end, "6m", values, decimals=1)
    assert series.granularity == "weekly"
    assert series.summary.total_days == 182
    assert len(series.points) == 26
    assert (series.points[0].bucket_start, series.points[0].bucket_end) == ("2025-09-01", "2025-09-07")
    assert (series.points[25].bucket_start, series.points[25].bucket_end) == ("2026-02-23", "2026-03-01")
    # Non-null denominator: mean(70, 80, 90) = 80.0, not 240 / 7 = 34.3.
    assert series.points[0].value == 80.0 and series.points[0].sample_days == 3
    # All-null bucket stays None (never 0.0).
    assert series.points[1].value is None and series.points[1].sample_days == 0
    assert series.points[25].value == 13.0 and series.points[25].sample_days == 7
    # Summary uses daily observations, not bucket means.
    assert series.summary.non_null_days == 10
    assert series.summary.average == round((70 + 80 + 90 + sum(10.0 + k for k in range(7))) / 10, 1)
    # Contiguous buckets.
    for a, b in zip(series.points, series.points[1:], strict=False):
        assert date.fromisoformat(b.bucket_start) == date.fromisoformat(a.bucket_end) + timedelta(days=1)


def test_empty_dataset_is_missing_data() -> None:
    start, end = trend_window_bounds(date(2026, 3, 1), "week")
    series = build_trend_series(start, end, "week", {}, decimals=1)
    assert series.status == "missing_data"
    assert len(series.points) == 7
    assert all(p.value is None and p.sample_days == 0 for p in series.points)
    assert series.summary.non_null_days == 0
    assert series.summary.total_days == 7
    assert series.summary.average is None
    assert series.summary.min is None and series.summary.max is None
    assert series.summary.latest is None and series.summary.latest_date is None


def test_empty_six_month_dataset_all_none_buckets() -> None:
    start, end = trend_window_bounds(date(2026, 3, 1), "6m")
    series = build_trend_series(start, end, "6m", {}, decimals=1)
    assert series.status == "missing_data"
    assert len(series.points) == 26
    assert all(p.value is None and p.sample_days == 0 for p in series.points)


def test_non_finite_values_are_treated_as_missing() -> None:
    start, end = trend_window_bounds(date(2026, 3, 1), "week")
    values = {start: math.nan, start + timedelta(days=1): math.inf, end: 5.0}
    series = build_trend_series(start, end, "week", values, decimals=1)
    assert [p.value for p in series.points] == [None, None, None, None, None, None, 5.0]
    assert series.summary.non_null_days == 1


def test_rounding_decimals_and_negative_zero() -> None:
    start, end = trend_window_bounds(date(2026, 3, 1), "week")
    series = build_trend_series(start, end, "week", {start: 7.345, end: -0.0001}, decimals=2)
    assert series.points[0].value == round(7.345, 2)
    assert series.points[-1].value == 0.0
    assert math.copysign(1.0, series.points[-1].value) == 1.0
    steps = build_trend_series(start, end, "week", {end: 10234.6}, decimals=0)
    assert steps.points[-1].value == 10235.0


# --- score_weekly_cardio_load worked examples -----------------------------------------------------

N = None
CARDIO_CASES = [
    # (id, prior, current, baseline, low, high, actual, prior_weeks, status)
    ("in_center", [30.0] * 7 + [40.0] * 7 + [50.0] * 7 + [40.0] * 7, [40.0] * 7, 280.0, 238.0, 322.0, 280.0, 4, "in"),
    ("in_low_edge", [40.0] * 28, [34.0] * 7, 280.0, 238.0, 322.0, 238.0, 4, "in"),
    ("in_high_edge", [40.0] * 28, [46.0] * 7, 280.0, 238.0, 322.0, 322.0, 4, "in"),
    ("below", [40.0] * 28, [30.0] * 7, 280.0, 238.0, 322.0, 210.0, 4, "below"),
    ("above", [40.0] * 28, [50.0] * 7, 280.0, 238.0, 322.0, 350.0, 4, "above"),
    (
        "two_weeks_partial",
        [N] * 14 + [40.0] * 5 + [N] * 2 + [40.0] * 7,
        [40.0] * 7,
        280.0,
        238.0,
        322.0,
        280.0,
        2,
        "in",
    ),
    ("one_prior_week", [40.0] * 7, [40.0] * 7, None, None, None, 280.0, 1, "insufficient_data"),
    ("sparse_prior_weeks", ([40.0] * 3 + [N] * 4) * 4, [40.0] * 7, None, None, None, 280.0, 0, "insufficient_data"),
    ("zero_prior_load", [0.0] * 28, [40.0] * 7, 0.0, None, None, 280.0, 4, "insufficient_data"),
    ("empty_current_week", [40.0] * 28, [N] * 7, None, None, None, None, 4, "insufficient_data"),
    ("negative_input", [40.0] * 27 + [-1.0], [40.0] * 7, None, None, None, None, 0, "invalid_data"),
]


@pytest.mark.parametrize(
    ("case", "prior", "current", "baseline", "low", "high", "actual", "prior_weeks", "status"),
    CARDIO_CASES,
    ids=[c[0] for c in CARDIO_CASES],
)
def test_weekly_cardio_load_worked_examples(
    case, prior, current, baseline, low, high, actual, prior_weeks, status
) -> None:
    result = score_weekly_cardio_load(prior + current)
    assert result.status == status
    assert result.baseline_weekly_load == baseline
    assert result.target_low == low
    assert result.target_high == high
    assert result.actual_load == actual
    assert result.prior_weeks_counted == prior_weeks
    assert result.unit == "trimp"
    if status in ("below", "in", "above"):
        assert result.detail is None
        assert result.current_week_days == 7
    else:
        assert result.detail


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, -0.5])
def test_weekly_cardio_load_invalid_inputs(bad: float) -> None:
    for loads in ([40.0] * 28 + [40.0] * 6 + [bad], [bad] + [40.0] * 34):
        result = score_weekly_cardio_load(loads)
        assert result.status == "invalid_data"
        assert result.actual_load is None and result.target_low is None and result.target_high is None
        assert result.baseline_weekly_load is None
        assert result.prior_weeks_counted == 0 and result.current_week_days == 0
        assert result.detail == "Daily cardio loads must be finite numbers >= 0."


def test_weekly_cardio_load_insufficient_details() -> None:
    assert score_weekly_cardio_load([40.0] * 28 + [N] * 7).detail == "No tracked days in the current week."
    one = score_weekly_cardio_load([40.0] * 14)
    assert one.detail == (
        "Need at least 2 prior weeks of tracked history (with >= 4 tracked days each) "
        "to compute a cardio load target (have 1)."
    )
    zero = score_weekly_cardio_load([0.0] * 28 + [10.0] * 7)
    assert zero.detail == "No training load recorded in the prior 4 weeks to establish a target band."
    assert zero.baseline_weekly_load == 0.0


def test_weekly_cardio_load_degenerate_inputs_never_raise() -> None:
    assert score_weekly_cardio_load([]).status == "insufficient_data"
    short = score_weekly_cardio_load([10.0, 20.0])
    assert short.status == "insufficient_data" and short.actual_load == 30.0
    assert short.current_week_days == 2


def test_weekly_cardio_load_partial_week_normalization_and_rest_days() -> None:
    # Tracked rest days (0.0) count toward the 4-day minimum; untracked days (None) do not.
    prior = ([70.0, 0.0, 70.0, 0.0, N, N, N]) * 4
    result = score_weekly_cardio_load(prior + [35.0] * 4 + [N] * 3)
    # Each prior week: 140 * 7/4 = 245.0.
    assert result.baseline_weekly_load == 245.0
    assert result.prior_weeks_counted == 4
    assert result.current_week_days == 4
    assert result.actual_load == 140.0
    assert result.status == "below"


# --- Period rollups ------------------------------------------------------------------------------------


def test_report_period_bounds() -> None:
    end = date(2026, 3, 1)
    assert report_period_bounds(end, "weekly") == (
        date(2026, 2, 23),
        end,
        date(2026, 2, 16),
        date(2026, 2, 22),
    )
    assert report_period_bounds(end, "monthly") == (
        date(2026, 1, 31),
        end,
        date(2026, 1, 1),
        date(2026, 1, 30),
    )


def test_summarize_period_comparison_basic() -> None:
    cmp = summarize_period_comparison([70.0, None, 80.0], [60.0, 70.0], unit="score", decimals=1)
    assert cmp.average == 75.0
    assert cmp.previous_average == 65.0
    assert cmp.change == 10.0
    assert cmp.days_with_data == 2 and cmp.previous_days_with_data == 2
    assert cmp.status == "ok" and cmp.unit == "score"


def test_summarize_period_comparison_negative_zero_and_one_sided() -> None:
    flat = summarize_period_comparison([7.1], [7.1000001], unit="hr", decimals=2)
    assert flat.change == 0.0 and math.copysign(1.0, flat.change) == 1.0

    only_current = summarize_period_comparison([5.0, math.nan], [None, math.inf], unit="ms", decimals=1)
    assert only_current.average == 5.0 and only_current.previous_average is None
    assert only_current.change is None and only_current.status == "ok"
    assert only_current.days_with_data == 1 and only_current.previous_days_with_data == 0

    only_previous = summarize_period_comparison([], [5.0], unit="ms", decimals=1)
    assert only_previous.average is None and only_previous.previous_average == 5.0
    assert only_previous.change is None and only_previous.status == "missing_data"


def test_metric_catalog() -> None:
    assert ts.TREND_METRIC_KEYS == (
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
    )
    assert ts.TREND_METRICS["sleep_duration"].decimals == 2
    assert ts.TREND_METRICS["steps"].decimals == 0
    assert ts.TREND_METRICS["vo2max"].unit == "mL/kg/min"
    assert {k for k, s in ts.TREND_METRICS.items() if s.chart_type == "line"} == {
        "recovery",
        "readiness",
        "sleep_score",
        "hrv",
        "rhr",
        "vo2max",
    }

"""Pinned worked examples and edge cases for fitbit_air.scoring (AC-3, AC-4, AC-5)."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

import fitbit_air.scoring as scoring
from fitbit_air.scoring import (
    WorkoutLoadInput as W,
    clamp,
    score_acwr,
    score_recovery,
    score_sleep,
    score_strain,
    workout_trimp,
)

HRV_B = [50.0, 54.0, 54.0, 58.0, 58.0, 62.0, 62.0, 66.0, 66.0, 70.0]
RHR_B = [50.0, 52.0, 52.0, 54.0, 54.0, 56.0, 56.0, 58.0, 58.0, 60.0]


# --- AC-3: purity ------------------------------------------------------------------


def test_scoring_module_is_stdlib_only_and_io_free() -> None:
    source = Path(scoring.__file__).read_text()
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module.split(".")[0])
    imported.discard("__future__")
    assert imported <= set(sys.stdlib_module_names), imported
    forbidden_modules = {"sqlite3", "fastapi", "os", "pathlib", "io", "socket", "urllib", "datetime", "time"}
    assert not imported & forbidden_modules

    called = {
        (n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", None))
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
    }
    assert not called & {"open", "today", "now", "getenv", "connect", "read_text"}


def test_clamp() -> None:
    assert clamp(-1.0, 0.0, 1.0) == 0.0
    assert clamp(2.0, 0.0, 1.0) == 1.0
    assert clamp(0.5, 0.0, 1.0) == 0.5


# --- Sleep ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("in_bed", "asleep", "need", "expected"),
    [
        pytest.param(460, 420, 480, (89, "ok"), id="solid-night"),
        pytest.param(360, 300, 480, (69, "ok"), id="short-night"),
        pytest.param(500, 540, 480, (100, "ok"), id="clamped-oversleep"),
        pytest.param(480, 0, 480, (0, "ok"), id="zero-asleep"),
        pytest.param(0, 0, 480, (None, "invalid_data"), id="zero-in-bed"),
        pytest.param(None, None, 480, (None, "missing_data"), id="missing-record"),
    ],
)
def test_sleep_worked_examples(in_bed, asleep, need, expected) -> None:
    result = score_sleep(in_bed, asleep, need)
    assert (result.value, result.status) == expected
    if result.status == "ok":
        assert result.detail is None
        assert isinstance(result.value, int)
    else:
        assert isinstance(result.detail, str) and result.detail


@pytest.mark.parametrize(
    ("in_bed", "asleep", "need", "status"),
    [
        (None, 400, 480, "missing_data"),
        (450, None, 480, "missing_data"),
        (None, 400, 0, "missing_data"),  # missing takes precedence over invalid
        (-10, 0, 480, "invalid_data"),
        (450, 400, 0, "invalid_data"),
        (450, 400, -480, "invalid_data"),
        (450, -1, 480, "invalid_data"),
    ],
)
def test_sleep_guards(in_bed, asleep, need, status) -> None:
    result = score_sleep(in_bed, asleep, need)
    assert result.value is None
    assert result.status == status


def test_sleep_default_need_is_480() -> None:
    assert score_sleep(460, 420).value == 89


# --- Strain --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("workouts", "rhr", "max_hr", "expected"),
    [
        pytest.param([W(45, 163), W(30, 109)], 55.0, 190.0, (13.3, 123.6, "ok"), id="two-workouts"),
        pytest.param([W(210, 163)], 55.0, 190.0, (21.0, 499.53, "ok"), id="clamped-marathon"),
        pytest.param([], 55.0, 190.0, (0.0, 0.0, "ok"), id="rest-day"),
        pytest.param([W(0, 150), W(30, 50)], 55.0, 190.0, (0.0, 0.0, "ok"), id="zero-dur-below-rhr"),
        pytest.param([W(30, 140)], 190.0, 190.0, (None, None, "invalid_data"), id="invalid-hr-bounds"),
    ],
)
def test_strain_worked_examples(workouts, rhr, max_hr, expected) -> None:
    result = score_strain(workouts, rhr_bpm=rhr, max_hr_bpm=max_hr)
    assert (result.value, result.total_trimp, result.status) == expected
    assert (result.detail is None) == (result.status == "ok")


def test_workout_trimp_intermediates() -> None:
    assert workout_trimp(45, 163, 55.0, 190.0) == pytest.approx(107.0431, abs=1e-4)
    assert workout_trimp(30, 109, 55.0, 190.0) == pytest.approx(16.5539, abs=1e-4)
    assert workout_trimp(210, 163, 55.0, 190.0) == pytest.approx(499.5346, abs=1e-4)
    assert workout_trimp(0, 150, 55.0, 190.0) == 0.0
    assert workout_trimp(30, 50, 55.0, 190.0) == 0.0
    assert workout_trimp(30, 55, 55.0, 190.0) == 0.0


def test_workout_trimp_degenerate_reserve_does_not_raise() -> None:
    assert workout_trimp(30, 140, 190.0, 190.0) == 0.0
    assert workout_trimp(30, 140, 200.0, 190.0) == 0.0


def test_strain_defaults_and_saturation() -> None:
    assert score_strain([W(45, 163), W(30, 109)]).value == 13.3
    # avg HR above max HR clamps hr_ratio to 1.0
    huge = score_strain([W(600, 250)])
    assert huge.value == 21.0 and huge.status == "ok"


@pytest.mark.parametrize(
    ("workouts", "rhr", "max_hr"),
    [
        ([W(30, 140)], 200.0, 190.0),
        ([W(30, 140)], 0.0, 190.0),
        ([W(30, 140)], -5.0, 190.0),
        ([W(-1, 140)], 55.0, 190.0),
        ([W(30, 0)], 55.0, 190.0),
        ([W(30, 140), W(30, -10)], 55.0, 190.0),
    ],
)
def test_strain_invalid_inputs(workouts, rhr, max_hr) -> None:
    result = score_strain(workouts, rhr_bpm=rhr, max_hr_bpm=max_hr)
    assert (result.value, result.total_trimp, result.status) == (None, None, "invalid_data")
    assert result.detail


# --- Recovery ------------------------------------------------------------------------


def test_recovery_baseline_fixtures_are_exact() -> None:
    from statistics import fmean, pstdev

    assert (fmean(HRV_B), pstdev(HRV_B)) == (60.0, 6.0)
    assert (fmean(RHR_B), pstdev(RHR_B)) == (55.0, 3.0)


@pytest.mark.parametrize(
    ("inputs", "hrv_b", "rhr_b", "expected"),
    [
        pytest.param((69, 52, 89), HRV_B, RHR_B, (80, "green", "ok"), id="green-day"),
        pytest.param((48, 61, 69), HRV_B, RHR_B, (25, "red", "ok"), id="red-day"),
        pytest.param((65, 53, 82), [60.0] * 7, [55.0] * 7, (73, "green", "ok"), id="flat-baseline-floor"),
        pytest.param((90, 40, 100), HRV_B, RHR_B, (100, "green", "ok"), id="upper-clamp"),
        pytest.param((30, 75, 0), HRV_B, RHR_B, (0, "red", "ok"), id="lower-clamp"),
        pytest.param((65, 54, 85), HRV_B[:6], RHR_B[:6], (None, None, "insufficient_baseline"), id="no-baseline-yet"),
        pytest.param((None, 54, 85), HRV_B, RHR_B, (None, None, "missing_data"), id="missing-hrv"),
    ],
)
def test_recovery_worked_examples(inputs, hrv_b, rhr_b, expected) -> None:
    hrv, rhr, sleep = inputs
    result = score_recovery(hrv, rhr, sleep, hrv_b, rhr_b)
    assert (result.value, result.zone, result.status) == expected
    assert (result.detail is None) == (result.status == "ok")


def test_recovery_yellow_zone_and_boundaries() -> None:
    assert scoring.recovery_zone(67) == "green"
    assert scoring.recovery_zone(66) == "yellow"
    assert scoring.recovery_zone(34) == "yellow"
    assert scoring.recovery_zone(33) == "red"
    # Baseline-average day with an average night -> 50*0.5 + 50*0.25 + 50*0.25
    result = score_recovery(60, 55, 50, HRV_B, RHR_B)
    assert (result.value, result.zone, result.status) == (50, "yellow", "ok")


@pytest.mark.parametrize(
    "inputs",
    [(None, 54, 85), (65, None, 85), (65, 54, None), (None, None, None)],
)
def test_recovery_missing_inputs(inputs) -> None:
    result = score_recovery(*inputs, HRV_B, RHR_B)
    assert (result.value, result.zone, result.status) == (None, None, "missing_data")


def test_recovery_missing_precedes_insufficient_baseline() -> None:
    result = score_recovery(None, 54, 85, [], [])
    assert result.status == "missing_data"


@pytest.mark.parametrize(
    ("hrv", "rhr", "hrv_b", "rhr_b"),
    [
        (0, 54, HRV_B, RHR_B),
        (65, -1, HRV_B, RHR_B),
        (65, 54, [*HRV_B[:-1], 0.0], RHR_B),
        (65, 54, HRV_B, [*RHR_B[:-1], -3.0]),
        (0, 54, [], []),  # invalid takes precedence over insufficient baseline
    ],
)
def test_recovery_invalid_inputs(hrv, rhr, hrv_b, rhr_b) -> None:
    result = score_recovery(hrv, rhr, 85, hrv_b, rhr_b)
    assert (result.value, result.zone, result.status) == (None, None, "invalid_data")


@pytest.mark.parametrize(
    ("hrv_b", "rhr_b"),
    [([], []), (HRV_B[:6], RHR_B), (HRV_B, RHR_B[:6]), ([60.0], [55.0])],
)
def test_recovery_insufficient_baseline(hrv_b, rhr_b) -> None:
    result = score_recovery(65, 54, 85, hrv_b, rhr_b)
    assert (result.value, result.zone, result.status) == (None, None, "insufficient_baseline")


def test_recovery_exactly_seven_days_is_enough() -> None:
    assert score_recovery(65, 54, 85, HRV_B[:7], RHR_B[:7]).status == "ok"


def test_recovery_flat_baseline_never_divides_by_zero() -> None:
    result = score_recovery(60, 55, 80, [60.0] * 30, [55.0] * 30)
    assert result.status == "ok"
    assert result.value == 58  # 25 + 12.5 + 20 = 57.5 -> round-half-even 58


def test_recovery_sleep_score_is_clamped() -> None:
    hi = score_recovery(60, 55, 150, HRV_B, RHR_B)
    lo = score_recovery(60, 55, -20, HRV_B, RHR_B)
    assert hi.value == score_recovery(60, 55, 100, HRV_B, RHR_B).value
    assert lo.value == score_recovery(60, 55, 0, HRV_B, RHR_B).value


# --- ACWR ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("loads", "acute", "chronic", "expected"),
    [
        pytest.param([80.0] * 21 + [100.0] * 7, 100.0, 85.0, (1.18, "sweet_spot", "ok"), id="sweet-spot"),
        pytest.param([60.0] * 21 + [100.0] * 7, 100.0, 70.0, (1.43, "caution", "ok"), id="caution"),
        pytest.param([60.0] * 21 + [120.0] * 7, 120.0, 75.0, (1.6, "high_risk", "ok"), id="high-risk"),
        pytest.param([100.0] * 21 + [50.0] * 7, 50.0, 87.5, (0.57, "undertraining", "ok"), id="undertraining"),
        pytest.param([0.0] * 28, 0.0, 0.0, (None, None, "zero_chronic_load"), id="zero-chronic"),
        pytest.param([80.0] * 27, None, None, (None, None, "insufficient_baseline"), id="no-baseline"),
    ],
)
def test_acwr_worked_examples(loads, acute, chronic, expected) -> None:
    result = score_acwr(loads)
    assert (result.value, result.zone, result.status) == expected
    assert result.acute_load == acute
    assert result.chronic_load == chronic
    assert (result.detail is None) == (result.status == "ok")


def test_acwr_zone_boundaries() -> None:
    assert scoring.acwr_zone(0.79) == "undertraining"
    assert scoring.acwr_zone(0.80) == "sweet_spot"
    assert scoring.acwr_zone(1.30) == "sweet_spot"
    assert scoring.acwr_zone(1.31) == "caution"
    assert scoring.acwr_zone(1.50) == "caution"
    assert scoring.acwr_zone(1.51) == "high_risk"


def test_acwr_uses_last_28_days_only() -> None:
    result = score_acwr([1000.0] * 10 + [80.0] * 21 + [100.0] * 7)
    assert (result.value, result.acute_load, result.chronic_load) == (1.18, 100.0, 85.0)


def test_acwr_zero_chronic_rounding_and_acute() -> None:
    result = score_acwr([0.0] * 28)
    assert (result.acute_load, result.chronic_load) == (0.0, 0.0)


@pytest.mark.parametrize("loads", [[], [50.0], [80.0] * 27])
def test_acwr_insufficient_baseline(loads) -> None:
    result = score_acwr(loads)
    assert (result.value, result.zone, result.acute_load, result.chronic_load, result.status) == (
        None, None, None, None, "insufficient_baseline",
    )


@pytest.mark.parametrize("loads", [[80.0] * 27 + [-1.0], [-5.0], [-1.0] + [0.0] * 27])
def test_acwr_negative_load_invalid(loads) -> None:
    result = score_acwr(loads)
    assert (result.value, result.zone, result.acute_load, result.chronic_load, result.status) == (
        None, None, None, None, "invalid_data",
    )


# --- Non-finite inputs (NaN / Inf) -> invalid_data, never raise ----------------------

NAN, INF = float("nan"), float("inf")


@pytest.mark.parametrize("bad", [NAN, INF, -INF], ids=["nan", "inf", "-inf"])
def test_non_finite_inputs_return_invalid_data(bad: float) -> None:
    for args in ((bad, 400, 480), (450, bad, 480), (450, 400, bad)):
        assert score_sleep(*args).status == "invalid_data", args
        assert score_sleep(*args).value is None

    for workouts, rhr, max_hr in (
        ([W(bad, 140)], 55.0, 190.0),
        ([W(30, bad)], 55.0, 190.0),
        ([W(30, 140)], bad, 190.0),
        ([W(30, 140)], 55.0, bad),
    ):
        r = score_strain(workouts, rhr, max_hr)
        assert (r.value, r.total_trimp, r.status) == (None, None, "invalid_data")

    for kwargs in (
        {"hrv_today": bad},
        {"rhr_today": bad},
        {"sleep_score": bad},
        {"hrv_baseline": HRV_B[:-1] + [bad]},
        {"rhr_baseline": RHR_B[:-1] + [bad]},
    ):
        args = {
            "hrv_today": 66.0, "rhr_today": 51.0, "sleep_score": 89,
            "hrv_baseline": HRV_B, "rhr_baseline": RHR_B,
        } | kwargs
        r = score_recovery(**args)
        assert (r.value, r.zone, r.status) == (None, None, "invalid_data"), kwargs

    r = score_acwr([50.0] * 27 + [bad])
    assert (r.value, r.zone, r.acute_load, r.chronic_load, r.status) == (
        None, None, None, None, "invalid_data",
    )

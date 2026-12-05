"""Pure Slice 5 scoring: pinned worked examples and crash-safety (AC-3, AC-4)."""

from __future__ import annotations

import ast
import math
from pathlib import Path

import pytest

from fitbit_air import sleep_detail as sd
from fitbit_air.scoring import RecoveryResult
from fitbit_air.sleep_detail import (
    SleepNightInput,
    format_clock_12h,
    format_clock_hhmm,
    format_duration_hm,
    parse_local_clock_minutes,
    score_readiness,
    score_sleep_consistency,
    score_sleep_need_and_debt,
    score_sleep_stages,
    score_vital_metric,
    score_vitals,
    suggest_bedtime,
)

NAN = float("nan")
INF = float("inf")

# --- Purity ------------------------------------------------------------------------

STDLIB_ALLOWED = {
    "__future__",
    "math",
    "collections.abc",
    "dataclasses",
    "datetime",
    "statistics",
    "typing",
    "zoneinfo",
}


def test_sleep_detail_is_pure_stdlib_plus_scoring() -> None:
    source = Path(sd.__file__).read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert imported <= STDLIB_ALLOWED | {"fitbit_air.scoring"}, imported
    for forbidden in ("sqlite3", "fastapi", "httpx", "import os", "date.today", "datetime.now", "open("):
        assert forbidden not in source, forbidden


# --- 1. Sleep stages ------------------------------------------------------------------

STAGE_CASES = [
    ((40, 220, 90, 110), (460, 420, 200), (8.7, 47.8, 19.6, 23.9, 43.5), "ok"),
    ((0, 240, 100, 100), (440, 440, 200), (0.0, 54.5, 22.7, 22.7, 45.5), "ok"),
    ((0, 0, 0, 0), None, None, "missing_data"),
    ((None, None, None, None), None, None, "missing_data"),
    ((-5, 200, 80, 90), None, None, "invalid_data"),
]


@pytest.mark.parametrize(("stages", "totals", "pcts", "status"), STAGE_CASES)
def test_sleep_stages_worked_examples(stages, totals, pcts, status) -> None:
    r = score_sleep_stages(*stages)
    assert r.status == status
    if totals is None:
        assert (r.total_stage_min, r.total_asleep_stage_min, r.restorative_min) == (None, None, None)
        assert (r.awake_pct, r.light_pct, r.deep_pct, r.rem_pct, r.restorative_pct) == (None,) * 5
        assert (r.awake_min, r.light_min, r.deep_min, r.rem_min) == (None,) * 4
        assert r.detail
    else:
        assert r.detail is None
        assert (r.total_stage_min, r.total_asleep_stage_min, r.restorative_min) == totals
        assert (r.awake_pct, r.light_pct, r.deep_pct, r.rem_pct, r.restorative_pct) == pcts
        assert (r.awake_min, r.light_min, r.deep_min, r.rem_min) == stages


def test_sleep_stages_details_and_passthrough() -> None:
    assert score_sleep_stages(0, 0, 0, 0).detail == "Sleep stage breakdown has zero total minutes."
    assert score_sleep_stages(None, 1, 1, 1).detail == "No sleep stage breakdown recorded for this date."
    assert score_sleep_stages(-5, 200, 80, 90).detail == "Sleep stage minutes must be >= 0."
    ok = score_sleep_stages(40, 220, 90, 110, 12, 8)
    assert (ok.to_fall_asleep_min, ok.after_wake_up_min) == (12, 8)
    assert score_sleep_stages(40, 220, 90, 110, -1, 8).status == "invalid_data"
    assert score_sleep_stages(40, 220, 90, 110, 1, -8).status == "invalid_data"
    assert score_sleep_stages(NAN, 220, 90, 110).status == "invalid_data"
    assert score_sleep_stages(40, INF, 90, 110).status == "invalid_data"


# --- 2. Sleep need & debt ----------------------------------------------------------------

DEBT_CASES = [
    ([(420, 480)] * 5, 10.0, 300, 75, 20, 575, "ok"),
    ([(420, 480), (420, 480), (510, 480)], 0.0, 90, 22, 0, 502, "ok"),
    ([(540, 480), (420, 480)], 0.0, 60, 15, 0, 495, "ok"),
    ([(360, 480)] * 7, 21.0, 360, 90, 42, 612, "ok"),
    ([(480, 480)] * 7, 0.0, 0, 0, 0, 480, "ok"),
    ([], 0.0, None, None, None, None, "missing_data"),
]


@pytest.mark.parametrize(
    ("nights", "strain", "debt", "debt_contrib", "strain_contrib", "rec", "status"), DEBT_CASES
)
def test_sleep_need_and_debt_worked_examples(
    nights, strain, debt, debt_contrib, strain_contrib, rec, status
) -> None:
    r = score_sleep_need_and_debt(
        [SleepNightInput(a, n) for a, n in nights], default_sleep_need_min=480, today_strain=strain
    )
    assert r.status == status
    assert r.base_need_min == 480
    assert r.debt_min == debt
    assert r.debt_contribution_min == debt_contrib
    assert r.strain_contribution_min == strain_contrib
    assert r.recommended_need_min == rec
    assert r.nights_counted == len(nights)
    assert r.window_days == 7
    if status == "ok":
        assert r.detail is None
    else:
        assert r.detail == "No sleep records in the 7-day window."


def test_sleep_need_uses_today_need_and_caps() -> None:
    r = score_sleep_need_and_debt([SleepNightInput(400, None)], today_sleep_need_min=500)
    assert r.base_need_min == 500 and r.debt_min == 80  # night need falls back to default 480
    big = score_sleep_need_and_debt([SleepNightInput(300, 700)], today_sleep_need_min=700, today_strain=21)
    assert big.recommended_need_min == 700  # base above 660 is the cap
    capped = score_sleep_need_and_debt([SleepNightInput(120, None)] * 3, today_strain=50.0)
    assert capped.strain_contribution_min == 42 and capped.recommended_need_min == 612


@pytest.mark.parametrize(
    "kwargs",
    [
        {"nights": [SleepNightInput(NAN)]},
        {"nights": [SleepNightInput(400, INF)]},
        {"nights": [SleepNightInput(-1)]},
        {"nights": [SleepNightInput(400, 0)]},
        {"nights": [], "default_sleep_need_min": 0},
        {"nights": [], "default_sleep_need_min": NAN},
        {"nights": [], "today_sleep_need_min": -5},
        {"nights": [], "today_strain": -1},
        {"nights": [], "today_strain": INF},
    ],
)
def test_sleep_need_invalid_inputs(kwargs) -> None:
    r = score_sleep_need_and_debt(**kwargs)
    assert r.status == "invalid_data"
    assert r.debt_min is None and r.recommended_need_min is None and r.detail


# --- 3. Consistency ------------------------------------------------------------------------

PERFECT = [(f"2026-02-2{i}T23:00:00", f"2026-02-2{i + 1}T07:00:00") for i in range(4)]
# 23:30, 23:45, 00:00, 00:15, 00:30 CST bedtimes / 06:45, 07:00, 07:00, 07:15, 07:00 wakes as UTC.
MIDNIGHT_WRAP = [
    ("2026-02-24T05:30:00Z", "2026-02-24T12:45:00Z"),
    ("2026-02-25T05:45:00Z", "2026-02-25T13:00:00Z"),
    ("2026-02-26T06:00:00Z", "2026-02-26T13:00:00Z"),
    ("2026-02-27T06:15:00Z", "2026-02-27T13:15:00Z"),
    ("2026-02-28T06:30:00Z", "2026-02-28T13:00:00Z"),
]
MODERATE = [
    ("2026-02-24T22:30:00-06:00", "2026-02-25T06:30:00-06:00"),
    ("2026-02-25T23:30:00-06:00", "2026-02-26T07:30:00-06:00"),
    ("2026-02-26T22:30:00-06:00", "2026-02-27T06:30:00-06:00"),
    ("2026-02-27T23:30:00-06:00", "2026-02-28T07:30:00-06:00"),
]
ERRATIC = [
    ("2026-02-24T21:00:00", "2026-02-25T05:00:00"),
    ("2026-02-26T01:00:00", "2026-02-26T09:00:00"),
    ("2026-02-26T21:00:00", "2026-02-27T05:00:00"),
    ("2026-02-28T01:00:00", "2026-02-28T09:00:00"),
]

CONSISTENCY_CASES = [
    (PERFECT, 0.0, 0.0, "23:00", "07:00", 100, "ok"),
    (MIDNIGHT_WRAP, 21.2, 9.5, "00:00", "07:00", 87, "ok"),
    (MODERATE, 30.0, 30.0, "23:00", "07:00", 75, "ok"),
    (ERRATIC, 120.0, 120.0, "23:00", "07:00", 0, "ok"),
    (PERFECT[:3], None, None, None, None, None, "insufficient_baseline"),
    ([(None, None)], None, None, None, None, None, "missing_data"),
]


@pytest.mark.parametrize(("pairs", "bed_sd", "wake_sd", "bed", "wake", "value", "status"), CONSISTENCY_CASES)
def test_consistency_worked_examples(pairs, bed_sd, wake_sd, bed, wake, value, status) -> None:
    r = score_sleep_consistency(pairs)
    assert (r.value, r.status) == (value, status)
    assert r.bedtime_sd_min == bed_sd
    assert r.wake_sd_min == wake_sd
    assert (r.typical_bedtime, r.typical_wake_time) == (bed, wake)
    assert r.window_days == 7
    if status == "ok":
        assert r.detail is None and r.nights_counted == len(pairs)
    elif status == "insufficient_baseline":
        assert r.nights_counted == 3
        assert r.detail == (
            "Need at least 4 nights with bedtime and wake times in the last 7 days (have 3)."
        )
    else:
        assert r.nights_counted == 0
        assert r.detail == "No sleep start/end timestamps in the last 7 days."


def test_consistency_skips_blank_and_rejects_malformed() -> None:
    assert score_sleep_consistency([("  ", "2026-02-25T07:00:00")] * 5).status == "missing_data"
    assert score_sleep_consistency([]).status == "missing_data"
    bad = score_sleep_consistency(PERFECT + [("not-a-time", "2026-02-25T07:00:00")])
    assert bad.status == "invalid_data"
    assert bad.detail == "Invalid ISO-8601 sleep timestamp."
    assert bad.value is None


def test_clock_helpers() -> None:
    assert parse_local_clock_minutes("2026-03-01T05:00:00Z") == 23 * 60.0  # CST
    assert parse_local_clock_minutes("2026-07-01T05:00:00z") == 0.0  # CDT
    assert parse_local_clock_minutes("2026-03-01T22:30:30") == 22 * 60 + 30.5
    assert format_clock_hhmm(-90.0) == "22:30"
    assert format_clock_hhmm(1440.0) == "00:00"
    assert format_clock_hhmm(419.6) == "07:00"
    with pytest.raises(ValueError):
        parse_local_clock_minutes("garbage")


@pytest.mark.parametrize(
    ("minutes", "expected"),
    [
        (0, "12:00 AM"),
        (1440, "12:00 AM"),
        (5, "12:05 AM"),
        (59, "12:59 AM"),
        (60, "1:00 AM"),
        (400, "6:40 AM"),
        (420, "7:00 AM"),
        (719, "11:59 AM"),
        (720, "12:00 PM"),
        (725, "12:05 PM"),
        (780, "1:00 PM"),
        (1235, "8:35 PM"),
        (1300, "9:40 PM"),
        (1439, "11:59 PM"),
        (-90.0, "10:30 PM"),
        (419.6, "7:00 AM"),
    ],
)
def test_format_clock_12h(minutes, expected) -> None:
    assert format_clock_12h(minutes) == expected


@pytest.mark.parametrize(
    ("minutes", "expected"),
    [
        (0, "0m"),
        (1, "1m"),
        (30, "30m"),
        (45, "45m"),
        (59, "59m"),
        (60, "1h 0m"),
        (120, "2h 0m"),
        (300, "5h 0m"),
        (420, "7h 0m"),
        (480, "8h 0m"),
        (540, "9h 0m"),
        (65, "1h 5m"),
        (125, "2h 5m"),
        (315, "5h 15m"),
        (574, "9h 34m"),
        (-5, "0m"),
    ],
)
def test_format_duration_hm(minutes, expected) -> None:
    assert format_duration_hm(minutes) == expected


# --- 4. Readiness ----------------------------------------------------------------------------

READINESS_CASES = [
    (RecoveryResult(80, "green", "ok"), 0, 0, (80, "green", "ok")),
    (RecoveryResult(80, "green", "ok"), 60, 5, (75, "green", "ok")),
    (RecoveryResult(80, "green", "ok"), 180, 15, (65, "yellow", "ok")),
    (RecoveryResult(80, "green", "ok"), 360, 25, (55, "yellow", "ok")),
    (RecoveryResult(20, "red", "ok"), 300, 25, (0, "red", "ok")),
    (
        RecoveryResult(None, None, "insufficient_baseline", "Need more"),
        60,
        None,
        (None, None, "insufficient_baseline"),
    ),
]


@pytest.mark.parametrize(("recovery", "debt", "penalty", "expected"), READINESS_CASES)
def test_readiness_worked_examples(recovery, debt, penalty, expected) -> None:
    r = score_readiness(recovery, debt)
    assert (r.value, r.zone, r.status) == expected
    assert r.debt_penalty == penalty
    if r.status == "ok":
        assert r.recovery_score == recovery.value and r.recovery_zone == recovery.zone
        assert r.sleep_debt_min == debt and r.detail is None
    else:
        assert r.detail == "Need more"
        assert (r.recovery_score, r.recovery_zone, r.sleep_debt_min) == (None, None, None)


def test_readiness_guards() -> None:
    rec = RecoveryResult(80, "green", "ok")
    missing = score_readiness(rec, None)
    assert (missing.status, missing.detail, missing.value) == (
        "missing_data",
        "Missing 7-day sleep debt.",
        None,
    )
    for bad in (NAN, INF, -1.0):
        r = score_readiness(rec, bad)
        assert r.status == "invalid_data"
        assert r.detail == "Sleep debt must be a finite number >= 0."
    r = score_readiness(RecoveryResult(None, None, "missing_data", "Missing for this date: HRV."), 0)
    assert (r.status, r.detail) == ("missing_data", "Missing for this date: HRV.")


# --- 5. Vitals ---------------------------------------------------------------------------------

RR_B = [14.0] * 5 + [16.0] * 5
SPO2_B = [96.5] * 5 + [97.5] * 5
TEMP_B = [-0.2] * 5 + [0.2] * 5

VITAL_CASES = [
    ("respiratory_rate", 15.5, RR_B, 0.5, ("ok", "none", None)),
    ("respiratory_rate", 17.0, RR_B, 2.0, ("ok", "warning", "high")),
    ("respiratory_rate", 18.0, RR_B, 3.0, ("ok", "critical", "high")),
    ("respiratory_rate", 13.0, RR_B, -2.0, ("ok", "warning", "low")),
    ("respiratory_rate", 16.0, [15.0] * 7, 2.0, ("ok", "warning", "high")),
    ("spo2", 99.0, SPO2_B, 4.0, ("ok", "none", None)),
    ("spo2", 96.0, SPO2_B, -2.0, ("ok", "warning", "low")),
    ("spo2", 95.5, SPO2_B, -3.0, ("ok", "critical", "low")),
    ("spo2", 89.0, [], None, ("insufficient_baseline", "critical", "low")),
    ("spo2", 91.5, [97.0] * 3, None, ("insufficient_baseline", "warning", "low")),
    ("spo2", None, SPO2_B, None, ("missing_data", "none", None)),
    ("skin_temp", 0.20, TEMP_B, 1.0, ("ok", "none", None)),
    ("skin_temp", 0.40, TEMP_B, 2.0, ("ok", "warning", "high")),
    ("skin_temp", 0.65, TEMP_B, 3.25, ("ok", "critical", "high")),
    ("skin_temp", -0.50, TEMP_B, -2.5, ("ok", "warning", "low")),
]


@pytest.mark.parametrize(("metric", "today", "baseline", "z", "expected"), VITAL_CASES)
def test_vitals_worked_examples(metric, today, baseline, z, expected) -> None:
    r = score_vital_metric(metric, today, baseline)
    assert r.z_score == z
    assert (r.status, r.alert_severity, r.alert_direction) == expected
    assert r.baseline_days == len(baseline)
    assert r.metric == metric


def test_vitals_baseline_stats_and_normal_range() -> None:
    rr = score_vital_metric("respiratory_rate", 15.5, RR_B)
    assert (rr.baseline_mean, rr.baseline_sd, rr.normal_low, rr.normal_high) == (15.0, 1.0, 13.0, 17.0)
    assert rr.unit == "breaths/min" and rr.value == 15.5 and rr.detail is None
    flat = score_vital_metric("respiratory_rate", 16.0, [15.0] * 7)
    assert flat.baseline_sd == 0.5
    temp = score_vital_metric("skin_temp", 0.52, TEMP_B)
    assert (temp.normal_low, temp.normal_high, temp.z_score, temp.unit) == (-0.4, 0.4, 2.6, "°C")
    spo2 = score_vital_metric("spo2", 99.0, [99.9] * 7)
    assert spo2.normal_high == 100.0  # clamped to 100
    low_rr = score_vital_metric("respiratory_rate", 1.0, [1.0] * 7)
    assert low_rr.normal_low == 0.0


def test_missing_spo2_never_alerts() -> None:
    r = score_vital_metric("spo2", None, SPO2_B)
    assert r.detail == (
        "No SpO2 reading recorded for this night (motion or low confidence may filter nights)."
    )
    assert (r.value, r.baseline_mean, r.z_score, r.normal_low) == (None, None, None, None)
    result = score_vitals(15.0, RR_B, None, SPO2_B, 0.0, TEMP_B)
    assert result.alerts == []
    assert result.spo2.status == "missing_data"


def test_insufficient_baseline_detail() -> None:
    r = score_vital_metric("respiratory_rate", 15.0, [15.0] * 6)
    assert r.status == "insufficient_baseline"
    assert r.detail == "Need at least 7 baseline nights in the prior 30 days (have 6)."
    assert r.value == 15.0 and r.alert_severity == "none"


@pytest.mark.parametrize(
    ("metric", "today", "baseline"),
    [
        ("respiratory_rate", NAN, RR_B),
        ("respiratory_rate", 0.0, RR_B),
        ("respiratory_rate", 15.0, RR_B + [-1.0]),
        ("spo2", 100.5, SPO2_B),
        ("spo2", 0.0, SPO2_B),
        ("spo2", 97.0, SPO2_B + [INF]),
        ("skin_temp", 10.5, TEMP_B),
        ("skin_temp", 0.1, TEMP_B + [-11.0]),
        ("skin_temp", -INF, TEMP_B),
    ],
)
def test_vitals_invalid_inputs(metric, today, baseline) -> None:
    r = score_vital_metric(metric, today, baseline)
    assert r.status == "invalid_data"
    assert (r.alert_severity, r.alert_direction, r.value, r.z_score) == ("none", None, None, None)


def test_skin_temp_zero_and_negative_are_valid() -> None:
    assert score_vital_metric("skin_temp", 0.0, TEMP_B).status == "ok"
    assert score_vital_metric("skin_temp", -10.0, [0.0] * 7).status == "ok"


def test_vitals_alert_assembly_messages_and_order() -> None:
    result = score_vitals(18.0, RR_B, 96.0, SPO2_B, 0.65, TEMP_B)
    assert [(a.metric, a.severity) for a in result.alerts] == [
        ("respiratory_rate", "critical"),
        ("skin_temp", "critical"),
        ("spo2", "warning"),
    ]
    messages = {a.metric: a.message for a in result.alerts}
    assert messages["respiratory_rate"] == (
        "Respiratory rate 18.0 breaths/min is 3.00 SD above your 30-day baseline."
    )
    assert messages["skin_temp"] == "Skin temperature +0.65 °C is 3.25 SD above your 30-day baseline."
    assert messages["spo2"] == "SpO2 96.0% is 2.00 SD below your 30-day baseline."

    rr_alert = result.alerts[0]
    assert (rr_alert.value, rr_alert.unit, rr_alert.baseline_mean, rr_alert.baseline_sd) == (
        18.0,
        "breaths/min",
        15.0,
        1.0,
    )
    assert rr_alert.direction == "high" and rr_alert.z_score == 3.0


def test_spo2_floor_messages() -> None:
    crit = score_vitals(None, [], 89.0, [], None, [])
    assert [a.message for a in crit.alerts] == ["SpO2 89.0% is below the 90% critical floor."]
    warn = score_vitals(None, [], 91.5, [97.0] * 3, None, [])
    assert [a.message for a in warn.alerts] == ["SpO2 91.5% is below the 92% warning floor."]
    # Below 90% with a full baseline: floor message even though z-score is also critical.
    crit_z = score_vitals(None, [], 89.2, SPO2_B, None, [])
    assert crit_z.alerts[0].severity == "critical"
    assert crit_z.alerts[0].message == "SpO2 89.2% is below the 90% critical floor."
    # Warning floor where z-score is already critical -> z-score message.
    tight = [97.0] * 10
    z_wins = score_vitals(None, [], 91.0, tight, None, [])
    assert z_wins.alerts[0].severity == "critical"
    assert z_wins.alerts[0].message == "SpO2 91.0% is 12.00 SD below your 30-day baseline."
    # Warning floor beats a "none" z-score (wide baseline).
    wide = [88.0, 98.0] * 5
    floor_wins = score_vital_metric("spo2", 91.0, wide)
    assert (floor_wins.alert_severity, floor_wins.alert_direction) == ("warning", "low")
    assert score_vitals(None, [], 91.0, wide, None, []).alerts[0].message == (
        "SpO2 91.0% is below the 92% warning floor."
    )


def test_vitals_empty_inputs_never_raise() -> None:
    result = score_vitals(None, [], None, [], None, [])
    assert result.alerts == []
    for r in (result.respiratory_rate, result.spo2, result.skin_temp):
        assert r.status == "missing_data" and r.alert_severity == "none" and r.detail


# --- 6. Bedtime coach ---------------------------------------------------------------------------

COACH_CASES = [
    (480, None, None, 0, None, None, "default_schedule", 510, "22:30", "07:00"),
    (480, 500, 420.0, 5, 85, 0, "personalized", 530, "22:10", "07:00"),
    (480, 555, 405.0, 7, 80, 300, "personalized", 585, "21:00", "06:45"),
    (480, 480, 540.0, 4, 75, 0, "personalized", 510, "00:30", "09:00"),
]


@pytest.mark.parametrize(
    ("base", "rec", "wake_min", "nights", "consistency", "debt", "basis", "in_bed", "bed", "wake"),
    COACH_CASES,
)
def test_bedtime_coach_worked_examples(
    base, rec, wake_min, nights, consistency, debt, basis, in_bed, bed, wake
) -> None:
    r = suggest_bedtime(base, rec, wake_min, nights, consistency, debt)
    assert r.status == "ok" and r.detail is None
    assert (r.basis, r.target_in_bed_min, r.suggested_bedtime, r.target_wake_time) == (
        basis,
        in_bed,
        bed,
        wake,
    )
    assert r.target_sleep_min == (rec if rec is not None else base)


def test_bedtime_coach_rationales() -> None:
    assert suggest_bedtime(480, None, None, 0).rationale == (
        "Using a default 7:00 AM wake time and 8h 0m sleep need (+30m wind-down). "
        "Log at least 4 nights with sleep times to personalize."
    )
    # Thin history (< 4 nights) falls back even with a typical wake time.
    assert suggest_bedtime(480, 500, 400.0, 3).basis == "default_schedule"
    assert suggest_bedtime(480, 500, 420.0, 5, 65, 300).rationale == (
        "Aim for 10:10 PM to get 8h 20m of sleep before your usual 7:00 AM wake time. "
        "Holding this bedtime will improve your weekly consistency (65/100)."
    )
    assert suggest_bedtime(480, 555, 405.0, 7, 80, 300).rationale == (
        "Aim for 9:00 PM to get 9h 15m of sleep before your usual 6:45 AM wake time, "
        "helping pay down 5h 0m of 7-day sleep debt."
    )
    assert suggest_bedtime(480, 500, 420.0, 5, 85, 0).rationale == (
        "Aim for 10:10 PM to get 8h 20m of sleep before your usual 7:00 AM wake time."
    )

    # Prompt example: 24-hour times and raw minutes are gone from the prose.
    prompt = suggest_bedtime(480, 574, 400.0, 7, 80, 315)
    assert prompt.suggested_bedtime == "20:35"
    assert prompt.target_wake_time == "06:40"
    assert prompt.target_sleep_min == 574
    assert prompt.rationale == (
        "Aim for 8:35 PM to get 9h 34m of sleep before your usual 6:40 AM wake time, "
        "helping pay down 5h 15m of 7-day sleep debt."
    )

    # After-midnight bedtime wraps to 12-hour "12:30 AM".
    late = suggest_bedtime(480, 480, 540.0, 4, 75, 0)
    assert late.suggested_bedtime == "00:30"
    assert late.target_wake_time == "09:00"
    assert late.rationale == (
        "Aim for 12:30 AM to get 8h 0m of sleep before your usual 9:00 AM wake time."
    )


def test_bedtime_coach_guards_and_cap() -> None:
    for args in ((0, None), (480, 0), (-5, 500)):
        r = suggest_bedtime(*args, None, 0)
        assert r.status == "invalid_data"
        assert (r.suggested_bedtime, r.basis, r.rationale) == (None, None, None)
    capped = suggest_bedtime(800, None, None, 0)
    assert capped.target_in_bed_min == 720 and capped.suggested_bedtime == "19:00"
    assert suggest_bedtime(480, None, math.nan, 5).status == "invalid_data"

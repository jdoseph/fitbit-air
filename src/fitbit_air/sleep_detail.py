"""Pure, deterministic Slice 5 scoring: sleep stages, need & debt, consistency,
unified readiness, nightly vitals alerts, and the rule-based bedtime coach.

Stdlib + :mod:`fitbit_air.scoring` only. Zero I/O: no database, filesystem, clock,
environment, or network access. Every scorer returns a typed result and never
raises on missing, non-finite, or degenerate inputs.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from statistics import fmean, pstdev
from typing import Literal
from zoneinfo import ZoneInfo

from fitbit_air.scoring import (
    BASELINE_WINDOW_DAYS,
    MIN_BASELINE_DAYS,
    RecoveryResult,
    RecoveryZone,
    Status,
    clamp,
    recovery_zone,
)

AlertSeverity = Literal["none", "warning", "critical"]
AlertDirection = Literal["high", "low"]
VitalMetricName = Literal["respiratory_rate", "spo2", "skin_temp"]
BedtimeBasis = Literal["personalized", "default_schedule"]

DEFAULT_TZ_NAME = "America/Chicago"

# --- Constants -------------------------------------------------------------------

SLEEP_DEBT_WINDOW_DAYS = 7
MAX_SLEEP_DEBT_MIN = 360.0
DEBT_REPAYMENT_FRACTION = 0.25
MAX_DEBT_CONTRIBUTION_MIN = 90.0
STRAIN_SLEEP_MIN_PER_POINT = 2.0
MAX_RECOMMENDED_NEED_MIN = 660

CONSISTENCY_WINDOW_DAYS = 7
MIN_CONSISTENCY_NIGHTS = 4
CONSISTENCY_MAX_SD_MIN = 120.0

READINESS_DEBT_MIN_PER_POINT = 12.0
READINESS_MAX_DEBT_PENALTY = 25.0

VITAL_WARNING_Z = 2.0
VITAL_CRITICAL_Z = 3.0
RESP_RATE_STD_FLOOR = 0.5
SPO2_STD_FLOOR = 0.5
SKIN_TEMP_STD_FLOOR = 0.2
SPO2_WARNING_FLOOR_PCT = 92.0
SPO2_CRITICAL_FLOOR_PCT = 90.0
MAX_SKIN_TEMP_ABS_DELTA_C = 10.0

DEFAULT_WAKE_TIME_MIN = 420
IN_BED_BUFFER_MIN = 30
MAX_TARGET_IN_BED_MIN = 720
BEDTIME_ROUNDING_STEP_MIN = 5

VITAL_UNITS: dict[str, str] = {
    "respiratory_rate": "breaths/min",
    "spo2": "%",
    "skin_temp": "°C",
}
VITAL_LABELS: dict[str, str] = {
    "respiratory_rate": "Respiratory rate",
    "spo2": "SpO2",
    "skin_temp": "Skin temperature",
}
_STD_FLOORS: dict[str, float] = {
    "respiratory_rate": RESP_RATE_STD_FLOOR,
    "spo2": SPO2_STD_FLOOR,
    "skin_temp": SKIN_TEMP_STD_FLOOR,
}
_MISSING_DETAILS: dict[str, str] = {
    "respiratory_rate": "No respiratory rate reading recorded for this night.",
    "spo2": "No SpO2 reading recorded for this night (motion or low confidence may filter nights).",
    "skin_temp": "No skin temperature reading recorded for this night.",
}
_INVALID_DETAILS: dict[str, str] = {
    "respiratory_rate": "Respiratory rate values must be finite and > 0.",
    "spo2": "SpO2 values must be finite and in (0, 100].",
    "skin_temp": "Skin temperature deviations must be finite and within +/-10 °C.",
}
_SEVERITY_RANK: dict[str, int] = {"none": 0, "warning": 1, "critical": 2}
_METRIC_ORDER: dict[str, int] = {"spo2": 0, "respiratory_rate": 1, "skin_temp": 2}


# --- Result types -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SleepStagesResult:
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
    status: Status
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class SleepNightInput:
    time_asleep_min: float
    sleep_need_min: float | None = None


@dataclass(frozen=True, slots=True)
class SleepNeedDebtResult:
    base_need_min: int | None
    debt_min: int | None
    debt_contribution_min: int | None
    strain_contribution_min: int | None
    recommended_need_min: int | None
    nights_counted: int
    window_days: int
    status: Status
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class SleepConsistencyResult:
    value: int | None
    bedtime_sd_min: float | None
    wake_sd_min: float | None
    typical_bedtime: str | None
    typical_wake_time: str | None
    nights_counted: int
    window_days: int
    status: Status
    detail: str | None = None
    typical_wake_min: float | None = None  # unrounded, for suggest_bedtime (not serialized)


@dataclass(frozen=True, slots=True)
class ReadinessResult:
    value: int | None
    zone: RecoveryZone | None
    recovery_score: int | None
    recovery_zone: RecoveryZone | None
    sleep_debt_min: int | None
    debt_penalty: int | None
    status: Status
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class VitalMetricResult:
    metric: VitalMetricName
    value: float | None
    unit: str
    baseline_mean: float | None
    baseline_sd: float | None
    baseline_days: int
    normal_low: float | None
    normal_high: float | None
    z_score: float | None
    alert_severity: AlertSeverity
    alert_direction: AlertDirection | None
    status: Status
    detail: str | None = None
    floor_severity: AlertSeverity = "none"  # SpO2 hard-floor severity (not serialized)


@dataclass(frozen=True, slots=True)
class VitalsAlert:
    metric: VitalMetricName
    severity: AlertSeverity
    direction: AlertDirection | None
    value: float | None
    unit: str
    baseline_mean: float | None
    baseline_sd: float | None
    z_score: float | None
    message: str


@dataclass(frozen=True, slots=True)
class VitalsResult:
    respiratory_rate: VitalMetricResult
    spo2: VitalMetricResult
    skin_temp: VitalMetricResult
    alerts: list[VitalsAlert]


@dataclass(frozen=True, slots=True)
class BedtimeCoachResult:
    suggested_bedtime: str | None
    target_wake_time: str | None
    target_sleep_min: int | None
    target_in_bed_min: int | None
    basis: BedtimeBasis | None
    rationale: str | None
    status: Status
    detail: str | None = None


# --- Helpers ------------------------------------------------------------------------


def _finite(*values: float) -> bool:
    try:
        return all(math.isfinite(v) for v in values)
    except TypeError:
        return False


# --- 1. Sleep stages ----------------------------------------------------------------


def _stages_empty(status: Status, detail: str) -> SleepStagesResult:
    return SleepStagesResult(
        None, None, None, None, None, None, None, None, None, None, None, None, None, None,
        status, detail,
    )


def score_sleep_stages(
    awake_min: int | None,
    light_min: int | None,
    deep_min: int | None,
    rem_min: int | None,
    to_fall_asleep_min: int | None = None,
    after_wake_up_min: int | None = None,
) -> SleepStagesResult:
    """Stage minutes + percentages of total stage minutes (awake + light + deep + rem)."""
    stages = (awake_min, light_min, deep_min, rem_min)
    if any(v is None for v in stages):
        return _stages_empty("missing_data", "No sleep stage breakdown recorded for this date.")
    optional = [v for v in (to_fall_asleep_min, after_wake_up_min) if v is not None]
    if not _finite(*stages, *optional):  # type: ignore[arg-type]
        return _stages_empty("invalid_data", "Sleep stage minutes must be >= 0.")
    if any(v < 0 for v in stages) or any(v < 0 for v in optional):  # type: ignore[operator]
        return _stages_empty("invalid_data", "Sleep stage minutes must be >= 0.")

    awake, light, deep, rem = stages  # type: ignore[misc]
    total = awake + light + deep + rem
    if total == 0:
        return _stages_empty("missing_data", "Sleep stage breakdown has zero total minutes.")

    asleep = light + deep + rem
    restorative = deep + rem
    return SleepStagesResult(
        awake_min=awake,
        light_min=light,
        deep_min=deep,
        rem_min=rem,
        total_stage_min=total,
        total_asleep_stage_min=asleep,
        restorative_min=restorative,
        awake_pct=round(100.0 * awake / total, 1),
        light_pct=round(100.0 * light / total, 1),
        deep_pct=round(100.0 * deep / total, 1),
        rem_pct=round(100.0 * rem / total, 1),
        restorative_pct=round(100.0 * restorative / total, 1),
        to_fall_asleep_min=to_fall_asleep_min,
        after_wake_up_min=after_wake_up_min,
        status="ok",
        detail=None,
    )


# --- 2. Sleep need & 7-day debt -------------------------------------------------------


def score_sleep_need_and_debt(
    nights: Sequence[SleepNightInput],
    default_sleep_need_min: float = 480.0,
    today_sleep_need_min: float | None = None,
    today_strain: float | None = None,
) -> SleepNeedDebtResult:
    """Tonight's recommended sleep need from base need + 25% of 7-day debt + strain."""

    def invalid(detail: str) -> SleepNeedDebtResult:
        return SleepNeedDebtResult(
            None, None, None, None, None, len(nights), SLEEP_DEBT_WINDOW_DAYS, "invalid_data", detail
        )

    values: list[float] = [default_sleep_need_min]
    if today_sleep_need_min is not None:
        values.append(today_sleep_need_min)
    if today_strain is not None:
        values.append(today_strain)
    for night in nights:
        values.append(night.time_asleep_min)
        if night.sleep_need_min is not None:
            values.append(night.sleep_need_min)
    if not _finite(*values):
        return invalid("Inputs must be finite numbers (no NaN or infinity).")
    if (
        default_sleep_need_min <= 0
        or (today_sleep_need_min is not None and today_sleep_need_min <= 0)
        or (today_strain is not None and today_strain < 0)
        or any(
            n.time_asleep_min < 0 or (n.sleep_need_min is not None and n.sleep_need_min <= 0)
            for n in nights
        )
    ):
        return invalid("Sleep need must be > 0, time asleep >= 0 and strain >= 0.")

    base_need = round(
        today_sleep_need_min if today_sleep_need_min is not None else default_sleep_need_min
    )
    if len(nights) == 0:
        return SleepNeedDebtResult(
            base_need_min=base_need,
            debt_min=None,
            debt_contribution_min=None,
            strain_contribution_min=None,
            recommended_need_min=None,
            nights_counted=0,
            window_days=SLEEP_DEBT_WINDOW_DAYS,
            status="missing_data",
            detail="No sleep records in the 7-day window.",
        )

    debt = 0.0
    for night in nights:
        need_i = night.sleep_need_min if night.sleep_need_min is not None else default_sleep_need_min
        debt = clamp(debt + (need_i - night.time_asleep_min), 0.0, MAX_SLEEP_DEBT_MIN)

    debt_contribution = round(clamp(DEBT_REPAYMENT_FRACTION * debt, 0.0, MAX_DEBT_CONTRIBUTION_MIN))
    strain_val = 0.0 if today_strain is None else clamp(today_strain, 0.0, 21.0)
    strain_contribution = round(STRAIN_SLEEP_MIN_PER_POINT * strain_val)
    upper_cap = max(base_need, MAX_RECOMMENDED_NEED_MIN)
    recommended = min(base_need + debt_contribution + strain_contribution, upper_cap)
    return SleepNeedDebtResult(
        base_need_min=base_need,
        debt_min=round(debt),
        debt_contribution_min=debt_contribution,
        strain_contribution_min=strain_contribution,
        recommended_need_min=recommended,
        nights_counted=len(nights),
        window_days=SLEEP_DEBT_WINDOW_DAYS,
        status="ok",
        detail=None,
    )


# --- 3. Sleep consistency --------------------------------------------------------------


def parse_local_clock_minutes(timestamp: str, tz_name: str = DEFAULT_TZ_NAME) -> float:
    """Minutes after local midnight in ``tz_name`` (naive inputs are already local).

    Raises ``ValueError`` on malformed timestamps.
    """
    if not isinstance(timestamp, str):
        raise ValueError("timestamp must be a string")
    value = timestamp.strip()
    if value.endswith(("Z", "z")):
        value = value[:-1] + "+00:00"
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is not None:
        dt = dt.astimezone(ZoneInfo(tz_name))
    return dt.hour * 60.0 + dt.minute + dt.second / 60.0


def format_clock_hhmm(minutes_from_midnight: float) -> str:
    total = round(minutes_from_midnight) % 1440
    return f"{total // 60:02d}:{total % 60:02d}"


def format_clock_12h(minutes_from_midnight: float) -> str:
    """Format minutes after local midnight as 12-hour clock time (e.g. '8:35 PM')."""
    total = round(minutes_from_midnight) % 1440
    hour24, minute = divmod(total, 60)
    hour12 = 12 if hour24 % 12 == 0 else hour24 % 12
    suffix = "AM" if hour24 < 12 else "PM"
    return f"{hour12}:{minute:02d} {suffix}"


def format_duration_hm(minutes: int | float) -> str:
    """Format a duration in minutes as 'Xh Ym' or 'Ym', matching iOS SleepVitalsFormatting.formatMinutes."""
    total = max(0, round(minutes))
    hours, rest = divmod(total, 60)
    return f"{hours}h {rest}m" if hours > 0 else f"{rest}m"


def _bed_centered(m: float) -> float:
    return m - 1440.0 if m >= 720.0 else m


def _consistency_empty(nights: int, status: Status, detail: str) -> SleepConsistencyResult:
    return SleepConsistencyResult(
        None, None, None, None, None, nights, CONSISTENCY_WINDOW_DAYS, status, detail
    )


def score_sleep_consistency(
    night_times: Sequence[tuple[str | None, str | None]],
    tz_name: str = DEFAULT_TZ_NAME,
) -> SleepConsistencyResult:
    """0-100 weekly bedtime/wake regularity from population SDs of local clock times."""
    beds: list[float] = []
    wakes: list[float] = []
    for start_time, end_time in night_times:
        if start_time is None or end_time is None:
            continue
        if not isinstance(start_time, str) or not isinstance(end_time, str):
            return _consistency_empty(0, "invalid_data", "Invalid ISO-8601 sleep timestamp.")
        if not start_time.strip() or not end_time.strip():
            continue
        try:
            bed = parse_local_clock_minutes(start_time, tz_name)
            wake = parse_local_clock_minutes(end_time, tz_name)
        except (ValueError, TypeError, OverflowError, KeyError, OSError):
            return _consistency_empty(0, "invalid_data", "Invalid ISO-8601 sleep timestamp.")
        beds.append(_bed_centered(bed))
        wakes.append(wake)

    n = len(beds)
    if n == 0:
        return _consistency_empty(
            0, "missing_data", "No sleep start/end timestamps in the last 7 days."
        )
    if n < MIN_CONSISTENCY_NIGHTS:
        return _consistency_empty(
            n,
            "insufficient_baseline",
            f"Need at least {MIN_CONSISTENCY_NIGHTS} nights with bedtime and wake times "
            f"in the last 7 days (have {n}).",
        )

    bedtime_sd = pstdev(beds)
    wake_sd = pstdev(wakes)
    combined_sd = 0.5 * (bedtime_sd + wake_sd)
    raw = 100.0 * (1.0 - combined_sd / CONSISTENCY_MAX_SD_MIN)
    typical_wake = fmean(wakes)
    return SleepConsistencyResult(
        value=round(clamp(raw, 0.0, 100.0)),
        bedtime_sd_min=round(bedtime_sd, 1),
        wake_sd_min=round(wake_sd, 1),
        typical_bedtime=format_clock_hhmm(fmean(beds)),
        typical_wake_time=format_clock_hhmm(typical_wake),
        nights_counted=n,
        window_days=CONSISTENCY_WINDOW_DAYS,
        status="ok",
        detail=None,
        typical_wake_min=typical_wake,
    )


# --- 4. Unified readiness -----------------------------------------------------------------


def _readiness_empty(status: Status, detail: str | None) -> ReadinessResult:
    return ReadinessResult(None, None, None, None, None, None, status, detail)


def score_readiness(recovery: RecoveryResult, sleep_debt_min: float | None) -> ReadinessResult:
    """Recovery minus a capped 7-day sleep-debt penalty (equals Recovery at zero debt)."""
    if recovery.status != "ok" or recovery.value is None:
        return _readiness_empty(recovery.status, recovery.detail)
    if sleep_debt_min is None:
        return _readiness_empty("missing_data", "Missing 7-day sleep debt.")
    if not _finite(sleep_debt_min) or sleep_debt_min < 0:
        return _readiness_empty("invalid_data", "Sleep debt must be a finite number >= 0.")

    debt_penalty = round(
        clamp(sleep_debt_min / READINESS_DEBT_MIN_PER_POINT, 0.0, READINESS_MAX_DEBT_PENALTY)
    )
    value = int(clamp(recovery.value - debt_penalty, 0, 100))
    return ReadinessResult(
        value=value,
        zone=recovery_zone(value),
        recovery_score=recovery.value,
        recovery_zone=recovery.zone,
        sleep_debt_min=round(sleep_debt_min),
        debt_penalty=debt_penalty,
        status="ok",
        detail=None,
    )


# --- 5. Nightly vitals alerts ----------------------------------------------------------------


def _value_ok(metric: VitalMetricName, v: float) -> bool:
    if not _finite(v):
        return False
    if metric == "respiratory_rate":
        return v > 0
    if metric == "spo2":
        return 0 < v <= 100
    return abs(v) <= MAX_SKIN_TEMP_ABS_DELTA_C


def _max_severity(a: AlertSeverity, b: AlertSeverity) -> AlertSeverity:
    return a if _SEVERITY_RANK[a] >= _SEVERITY_RANK[b] else b


def score_vital_metric(
    metric: VitalMetricName,
    today_value: float | None,
    baseline: Sequence[float],
) -> VitalMetricResult:
    """Classify tonight's vital vs. its strictly prior 30-day baseline (+ SpO2 hard floors)."""
    unit = VITAL_UNITS[metric]
    n = len(baseline)

    def empty(status: Status, detail: str) -> VitalMetricResult:
        return VitalMetricResult(
            metric, None, unit, None, None, n, None, None, None, "none", None, status, detail
        )

    if today_value is None:
        return empty("missing_data", _MISSING_DETAILS[metric])
    if not _value_ok(metric, today_value) or not all(_value_ok(metric, v) for v in baseline):
        return empty("invalid_data", _INVALID_DETAILS[metric])

    floor_severity: AlertSeverity = "none"
    if metric == "spo2":
        if today_value < SPO2_CRITICAL_FLOOR_PCT:
            floor_severity = "critical"
        elif today_value < SPO2_WARNING_FLOOR_PCT:
            floor_severity = "warning"
    floor_dir: AlertDirection | None = "low" if floor_severity != "none" else None

    if n < MIN_BASELINE_DAYS:
        return VitalMetricResult(
            metric=metric,
            value=round(today_value, 2),
            unit=unit,
            baseline_mean=None,
            baseline_sd=None,
            baseline_days=n,
            normal_low=None,
            normal_high=None,
            z_score=None,
            alert_severity=floor_severity,
            alert_direction=floor_dir,
            status="insufficient_baseline",
            detail=(
                f"Need at least {MIN_BASELINE_DAYS} baseline nights in the prior "
                f"{BASELINE_WINDOW_DAYS} days (have {n})."
            ),
            floor_severity=floor_severity,
        )

    mean = fmean(baseline)
    sd = max(pstdev(baseline), _STD_FLOORS[metric])
    z_score = round((today_value - mean) / sd, 2)
    if metric == "spo2":
        normal_low = round(clamp(mean - 2.0 * sd, 0.0, 100.0), 2)
        normal_high = round(clamp(mean + 2.0 * sd, 0.0, 100.0), 2)
    elif metric == "respiratory_rate":
        normal_low = round(max(0.0, mean - 2.0 * sd), 2)
        normal_high = round(mean + 2.0 * sd, 2)
    else:
        normal_low = round(mean - 2.0 * sd, 2)
        normal_high = round(mean + 2.0 * sd, 2)

    z_severity: AlertSeverity = "none"
    z_dir: AlertDirection | None = None
    if metric == "spo2":
        if z_score <= -VITAL_CRITICAL_Z:
            z_severity, z_dir = "critical", "low"
        elif z_score <= -VITAL_WARNING_Z:
            z_severity, z_dir = "warning", "low"
    else:
        if abs(z_score) >= VITAL_CRITICAL_Z:
            z_severity = "critical"
        elif abs(z_score) >= VITAL_WARNING_Z:
            z_severity = "warning"
        if z_severity != "none":
            z_dir = "high" if z_score > 0 else "low"

    severity = _max_severity(floor_severity, z_severity)
    if severity == "none":
        direction: AlertDirection | None = None
    elif _SEVERITY_RANK[floor_severity] >= _SEVERITY_RANK[z_severity]:
        direction = floor_dir
    else:
        direction = z_dir

    return VitalMetricResult(
        metric=metric,
        value=round(today_value, 2),
        unit=unit,
        baseline_mean=round(mean, 2),
        baseline_sd=round(sd, 2),
        baseline_days=n,
        normal_low=normal_low,
        normal_high=normal_high,
        z_score=z_score,
        alert_severity=severity,
        alert_direction=direction,
        status="ok",
        detail=None,
        floor_severity=floor_severity,
    )


def _formatted_value(metric: VitalMetricName, value: float) -> str:
    if metric == "respiratory_rate":
        return f"{value:.1f} breaths/min"
    if metric == "spo2":
        return f"{value:.1f}%"
    return f"{value:+.2f} °C"


def _alert_message(r: VitalMetricResult) -> str:
    value = r.value if r.value is not None else 0.0
    if r.metric == "spo2" and r.floor_severity != "none":
        z_severity: AlertSeverity = "none"
        if r.z_score is not None:
            if r.z_score <= -VITAL_CRITICAL_Z:
                z_severity = "critical"
            elif r.z_score <= -VITAL_WARNING_Z:
                z_severity = "warning"
        if (
            value < SPO2_CRITICAL_FLOOR_PCT
            or r.z_score is None
            or _SEVERITY_RANK[r.floor_severity] > _SEVERITY_RANK[z_severity]
        ):
            below_critical = value < SPO2_CRITICAL_FLOOR_PCT
            floor = 90 if below_critical else 92
            kind = "critical" if below_critical else "warning"
            return f"SpO2 {value:.1f}% is below the {floor}% {kind} floor."
    z = r.z_score if r.z_score is not None else 0.0
    side = "above" if r.alert_direction == "high" else "below"
    return (
        f"{VITAL_LABELS[r.metric]} {_formatted_value(r.metric, value)} is "
        f"{abs(z):.2f} SD {side} your 30-day baseline."
    )


def score_vitals(
    respiratory_rate_today: float | None,
    respiratory_rate_baseline: Sequence[float],
    spo2_today: float | None,
    spo2_baseline: Sequence[float],
    skin_temp_delta_today: float | None,
    skin_temp_delta_baseline: Sequence[float],
) -> VitalsResult:
    """Score all three nightly vitals and assemble sorted in-app alerts."""
    rr = score_vital_metric("respiratory_rate", respiratory_rate_today, respiratory_rate_baseline)
    spo2 = score_vital_metric("spo2", spo2_today, spo2_baseline)
    skin = score_vital_metric("skin_temp", skin_temp_delta_today, skin_temp_delta_baseline)

    alerts = [
        VitalsAlert(
            metric=r.metric,
            severity=r.alert_severity,
            direction=r.alert_direction,
            value=r.value,
            unit=r.unit,
            baseline_mean=r.baseline_mean,
            baseline_sd=r.baseline_sd,
            z_score=r.z_score,
            message=_alert_message(r),
        )
        for r in (rr, spo2, skin)
        if r.alert_severity != "none"
    ]
    alerts.sort(key=lambda a: (0 if a.severity == "critical" else 1, _METRIC_ORDER[a.metric]))
    return VitalsResult(respiratory_rate=rr, spo2=spo2, skin_temp=skin, alerts=alerts)


# --- 6. Rule-based bedtime coach ----------------------------------------------------------------


def suggest_bedtime(
    base_need_min: int,
    recommended_need_min: int | None,
    typical_wake_min: float | None,
    nights_with_times: int,
    consistency_score: int | None = None,
    sleep_debt_min: int | None = None,
) -> BedtimeCoachResult:
    """Deterministic bedtime suggestion (not a chat; no notifications)."""
    if (
        base_need_min is None
        or not _finite(base_need_min)
        or base_need_min <= 0
        or (
            recommended_need_min is not None
            and (not _finite(recommended_need_min) or recommended_need_min <= 0)
        )
        or (typical_wake_min is not None and not _finite(typical_wake_min))
    ):
        return BedtimeCoachResult(
            None, None, None, None, None, None, "invalid_data",
            "Sleep need must be a finite number > 0.",
        )

    target_sleep_min = recommended_need_min if recommended_need_min is not None else base_need_min
    target_in_bed_min = min(target_sleep_min + IN_BED_BUFFER_MIN, MAX_TARGET_IN_BED_MIN)

    basis: BedtimeBasis
    if nights_with_times >= MIN_CONSISTENCY_NIGHTS and typical_wake_min is not None:
        basis = "personalized"
        step = BEDTIME_ROUNDING_STEP_MIN
        wake_rounded = (round(typical_wake_min / float(step)) * step) % 1440
    else:
        basis = "default_schedule"
        wake_rounded = DEFAULT_WAKE_TIME_MIN

    bed_raw = (wake_rounded - target_in_bed_min) % 1440
    bed_rounded = (round(bed_raw / float(BEDTIME_ROUNDING_STEP_MIN)) * BEDTIME_ROUNDING_STEP_MIN) % 1440
    suggested_bedtime = format_clock_hhmm(bed_rounded)
    target_wake_time = format_clock_hhmm(wake_rounded)

    bed_label = format_clock_12h(bed_rounded)
    wake_label = format_clock_12h(wake_rounded)
    sleep_label = format_duration_hm(target_sleep_min)
    buffer_label = format_duration_hm(IN_BED_BUFFER_MIN)

    if basis == "default_schedule":
        rationale = (
            f"Using a default {wake_label} wake time and {sleep_label} sleep need "
            f"(+{buffer_label} wind-down). Log at least 4 nights with sleep times to personalize."
        )
    elif consistency_score is not None and consistency_score < 70:
        rationale = (
            f"Aim for {bed_label} to get {sleep_label} of sleep before your "
            f"usual {wake_label} wake time. Holding this bedtime will improve your "
            f"weekly consistency ({consistency_score}/100)."
        )
    elif sleep_debt_min is not None and sleep_debt_min >= 60:
        debt_label = format_duration_hm(sleep_debt_min)
        rationale = (
            f"Aim for {bed_label} to get {sleep_label} of sleep before your "
            f"usual {wake_label} wake time, helping pay down {debt_label} of "
            "7-day sleep debt."
        )
    else:
        rationale = (
            f"Aim for {bed_label} to get {sleep_label} of sleep before your "
            f"usual {wake_label} wake time."
        )

    return BedtimeCoachResult(
        suggested_bedtime=suggested_bedtime,
        target_wake_time=target_wake_time,
        target_sleep_min=target_sleep_min,
        target_in_bed_min=target_in_bed_min,
        basis=basis,
        rationale=rationale,
        status="ok",
        detail=None,
    )

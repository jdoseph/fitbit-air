"""Weekly / monthly report assembly + lazily cached, budget-guarded coach summaries (Slice 9).

There is no scheduler job: a summary is generated only on the first ``GET /reports/*`` request
for a ``(period_type, period_start, period_end)`` window that has data, then served from the
``report_summaries`` cache with zero client calls and zero ledger rows. Budget/daily-limit
refusals, missing API keys and upstream failures degrade to ``summary = None`` with a plain
``summary_status`` and are never cached.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import asdict
from datetime import date, datetime, timedelta
from typing import Any

from fitbit_air import coach_db, trends_db
from fitbit_air import trends_scoring as ts
from fitbit_air.coach_budget import (
    BUDGET_PAUSED_PHRASE,
    MAX_OUTPUT_TOKENS,
    MODEL_ID,
    DailyLimitReachedError,
    MonthlyBudgetReachedError,
    PromptTooLargeError,
    enforce_pre_call,
    usage_cost,
)
from fitbit_air.coach_client import (
    REPORT_PERIOD_PREFIX,
    TASK_REPORT_MARKER,
    CoachClient,
    CoachClientConfigError,
    resolve_client_from_env,
)
from fitbit_air.coach_service import response_text
from fitbit_air.timeutil import format_utc_iso
from fitbit_air.trends_models import (
    CardioLoadTargetOut,
    ReportMetricsOut,
    ReportMetricSummaryOut,
    ReportResponse,
    ReportVo2MaxOut,
    ReportWorkoutsOut,
)

ClientProvider = Callable[[], CoachClient]

REPORT_MAX_OUTPUT_TOKENS = min(1024, MAX_OUTPUT_TOKENS)

REPORT_METRICS: tuple[str, ...] = (
    "recovery",
    "readiness",
    "strain",
    "sleep_score",
    "sleep_duration",
    "hrv",
    "rhr",
    "azm",
    "steps",
)

NO_DATA_DETAIL = "No data recorded in this period to summarize."
UNAVAILABLE_DETAIL = "Coach service is temporarily unavailable."
EMPTY_SUMMARY_DETAIL = "Coach returned an empty summary."

REPORT_SYSTEM_PROMPT = """You are the personal recovery and training coach for Joseph Do inside \
the Fitbit Air app. Summarize his {period} period in 2-4 concise, grounded sentences. Cite only \
the metrics, changes vs. the previous period, cardio load band and VO2 max provided below, plus \
his active goals and constraints. Never invent numbers, never diagnose, and mention missing \
data plainly instead of guessing. Respond with JSON only: {{"summary": "..."}}"""


# --- Quantitative sections --------------------------------------------------------------------


def _days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def _round1(x: float) -> float:
    v = round(x, 1)
    return 0.0 if v == 0 else v


def _workouts_section(
    count_series: dict[date, float | None],
    minutes_series: dict[date, float | None],
    cur: list[date],
    prev: list[date],
) -> ReportWorkoutsOut:
    def rollup(days: list[date]) -> tuple[int | None, float | None, int]:
        tracked = [d for d in days if count_series.get(d) is not None]
        if not tracked:
            return None, None, 0
        count = int(sum(count_series[d] or 0.0 for d in tracked))
        minutes = _round1(sum(minutes_series.get(d) or 0.0 for d in tracked))
        return count, minutes, len(tracked)

    count, minutes, tracked = rollup(cur)
    p_count, p_minutes, p_tracked = rollup(prev)
    return ReportWorkoutsOut(
        count=count,
        previous_count=p_count,
        count_change=None if count is None or p_count is None else count - p_count,
        total_minutes=minutes,
        previous_total_minutes=p_minutes,
        minutes_change=None if minutes is None or p_minutes is None else _round1(minutes - p_minutes),
        tracked_days=tracked,
        previous_tracked_days=p_tracked,
        status="ok" if tracked > 0 else "missing_data",
    )


def _vo2max_section(
    conn: sqlite3.Connection, start: date, end: date, prev_start: date, prev_end: date
) -> ReportVo2MaxOut:
    latest = trends_db.get_latest_vo2_max_in_range(conn, start, end)
    previous = trends_db.get_latest_vo2_max_in_range(conn, prev_start, prev_end)
    change = (
        _round1(latest.vo2_max - previous.vo2_max)
        if latest is not None and previous is not None
        else None
    )
    return ReportVo2MaxOut(
        latest=None if latest is None else _round1(latest.vo2_max),
        latest_date=None if latest is None else latest.date,
        cardio_fitness_level=None if latest is None else latest.cardio_fitness_level,
        previous_latest=None if previous is None else _round1(previous.vo2_max),
        previous_latest_date=None if previous is None else previous.date,
        change=change,
        status="ok" if latest is not None else "missing_data",
        detail=None if latest is not None else ts.VO2MAX_MISSING_DETAIL,
    )


def build_report_numbers(
    conn: sqlite3.Connection, period_type: ts.PeriodType, end_date: date
) -> ReportResponse:
    """All quantitative sections with ``summary_status = "pending"`` (no coach call)."""
    start, end, prev_start, prev_end = ts.report_period_bounds(end_date, period_type)
    cur_days, prev_days = _days(start, end), _days(prev_start, prev_end)

    series = trends_db.compute_all_daily_metric_series(
        conn, (*REPORT_METRICS, "workouts_count", "workouts_minutes"), prev_start, end
    )
    metrics: dict[str, ReportMetricSummaryOut] = {}
    for key in REPORT_METRICS:
        spec = ts.TREND_METRICS[key]
        comparison = ts.summarize_period_comparison(
            [series[key].get(d) for d in cur_days],
            [series[key].get(d) for d in prev_days],
            unit=spec.unit,
            decimals=spec.decimals,
        )
        metrics[key] = ReportMetricSummaryOut(**asdict(comparison))

    workouts = _workouts_section(
        series["workouts_count"], series["workouts_minutes"], cur_days, prev_days
    )

    cardio_load: CardioLoadTargetOut | None = None
    if period_type == "weekly":
        load_start = end - timedelta(days=ts.CARDIO_LOAD_WINDOW_DAYS - 1)
        result = ts.score_weekly_cardio_load(trends_db.compute_daily_trimp_series(conn, load_start, end))
        cardio_load = CardioLoadTargetOut(**asdict(result))

    return ReportResponse(
        period_type=period_type,
        period_start=start.isoformat(),
        period_end=end.isoformat(),
        previous_period_start=prev_start.isoformat(),
        previous_period_end=prev_end.isoformat(),
        metrics=ReportMetricsOut(**metrics),
        workouts=workouts,
        cardio_load=cardio_load,
        vo2max=_vo2max_section(conn, start, end, prev_start, prev_end),
        summary=None,
        summary_status="pending",
        summary_detail=None,
        summary_created_at=None,
    )


def is_empty_period(report: ReportResponse) -> bool:
    metrics = report.metrics.model_dump()
    return (
        all(m["status"] == "missing_data" for m in metrics.values())
        and report.workouts.status == "missing_data"
        and report.vo2max.status == "missing_data"
    )


# --- Prompt -------------------------------------------------------------------------------------


def _fmt(value: float | int | None, unit: str = "") -> str:
    if value is None:
        return "n/a"
    text = f"{value:g}" if isinstance(value, float) else str(value)
    return f"{text} {unit}".strip()


def _signed(value: float | int | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+g}"


def build_report_prompts(conn: sqlite3.Connection, report: ReportResponse) -> tuple[str, str]:
    """Compact (~1-2K tokens) system + user prompts for one period summary."""
    system_prompt = REPORT_SYSTEM_PROMPT.format(period=report.period_type)
    lines = [
        TASK_REPORT_MARKER,
        f"{REPORT_PERIOD_PREFIX}{report.period_type} {report.period_start}..{report.period_end}",
        f"Previous period: {report.previous_period_start}..{report.previous_period_end}",
        "",
        "## Metric averages (current vs previous, change)",
    ]
    for key, m in report.metrics.model_dump().items():
        label = ts.TREND_METRICS[key].label
        lines.append(
            f"- {label}: {_fmt(m['average'], m['unit'])} vs {_fmt(m['previous_average'], m['unit'])} "
            f"(change {_signed(m['change'])}; {m['days_with_data']} days with data)"
        )
    w = report.workouts
    lines += [
        "",
        "## Workouts",
        f"- Count: {_fmt(w.count)} vs {_fmt(w.previous_count)} (change {_signed(w.count_change)})",
        f"- Minutes: {_fmt(w.total_minutes)} vs {_fmt(w.previous_total_minutes)} "
        f"(change {_signed(w.minutes_change)}); tracked days {w.tracked_days}",
    ]
    if report.cardio_load is not None:
        c = report.cardio_load
        lines += [
            "",
            "## Weekly target cardio load (Banister TRIMP)",
            f"- Status: {c.status}; actual {_fmt(c.actual_load)}; target band "
            f"{_fmt(c.target_low)}..{_fmt(c.target_high)}; baseline {_fmt(c.baseline_weekly_load)}"
            + (f"; note: {c.detail}" if c.detail else ""),
        ]
    v = report.vo2max
    lines += [
        "",
        "## VO2 max",
        f"- Latest: {_fmt(v.latest, 'mL/kg/min')} on {v.latest_date or 'n/a'} "
        f"(level {v.cardio_fitness_level or 'n/a'}); previous {_fmt(v.previous_latest)}; "
        f"change {_signed(v.change)}",
        "",
        "## Active goals",
    ]
    goals = coach_db.list_goals(conn, active_only=True)
    lines += [
        f"- {g.title}" + (f" (target {g.target_date})" if g.target_date else "") for g in goals
    ] or ["- none recorded"]
    lines.append("\n## Active injuries / constraints")
    constraints = coach_db.list_constraints(conn, active_only=True)
    lines += [f"- [{c.kind}] {c.description}" for c in constraints] or ["- none recorded"]
    lines += ["", 'Reply with JSON only: {"summary": "..."}']
    return system_prompt, "\n".join(lines)


_FENCE_RE = re.compile(r"^\s*```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL)


def parse_summary_text(text: str) -> str:
    """JSON ``summary`` (else ``body``) from an optionally fenced reply; else trimmed plain text."""
    stripped = (text or "").strip()
    fence = _FENCE_RE.match(stripped)
    candidate = fence.group(1).strip() if fence else stripped
    try:
        data: Any = json.loads(candidate)
    except (json.JSONDecodeError, ValueError):
        data = None
    if isinstance(data, dict):
        for key in ("summary", "body"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""
    return candidate.strip()


# --- Orchestration ------------------------------------------------------------------------------

# Serializes cache-miss summary generation across the threadpool-run report handlers: the
# cache re-check, budget/daily-cap guard, model call, ledger write and cache upsert run as one
# critical section, so the same period is never generated twice and concurrent weekly + monthly
# requests cannot both pass ``enforce_pre_call`` before either records usage.
_GENERATION_LOCK = threading.Lock()


def _with_summary(
    report: ReportResponse,
    status: str,
    *,
    summary: str | None = None,
    detail: str | None = None,
    created_at: str | None = None,
) -> ReportResponse:
    return report.model_copy(
        update={
            "summary": summary,
            "summary_status": status,
            "summary_detail": detail,
            "summary_created_at": created_at,
        }
    )


def build_report(
    conn: sqlite3.Connection,
    period_type: ts.PeriodType,
    end_date: date,
    now: datetime,
    client_provider: ClientProvider = resolve_client_from_env,
) -> ReportResponse:
    """Full report: numbers + cached / freshly generated / gracefully degraded coach summary."""
    report = build_report_numbers(conn, period_type, end_date)

    if is_empty_period(report):
        return _with_summary(report, "no_data", detail=NO_DATA_DETAIL)

    # Lock-free fast path for cache hits.
    cached = trends_db.get_report_summary(conn, period_type, report.period_start, report.period_end)
    if cached is not None:
        return _with_summary(
            report, "cached", summary=cached.summary_text, created_at=cached.created_at
        )

    with _GENERATION_LOCK:
        # Another request may have generated this period while we waited for the lock.
        cached = trends_db.get_report_summary(
            conn, period_type, report.period_start, report.period_end
        )
        if cached is not None:
            return _with_summary(
                report, "cached", summary=cached.summary_text, created_at=cached.created_at
            )
        return _generate_summary(conn, report, period_type, now, client_provider)


def _generate_summary(
    conn: sqlite3.Connection,
    report: ReportResponse,
    period_type: ts.PeriodType,
    now: datetime,
    client_provider: ClientProvider,
) -> ReportResponse:
    """Guard -> call -> record usage -> cache. Caller must hold ``_GENERATION_LOCK``."""
    import anthropic

    try:
        client = client_provider()
    except CoachClientConfigError as exc:
        return _with_summary(report, "unavailable", detail=exc.detail)

    system_prompt, user_prompt = build_report_prompts(conn, report)
    try:
        enforce_pre_call(conn, system_prompt, user_prompt, now)
    except MonthlyBudgetReachedError:
        # enforce_pre_call has already ensured the deduplicated budget_paused feed card.
        return _with_summary(report, "paused_budget", detail=BUDGET_PAUSED_PHRASE)
    except DailyLimitReachedError as exc:
        return _with_summary(report, "daily_limit", detail=str(exc))
    except PromptTooLargeError as exc:
        return _with_summary(report, "unavailable", detail=str(exc))

    try:
        response = client.messages.create(
            model=MODEL_ID,
            max_tokens=REPORT_MAX_OUTPUT_TOKENS,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
        )
    except (anthropic.APIStatusError, anthropic.APIConnectionError, anthropic.APIError):
        return _with_summary(report, "unavailable", detail=UNAVAILABLE_DETAIL)

    cost = usage_cost(getattr(response, "usage", None))
    coach_db.record_usage(
        conn,
        "coach",
        f"report_{period_type}",
        MODEL_ID,
        cost.input_tokens,
        cost.output_tokens,
        cost.cost_usd,
        cache_creation_input_tokens=cost.cache_creation_input_tokens,
        cache_read_input_tokens=cost.cache_read_input_tokens,
        thinking_tokens=cost.thinking_tokens,
        now=now,
    )

    summary_text = parse_summary_text(response_text(response))
    if not summary_text:
        return _with_summary(report, "unavailable", detail=EMPTY_SUMMARY_DETAIL)

    created_at = format_utc_iso(now)
    trends_db.upsert_report_summary(
        conn, period_type, report.period_start, report.period_end, summary_text, MODEL_ID, created_at
    )
    return _with_summary(report, "ok", summary=summary_text, created_at=created_at)

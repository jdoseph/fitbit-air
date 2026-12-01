"""Prompt assembly (30-60d metrics + memory), response parsing, brief & ask orchestration."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from statistics import fmean
from typing import Any, Literal

from fitbit_air import coach_db, db
from fitbit_air.coach_budget import (
    MAX_OUTPUT_TOKENS,
    MODEL_ID,
    PROMPT_TOKEN_TARGET,
    UsageCost,
    enforce_pre_call,
    estimate_prompt_tokens,
    usage_cost,
)
from fitbit_air.coach_client import (
    QUESTION_CLOSE,
    QUESTION_OPEN,
    TARGET_DATE_PREFIX,
    TASK_ASK_MARKER,
    TASK_BRIEF_MARKER,
    CoachClient,
)
from fitbit_air.coach_models import FeedCard

DEFAULT_WINDOW_DAYS = 60
SHRUNK_WINDOW_DAYS = 30
RECENT_NOTE_DAYS = 14
TRIMMED_NOTE_CHARS = 280

Task = Literal["brief", "ask"]

SYSTEM_PROMPT = """You are the personal recovery and training coach for Joseph Do inside the \
Fitbit Air app (single user, timezone America/Chicago).

Grounding rules:
- Cite the actual scores and numbers provided (recovery, strain, sleep, ACWR, RHR, HRV, workouts).
- Be honest about data gaps: if a metric is missing or its status is not "ok", say so. Never invent \
missing metrics.
- Respect every active injury and constraint. Never prescribe training that conflicts with them.
- Build on the active goals, the active plan, and your recent coach notes.
- Be concise and actionable.

Respond with ONLY a single JSON object (no prose outside it) using this schema:
{
  "card_type": "insight" | "plan_change" | "qa",
  "title": "Short card title",
  "body": "Concise, actionable coaching response.",
  "coach_note": "Optional 1-sentence note to retain for 14 days, or null",
  "plan_update": {"title": "Updated plan title", "summary": "Updated plan summary"} or null
}
Only include plan_update when the training plan should actually change."""


class CoachUpstreamError(Exception):
    """Anthropic SDK / network failure in live mode."""

    code = "upstream_error"


# --- Prompt assembly ------------------------------------------------------------------------


def _fmt(value: float | None, digits: int = 1) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def _avg(values: list[float]) -> float | None:
    return fmean(values) if values else None


def _metric_rows(conn: sqlite3.Connection, target: date, days: int) -> tuple[list[str], list[str]]:
    """Compact per-day rows for ``[target - (days - 1)d, target]`` plus 7d/30d summary lines."""
    from fitbit_air import api  # lazy: api.py mounts the coach router

    start = target - timedelta(days=days - 1)
    rows: list[str] = []
    per_day: list[dict[str, float | None]] = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        sleep_rec = db.get_sleep(conn, day)
        sleep = api.compute_sleep(conn, day)
        strain = api.compute_strain(conn, day)
        rhr = db.get_rhr(conn, day)
        hrv = db.get_hrv(conn, day)
        workouts = db.get_workouts(conn, day)
        hours = None if sleep_rec is None else sleep_rec.time_asleep_min / 60.0
        workout_txt = (
            "; ".join(
                f"{w.sport or 'workout'} {w.duration_min:.0f}min avgHR {w.avg_hr_bpm:.0f}"
                for w in workouts
            )
            or "none"
        )
        strain_val = strain.value if strain.status == "ok" else None
        trimp = strain.total_trimp if strain.status == "ok" else None
        rows.append(
            f"{day.isoformat()} | sleep {sleep.value if sleep.value is not None else 'n/a'}"
            f" ({_fmt(hours)}h) | RHR {_fmt(rhr)} | HRV {_fmt(hrv)} | strain {_fmt(strain_val)}"
            f" (TRIMP {_fmt(trimp)}) | workouts: {workout_txt}"
        )
        per_day.append(
            {
                "sleep": None if sleep.value is None else float(sleep.value),
                "rhr": rhr,
                "hrv": hrv,
                "strain": strain_val,
            }
        )

    summary: list[str] = []
    for span in (7, 30):
        tail = per_day[-span:]

        def col(key: str, tail: list[dict[str, float | None]] = tail) -> list[float]:
            return [v for d in tail if (v := d[key]) is not None]

        summary.append(
            f"{span}-day avg: sleep {_fmt(_avg(col('sleep')))} | RHR {_fmt(_avg(col('rhr')))}"
            f" | HRV {_fmt(_avg(col('hrv')))} | strain {_fmt(_avg(col('strain')))}"
        )
    return rows, summary


def _memory_section(conn: sqlite3.Connection, target: date, trim_notes: bool) -> list[str]:
    lines = ["## Active goals"]
    goals = coach_db.list_goals(conn, active_only=True)
    lines += [
        f"- {g.title}"
        + (f" (target {g.target_date})" if g.target_date else "")
        + (f": {g.detail}" if g.detail else "")
        for g in goals
    ] or ["- none recorded"]

    lines.append("\n## Active plan")
    plan = coach_db.get_active_plan(conn)
    lines.append(f"- {plan.title}: {plan.summary}" if plan else "- none recorded")

    lines.append("\n## Active injuries / constraints")
    constraints = coach_db.list_constraints(conn, active_only=True)
    lines += [f"- [{c.kind}] {c.description}" for c in constraints] or ["- none recorded"]

    lines.append(f"\n## Coach notes (last {RECENT_NOTE_DAYS} days)")
    notes = coach_db.list_recent_coach_notes(conn, target, days=RECENT_NOTE_DAYS)
    note_lines = []
    for n in notes:
        content = n.content
        if trim_notes and len(content) > TRIMMED_NOTE_CHARS:
            content = content[: TRIMMED_NOTE_CHARS - 1] + "…"
        note_lines.append(f"- {n.note_date}: {content}")
    lines += note_lines or ["- none recorded"]
    return lines


def _task_section(task: Task, target: date, question: str | None) -> list[str]:
    if task == "brief":
        return [
            TASK_BRIEF_MARKER,
            (
                f"Write Joseph's morning brief / daily insight for {target.isoformat()}: "
                "summarize readiness from today's scores and recent trends, and recommend "
                'today\'s training. Use card_type "insight", or "plan_change" with a '
                "plan_update if the plan must change."
            ),
        ]
    return [
        TASK_ASK_MARKER,
        (
            'Answer Joseph\'s question using the data above. Use card_type "qa"; include a '
            "plan_update only if the answer changes the training plan."
        ),
        f"{QUESTION_OPEN}{question or ''}{QUESTION_CLOSE}",
    ]


def build_user_prompt(
    conn: sqlite3.Connection,
    target: date,
    task: Task,
    question: str | None = None,
    window_days: int = DEFAULT_WINDOW_DAYS,
    trim_notes: bool = False,
) -> str:
    from fitbit_air import api  # lazy: api.py mounts the coach router

    profile = db.get_user_profile(conn)
    today = api.build_today(conn, target)
    rows, summary = _metric_rows(conn, target, window_days)
    start = target - timedelta(days=window_days - 1)

    parts: list[str] = [
        f"{TARGET_DATE_PREFIX}{target.isoformat()}",
        "",
        "## User profile",
        f"- name: {profile.name}",
        f"- max_hr_bpm: {profile.max_hr_bpm}",
        f"- default_rhr_bpm: {profile.default_rhr_bpm}",
        f"- default_sleep_need_min: {profile.default_sleep_need_min}",
        "",
        f"## Today's scores ({target.isoformat()})",
        today.model_dump_json(),
        "",
        f"## Rolling {window_days}-day metrics ({start.isoformat()} to {target.isoformat()})",
        "date | sleep score (hours asleep) | RHR bpm | HRV rmssd ms | strain (TRIMP) | workouts",
        *rows,
        *summary,
        "",
        *_memory_section(conn, target, trim_notes),
        "",
        *_task_section(task, target, question),
    ]
    return "\n".join(parts)


def assemble_prompts(
    conn: sqlite3.Connection, target: date, task: Task, question: str | None = None
) -> tuple[str, str]:
    """System + user prompt; shrinks to a 30-day window and trims notes above the soft target."""
    user = build_user_prompt(conn, target, task, question, DEFAULT_WINDOW_DAYS)
    if estimate_prompt_tokens(SYSTEM_PROMPT, user) > PROMPT_TOKEN_TARGET:
        user = build_user_prompt(conn, target, task, question, SHRUNK_WINDOW_DAYS, trim_notes=True)
    return SYSTEM_PROMPT, user


# --- Response parsing ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PlanUpdate:
    title: str
    summary: str


@dataclass(frozen=True, slots=True)
class CoachOutput:
    card_type: str | None
    title: str
    body: str
    coach_note: str | None
    plan_update: PlanUpdate | None


_FENCE_RE = re.compile(r"^\s*```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL)


def _str_or_none(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def parse_coach_output(text: str, default_title: str) -> CoachOutput:
    """Parse the JSON reply (optional code fences); fall back cleanly to plain text."""
    stripped = text.strip()
    fence = _FENCE_RE.match(stripped)
    candidate = fence.group(1).strip() if fence else stripped
    try:
        data = json.loads(candidate)
    except (json.JSONDecodeError, ValueError):
        data = None

    if not isinstance(data, dict):
        return CoachOutput(
            card_type=None,
            title=default_title,
            body=stripped or "(empty coach response)",
            coach_note=None,
            plan_update=None,
        )

    plan_update = None
    raw_plan = data.get("plan_update")
    if isinstance(raw_plan, dict):
        p_title, p_summary = (
            _str_or_none(raw_plan.get("title")),
            _str_or_none(raw_plan.get("summary")),
        )
        if p_title and p_summary:
            plan_update = PlanUpdate(title=p_title, summary=p_summary)

    return CoachOutput(
        card_type=_str_or_none(data.get("card_type")),
        title=_str_or_none(data.get("title")) or default_title,
        body=_str_or_none(data.get("body")) or stripped or "(empty coach response)",
        coach_note=_str_or_none(data.get("coach_note")),
        plan_update=plan_update,
    )


def response_text(response: Any) -> str:
    return "".join(
        getattr(block, "text", "")
        for block in getattr(response, "content", None) or []
        if getattr(block, "type", None) == "text"
    )


# --- Orchestration -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BriefResult:
    card: FeedCard
    usage: UsageCost
    model: str


@dataclass(frozen=True, slots=True)
class AskResult:
    question: str
    answer: str
    card: FeedCard
    plan_change_card: FeedCard | None
    usage: UsageCost
    model: str


def _call_model(
    conn: sqlite3.Connection,
    client: CoachClient,
    operation: str,
    system_prompt: str,
    user_prompt: str,
    now: datetime,
) -> tuple[str, UsageCost]:
    """Guard, call ``messages.create`` and record usage. Returns (text, usage)."""
    import anthropic

    enforce_pre_call(conn, system_prompt, user_prompt, now)
    try:
        response = client.messages.create(
            model=MODEL_ID,
            max_tokens=MAX_OUTPUT_TOKENS,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
        )
    except anthropic.APIStatusError as exc:
        raise CoachUpstreamError(f"Anthropic API error (HTTP {exc.status_code}).") from exc
    except anthropic.APIConnectionError as exc:
        raise CoachUpstreamError("Could not reach the Anthropic API.") from exc
    except anthropic.APIError as exc:
        raise CoachUpstreamError("Anthropic API request failed.") from exc

    cost = usage_cost(getattr(response, "usage", None))
    coach_db.record_usage(
        conn,
        "coach",
        operation,
        MODEL_ID,
        cost.input_tokens,
        cost.output_tokens,
        cost.cost_usd,
        cache_creation_input_tokens=cost.cache_creation_input_tokens,
        cache_read_input_tokens=cost.cache_read_input_tokens,
        thinking_tokens=cost.thinking_tokens,
        now=now,
    )
    return response_text(response), cost


def run_brief(
    conn: sqlite3.Connection, client: CoachClient, target: date, now: datetime
) -> BriefResult:
    system_prompt, user_prompt = assemble_prompts(conn, target, "brief")
    text, cost = _call_model(conn, client, "brief", system_prompt, user_prompt, now)
    out = parse_coach_output(text, default_title=f"Morning Brief — {target.isoformat()}")

    is_plan_change = out.plan_update is not None or out.card_type == "plan_change"
    if out.plan_update is not None:
        coach_db.set_active_plan(conn, out.plan_update.title, out.plan_update.summary, now=now)
    card = coach_db.insert_feed_card(
        conn,
        "plan_change" if is_plan_change else "insight",
        out.title,
        out.body,
        target_date=target,
        now=now,
    )
    if out.coach_note:
        coach_db.add_coach_note(conn, target, out.coach_note, source_card_id=card.id, now=now)
    return BriefResult(card=card, usage=cost, model=MODEL_ID)


def run_ask(
    conn: sqlite3.Connection,
    client: CoachClient,
    question: str,
    target: date,
    now: datetime,
) -> AskResult:
    question = question.strip()
    system_prompt, user_prompt = assemble_prompts(conn, target, "ask", question)
    text, cost = _call_model(conn, client, "ask", system_prompt, user_prompt, now)
    out = parse_coach_output(text, default_title="Coach Answer")

    card = coach_db.insert_feed_card(
        conn, "qa", out.title, out.body, question=question, target_date=target, now=now
    )
    plan_card = None
    if out.plan_update is not None:
        coach_db.set_active_plan(conn, out.plan_update.title, out.plan_update.summary, now=now)
        plan_card = coach_db.insert_feed_card(
            conn,
            "plan_change",
            out.plan_update.title,
            out.plan_update.summary,
            target_date=target,
            now=now,
        )
    if out.coach_note:
        coach_db.add_coach_note(conn, target, out.coach_note, source_card_id=card.id, now=now)
    return AskResult(
        question=question,
        answer=out.body,
        card=card,
        plan_change_card=plan_card,
        usage=cost,
        model=MODEL_ID,
    )

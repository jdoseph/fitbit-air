"""Slice 7 behavior impact engine: yes-vs-no mean Recovery/Sleep deltas per journal tag.

Means and counts only -- no regressions, p-values or causal claims. A delta is reported
only when a tag has at least :data:`MIN_GROUP_DAYS` yes days AND no days with a score.
"""

from __future__ import annotations

import sqlite3
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from fitbit_air import journal_db
from fitbit_air.journal_models import JournalTag

MIN_GROUP_DAYS = 5
WINDOW = "all"

ImpactStatus = Literal["ok", "insufficient_data"]


@dataclass(frozen=True, slots=True)
class MetricImpactResult:
    status: ImpactStatus
    delta: float | None
    yes_mean: float | None
    no_mean: float | None
    yes_days: int
    no_days: int
    detail: str | None


@dataclass(frozen=True, slots=True)
class TagImpactResult:
    tag: JournalTag
    recovery: MetricImpactResult
    sleep: MetricImpactResult


def compute_metric_impact(
    yes_scores: Sequence[float],
    no_scores: Sequence[float],
    min_days: int = MIN_GROUP_DAYS,
) -> MetricImpactResult:
    """Pure yes-vs-no mean comparison with the hard ``min_days``/``min_days`` gate."""
    n_yes, n_no = len(yes_scores), len(no_scores)
    if n_yes < min_days or n_no < min_days:
        return MetricImpactResult(
            status="insufficient_data",
            delta=None,
            yes_mean=None,
            no_mean=None,
            yes_days=n_yes,
            no_days=n_no,
            detail=(
                f"Need at least {min_days} yes and {min_days} no days with a score "
                f"(have {n_yes} yes, {n_no} no)."
            ),
        )
    raw_yes = statistics.fmean(yes_scores)
    raw_no = statistics.fmean(no_scores)
    delta = round(raw_yes - raw_no, 1)
    return MetricImpactResult(
        status="ok",
        delta=0.0 if delta == 0.0 else delta,
        yes_mean=round(raw_yes, 1),
        no_mean=round(raw_no, 1),
        yes_days=n_yes,
        no_days=n_no,
        detail=None,
    )


def _sort_key(item: TagImpactResult) -> tuple[int, float, int, int]:
    deltas = [m.delta for m in (item.recovery, item.sleep) if m.delta is not None]
    has_ok = item.recovery.status == "ok" or item.sleep.status == "ok"
    magnitude = max((abs(d) for d in deltas), default=0.0)
    return (0 if has_ok else 1, -magnitude if has_ok else 0.0, item.tag.sort_order, item.tag.id)


def compute_journal_impacts(conn: sqlite3.Connection) -> list[TagImpactResult]:
    """Evaluate every active tag over all journal history (same-date score pairing)."""
    from fitbit_air.api import compute_recovery, compute_sleep  # lazy: avoid import cycles

    tags = journal_db.list_tags(conn, active_only=True)
    entries = journal_db.list_all_active_entries(conn)

    sleep_ok: dict[str, int] = {}
    recovery_ok: dict[str, int] = {}
    for d_str in sorted({d for _, d, _ in entries}):
        d = date.fromisoformat(d_str)
        sleep_res = compute_sleep(conn, d)
        if sleep_res.status == "ok" and sleep_res.value is not None:
            sleep_ok[d_str] = sleep_res.value
        rec_res = compute_recovery(conn, d, sleep_res.value)
        if rec_res.status == "ok" and rec_res.value is not None:
            recovery_ok[d_str] = rec_res.value

    by_tag: dict[int, list[tuple[str, int]]] = {}
    for tag_id, d_str, value in entries:
        by_tag.setdefault(tag_id, []).append((d_str, value))

    results: list[TagImpactResult] = []
    for tag in tags:
        rows = by_tag.get(tag.id, [])
        rec_yes = [recovery_ok[d] for d, v in rows if v == 1 and d in recovery_ok]
        rec_no = [recovery_ok[d] for d, v in rows if v == 0 and d in recovery_ok]
        slp_yes = [sleep_ok[d] for d, v in rows if v == 1 and d in sleep_ok]
        slp_no = [sleep_ok[d] for d, v in rows if v == 0 and d in sleep_ok]
        results.append(
            TagImpactResult(
                tag=tag,
                recovery=compute_metric_impact(rec_yes, rec_no),
                sleep=compute_metric_impact(slp_yes, slp_no),
            )
        )
    results.sort(key=_sort_key)
    return results

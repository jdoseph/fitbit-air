"""Repository functions for coach memory tables, ``coach_feed`` and ``api_usage_ledger``.

Rows are retained indefinitely: status transitions supersede/resolve/archive rather than delete.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta

from fitbit_air.coach_budget import (
    BUDGET_PAUSED_PHRASE,
    chicago_date_key,
    chicago_month_key,
    to_utc_iso,
    utc_now,
)
from fitbit_air.coach_models import (
    CARD_TYPES,
    CoachConstraint,
    CoachGoal,
    CoachNote,
    CoachPlan,
    FeedCard,
    UsageRecord,
)

DateLike = date | str


def _iso_date(d: DateLike) -> str:
    return d.isoformat() if isinstance(d, date) else str(d)


def _ts(now: datetime | None) -> str:
    return to_utc_iso(now if now is not None else utc_now())


# --- Goals --------------------------------------------------------------------------------

_GOAL_COLS = "id, title, detail, target_date, status, created_at, updated_at"


def _goal(row: sqlite3.Row) -> CoachGoal:
    return CoachGoal(**{k: row[k] for k in row.keys()})


def create_goal(
    conn: sqlite3.Connection,
    title: str,
    detail: str = "",
    target_date: DateLike | None = None,
    now: datetime | None = None,
) -> CoachGoal:
    ts = _ts(now)
    with conn:
        cur = conn.execute(
            "INSERT INTO coach_goals (title, detail, target_date, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 'active', ?, ?)",
            (title, detail, None if target_date is None else _iso_date(target_date), ts, ts),
        )
    return get_goal(conn, int(cur.lastrowid or 0))


def get_goal(conn: sqlite3.Connection, goal_id: int) -> CoachGoal:
    row = conn.execute(f"SELECT {_GOAL_COLS} FROM coach_goals WHERE id = ?", (goal_id,)).fetchone()
    if row is None:
        raise KeyError(f"coach goal {goal_id} not found")
    return _goal(row)


def list_goals(conn: sqlite3.Connection, active_only: bool = True) -> list[CoachGoal]:
    where = " WHERE status = 'active'" if active_only else ""
    rows = conn.execute(f"SELECT {_GOAL_COLS} FROM coach_goals{where} ORDER BY id").fetchall()
    return [_goal(r) for r in rows]


def update_goal_status(
    conn: sqlite3.Connection, goal_id: int, status: str, now: datetime | None = None
) -> CoachGoal:
    with conn:
        conn.execute(
            "UPDATE coach_goals SET status = ?, updated_at = ? WHERE id = ?",
            (status, _ts(now), goal_id),
        )
    return get_goal(conn, goal_id)


# --- Plans --------------------------------------------------------------------------------

_PLAN_COLS = "id, title, summary, status, created_at, updated_at"


def _plan(row: sqlite3.Row) -> CoachPlan:
    return CoachPlan(**{k: row[k] for k in row.keys()})


def set_active_plan(
    conn: sqlite3.Connection, title: str, summary: str, now: datetime | None = None
) -> CoachPlan:
    """Supersede any active plan and insert a new active one in a single transaction."""
    ts = _ts(now)
    with conn:
        conn.execute(
            "UPDATE coach_plans SET status = 'superseded', updated_at = ? WHERE status = 'active'",
            (ts,),
        )
        cur = conn.execute(
            "INSERT INTO coach_plans (title, summary, status, created_at, updated_at) "
            "VALUES (?, ?, 'active', ?, ?)",
            (title, summary, ts, ts),
        )
    row = conn.execute(
        f"SELECT {_PLAN_COLS} FROM coach_plans WHERE id = ?", (int(cur.lastrowid or 0),)
    ).fetchone()
    return _plan(row)


def get_active_plan(conn: sqlite3.Connection) -> CoachPlan | None:
    row = conn.execute(
        f"SELECT {_PLAN_COLS} FROM coach_plans WHERE status = 'active' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return None if row is None else _plan(row)


def list_plans(conn: sqlite3.Connection) -> list[CoachPlan]:
    rows = conn.execute(f"SELECT {_PLAN_COLS} FROM coach_plans ORDER BY id").fetchall()
    return [_plan(r) for r in rows]


# --- Constraints / injuries ---------------------------------------------------------------

_CONSTRAINT_COLS = "id, kind, description, status, created_at, updated_at"


def _constraint(row: sqlite3.Row) -> CoachConstraint:
    return CoachConstraint(**{k: row[k] for k in row.keys()})


def get_constraint(conn: sqlite3.Connection, constraint_id: int) -> CoachConstraint:
    row = conn.execute(
        f"SELECT {_CONSTRAINT_COLS} FROM coach_constraints WHERE id = ?", (constraint_id,)
    ).fetchone()
    if row is None:
        raise KeyError(f"coach constraint {constraint_id} not found")
    return _constraint(row)


def create_constraint(
    conn: sqlite3.Connection,
    description: str,
    kind: str = "constraint",
    now: datetime | None = None,
) -> CoachConstraint:
    ts = _ts(now)
    with conn:
        cur = conn.execute(
            "INSERT INTO coach_constraints (kind, description, status, created_at, updated_at) "
            "VALUES (?, ?, 'active', ?, ?)",
            (kind, description, ts, ts),
        )
    return get_constraint(conn, int(cur.lastrowid or 0))


def list_constraints(conn: sqlite3.Connection, active_only: bool = True) -> list[CoachConstraint]:
    where = " WHERE status = 'active'" if active_only else ""
    rows = conn.execute(
        f"SELECT {_CONSTRAINT_COLS} FROM coach_constraints{where} ORDER BY id"
    ).fetchall()
    return [_constraint(r) for r in rows]


def update_constraint_status(
    conn: sqlite3.Connection, constraint_id: int, status: str, now: datetime | None = None
) -> CoachConstraint:
    with conn:
        conn.execute(
            "UPDATE coach_constraints SET status = ?, updated_at = ? WHERE id = ?",
            (status, _ts(now), constraint_id),
        )
    return get_constraint(conn, constraint_id)


# --- Coach notes --------------------------------------------------------------------------

_NOTE_COLS = "id, note_date, content, source_card_id, created_at"


def _note(row: sqlite3.Row) -> CoachNote:
    return CoachNote(**{k: row[k] for k in row.keys()})


def add_coach_note(
    conn: sqlite3.Connection,
    note_date: DateLike,
    content: str,
    source_card_id: int | None = None,
    now: datetime | None = None,
) -> CoachNote:
    with conn:
        cur = conn.execute(
            "INSERT INTO coach_notes (note_date, content, source_card_id, created_at) "
            "VALUES (?, ?, ?, ?)",
            (_iso_date(note_date), content, source_card_id, _ts(now)),
        )
    row = conn.execute(
        f"SELECT {_NOTE_COLS} FROM coach_notes WHERE id = ?", (int(cur.lastrowid or 0),)
    ).fetchone()
    return _note(row)


def list_recent_coach_notes(
    conn: sqlite3.Connection, target_date: DateLike, days: int = 14
) -> list[CoachNote]:
    """Notes with ``note_date`` in inclusive ``[target_date - (days - 1)d, target_date]``."""
    end = target_date if isinstance(target_date, date) else date.fromisoformat(str(target_date))
    start = end - timedelta(days=days - 1)
    rows = conn.execute(
        f"SELECT {_NOTE_COLS} FROM coach_notes WHERE note_date BETWEEN ? AND ? "
        "ORDER BY note_date ASC, id ASC",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    return [_note(r) for r in rows]


def list_all_coach_notes(conn: sqlite3.Connection) -> list[CoachNote]:
    rows = conn.execute(
        f"SELECT {_NOTE_COLS} FROM coach_notes ORDER BY note_date ASC, id ASC"
    ).fetchall()
    return [_note(r) for r in rows]


# --- Feed ---------------------------------------------------------------------------------

_CARD_COLS = "id, card_type, title, body, question, target_date, chicago_month, created_at"


def _card(row: sqlite3.Row) -> FeedCard:
    return FeedCard(**{k: row[k] for k in row.keys()})


def get_feed_card(conn: sqlite3.Connection, card_id: int) -> FeedCard:
    row = conn.execute(f"SELECT {_CARD_COLS} FROM coach_feed WHERE id = ?", (card_id,)).fetchone()
    if row is None:
        raise KeyError(f"feed card {card_id} not found")
    return _card(row)


def insert_feed_card(
    conn: sqlite3.Connection,
    card_type: str,
    title: str,
    body: str,
    question: str | None = None,
    target_date: DateLike | None = None,
    chicago_month: str | None = None,
    now: datetime | None = None,
) -> FeedCard:
    if card_type not in CARD_TYPES:
        raise ValueError(f"unknown card_type: {card_type}")
    with conn:
        cur = conn.execute(
            "INSERT INTO coach_feed "
            "(card_type, title, body, question, target_date, chicago_month, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                card_type,
                title,
                body,
                question,
                None if target_date is None else _iso_date(target_date),
                chicago_month,
                _ts(now),
            ),
        )
    return get_feed_card(conn, int(cur.lastrowid or 0))


def _find_budget_paused_card(conn: sqlite3.Connection, chicago_month: str) -> FeedCard | None:
    row = conn.execute(
        f"SELECT {_CARD_COLS} FROM coach_feed "
        "WHERE card_type = 'budget_paused' AND chicago_month = ? ORDER BY id LIMIT 1",
        (chicago_month,),
    ).fetchone()
    return None if row is None else _card(row)


def has_budget_paused_card(conn: sqlite3.Connection, chicago_month: str) -> bool:
    return _find_budget_paused_card(conn, chicago_month) is not None


def ensure_budget_paused_card(
    conn: sqlite3.Connection,
    chicago_month: str,
    target_date: DateLike,
    body: str,
    now: datetime | None = None,
) -> FeedCard:
    """Return the month's existing ``budget_paused`` card, or insert exactly one."""
    existing = _find_budget_paused_card(conn, chicago_month)
    if existing is not None:
        return existing
    try:
        return insert_feed_card(
            conn,
            "budget_paused",
            BUDGET_PAUSED_PHRASE,
            body,
            target_date=target_date,
            chicago_month=chicago_month,
            now=now,
        )
    except sqlite3.IntegrityError:
        # Lost a race against the unique partial index: return the winner.
        existing = _find_budget_paused_card(conn, chicago_month)
        if existing is None:
            raise
        return existing


def list_feed_cards(conn: sqlite3.Connection, limit: int = 50) -> list[FeedCard]:
    rows = conn.execute(
        f"SELECT {_CARD_COLS} FROM coach_feed ORDER BY created_at DESC, id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [_card(r) for r in rows]


# --- Usage ledger ---------------------------------------------------------------------------

_USAGE_COLS = (
    "id, source, operation, model, input_tokens, output_tokens, cache_creation_input_tokens, "
    "cache_read_input_tokens, thinking_tokens, cost_usd, chicago_date, chicago_month, created_at"
)


def record_usage(
    conn: sqlite3.Connection,
    source: str,
    operation: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cost_usd: float,
    cache_creation_input_tokens: int = 0,
    cache_read_input_tokens: int = 0,
    thinking_tokens: int = 0,
    now: datetime | None = None,
) -> UsageRecord:
    when = now if now is not None else utc_now()
    with conn:
        cur = conn.execute(
            f"INSERT INTO api_usage_ledger ({_USAGE_COLS.removeprefix('id, ')}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                source,
                operation,
                model,
                input_tokens,
                output_tokens,
                cache_creation_input_tokens,
                cache_read_input_tokens,
                thinking_tokens,
                float(cost_usd),
                chicago_date_key(when),
                chicago_month_key(when),
                to_utc_iso(when),
            ),
        )
    row = conn.execute(
        f"SELECT {_USAGE_COLS} FROM api_usage_ledger WHERE id = ?", (int(cur.lastrowid or 0),)
    ).fetchone()
    return UsageRecord(**{k: row[k] for k in row.keys()})


def get_month_spend_usd(conn: sqlite3.Connection, chicago_month: str) -> float:
    """``SUM(cost_usd)`` across all sources for a Chicago ``YYYY-MM``."""
    row = conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0.0) FROM api_usage_ledger WHERE chicago_month = ?",
        (chicago_month,),
    ).fetchone()
    return float(row[0])


def get_daily_coach_call_count(conn: sqlite3.Connection, chicago_date: str) -> int:
    """``COUNT(*)`` of ``source = 'coach'`` rows for a Chicago ``YYYY-MM-DD``."""
    row = conn.execute(
        "SELECT COUNT(*) FROM api_usage_ledger WHERE source = 'coach' AND chicago_date = ?",
        (chicago_date,),
    ).fetchone()
    return int(row[0])

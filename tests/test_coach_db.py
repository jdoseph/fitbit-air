"""Coach migration & repository tests (Slice 6, AC-2)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta

import pytest

from fitbit_air import coach_db, db
from fitbit_air.coach_budget import BUDGET_PAUSED_PHRASE
from fitbit_air.migrations import apply_migrations

D = date(2026, 3, 1)
T0 = datetime(2026, 3, 1, 13, 0, 0, tzinfo=UTC)

NEW_TABLES = {
    "coach_goals",
    "coach_plans",
    "coach_constraints",
    "coach_notes",
    "coach_feed",
    "api_usage_ledger",
}
NEW_INDEXES = {
    "idx_coach_feed_created",
    "idx_coach_feed_budget_paused_month",
    "idx_coach_notes_date",
    "idx_api_usage_chicago_month",
    "idx_api_usage_source_date",
}


@pytest.fixture
def conn(tmp_path):
    with closing(db.get_connection(tmp_path / "coach.db")) as c:
        yield c


def _names(c: sqlite3.Connection, kind: str) -> set[str]:
    rows = c.execute("SELECT name FROM sqlite_master WHERE type = ?", (kind,)).fetchall()
    return {r[0] for r in rows}


# --- Migrations ------------------------------------------------------------------------


def test_init_db_creates_coach_tables_and_indexes(conn) -> None:
    assert NEW_TABLES <= _names(conn, "table")
    assert NEW_INDEXES <= _names(conn, "index")
    applied = [r[0] for r in conn.execute("SELECT version FROM schema_migrations")]
    assert "006_coach_feed" in applied


def test_migrations_are_idempotent(conn) -> None:
    coach_db.create_goal(conn, "Run a sub-20 5k", now=T0)
    before = _names(conn, "table") | _names(conn, "index")
    db.init_db(conn)
    db.init_db(conn)
    assert apply_migrations(conn) == []
    assert (_names(conn, "table") | _names(conn, "index")) == before
    assert (
        conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE version = '006_coach_feed'").fetchone()[0]
        == 1
    )
    assert len(coach_db.list_goals(conn)) == 1


def test_upgrades_existing_slice1_db_without_losing_rows(tmp_path) -> None:
    path = tmp_path / "slice1.db"
    with closing(sqlite3.connect(path)) as raw:
        raw.executescript(db.DDL)  # Slice 1 schema only, no migrations
        raw.execute("INSERT INTO daily_rhr (date, rhr_bpm) VALUES ('2026-03-01', 54.0)")
        raw.execute(
            "INSERT INTO workouts (date, start_time, duration_min, avg_hr_bpm, max_hr_bpm, sport) "
            "VALUES ('2026-03-01', '2026-03-01T07:00:00', 30, 150, 170, 'running')"
        )
        raw.execute("UPDATE user_profile SET name = 'Joe' WHERE id = 1")
        raw.commit()
        assert not (NEW_TABLES & _names(raw, "table"))

    with closing(db.get_connection(path)) as upgraded:
        assert NEW_TABLES <= _names(upgraded, "table")
        assert NEW_INDEXES <= _names(upgraded, "index")
        assert db.get_rhr(upgraded, "2026-03-01") == 54.0
        assert len(db.get_workouts(upgraded, "2026-03-01")) == 1
        assert db.get_user_profile(upgraded).name == "Joe"


# --- Goals / plans / constraints ------------------------------------------------------------


def test_goal_crud_keeps_rows(conn) -> None:
    g1 = coach_db.create_goal(conn, "Sub-20 5k", detail="Spring race", target_date=D, now=T0)
    g2 = coach_db.create_goal(conn, "Sleep 8h", now=T0)
    assert g1.status == "active" and g1.target_date == "2026-03-01"
    assert g1.created_at == "2026-03-01T13:00:00Z"

    done = coach_db.update_goal_status(conn, g1.id, "completed", now=T0 + timedelta(hours=1))
    assert done.status == "completed" and done.updated_at == "2026-03-01T14:00:00Z"
    assert [g.id for g in coach_db.list_goals(conn)] == [g2.id]
    assert [g.id for g in coach_db.list_goals(conn, active_only=False)] == [g1.id, g2.id]


def test_set_active_plan_supersedes_without_deleting(conn) -> None:
    assert coach_db.get_active_plan(conn) is None
    p1 = coach_db.set_active_plan(conn, "Base build", "4x easy runs/week", now=T0)
    p2 = coach_db.set_active_plan(conn, "Deload", "Easy week", now=T0 + timedelta(days=1))
    assert coach_db.get_active_plan(conn) == p2
    plans = coach_db.list_plans(conn)
    assert [(p.id, p.status) for p in plans] == [(p1.id, "superseded"), (p2.id, "active")]
    active = conn.execute("SELECT COUNT(*) FROM coach_plans WHERE status = 'active'").fetchone()
    assert active[0] == 1


def test_constraint_crud(conn) -> None:
    c1 = coach_db.create_constraint(conn, "Sore left knee", kind="injury", now=T0)
    c2 = coach_db.create_constraint(conn, "No gym on weekdays", now=T0)
    assert c1.kind == "injury" and c2.kind == "constraint"
    coach_db.update_constraint_status(conn, c1.id, "resolved", now=T0)
    assert [c.id for c in coach_db.list_constraints(conn)] == [c2.id]
    assert len(coach_db.list_constraints(conn, active_only=False)) == 2


@pytest.mark.parametrize(
    "table, cols, values",
    [
        ("coach_goals", "user_id, title, created_at, updated_at", (2, "x", "t", "t")),
        ("coach_plans", "user_id, title, summary, created_at, updated_at", (2, "x", "y", "t", "t")),
        ("coach_constraints", "user_id, description, created_at, updated_at", (2, "x", "t", "t")),
        ("coach_notes", "user_id, note_date, content, created_at", (2, "2026-03-01", "x", "t")),
        ("coach_feed", "user_id, card_type, title, body, created_at", (2, "qa", "x", "y", "t")),
    ],
)
def test_single_user_check_enforced(conn, table, cols, values) -> None:
    placeholders = ", ".join("?" for _ in values)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({placeholders})", values)


def test_invalid_statuses_and_card_types_rejected(conn) -> None:
    goal = coach_db.create_goal(conn, "x", now=T0)
    with pytest.raises(sqlite3.IntegrityError):
        coach_db.update_goal_status(conn, goal.id, "deleted")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO coach_feed (card_type, title, body, created_at) VALUES ('meme','x','y','t')"
        )
    with pytest.raises(ValueError):
        coach_db.insert_feed_card(conn, "meme", "x", "y")


# --- Coach notes -----------------------------------------------------------------------------


def test_recent_notes_window_is_strictly_14_days(conn) -> None:
    for offset in (-20, -14, -13, -5, 0, 1):
        coach_db.add_coach_note(conn, D + timedelta(days=offset), f"note {offset}", now=T0)
    recent = coach_db.list_recent_coach_notes(conn, D, days=14)
    assert [n.content for n in recent] == ["note -13", "note -5", "note 0"]
    assert recent[0].note_date == (D - timedelta(days=13)).isoformat()
    # String dates work too, and notes are retained indefinitely.
    assert coach_db.list_recent_coach_notes(conn, "2026-03-01") == recent
    assert len(coach_db.list_all_coach_notes(conn)) == 6


def test_recent_notes_ordered_by_date_then_id(conn) -> None:
    b = coach_db.add_coach_note(conn, D, "b", now=T0)
    a = coach_db.add_coach_note(conn, D - timedelta(days=1), "a", now=T0)
    c = coach_db.add_coach_note(conn, D, "c", now=T0)
    assert [n.id for n in coach_db.list_recent_coach_notes(conn, D)] == [a.id, b.id, c.id]


def test_note_links_source_card(conn) -> None:
    card = coach_db.insert_feed_card(conn, "insight", "t", "b", target_date=D, now=T0)
    note = coach_db.add_coach_note(conn, D, "keep this", source_card_id=card.id, now=T0)
    assert note.source_card_id == card.id


# --- Feed ----------------------------------------------------------------------------------------


def test_list_feed_cards_newest_first(conn) -> None:
    old = coach_db.insert_feed_card(conn, "insight", "old", "b", target_date=D, now=T0)
    tie1 = coach_db.insert_feed_card(
        conn, "qa", "tie1", "b", question="q?", now=T0 + timedelta(hours=1)
    )
    tie2 = coach_db.insert_feed_card(conn, "plan_change", "tie2", "b", now=T0 + timedelta(hours=1))
    newest = coach_db.insert_feed_card(conn, "insight", "new", "b", now=T0 + timedelta(hours=2))
    cards = coach_db.list_feed_cards(conn)
    assert [c.id for c in cards] == [newest.id, tie2.id, tie1.id, old.id]
    assert [c.id for c in coach_db.list_feed_cards(conn, limit=2)] == [newest.id, tie2.id]
    assert cards[2].question == "q?"


def test_ensure_budget_paused_card_dedupes_per_month(conn) -> None:
    first = coach_db.ensure_budget_paused_card(conn, "2026-03", "2026-03-05", "body", now=T0)
    again = coach_db.ensure_budget_paused_card(conn, "2026-03", "2026-03-20", "other", now=T0)
    assert again == first
    assert first.title == BUDGET_PAUSED_PHRASE
    assert first.card_type == "budget_paused" and first.chicago_month == "2026-03"
    april = coach_db.ensure_budget_paused_card(conn, "2026-04", "2026-04-01", "body", now=T0)
    assert april.id != first.id
    with pytest.raises(sqlite3.IntegrityError):
        coach_db.insert_feed_card(conn, "budget_paused", "dup", "dup", chicago_month="2026-03")


# --- Usage ledger ------------------------------------------------------------------------------


def test_usage_ledger_spend_and_daily_counts(conn) -> None:
    noon_chi = datetime(2026, 3, 10, 18, 0, tzinfo=UTC)  # 12:00 CDT
    row = coach_db.record_usage(
        conn, "coach", "ask", "claude-haiku-5-5", 100, 10, 0.25, now=noon_chi
    )
    assert (row.chicago_date, row.chicago_month, row.created_at) == (
        "2026-03-10",
        "2026-03",
        "2026-03-10T18:00:00Z",
    )
    coach_db.record_usage(conn, "eval", "grade", "claude-haiku-5-5", 1, 1, 0.5, now=noon_chi)
    coach_db.record_usage(
        conn, "coach", "ask", "claude-haiku-5-5", 1, 1, 1.0, now=noon_chi - timedelta(days=1)
    )
    assert coach_db.get_month_spend_usd(conn, "2026-03") == pytest.approx(1.75)
    assert coach_db.get_month_spend_usd(conn, "2026-04") == 0.0
    assert coach_db.get_daily_coach_call_count(conn, "2026-03-10") == 1
    assert coach_db.get_daily_coach_call_count(conn, "2026-03-09") == 1

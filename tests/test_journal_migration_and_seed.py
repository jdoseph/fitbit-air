"""Slice 7 migration + seed tests (AC-1, AC-2, AC-6)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pytest

from fitbit_air import db, journal_db
from fitbit_air.journal_impact import compute_journal_impacts
from fitbit_air.migrations import MIGRATIONS_DIR, apply_migrations, migration_files
from fitbit_air.seed import seed_database

EXPECTED_TAGS = [
    (1, "alcohol", "Alcohol", 10, 1),
    (2, "late_caffeine", "Late Caffeine", 20, 1),
    (3, "late_meal", "Late Meal", 30, 1),
    (4, "screens_before_bed", "Screens Before Bed", 40, 1),
    (5, "magnesium", "Magnesium", 50, 1),
    (6, "melatonin", "Melatonin", 60, 1),
    (7, "reading_before_bed", "Reading Before Bed", 70, 1),
    (8, "stretching_mobility", "Stretching / Mobility", 80, 1),
    (9, "high_stress_day", "High Stress Day", 90, 1),
    (10, "travel", "Travel", 100, 1),
]


def _names(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'index')")}


def _tags(conn) -> list[tuple]:
    return [tuple(r) for r in conn.execute(
        "SELECT id, slug, display_name, sort_order, active FROM journal_tags ORDER BY id"
    )]


def _entries(path: Path) -> list[tuple]:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(
            "SELECT date, tag_id, value, logged_at FROM journal_entries ORDER BY date, tag_id"
        ).fetchall()


def _daily(path: Path) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(path)) as conn:
        out = {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall() for t in db.DATA_TABLES}
        out["user_profile"] = conn.execute("SELECT * FROM user_profile").fetchall()
        return out


# --- Migration ------------------------------------------------------------------------


def test_migration_discovered_in_order() -> None:
    stems = [p.stem for p in migration_files()]
    assert "007_journal" in stems
    assert stems == sorted(stems)
    assert stems.index("003_local_server") < stems.index("007_journal")


def test_migration_is_additive_only() -> None:
    sql = (MIGRATIONS_DIR / "007_journal.sql").read_text(encoding="utf-8").upper()
    statements = [s.strip() for s in sql.split(";") if s.strip()]
    statements = ["\n".join(ln for ln in s.splitlines() if not ln.startswith("--")) for s in statements]
    for stmt in statements:
        assert stmt.startswith(
            ("CREATE TABLE IF NOT EXISTS", "CREATE INDEX IF NOT EXISTS", "INSERT OR IGNORE INTO")
        ), stmt
    assert "CREATE TABLE IF NOT EXISTS JOURNAL_TAGS" in sql
    assert "CREATE TABLE IF NOT EXISTS JOURNAL_ENTRIES" in sql
    assert "CREATE INDEX IF NOT EXISTS IDX_JOURNAL_ENTRIES_TAG_DATE" in sql
    assert "INSERT OR IGNORE INTO JOURNAL_TAGS" in sql


def test_init_db_creates_tables_and_catalog(tmp_path) -> None:
    with closing(db.get_connection(tmp_path / "m.db")) as conn:
        assert {"journal_tags", "journal_entries", "idx_journal_entries_tag_date"} <= _names(conn)
        assert _tags(conn) == EXPECTED_TAGS
        versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations")]
        assert "007_journal" in versions
        assert conn.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0] == 0


def test_default_tags_mirror_migration() -> None:
    assert list(journal_db.DEFAULT_JOURNAL_TAGS) == EXPECTED_TAGS


def test_migration_idempotent_preserves_entries(tmp_path) -> None:
    path = tmp_path / "m.db"
    with closing(db.get_connection(path)) as conn:
        journal_db.apply_day_updates(conn, "2026-03-01", [(1, True), (5, False)], "2026-03-01T14:00:00Z")
        # A user-renamed tag must not be overwritten by INSERT OR IGNORE re-runs.
        conn.execute("UPDATE journal_tags SET display_name = 'Booze' WHERE id = 1")
        conn.commit()
        assert apply_migrations(conn) == []
        conn.executescript((MIGRATIONS_DIR / "007_journal.sql").read_text(encoding="utf-8"))
        journal_db.ensure_default_tags(conn)
        db.init_db(conn)
    with closing(db.get_connection(path)) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM schema_migrations WHERE version = '007_journal'"
        ).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM journal_tags").fetchone()[0] == 10
        assert conn.execute("SELECT display_name FROM journal_tags WHERE id = 1").fetchone()[0] == "Booze"
    assert _entries(path) == [
        ("2026-03-01", 1, 1, "2026-03-01T14:00:00Z"),
        ("2026-03-01", 5, 0, "2026-03-01T14:00:00Z"),
    ]


def test_pre_journal_database_is_upgraded(tmp_path) -> None:
    path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(path)) as raw:
        raw.executescript(db.DDL)
        raw.execute("INSERT INTO daily_rhr (date, rhr_bpm) VALUES ('2026-03-01', 52.0)")
        raw.commit()
        assert "007_journal" in apply_migrations(raw)
        assert _tags(raw) == EXPECTED_TAGS
        assert raw.execute("SELECT rhr_bpm FROM daily_rhr").fetchone()[0] == 52.0


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO journal_entries VALUES ('2026-03-01', 1, 2, 'x')",
        "INSERT INTO journal_entries VALUES ('2026-03-01', 1, -1, 'x')",
        "INSERT INTO journal_entries VALUES ('2026-3-1', 1, 1, 'x')",
        "INSERT INTO journal_entries VALUES ('2026-03-01', 99, 1, 'x')",
        "INSERT INTO journal_entries VALUES ('2026-03-01', 1, NULL, 'x')",
        "INSERT INTO journal_entries VALUES ('2026-03-01', 1, 1, NULL)",
        "INSERT INTO journal_tags VALUES (11, '', 'Blank', 110, 1)",
        "INSERT INTO journal_tags VALUES (11, 'alcohol', 'Dup slug', 110, 1)",
        "INSERT INTO journal_tags VALUES (11, 'new', '', 110, 1)",
        "INSERT INTO journal_tags VALUES (11, 'new', 'New', 10, 1)",
        "INSERT INTO journal_tags VALUES (11, 'new', 'New', 110, 2)",
    ],
)
def test_constraints_enforced(tmp_path, sql) -> None:
    with closing(db.get_connection(tmp_path / "c.db")) as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(sql)


def test_primary_key_and_restrict(tmp_path) -> None:
    with closing(db.get_connection(tmp_path / "c.db")) as conn:
        conn.execute("INSERT INTO journal_entries VALUES ('2026-03-01', 1, 1, '2026-03-01T14:00:00Z')")
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO journal_entries VALUES ('2026-03-01', 1, 0, '2026-03-01T15:00:00Z')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM journal_tags WHERE id = 1")


# --- Seed --------------------------------------------------------------------------------


@pytest.fixture
def seeded(tmp_path) -> Path:
    path = tmp_path / "seed.db"
    seed_database(path)
    return path


def test_seed_writes_catalog_and_110_entries(seeded) -> None:
    with closing(db.get_connection(seeded)) as conn:
        assert _tags(conn) == EXPECTED_TAGS
    rows = _entries(seeded)
    assert len(rows) == 110
    assert all(logged == f"{d}T14:00:00Z" for d, _, _, logged in rows)
    assert all(v in (0, 1) for _, _, v, _ in rows)
    assert min(d for d, *_ in rows) >= "2026-01-01" and max(d for d, *_ in rows) == "2026-03-01"


def test_seed_end_date_mixed_checkin(seeded) -> None:
    with closing(db.get_connection(seeded)) as conn:
        day = journal_db.get_day_entries(conn, "2026-03-01")
        slugs = {t.id: t.slug for t in journal_db.list_tags(conn)}
    values = {slugs[tag_id]: rec.value for tag_id, rec in day.items()}
    assert values == {
        "screens_before_bed": 1,
        "reading_before_bed": 1,
        "late_meal": 0,
        "stretching_mobility": 0,
    }


def test_seed_is_deterministic_across_paths(tmp_path) -> None:
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    seed_database(a)
    seed_database(b)
    assert _entries(a) == _entries(b)


def test_reseed_is_idempotent_and_clears_foreign_entries(seeded) -> None:
    before = _entries(seeded)
    with closing(db.get_connection(seeded)) as conn:
        journal_db.apply_day_updates(conn, "2020-01-01", [(6, True), (9, False)], "2020-01-01T00:00:00Z")
        journal_db.apply_day_updates(conn, "2026-03-01", [(1, True)], "2026-03-01T23:00:00Z")
    seed_database(seeded)
    assert _entries(seeded) == before


def test_seed_keeps_existing_rows_bit_for_bit(tmp_path, monkeypatch) -> None:
    with_journal = tmp_path / "with.db"
    seed_database(with_journal)
    monkeypatch.setattr(journal_db, "seed_journal", lambda *a, **k: 0)
    without_journal = tmp_path / "without.db"
    seed_database(without_journal)
    assert _daily(with_journal) == _daily(without_journal)
    assert _entries(without_journal) == []


def test_seed_journal_failure_rolls_back(seeded, monkeypatch) -> None:
    before_entries, before_daily = _entries(seeded), _daily(seeded)

    def boom(*args, **kwargs):
        raise RuntimeError("journal boom")

    monkeypatch.setattr(journal_db, "seed_journal", boom)
    with pytest.raises(RuntimeError, match="journal boom"):
        seed_database(seeded, seed=7)
    assert _entries(seeded) == before_entries
    assert _daily(seeded) == before_daily


@pytest.mark.parametrize(("days", "expected_rows"), [(1, 5), (3, 17), (5, 28), (10, 53)])
def test_seed_small_days(tmp_path, days, expected_rows) -> None:
    path = tmp_path / f"s{days}.db"
    end = date(2026, 3, 1)
    seed_database(path, days=days, end_date=end)
    rows = _entries(path)
    assert len(rows) == expected_rows
    start = (end - timedelta(days=days - 1)).isoformat()
    assert all(start <= d <= end.isoformat() for d, *_ in rows)
    with closing(db.get_connection(path)) as conn:
        assert _tags(conn) == EXPECTED_TAGS
        results = compute_journal_impacts(conn)
    assert len(results) == 10
    for r in results:
        for m in (r.recovery, r.sleep):
            if m.status == "insufficient_data":
                assert m.delta is None


def _impact_map(path: Path) -> dict:
    with closing(db.get_connection(path)) as conn:
        return {r.tag.slug: r for r in compute_journal_impacts(conn)}


def _t(m) -> tuple:
    return (m.status, m.delta, m.yes_mean, m.no_mean, m.yes_days, m.no_days)


@pytest.mark.parametrize("end", [date(2026, 3, 1), date(2026, 11, 30)])
def test_seed_pinned_impacts(tmp_path, end) -> None:
    path = tmp_path / "pin.db"
    seed_database(path, end_date=end)
    r = _impact_map(path)
    assert _t(r["alcohol"].recovery) == ("ok", -32.3, 42.9, 75.2, 12, 18)
    assert _t(r["alcohol"].sleep) == ("ok", -2.7, 88.5, 91.2, 12, 18)
    assert _t(r["late_caffeine"].sleep) == ("ok", -16.4, 79.8, 96.2, 12, 18)
    assert _t(r["late_caffeine"].recovery) == ("ok", -4.3, 58.8, 63.1, 10, 17)
    assert _t(r["magnesium"].sleep) == ("ok", 18.4, 97.7, 79.3, 10, 10)
    assert _t(r["magnesium"].recovery) == ("ok", 9.6, 69.1, 59.6, 9, 9)
    for slug, counts in [
        ("late_meal", (4, 6)),
        ("screens_before_bed", (6, 4)),
        ("reading_before_bed", (3, 3)),
        ("stretching_mobility", (2, 2)),
        ("melatonin", (0, 0)),
        ("high_stress_day", (0, 0)),
        ("travel", (0, 0)),
    ]:
        for m in (r[slug].recovery, r[slug].sleep):
            assert _t(m) == ("insufficient_data", None, None, None, *counts)
    with closing(db.get_connection(path)) as conn:
        order = [x.tag.slug for x in compute_journal_impacts(conn)]
    assert order[:3] == ["alcohol", "magnesium", "late_caffeine"]

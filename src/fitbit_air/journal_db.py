"""Slice 7 journal repository: tag catalog, check-in queries/upserts, deterministic seed."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import date, timedelta

from fitbit_air.journal_models import JournalEntryRecord, JournalTag

DateLike = date | str

# Mirrors the ``INSERT OR IGNORE`` catalog in ``migrations/007_journal.sql``.
# (id, slug, display_name, sort_order, active)
DEFAULT_JOURNAL_TAGS: tuple[tuple[int, str, str, int, int], ...] = (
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
)


def _iso(d: DateLike) -> str:
    return d.isoformat() if isinstance(d, date) else str(d)


def _tag(row: sqlite3.Row | tuple) -> JournalTag:
    return JournalTag(
        id=int(row[0]),
        slug=str(row[1]),
        display_name=str(row[2]),
        sort_order=int(row[3]),
        active=bool(row[4]),
    )


# --- Catalog -------------------------------------------------------------------------


def ensure_default_tags(conn: sqlite3.Connection, *, commit: bool = True) -> None:
    """Idempotently insert the 10 built-in tags (never overwrites existing rows)."""
    conn.executemany(
        "INSERT OR IGNORE INTO journal_tags (id, slug, display_name, sort_order, active) "
        "VALUES (?, ?, ?, ?, ?)",
        DEFAULT_JOURNAL_TAGS,
    )
    if commit:
        conn.commit()


def list_tags(conn: sqlite3.Connection, *, active_only: bool = True) -> list[JournalTag]:
    where = " WHERE active = 1" if active_only else ""
    rows = conn.execute(
        "SELECT id, slug, display_name, sort_order, active FROM journal_tags"
        f"{where} ORDER BY sort_order ASC, id ASC"
    ).fetchall()
    return [_tag(r) for r in rows]


def get_tags_by_slug(
    conn: sqlite3.Connection, *, active_only: bool = True
) -> dict[str, JournalTag]:
    return {t.slug: t for t in list_tags(conn, active_only=active_only)}


# --- Entries -------------------------------------------------------------------------


def get_day_entries(conn: sqlite3.Connection, day: DateLike) -> dict[int, JournalEntryRecord]:
    rows = conn.execute(
        "SELECT date, tag_id, value, logged_at FROM journal_entries WHERE date = ? "
        "ORDER BY tag_id",
        (_iso(day),),
    ).fetchall()
    return {
        int(r[1]): JournalEntryRecord(
            date=str(r[0]), tag_id=int(r[1]), value=int(r[2]), logged_at=str(r[3])
        )
        for r in rows
    }


def list_all_active_entries(conn: sqlite3.Connection) -> list[tuple[int, str, int]]:
    """``(tag_id, date, value)`` for every entry of an active tag, by ``date, tag_id``."""
    rows = conn.execute(
        "SELECT e.tag_id, e.date, e.value FROM journal_entries AS e "
        "JOIN journal_tags AS t ON t.id = e.tag_id "
        "WHERE t.active = 1 ORDER BY e.date ASC, e.tag_id ASC"
    ).fetchall()
    return [(int(r[0]), str(r[1]), int(r[2])) for r in rows]


def apply_day_updates(
    conn: sqlite3.Connection,
    day: DateLike,
    updates: Sequence[tuple[int, bool | None]],
    logged_at: str,
    *,
    commit: bool = True,
) -> None:
    """Upsert (``True``/``False``) or delete (``None``) each ``(tag_id, value)`` for ``day``.

    With ``commit=True`` all writes run in one transaction (rolled back on error).
    """
    day_iso = _iso(day)

    def _write() -> None:
        for tag_id, val in updates:
            if val is None:
                conn.execute(
                    "DELETE FROM journal_entries WHERE date = ? AND tag_id = ?",
                    (day_iso, tag_id),
                )
            else:
                conn.execute(
                    "INSERT INTO journal_entries (date, tag_id, value, logged_at) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT (date, tag_id) DO UPDATE SET "
                    "value = excluded.value, logged_at = excluded.logged_at",
                    (day_iso, tag_id, 1 if val else 0, logged_at),
                )

    if commit:
        with conn:  # commits on success, rolls back on any exception
            _write()
    else:
        _write()


# --- Deterministic sample check-ins ----------------------------------------------------


def _split_last(
    days_list: Sequence[date], yes_target: int, no_target: int, *, yes_first: bool
) -> list[tuple[date, int]]:
    total = yes_target + no_target
    if total <= 0:
        return []
    w = list(days_list[-total:])
    if yes_first:
        head, head_val, tail_val = min(yes_target, len(w)), 1, 0
    else:
        head, head_val, tail_val = min(no_target, len(w)), 0, 1
    return [(d, head_val if i < head else tail_val) for i, d in enumerate(w)]


def _bottom_top(
    ranked: Sequence[tuple[str, int]], bottom: int, top: int, *, bottom_value: int
) -> list[tuple[str, int]]:
    """Assign ``bottom_value`` to the lowest ``bottom`` days and the other value to the top ``top``."""
    out = [(d, bottom_value) for d, _ in ranked[:bottom]] if bottom > 0 else []
    if top > 0:
        out += [(d, 1 - bottom_value) for d, _ in ranked[-top:]]
    return out


def seed_journal(
    conn: sqlite3.Connection, *, start_date: date, days: int, commit: bool = False
) -> int:
    """Replace ``journal_entries`` with deterministic sample check-ins; returns rows inserted.

    Draws no randomness: assignments are derived from the already-seeded Sleep and
    Recovery scores so the seeded impacts are reproducible.
    """
    from fitbit_air.api import compute_recovery, compute_sleep  # lazy: avoid import cycles

    conn.execute("DELETE FROM journal_entries")
    ensure_default_tags(conn, commit=False)

    all_days = [start_date + timedelta(days=o) for o in range(days)]
    sleep_scores: dict[str, int] = {}
    rec_scores: dict[str, int] = {}
    for d in all_days:
        sleep_res = compute_sleep(conn, d)
        if sleep_res.status == "ok" and sleep_res.value is not None:
            sleep_scores[d.isoformat()] = sleep_res.value
        rec_res = compute_recovery(conn, d, sleep_res.value)
        if rec_res.status == "ok" and rec_res.value is not None:
            rec_scores[d.isoformat()] = rec_res.value

    rec_sorted = sorted(rec_scores.items(), key=lambda kv: (kv[1], kv[0]))
    slp_sorted = sorted(sleep_scores.items(), key=lambda kv: (kv[1], kv[0]))
    r_len, s_len = len(rec_sorted), len(slp_sorted)

    slug_to_id = {slug: tag_id for tag_id, slug, *_ in DEFAULT_JOURNAL_TAGS}
    rows: list[tuple[str, int, int]] = []

    def add(slug: str, assignments: Sequence[tuple[DateLike, int]]) -> None:
        rows.extend((_iso(d), slug_to_id[slug], v) for d, v in assignments)

    y = min(12, r_len // 3)
    add("alcohol", _bottom_top(rec_sorted, y, min(18, r_len - y), bottom_value=1))
    y = min(12, s_len // 3)
    add("late_caffeine", _bottom_top(slp_sorted, y, min(18, s_len - y), bottom_value=1))
    k = min(10, s_len // 2)
    add("magnesium", _bottom_top(slp_sorted, k, k, bottom_value=0))
    add("late_meal", _split_last(all_days, 4, 6, yes_first=True))
    add("screens_before_bed", _split_last(all_days, 6, 4, yes_first=False))
    add("reading_before_bed", _split_last(all_days, 3, 3, yes_first=False))
    add("stretching_mobility", _split_last(all_days, 2, 2, yes_first=True))

    conn.executemany(
        "INSERT INTO journal_entries (date, tag_id, value, logged_at) VALUES (?, ?, ?, ?)",
        [(d, tag_id, v, f"{d}T14:00:00Z") for d, tag_id, v in rows],
    )
    if commit:
        conn.commit()
    return len(rows)

"""Slice 7 impact engine tests: 5/5 gate, pinned math, DB integration, ordering (AC-3)."""

from __future__ import annotations

import math
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pytest

from fitbit_air import db, journal_db
from fitbit_air.journal_impact import (
    MIN_GROUP_DAYS,
    MetricImpactResult,
    compute_journal_impacts,
    compute_metric_impact,
)

# --- Pure core: every worked example from the spec ----------------------------------

WORKED_EXAMPLES = [
    ([45, 50, 48, 52, 55], [68, 72, 70, 74, 76], ("ok", -22.0, 50.0, 72.0, 5, 5)),
    ([90, 92, 95, 91, 94, 93], [80, 82, 85, 81, 84, 83, 86], ("ok", 9.5, 92.5, 83.0, 6, 7)),
    ([80, 80, 80, 80, 80, 81], [80, 80, 80, 80, 80, 77], ("ok", 0.7, 80.2, 79.5, 6, 6)),
    ([70, 70, 70, 70, 70], [70, 70, 70, 70, 70], ("ok", 0.0, 70.0, 70.0, 5, 5)),
    ([50, 52, 48, 55], [70, 72, 74, 68, 76], ("insufficient_data", None, None, None, 4, 5)),
    ([50, 52, 48, 55, 51], [70, 72, 74, 68], ("insufficient_data", None, None, None, 5, 4)),
    ([], [], ("insufficient_data", None, None, None, 0, 0)),
]


def _tuple(r: MetricImpactResult) -> tuple:
    return (r.status, r.delta, r.yes_mean, r.no_mean, r.yes_days, r.no_days)


@pytest.mark.parametrize(("yes", "no", "expected"), WORKED_EXAMPLES)
def test_worked_examples(yes, no, expected) -> None:
    assert _tuple(compute_metric_impact(yes, no)) == expected


def test_min_group_days_constant() -> None:
    assert MIN_GROUP_DAYS == 5


def test_ok_result_has_no_detail() -> None:
    assert compute_metric_impact([45, 50, 48, 52, 55], [68, 72, 70, 74, 76]).detail is None


def test_insufficient_detail_copy() -> None:
    r = compute_metric_impact([50, 52, 48, 55], [70, 72, 74, 68, 76, 70])
    assert r.detail == "Need at least 5 yes and 5 no days with a score (have 4 yes, 6 no)."


def test_under_threshold_never_reports_zero() -> None:
    r = compute_metric_impact([70, 70, 70, 70], [70, 70, 70, 70, 70])
    assert r.delta is None and r.yes_mean is None and r.no_mean is None


def test_negative_zero_is_normalized() -> None:
    r = compute_metric_impact([70.0] * 5, [70.04] * 5)
    assert r.status == "ok"
    assert r.delta == 0.0
    assert math.copysign(1.0, r.delta) == 1.0


def test_custom_min_days() -> None:
    assert compute_metric_impact([1, 2], [3, 4], min_days=2).status == "ok"
    assert compute_metric_impact([1], [3, 4], min_days=2).status == "insufficient_data"


# --- DB-backed evaluator ----------------------------------------------------------------
#
# Hand-seeded fixture: 20 days with constant HRV 60 / RHR 55, so from day index 7 on
# (>= 7 baseline days) Recovery = round(37.5 + 0.25 * sleep). Days 0-6 have
# ``recovery.status == "insufficient_baseline"`` but a valid Sleep score.
# time_in_bed == time_asleep and need 480 -> Sleep = round(30 + 70 * asleep / 480):
#   asleep 192 -> Sleep 58 -> Recovery 52 ("low" days)
#   asleep 384 -> Sleep 86 -> Recovery 59 ("high" days)
#   asleep 480 -> Sleep 100 (unlogged filler days 5 and 6)

D0 = date(2026, 2, 1)
N_DAYS = 20
LOW_DAYS = {0, 1, 2, 3, 4, 7, 8, 9, 10, 11}
HIGH_DAYS = {12, 13, 14, 15, 16, 17, 18, 19}


def _day(i: int) -> date:
    return D0 + timedelta(days=i)


def _seed_scores(conn) -> None:
    for i in range(N_DAYS):
        asleep = 192 if i in LOW_DAYS else 384 if i in HIGH_DAYS else 480
        db.upsert_sleep(conn, _day(i), asleep, asleep, 480, commit=False)
        db.upsert_hrv(conn, _day(i), 60.0, commit=False)
        db.upsert_rhr(conn, _day(i), 55.0, commit=False)
    conn.commit()


def _log(conn, slug: str, yes: list[int], no: list[int]) -> None:
    tag_id = journal_db.get_tags_by_slug(conn)[slug].id
    for i in yes:
        journal_db.apply_day_updates(conn, _day(i), [(tag_id, True)], "2026-02-01T14:00:00Z")
    for i in no:
        journal_db.apply_day_updates(conn, _day(i), [(tag_id, False)], "2026-02-01T14:00:00Z")


@pytest.fixture
def conn(tmp_path: Path):
    with closing(db.get_connection(tmp_path / "impact.db")) as c:
        _seed_scores(c)
        yield c


def _seeded_hand_db(conn) -> None:
    _log(conn, "alcohol", yes=[0, 1, 2, 3, 4, 7, 8, 9, 10, 11], no=list(range(12, 20)))
    _log(conn, "magnesium", yes=[12, 13, 14, 15, 16], no=[7, 8, 9, 10, 11])
    _log(conn, "late_caffeine", yes=[12, 13, 14, 15, 16], no=[17, 18, 19, 7, 8])
    _log(conn, "late_meal", yes=[7, 8, 9, 10], no=[12, 13, 14, 15, 16])


def _by_slug(conn) -> dict:
    return {r.tag.slug: r for r in compute_journal_impacts(conn)}


def test_fixture_scores_are_as_designed(conn) -> None:
    from fitbit_air.api import compute_recovery, compute_sleep

    low, high, filler, early = _day(7), _day(12), _day(5), _day(0)
    assert compute_sleep(conn, low).value == 58
    assert compute_recovery(conn, low, 58).value == 52
    assert compute_sleep(conn, high).value == 86
    assert compute_recovery(conn, high, 86).value == 59
    assert compute_sleep(conn, filler).value == 100
    assert compute_recovery(conn, early, 58).status == "insufficient_baseline"


def test_hand_seeded_end_to_end_pin(conn) -> None:
    _seeded_hand_db(conn)
    r = _by_slug(conn)

    alcohol = r["alcohol"]
    # Sleep counts all 10 yes days (incl. baseline days 0-4); Recovery only days 7-11.
    assert _tuple(alcohol.sleep) == ("ok", -28.0, 58.0, 86.0, 10, 8)
    assert _tuple(alcohol.recovery) == ("ok", -7.0, 52.0, 59.0, 5, 8)

    assert _tuple(r["magnesium"].sleep) == ("ok", 28.0, 86.0, 58.0, 5, 5)
    assert _tuple(r["magnesium"].recovery) == ("ok", 7.0, 59.0, 52.0, 5, 5)

    # no group: 86, 86, 86, 58, 58 -> 74.8; recovery 59, 59, 59, 52, 52 -> 56.2
    assert _tuple(r["late_caffeine"].sleep) == ("ok", 11.2, 86.0, 74.8, 5, 5)
    assert _tuple(r["late_caffeine"].recovery) == ("ok", 2.8, 59.0, 56.2, 5, 5)

    assert _tuple(r["late_meal"].sleep) == ("insufficient_data", None, None, None, 4, 5)
    assert _tuple(r["late_meal"].recovery) == ("insufficient_data", None, None, None, 4, 5)

    for slug in ("screens_before_bed", "melatonin", "reading_before_bed",
                 "stretching_mobility", "high_stress_day", "travel"):
        assert _tuple(r[slug].sleep) == ("insufficient_data", None, None, None, 0, 0)
        assert _tuple(r[slug].recovery) == ("insufficient_data", None, None, None, 0, 0)


def test_baseline_days_excluded_from_recovery_only(conn) -> None:
    # 5 yes days all inside the 7-day onboarding window: Sleep ok, Recovery gated.
    _log(conn, "travel", yes=[0, 1, 2, 3, 4], no=[12, 13, 14, 15, 16])
    t = _by_slug(conn)["travel"]
    assert t.sleep.status == "ok" and t.sleep.delta == -28.0
    assert _tuple(t.recovery) == ("insufficient_data", None, None, None, 0, 5)


def test_missing_hrv_excludes_day_from_recovery(conn) -> None:
    conn.execute("DELETE FROM daily_hrv WHERE date = ?", (_day(12).isoformat(),))
    conn.commit()
    _log(conn, "travel", yes=[7, 8, 9, 10, 11], no=[12, 13, 14, 15, 16])
    t = _by_slug(conn)["travel"]
    assert (t.sleep.yes_days, t.sleep.no_days) == (5, 5)
    assert (t.recovery.yes_days, t.recovery.no_days) == (5, 4)
    assert t.recovery.status == "insufficient_data" and t.recovery.delta is None


def test_unlogged_days_are_ignored(conn) -> None:
    # Days 5 and 6 (Sleep 100) are never logged, so they never enter either group.
    _log(conn, "travel", yes=[7, 8, 9, 10, 11], no=[12, 13, 14, 15, 16])
    before = _by_slug(conn)["travel"]
    # Logging then clearing a day leaves the result unchanged (null == not logged).
    tag_id = journal_db.get_tags_by_slug(conn)["travel"].id
    journal_db.apply_day_updates(conn, _day(5), [(tag_id, False)], "2026-02-01T14:00:00Z")
    journal_db.apply_day_updates(conn, _day(5), [(tag_id, None)], "2026-02-01T14:00:00Z")
    after = _by_slug(conn)["travel"]
    assert before == after
    assert _tuple(after.sleep) == ("ok", -28.0, 58.0, 86.0, 5, 5)


def test_entries_without_any_score_are_ignored(conn) -> None:
    # Days outside the scored range have no sleep record -> excluded from both groups.
    tag_id = journal_db.get_tags_by_slug(conn)["travel"].id
    for i in range(30, 40):
        journal_db.apply_day_updates(conn, _day(i), [(tag_id, i % 2 == 0)], "2026-02-01T14:00:00Z")
    t = _by_slug(conn)["travel"]
    assert (t.sleep.yes_days, t.sleep.no_days) == (0, 0)
    assert (t.recovery.yes_days, t.recovery.no_days) == (0, 0)


def test_sort_order(conn) -> None:
    _seeded_hand_db(conn)
    order = [r.tag.slug for r in compute_journal_impacts(conn)]
    assert order == [
        # reported: max |delta| desc (alcohol & magnesium tie at 28.0 -> sort_order)
        "alcohol",
        "magnesium",
        "late_caffeine",
        # insufficient_data: sort_order asc
        "late_meal",
        "screens_before_bed",
        "melatonin",
        "reading_before_bed",
        "stretching_mobility",
        "high_stress_day",
        "travel",
    ]


def test_inactive_tags_excluded(conn) -> None:
    _seeded_hand_db(conn)
    conn.execute("UPDATE journal_tags SET active = 0 WHERE slug = 'alcohol'")
    conn.commit()
    slugs = [r.tag.slug for r in compute_journal_impacts(conn)]
    assert "alcohol" not in slugs
    assert len(slugs) == 9


def test_empty_db_all_insufficient(tmp_path: Path) -> None:
    with closing(db.get_connection(tmp_path / "empty.db")) as c:
        results = compute_journal_impacts(c)
    assert [r.tag.sort_order for r in results] == list(range(10, 110, 10))
    for r in results:
        assert _tuple(r.recovery) == ("insufficient_data", None, None, None, 0, 0)
        assert _tuple(r.sleep) == ("insufficient_data", None, None, None, 0, 0)

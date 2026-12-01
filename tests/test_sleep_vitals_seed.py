"""Slice 5 seed extension: stages, nightly vitals, alert nights, isolation (AC-7)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pytest

from fitbit_air import db, seed
from fitbit_air import sleep_vitals_db as svdb
from fitbit_air.seed import seed_database
from fitbit_air.sleep_vitals_api import build_vitals
from fitbit_air.timeutil import APP_TZ, parse_utc_iso

E = seed.DEFAULT_END_DATE
SLICE1_TABLES = ("user_profile", "daily_sleep", "daily_rhr", "daily_hrv", "workouts")


def dump(path: Path, tables) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(path)) as c:
        return {t: c.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in tables}


@pytest.fixture(scope="module")
def seeded(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("seed") / "seeded.db"
    seed_database(path)
    return path


def test_row_counts(seeded) -> None:
    rows = dump(seeded, svdb.SLEEP_VITALS_TABLES)
    assert len(rows["sleep_stages"]) == 60
    assert len(rows["daily_respiratory_rate"]) == 60
    assert len(rows["daily_skin_temp"]) == 60
    assert len(rows["daily_spo2"]) == 53
    start = E - timedelta(days=59)
    present = {r[0] for r in rows["daily_spo2"]}
    missing = sorted(
        (date.fromisoformat(d) - start).days
        for d in (start + timedelta(days=k) for k in range(60))
        for d in [d.isoformat()]
        if d not in present
    )
    assert missing == [4, 13, 22, 31, 40, 49, 58]
    assert (E - timedelta(days=1)).isoformat() not in present


def test_stage_invariants_every_night(seeded) -> None:
    with closing(db.get_connection(seeded)) as c:
        sleep = {r.date: r for r in svdb.get_sleep_window(c, E - timedelta(days=59), E)}
        stages = svdb.get_sleep_stages_window(c, E - timedelta(days=59), E)
    assert len(stages) == 60
    for s in stages:
        night = sleep[s.date]
        assert s.light_min + s.deep_min + s.rem_min == night.time_asleep_min
        assert s.awake_min + s.light_min + s.deep_min + s.rem_min == night.time_in_bed_min
        assert min(s.awake_min, s.light_min, s.deep_min, s.rem_min) >= 0
        assert 0 <= s.to_fall_asleep_min <= s.awake_min
        assert 0 <= s.after_wake_up_min <= s.awake_min - s.to_fall_asleep_min
        assert s.external_id == f"seed-sleep-{s.date}"
        start, end = parse_utc_iso(s.start_time), parse_utc_iso(s.end_time)
        assert s.end_time.endswith("Z") and len(s.end_time) == 20
        assert (end - start) == timedelta(minutes=night.time_in_bed_min)
        end_local = end.astimezone(APP_TZ)
        assert end_local.date().isoformat() == s.date
        assert 345 <= end_local.hour * 60 + end_local.minute <= 495


def test_vital_value_ranges(seeded) -> None:
    rows = dump(seeded, ("daily_respiratory_rate", "daily_spo2", "daily_skin_temp"))
    alert_days = {(E - timedelta(days=k)).isoformat() for k in (0, 2, 3, 5)}
    for d, v in rows["daily_respiratory_rate"]:
        if d not in alert_days:
            assert 13.0 <= v <= 16.5
    for d, avg, lo, hi, sd in rows["daily_spo2"]:
        if d not in alert_days:
            assert 95.5 <= avg <= 99.0
            assert lo == round(max(90.0, avg - 1.5), 1) and hi == round(min(100.0, avg + 1.5), 1)
            assert 0.4 <= sd <= 0.9
    for d, nightly, baseline, delta, rel in rows["daily_skin_temp"]:
        assert baseline == 33.8 and rel == 0.2
        assert nightly == round(baseline + delta, 2)
        if d not in alert_days:
            assert -0.45 <= delta <= 0.45


def test_deterministic_and_idempotent(tmp_path, seeded) -> None:
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    seed_database(a)
    seed_database(b)
    seed_database(b)  # re-seed is idempotent
    tables = svdb.SLEEP_VITALS_TABLES + SLICE1_TABLES
    assert dump(a, tables) == dump(b, tables) == dump(seeded, tables)


def test_reseed_clears_foreign_rows(tmp_path) -> None:
    path = tmp_path / "f.db"
    seed_database(path, days=12)
    with closing(db.get_connection(path)) as c:
        svdb.upsert_respiratory_rate(c, date(2020, 1, 1), 15.0)
        svdb.upsert_sleep_stages(c, date(2020, 1, 1), awake_min=1, light_min=1, deep_min=1, rem_min=1)
    seed_database(path, days=12)
    with closing(db.get_connection(path)) as c:
        assert svdb.get_respiratory_rate(c, date(2020, 1, 1)) is None
        assert svdb.get_sleep_stages(c, date(2020, 1, 1)) is None


def test_slice1_rows_unperturbed(tmp_path, monkeypatch) -> None:
    """Isolated RNG: Slice 1 tables match a seed with the Slice 5 hook disabled."""
    with_hook = tmp_path / "with.db"
    seed_database(with_hook, days=45, seed=7, end_date=date(2026, 5, 10))
    monkeypatch.setattr(svdb, "seed_sleep_vitals", lambda *a, **k: None)
    without = tmp_path / "without.db"
    seed_database(without, days=45, seed=7, end_date=date(2026, 5, 10))
    assert dump(with_hook, SLICE1_TABLES) == dump(without, SLICE1_TABLES)
    assert dump(without, ("sleep_stages",))["sleep_stages"] == []


def test_different_seed_differs(tmp_path) -> None:
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    seed_database(a, seed=1)
    seed_database(b, seed=2)
    assert dump(a, ("daily_respiratory_rate",)) != dump(b, ("daily_respiratory_rate",))


def test_alert_nights(seeded) -> None:
    with closing(db.get_connection(seeded)) as c:
        today = build_vitals(c, E)
        yesterday = build_vitals(c, E - timedelta(days=1))
        rr_night = build_vitals(c, E - timedelta(days=2))
        spo2_crit = build_vitals(c, E - timedelta(days=3))
        spo2_warn = build_vitals(c, E - timedelta(days=5))

    # Today: skin-temp warning (high), RR & SpO2 normal.
    assert [(a.metric, a.severity, a.direction) for a in today.alerts] == [
        ("skin_temp", "warning", "high")
    ]
    assert today.skin_temp.value == 0.52
    assert (today.skin_temp.nightly_c, today.skin_temp.baseline_c) == (34.32, 33.8)
    assert today.respiratory_rate.alert_severity == "none"
    assert today.spo2.status == "ok" and today.spo2.alert_severity == "none"

    # Yesterday: SpO2 missing, never an SpO2 alert.
    assert yesterday.spo2.status == "missing_data"
    assert yesterday.spo2.alert_severity == "none"
    assert all(a.metric != "spo2" for a in yesterday.alerts)

    assert rr_night.respiratory_rate.value == 17.8
    assert (rr_night.respiratory_rate.alert_severity, rr_night.respiratory_rate.alert_direction) == (
        "critical",
        "high",
    )

    assert spo2_crit.spo2.value == 89.2
    assert (spo2_crit.spo2.lower_bound_pct, spo2_crit.spo2.upper_bound_pct) == (87.5, 91.5)
    assert (spo2_crit.spo2.alert_severity, spo2_crit.spo2.alert_direction) == ("critical", "low")
    assert spo2_crit.alerts[0].message == "SpO2 89.2% is below the 90% critical floor."

    assert spo2_warn.spo2.value == 95.9
    assert (spo2_warn.spo2.alert_severity, spo2_warn.spo2.alert_direction) == ("warning", "low")
    assert spo2_warn.spo2.z_score <= -2.0


def test_baseline_spo2_nights_after_day_30(seeded) -> None:
    with closing(db.get_connection(seeded)) as c:
        for k in range(0, 30):
            start, end = svdb.vitals_baseline_bounds(E - timedelta(days=k))
            assert len(svdb.get_spo2_window(c, start, end)) >= 25


def test_short_seed_has_no_overrides(tmp_path) -> None:
    path = tmp_path / "short.db"
    seed_database(path, days=9)
    rows = dump(path, svdb.SLEEP_VITALS_TABLES)
    assert len(rows["sleep_stages"]) == 9
    assert len(rows["daily_spo2"]) == 8  # only offset 4 skipped
    assert all(13.0 <= v <= 16.5 for _, v in rows["daily_respiratory_rate"])
    assert all(-0.45 <= r[3] <= 0.45 for r in rows["daily_skin_temp"])


def test_seed_single_commit_still_holds(tmp_path, monkeypatch) -> None:
    commits = 0
    real_connect = db.get_connection

    class CountingConn:
        def __init__(self, conn):
            self._conn = conn

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def commit(self):
            nonlocal commits
            commits += 1
            self._conn.commit()

        def __enter__(self):
            return self._conn.__enter__()

        def __exit__(self, *exc):
            nonlocal commits
            if exc[0] is None:
                commits += 1
            return self._conn.__exit__(*exc)

    monkeypatch.setattr(db, "get_connection", lambda p: CountingConn(real_connect(p)))
    seed_database(tmp_path / "s.db")
    assert commits == 1


def test_reseed_atomic_for_new_tables(seeded, tmp_path, monkeypatch) -> None:
    path = tmp_path / "atomic.db"
    seed_database(path)
    before = dump(path, svdb.SLEEP_VITALS_TABLES + SLICE1_TABLES)
    real = svdb.upsert_skin_temp
    calls = 0

    def flaky(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 10:
            raise RuntimeError("boom in vitals")
        return real(*args, **kwargs)

    monkeypatch.setattr(svdb, "upsert_skin_temp", flaky)
    with pytest.raises(RuntimeError, match="boom in vitals"):
        seed_database(path, seed=7)
    assert dump(path, svdb.SLEEP_VITALS_TABLES + SLICE1_TABLES) == before

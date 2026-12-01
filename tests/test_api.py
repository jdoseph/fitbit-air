"""GET /today API contract tests (AC-7)."""

from __future__ import annotations

from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fitbit_air import db
from fitbit_air.api import DEFAULT_DB_PATH, app, daily_loads, get_db_path
from fitbit_air.scoring import workout_trimp
from fitbit_air.seed import seed_database
from fitbit_air.timeutil import today_chicago

D = date(2026, 3, 1)
HRV_B = [50.0, 54.0, 54.0, 58.0, 58.0, 62.0, 62.0, 66.0, 66.0, 70.0]
# RHR_B shifted by +3 bpm (mean 58.0, pstdev 3.0) so that today's RHR can be
# 55.0 -- the strain worked example's resting HR -- while z_rhr stays +1.0
# exactly as in the "Green day" recovery worked example.
RHR_B_SHIFTED = [53.0, 55.0, 55.0, 57.0, 57.0, 59.0, 59.0, 61.0, 61.0, 63.0]

EXPECTED_WORKED_EXAMPLE = {
    "date": "2026-03-01",
    "recovery": {"value": 80, "zone": "green", "status": "ok", "detail": None},
    "strain": {"value": 13.3, "total_trimp": 123.6, "status": "ok", "detail": None},
    "sleep": {"value": 89, "status": "ok", "detail": None},
    "acwr": {
        "value": 1.18,
        "zone": "sweet_spot",
        "acute_load": 100.0,
        "chronic_load": 85.0,
        "status": "ok",
        "detail": None,
    },
}


TOKEN = "test-token-slice-03"
FRESHNESS_KEYS = {"last_synced_at", "is_stale", "stale_reason", "stale_threshold_hours"}


@pytest.fixture
def client(monkeypatch) -> TestClient:
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", TOKEN)
    monkeypatch.delenv("FITBIT_AIR_STALE_HOURS", raising=False)
    return TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"})


@pytest.fixture
def db_path(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "api.db"
    monkeypatch.setenv("FITBIT_AIR_DB", str(path))
    return path


def _insert_load(conn, day: date, target_trimp: float, rhr: float) -> None:
    """Insert one workout whose Banister TRIMP equals ``target_trimp``."""
    avg_hr = 150.0
    duration = target_trimp / workout_trimp(1.0, avg_hr, rhr, 190.0)
    db.insert_workout(conn, day, f"{day.isoformat()}T07:00:00", duration, avg_hr, 175.0, "running")


def hand_seed(path: Path) -> None:
    """Build a DB whose /today for D reproduces every worked-example value."""
    with closing(db.get_connection(path)) as conn:
        # Sleep "Solid night" -> 89
        db.upsert_sleep(conn, D, 460, 420, 480)

        # Recovery "Green day": hrv 69 vs HRV_B (z=+1.5), rhr z=+1.0, sleep 89 -> 80
        rhr_by_day: dict[date, float] = {}
        for i, (hrv, rhr) in enumerate(zip(HRV_B, RHR_B_SHIFTED, strict=True)):
            day = D - timedelta(days=10 - i)
            db.upsert_hrv(conn, day, hrv)
            db.upsert_rhr(conn, day, rhr)
            rhr_by_day[day] = rhr
        db.upsert_hrv(conn, D, 69.0)
        db.upsert_rhr(conn, D, 55.0)

        # Strain "Two workouts" on D (rhr 55) -> 13.3 / 123.6
        db.insert_workout(conn, D, "2026-03-01T07:00:00", 45, 163, 180, "running")
        db.insert_workout(conn, D, "2026-03-01T18:00:00", 30, 109, 125, "walking")
        today_trimp = workout_trimp(45, 163, 55.0, 190.0) + workout_trimp(30, 109, 55.0, 190.0)

        # ACWR "Sweet spot": 21 days of 80.0, then last 7 days summing to 700.0
        for k in range(27, 6, -1):
            day = D - timedelta(days=k)
            _insert_load(conn, day, 80.0, rhr_by_day.get(day, 55.0))
        per_day = (700.0 - today_trimp) / 6.0
        for k in range(6, 0, -1):
            day = D - timedelta(days=k)
            _insert_load(conn, day, per_day, rhr_by_day[day])


def test_today_hand_seeded_matches_worked_examples(client, db_path) -> None:
    hand_seed(db_path)
    with closing(db.get_connection(db_path)) as conn:
        loads = daily_loads(conn, D)
    assert len(loads) == 28
    assert loads[:21] == pytest.approx([80.0] * 21)
    assert sum(loads[-7:]) == pytest.approx(700.0)

    resp = client.get("/today", params={"date": "2026-03-01"})
    assert resp.status_code == 200
    body = resp.json()
    freshness = body.pop("freshness")
    assert body == EXPECTED_WORKED_EXAMPLE
    assert set(freshness) == FRESHNESS_KEYS
    # Fresh DB: no job has run yet -> stale "never synced".
    assert freshness["last_synced_at"] is None
    assert freshness["is_stale"] is True
    assert freshness["stale_threshold_hours"] == 4


def test_today_seeded_day_60_all_ok(client, db_path) -> None:
    seed_database(db_path)
    resp = client.get("/today?date=2026-03-01")
    assert resp.status_code == 200
    body = resp.json()
    assert body["date"] == "2026-03-01"
    for metric in ("recovery", "strain", "sleep", "acwr"):
        assert body[metric]["status"] == "ok", (metric, body[metric])
        assert body[metric]["detail"] is None
        assert body[metric]["value"] is not None
    assert body["recovery"]["zone"] in {"green", "yellow", "red"}
    assert body["acwr"]["zone"] in {"undertraining", "sweet_spot", "caution", "high_risk"}


def test_today_seeded_day_1_insufficient_baseline(client, db_path) -> None:
    seed_database(db_path)
    body = client.get("/today?date=2026-01-01").json()
    assert body["recovery"]["value"] is None
    assert body["recovery"]["zone"] is None
    assert body["recovery"]["status"] == "insufficient_baseline"
    assert isinstance(body["recovery"]["detail"], str)
    assert {k: body["acwr"][k] for k in ("value", "zone", "acute_load", "chronic_load", "status")} == {
        "value": None,
        "zone": None,
        "acute_load": None,
        "chronic_load": None,
        "status": "insufficient_baseline",
    }
    assert isinstance(body["acwr"]["detail"], str)
    assert body["sleep"]["status"] == "ok"
    assert body["strain"]["status"] == "ok"


def test_today_seeded_day_27_vs_28_acwr_history(client, db_path) -> None:
    seed_database(db_path)
    day27 = client.get("/today?date=2026-01-27").json()["acwr"]
    day28 = client.get("/today?date=2026-01-28").json()["acwr"]
    assert day27["status"] == "insufficient_baseline"
    assert day28["status"] in {"ok", "zero_chronic_load"}


def test_today_empty_db(client, db_path) -> None:
    resp = client.get("/today?date=2026-03-01")
    assert resp.status_code == 200
    body = resp.json()
    assert body["sleep"] == {"value": None, "status": "missing_data", "detail": body["sleep"]["detail"]}
    assert body["sleep"]["detail"]
    assert body["strain"] == {"value": 0.0, "total_trimp": 0.0, "status": "ok", "detail": None}
    assert body["recovery"]["status"] == "missing_data"
    assert body["recovery"]["value"] is None and body["recovery"]["zone"] is None
    assert body["acwr"]["status"] == "insufficient_baseline"
    assert body["acwr"]["value"] is None


def test_today_defaults_to_today(client, db_path) -> None:
    before = today_chicago().isoformat()
    resp = client.get("/today")
    after = today_chicago().isoformat()
    assert resp.status_code == 200
    assert resp.json()["date"] in {before, after}


@pytest.mark.parametrize("bad", ["2026-13-01", "2026-02-30", "03/01/2026", "20260301", "not-a-date", "2026-3-1"])
def test_today_malformed_date_422(client, db_path, bad) -> None:
    assert client.get("/today", params={"date": bad}).status_code == 422


def test_today_honors_db_env_per_request(client, tmp_path, monkeypatch) -> None:
    seeded, empty = tmp_path / "seeded.db", tmp_path / "empty.db"
    seed_database(seeded)
    monkeypatch.setenv("FITBIT_AIR_DB", str(seeded))
    assert client.get("/today?date=2026-03-01").json()["sleep"]["status"] == "ok"
    monkeypatch.setenv("FITBIT_AIR_DB", str(empty))
    assert client.get("/today?date=2026-03-01").json()["sleep"]["status"] == "missing_data"
    assert empty.exists()


def test_sleep_need_null_falls_back_to_profile_default(client, db_path) -> None:
    with closing(db.get_connection(db_path)) as conn:
        db.upsert_sleep(conn, D, 460, 420, None)
    assert client.get("/today?date=2026-03-01").json()["sleep"]["value"] == 89
    with closing(db.get_connection(db_path)) as conn:
        db.upsert_user_profile(conn, default_sleep_need_min=420)
    # dur = 1.0, eff = 420/460 -> 70 + 27.39 = 97.39 -> 97
    assert client.get("/today?date=2026-03-01").json()["sleep"]["value"] == 97


def test_strain_uses_daily_rhr_else_profile_default(client, db_path) -> None:
    with closing(db.get_connection(db_path)) as conn:
        db.insert_workout(conn, D, "2026-03-01T07:00:00", 45, 163, 180)
        db.insert_workout(conn, D, "2026-03-01T18:00:00", 30, 109, 125)
    strain = client.get("/today?date=2026-03-01").json()["strain"]
    assert (strain["value"], strain["total_trimp"]) == (13.3, 123.6)  # default rhr 55.0

    with closing(db.get_connection(db_path)) as conn:
        db.upsert_rhr(conn, D, 190.0)  # degenerate reserve for this day
    assert client.get("/today?date=2026-03-01").json()["strain"]["status"] == "invalid_data"


def test_acwr_does_not_pad_pre_onboarding_days(client, db_path) -> None:
    with closing(db.get_connection(db_path)) as conn:
        for k in range(10):
            day = D - timedelta(days=k)
            db.insert_workout(conn, day, f"{day.isoformat()}T07:00:00", 45, 163, 180)
        assert len(daily_loads(conn, D)) == 10
    assert client.get("/today?date=2026-03-01").json()["acwr"]["status"] == "insufficient_baseline"


def test_acwr_zero_chronic_load_from_db(client, db_path) -> None:
    with closing(db.get_connection(db_path)) as conn:
        db.upsert_rhr(conn, D - timedelta(days=27), 55.0)  # history but no workouts
    acwr = client.get("/today?date=2026-03-01").json()["acwr"]
    assert (acwr["status"], acwr["value"], acwr["acute_load"], acwr["chronic_load"]) == (
        "zero_chronic_load", None, 0.0, 0.0,
    )


def test_empty_db_env_is_treated_as_unset(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    expected = str(tmp_path / ".local/share/fitbit-air/fitbit_air.db")
    assert DEFAULT_DB_PATH == "~/.local/share/fitbit-air/fitbit_air.db"
    monkeypatch.setenv("FITBIT_AIR_DB", "")
    assert get_db_path() == expected
    monkeypatch.delenv("FITBIT_AIR_DB")
    assert get_db_path() == expected
    monkeypatch.setenv("FITBIT_AIR_DB", "~/x.db")
    assert get_db_path() == str(tmp_path / "x.db")

"""GET /sleep, /vitals, /readiness contract, auth and timezone tests (AC-5, AC-6)."""

from __future__ import annotations

import copy
import math
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fitbit_air import api, db
from fitbit_air import sleep_vitals_db as svdb
from fitbit_air.api import app
from fitbit_air.scoring import workout_trimp
from fitbit_air.seed import seed_database

TOKEN = "test-token-slice-05"
D = date(2026, 3, 1)
ROUTES = ("/sleep", "/vitals", "/readiness")

# Same Recovery "Green day" inputs as tests/test_api.py (recovery 80 with sleep score 89).
HRV_B = [50.0, 54.0, 54.0, 58.0, 58.0, 62.0, 62.0, 66.0, 66.0, 70.0]
RHR_B_SHIFTED = [53.0, 55.0, 55.0, 57.0, 57.0, 59.0, 59.0, 61.0, 61.0, 63.0]

# Midnight-wrap consistency example: 23:30 / 23:45 / 00:00 / 00:15 / 00:30 CST bedtimes and
# 06:45 / 07:00 / 07:00 / 07:15 / 07:00 CST wakes, as UTC. The target night (D) is the
# 00:00 -> 07:00 pair. The spec's illustrative /sleep example shows 05:00Z / 12:40Z for D,
# but that night would itself be in the 7-day consistency window and could not yield the
# pinned 21.2 / 9.5 SDs, so D's timestamps are the only values that differ from the spec.
CONSISTENCY_NIGHTS = {
    D - timedelta(days=4): ("2026-02-25T05:30:00Z", "2026-02-25T12:45:00Z"),
    D - timedelta(days=3): ("2026-02-26T05:45:00Z", "2026-02-26T13:00:00Z"),
    D - timedelta(days=2): ("2026-02-27T06:15:00Z", "2026-02-27T13:15:00Z"),
    D - timedelta(days=1): ("2026-02-28T06:30:00Z", "2026-02-28T13:00:00Z"),
    D: ("2026-03-01T06:00:00Z", "2026-03-01T13:00:00Z"),
}

EXPECTED_SLEEP = {
    "date": "2026-03-01",
    "sleep_score": {"value": 89, "status": "ok", "detail": None},
    "duration": {
        "time_in_bed_min": 460,
        "time_asleep_min": 420,
        "efficiency_pct": 91.3,
        "start_time": "2026-03-01T06:00:00Z",
        "end_time": "2026-03-01T13:00:00Z",
        "status": "ok",
        "detail": None,
    },
    "stages": {
        "awake_min": 40,
        "light_min": 220,
        "deep_min": 90,
        "rem_min": 110,
        "total_stage_min": 460,
        "total_asleep_stage_min": 420,
        "restorative_min": 200,
        "awake_pct": 8.7,
        "light_pct": 47.8,
        "deep_pct": 19.6,
        "rem_pct": 23.9,
        "restorative_pct": 43.5,
        "to_fall_asleep_min": 12,
        "after_wake_up_min": 8,
        "status": "ok",
        "detail": None,
    },
    "need_and_debt": {
        "base_need_min": 480,
        "debt_min": 120,
        "debt_contribution_min": 30,
        "strain_contribution_min": 20,
        "recommended_need_min": 530,
        "nights_counted": 7,
        "window_days": 7,
        "status": "ok",
        "detail": None,
    },
    "consistency": {
        "value": 87,
        "bedtime_sd_min": 21.2,
        "wake_sd_min": 9.5,
        "typical_bedtime": "00:00",
        "typical_wake_time": "07:00",
        "nights_counted": 5,
        "window_days": 7,
        "status": "ok",
        "detail": None,
    },
    "bedtime_coach": {
        "suggested_bedtime": "21:40",
        "target_wake_time": "07:00",
        "target_sleep_min": 530,
        "target_in_bed_min": 560,
        "basis": "personalized",
        "rationale": (
            "Aim for 9:40 PM to get 8h 50m of sleep before your usual 7:00 AM wake time, "
            "helping pay down 2h 0m of 7-day sleep debt."
        ),
        "status": "ok",
        "detail": None,
    },
}

EXPECTED_READINESS = {
    "date": "2026-03-01",
    "readiness": {
        "value": 75,
        "zone": "green",
        "recovery_score": 80,
        "recovery_zone": "green",
        "sleep_debt_min": 60,
        "debt_penalty": 5,
        "status": "ok",
        "detail": None,
    },
}

EXPECTED_VITALS = {
    "date": "2026-02-28",
    "respiratory_rate": {
        "metric": "respiratory_rate",
        "value": 15.1,
        "unit": "breaths/min",
        "baseline_mean": 15.0,
        "baseline_sd": 1.0,
        "baseline_days": 30,
        "normal_low": 13.0,
        "normal_high": 17.0,
        "z_score": 0.1,
        "alert_severity": "none",
        "alert_direction": None,
        "status": "ok",
        "detail": None,
    },
    "spo2": {
        "metric": "spo2",
        "value": None,
        "unit": "%",
        "baseline_mean": None,
        "baseline_sd": None,
        "baseline_days": 27,
        "normal_low": None,
        "normal_high": None,
        "z_score": None,
        "alert_severity": "none",
        "alert_direction": None,
        "lower_bound_pct": None,
        "upper_bound_pct": None,
        "status": "missing_data",
        "detail": "No SpO2 reading recorded for this night (motion or low confidence may filter nights).",
    },
    "skin_temp": {
        "metric": "skin_temp",
        "value": 0.52,
        "unit": "°C",
        "baseline_mean": 0.0,
        "baseline_sd": 0.2,
        "baseline_days": 30,
        "normal_low": -0.4,
        "normal_high": 0.4,
        "z_score": 2.6,
        "alert_severity": "warning",
        "alert_direction": "high",
        "nightly_c": 34.32,
        "baseline_c": 33.8,
        "status": "ok",
        "detail": None,
    },
    "alerts": [
        {
            "metric": "skin_temp",
            "severity": "warning",
            "direction": "high",
            "value": 0.52,
            "unit": "°C",
            "baseline_mean": 0.0,
            "baseline_sd": 0.2,
            "z_score": 2.6,
            "message": "Skin temperature +0.52 °C is 2.60 SD above your 30-day baseline.",
        }
    ],
}


@pytest.fixture
def client(monkeypatch) -> TestClient:
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", TOKEN)
    monkeypatch.delenv("FITBIT_AIR_STALE_HOURS", raising=False)
    return TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"})


@pytest.fixture
def db_path(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "sv_api.db"
    monkeypatch.setenv("FITBIT_AIR_DB", str(path))
    return path


def seed_sleep_example(path: Path) -> None:
    with closing(db.get_connection(path)) as conn:
        for k in range(6, 1, -1):
            db.upsert_sleep(conn, D - timedelta(days=k), 500, 480, 480)
        db.upsert_sleep(conn, D - timedelta(days=1), 500, 420, 480)
        db.upsert_sleep(conn, D, 460, 420, 480)  # sleep score 89; 7-day debt 120

        # Strain 10.0 -> +20 min (no RHR row today, so the profile default 55 bpm applies).
        trimp = 15.0 * (math.exp(10.0 / 6.0) - 1.0)
        duration = trimp / workout_trimp(1.0, 150.0, 55.0, 190.0)
        db.insert_workout(conn, D, "2026-03-01T07:00:00", duration, 150.0, 175.0, "running")

        # Two nights with stage rows but no timestamps (skipped by consistency).
        for k in (6, 5):
            svdb.upsert_sleep_stages(
                conn, D - timedelta(days=k), awake_min=20, light_min=260, deep_min=100, rem_min=120
            )
        for day, (start, end) in CONSISTENCY_NIGHTS.items():
            if day == D:
                svdb.upsert_sleep_stages(
                    conn,
                    day,
                    awake_min=40,
                    light_min=220,
                    deep_min=90,
                    rem_min=110,
                    external_id="ex-1",
                    start_time=start,
                    end_time=end,
                    to_fall_asleep_min=12,
                    after_wake_up_min=8,
                )
            else:
                svdb.upsert_sleep_stages(
                    conn,
                    day,
                    awake_min=20,
                    light_min=260,
                    deep_min=100,
                    rem_min=120,
                    start_time=start,
                    end_time=end,
                )


def seed_readiness_example(path: Path) -> None:
    with closing(db.get_connection(path)) as conn:
        db.upsert_sleep(conn, D, 460, 420, 480)  # sleep 89, 7-day debt 60
        for i, (hrv, rhr) in enumerate(zip(HRV_B, RHR_B_SHIFTED, strict=True)):
            day = D - timedelta(days=10 - i)
            db.upsert_hrv(conn, day, hrv)
            db.upsert_rhr(conn, day, rhr)
        db.upsert_hrv(conn, D, 69.0)
        db.upsert_rhr(conn, D, 55.0)


def seed_vitals_example(path: Path) -> date:
    target = date(2026, 2, 28)
    with closing(db.get_connection(path)) as conn:
        for k in range(1, 31):
            day = target - timedelta(days=k)
            svdb.upsert_respiratory_rate(conn, day, 14.0 if k % 2 else 16.0)
            delta = -0.2 if k % 2 else 0.2
            svdb.upsert_skin_temp(conn, day, round(33.8 + delta, 2), baseline_c=33.8, delta_c=delta)
            if k > 3:
                svdb.upsert_spo2(conn, day, 97.0)
        # Outside the window: older than D-30 and after the target never count.
        svdb.upsert_respiratory_rate(conn, target - timedelta(days=31), 40.0)
        svdb.upsert_respiratory_rate(conn, target + timedelta(days=1), 40.0)
        svdb.upsert_spo2(conn, target + timedelta(days=1), 70.0)

        svdb.upsert_respiratory_rate(conn, target, 15.1)
        svdb.upsert_skin_temp(conn, target, 34.32, baseline_c=33.8, delta_c=0.52)
    return target


# --- Auth ---------------------------------------------------------------------------------


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Token {TOKEN}"}, {"Authorization": "Bearer"}],
)
def test_routes_reject_bad_tokens(monkeypatch, db_path, route, headers) -> None:
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", TOKEN)
    resp = TestClient(app).get(route, headers=headers)
    assert resp.status_code == 401
    assert resp.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("token_env", [None, ""])
def test_routes_fail_closed_without_server_token(monkeypatch, db_path, route, token_env) -> None:
    if token_env is None:
        monkeypatch.delenv("FITBIT_AIR_API_TOKEN", raising=False)
    else:
        monkeypatch.setenv("FITBIT_AIR_API_TOKEN", token_env)
    resp = TestClient(app).get(route, headers={"Authorization": f"Bearer {TOKEN}"})
    assert resp.status_code == 401
    assert resp.headers["WWW-Authenticate"] == "Bearer"


def test_routes_ok_with_token_and_health_public(client, db_path, monkeypatch) -> None:
    for route in ROUTES:
        assert client.get(route).status_code == 200
    monkeypatch.delenv("FITBIT_AIR_API_TOKEN", raising=False)
    assert TestClient(app).get("/health").status_code == 200


# --- Dates -----------------------------------------------------------------------------------


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("bad", ["2026-3-1", "2026-02-30", "yesterday", "2026-03-01T00:00"])
def test_malformed_date_is_422(client, db_path, route, bad) -> None:
    assert client.get(route, params={"date": bad}).status_code == 422


@pytest.mark.parametrize("route", ROUTES)
def test_default_date_is_today_in_chicago(client, db_path, monkeypatch, route) -> None:
    # 03:30 UTC on Mar 2 is still Mar 1 (21:30 CST) in Chicago.
    monkeypatch.setattr(api, "_now_utc", lambda: datetime(2026, 3, 2, 3, 30, tzinfo=UTC))
    assert client.get(route).json()["date"] == "2026-03-01"


def test_db_path_resolved_per_request(client, tmp_path, monkeypatch) -> None:
    first, second = tmp_path / "one.db", tmp_path / "two.db"
    seed_readiness_example(first)
    monkeypatch.setenv("FITBIT_AIR_DB", str(first))
    assert client.get("/readiness", params={"date": "2026-03-01"}).json()["readiness"]["value"] == 75
    monkeypatch.setenv("FITBIT_AIR_DB", str(second))
    assert client.get("/readiness", params={"date": "2026-03-01"}).json()["readiness"]["value"] is None


# --- Worked-example payloads ------------------------------------------------------------------


def test_sleep_worked_example_payload(client, db_path) -> None:
    seed_sleep_example(db_path)
    resp = client.get("/sleep", params={"date": "2026-03-01"})
    assert resp.status_code == 200
    assert resp.json() == EXPECTED_SLEEP


def test_readiness_worked_example_payload(client, db_path) -> None:
    seed_readiness_example(db_path)
    resp = client.get("/readiness", params={"date": "2026-03-01"})
    assert resp.status_code == 200
    assert resp.json() == EXPECTED_READINESS


def test_vitals_worked_example_payload(client, db_path) -> None:
    target = seed_vitals_example(db_path)
    resp = client.get("/vitals", params={"date": target.isoformat()})
    assert resp.status_code == 200
    assert resp.json() == EXPECTED_VITALS


def test_zero_total_stage_row_is_missing_not_zero_bars(client, db_path) -> None:
    seed_sleep_example(db_path)
    with closing(db.get_connection(db_path)) as conn:
        svdb.upsert_sleep_stages(conn, D, awake_min=0, light_min=0, deep_min=0, rem_min=0)
    stages = client.get("/sleep", params={"date": "2026-03-01"}).json()["stages"]
    assert stages["status"] == "missing_data"
    assert stages["detail"] == "Sleep stage breakdown has zero total minutes."
    assert all(v is None for k, v in stages.items() if k not in ("status", "detail"))


# --- Empty DB & day 1 ---------------------------------------------------------------------------


def test_empty_db_sleep(client, db_path) -> None:
    body = client.get("/sleep", params={"date": "2026-03-01"}).json()
    for section in ("sleep_score", "duration", "stages", "need_and_debt", "consistency"):
        assert body[section]["status"] == "missing_data", section
        assert body[section]["detail"], section
    assert body["duration"] == {
        "time_in_bed_min": None,
        "time_asleep_min": None,
        "efficiency_pct": None,
        "start_time": None,
        "end_time": None,
        "status": "missing_data",
        "detail": "No sleep record for this date.",
    }
    need = body["need_and_debt"]
    assert (need["base_need_min"], need["nights_counted"], need["window_days"]) == (480, 0, 7)
    assert need["debt_min"] is None and need["recommended_need_min"] is None
    assert body["consistency"]["value"] is None and body["consistency"]["nights_counted"] == 0
    coach = body["bedtime_coach"]
    assert coach["status"] == "ok" and coach["basis"] == "default_schedule"
    assert (coach["suggested_bedtime"], coach["target_wake_time"]) == ("22:30", "07:00")
    assert (coach["target_sleep_min"], coach["target_in_bed_min"]) == (480, 510)
    assert coach["rationale"] == (
        "Using a default 7:00 AM wake time and 8h 0m sleep need (+30m wind-down). "
        "Log at least 4 nights with sleep times to personalize."
    )


# --- Bedtime coach rationale branches ------------------------------------------------------------

# Erratic nights (CST = UTC-6): bedtimes alternate 20:00 / 02:00 and wakes 04:00 / 10:00, so
# the mean wake is 07:00 but the combined SD exceeds 120 min (consistency 0).
ERRATIC_NIGHTS = {
    D - timedelta(days=3): ("2026-02-26T02:00:00Z", "2026-02-26T10:00:00Z"),
    D - timedelta(days=2): ("2026-02-27T08:00:00Z", "2026-02-27T16:00:00Z"),
    D - timedelta(days=1): ("2026-02-28T02:00:00Z", "2026-02-28T10:00:00Z"),
    D: ("2026-03-01T08:00:00Z", "2026-03-01T16:00:00Z"),
}

# Consistent 23:00 -> 07:00 CST nights.
STEADY_NIGHTS = {
    D - timedelta(days=k): (
        f"{(D - timedelta(days=k)).isoformat()}T05:00:00Z",
        f"{(D - timedelta(days=k)).isoformat()}T13:00:00Z",
    )
    for k in range(3, -1, -1)
}


def seed_coach_nights(path: Path, nights: dict[date, tuple[str, str]]) -> None:
    with closing(db.get_connection(path)) as conn:
        for day, (start, end) in nights.items():
            db.upsert_sleep(conn, day, 480, 480, 480)
            svdb.upsert_sleep_stages(
                conn,
                day,
                awake_min=0,
                light_min=280,
                deep_min=100,
                rem_min=100,
                start_time=start,
                end_time=end,
            )


@pytest.mark.parametrize(
    ("nights", "consistency", "rationale"),
    [
        (
            ERRATIC_NIGHTS,
            0,
            "Aim for 10:30 PM to get 8h 0m of sleep before your usual 7:00 AM wake time. "
            "Holding this bedtime will improve your weekly consistency (0/100).",
        ),
        (
            STEADY_NIGHTS,
            100,
            "Aim for 10:30 PM to get 8h 0m of sleep before your usual 7:00 AM wake time.",
        ),
    ],
    ids=["low_consistency", "plain_personalized"],
)
def test_sleep_bedtime_coach_rationale_branches(
    client, db_path, nights, consistency, rationale
) -> None:
    seed_coach_nights(db_path, nights)
    body = client.get("/sleep", params={"date": "2026-03-01"}).json()
    assert body["consistency"]["value"] == consistency
    assert body["consistency"]["typical_wake_time"] == "07:00"
    assert body["need_and_debt"]["debt_min"] == 0
    coach = body["bedtime_coach"]
    assert coach["status"] == "ok" and coach["basis"] == "personalized"
    assert (coach["suggested_bedtime"], coach["target_wake_time"]) == ("22:30", "07:00")
    assert (coach["target_sleep_min"], coach["target_in_bed_min"]) == (480, 510)
    assert coach["rationale"] == rationale


def test_empty_db_vitals_and_readiness(client, db_path) -> None:
    vitals = client.get("/vitals", params={"date": "2026-03-01"}).json()
    assert vitals["alerts"] == []
    for metric in ("respiratory_rate", "spo2", "skin_temp"):
        assert vitals[metric]["status"] == "missing_data"
        assert vitals[metric]["alert_severity"] == "none"
        assert vitals[metric]["value"] is None and vitals[metric]["detail"]
    readiness = client.get("/readiness", params={"date": "2026-03-01"}).json()["readiness"]
    assert readiness["status"] == "missing_data"
    assert readiness["detail"]
    for key in ("value", "zone", "recovery_score", "recovery_zone", "sleep_debt_min", "debt_penalty"):
        assert readiness[key] is None


def test_seeded_day_one_is_insufficient_baseline(client, db_path) -> None:
    seed_database(db_path, end_date=D)
    first = (D - timedelta(days=59)).isoformat()
    sleep = client.get("/sleep", params={"date": first}).json()
    assert sleep["consistency"]["status"] == "insufficient_baseline"
    assert sleep["consistency"]["nights_counted"] == 1
    assert sleep["bedtime_coach"]["basis"] == "default_schedule"
    assert sleep["stages"]["status"] == "ok"
    readiness = client.get("/readiness", params={"date": first}).json()["readiness"]
    assert readiness["status"] == "insufficient_baseline" and readiness["value"] is None
    vitals = client.get("/vitals", params={"date": first}).json()
    for metric in ("respiratory_rate", "spo2", "skin_temp"):
        assert vitals[metric]["status"] == "insufficient_baseline"
        assert vitals[metric]["baseline_days"] == 0
    assert vitals["alerts"] == []


def test_seeded_today_has_skin_temp_alert(client, db_path) -> None:
    seed_database(db_path, end_date=D)
    vitals = client.get("/vitals", params={"date": D.isoformat()}).json()
    assert [(a["metric"], a["severity"]) for a in vitals["alerts"]] == [("skin_temp", "warning")]
    sleep = client.get("/sleep", params={"date": D.isoformat()}).json()
    assert all(sleep[s]["status"] == "ok" for s in ("duration", "stages", "need_and_debt", "consistency"))
    assert sleep["bedtime_coach"]["basis"] == "personalized"
    assert client.get("/readiness", params={"date": D.isoformat()}).json()["readiness"]["status"] == "ok"


# --- /today unchanged ------------------------------------------------------------------------------

TODAY_KEYS = {
    "date": None,
    "recovery": {"value", "zone", "status", "detail"},
    "strain": {"value", "total_trimp", "status", "detail"},
    "sleep": {"value", "status", "detail"},
    "acwr": {"value", "zone", "acute_load", "chronic_load", "status", "detail"},
    "freshness": {"last_synced_at", "is_stale", "stale_reason", "stale_threshold_hours"},
}


def test_today_contract_unchanged_by_slice5_tables(client, db_path, monkeypatch) -> None:
    monkeypatch.setattr(api, "_now_utc", lambda: datetime(2026, 3, 1, 18, 0, tzinfo=UTC))
    seed_database(db_path, end_date=D)
    with_vitals = client.get("/today").json()
    assert set(with_vitals) == set(TODAY_KEYS)
    for key, sub in TODAY_KEYS.items():
        if sub is not None:
            assert set(with_vitals[key]) == sub, key

    snapshot = copy.deepcopy(with_vitals)
    with closing(db.get_connection(db_path)) as conn:
        svdb.clear_sleep_vitals_tables(conn)
    assert client.get("/today").json() == snapshot
    assert snapshot["sleep"]["status"] == "ok" and snapshot["recovery"]["status"] == "ok"

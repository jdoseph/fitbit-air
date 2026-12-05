"""Slice 9 ``GET /trends`` + ``GET /reports/{weekly,monthly}`` API tests (AC-4..AC-7). Zero network."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest
from fastapi.testclient import TestClient

from fitbit_air import api, coach_client, coach_db, db, reports_service, trends_api, trends_db
from fitbit_air import google_health_db as ghdb
from fitbit_air.api import app
from fitbit_air.coach_budget import BUDGET_PAUSED_PHRASE, MODEL_ID
from fitbit_air.coach_client import FakeAnthropicClient
from fitbit_air.scoring import daily_trimp
from fitbit_air.seed import seed_database

TOKEN = "test-token-slice-09"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
D = date(2026, 3, 1)
NOW = datetime(2026, 3, 1, 14, 0, tzinfo=UTC)  # 08:00 CST on D
ROUTES = ("/trends?metric=recovery&range=week", "/reports/weekly", "/reports/monthly")
METRICS = (
    "recovery",
    "readiness",
    "strain",
    "sleep_score",
    "sleep_duration",
    "hrv",
    "rhr",
    "azm",
    "steps",
    "workouts_count",
    "workouts_minutes",
    "vo2max",
)


class SpyProvider:
    """Counts client constructions and ``messages.create`` calls on a shared fake client."""

    def __init__(self, client: Any | None = None) -> None:
        self.client = client if client is not None else FakeAnthropicClient()
        self.resolved = 0

    def __call__(self) -> Any:
        self.resolved += 1
        return self.client

    @property
    def calls(self) -> list[dict[str, Any]]:
        return self.client.calls


class RaisingClient:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc
        self.calls: list[dict[str, Any]] = []
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        raise self.exc


class TextClient:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls: list[dict[str, Any]] = []
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=self.text)],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=100),
        )


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "trends.db"
    monkeypatch.setenv("FITBIT_AIR_DB", str(path))
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", TOKEN)
    monkeypatch.setenv("FITBIT_AIR_COACH_CLIENT", "fake")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(api, "_now_utc", lambda: NOW)
    return path


@pytest.fixture
def client(db_path: Path) -> Iterator[TestClient]:
    try:
        yield TestClient(app, headers=AUTH)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def spy(client: TestClient) -> SpyProvider:
    provider = SpyProvider()
    app.dependency_overrides[trends_api.get_report_client_provider] = lambda: provider
    return provider


def _count(path: Path, table: str) -> int:
    with closing(db.get_connection(path)) as conn:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def _ledger(path: Path) -> list[dict[str, Any]]:
    with closing(db.get_connection(path)) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM api_usage_ledger ORDER BY id")]


def _budget_cards(path: Path) -> int:
    with closing(db.get_connection(path)) as conn:
        return int(
            conn.execute("SELECT COUNT(*) FROM coach_feed WHERE card_type = 'budget_paused'").fetchone()[0]
        )


# Controlled dataset: D-64..D tracked daily except an untracked gap; one 40-min run every day.
RUN_MIN, RUN_HR = 40.0, 150.0


def seed_controlled(path: Path, *, gap: set[date] | None = None) -> None:
    gap = gap or set()
    with closing(db.get_connection(path)) as conn:
        for k in range(65):
            day = D - timedelta(days=k)
            if day in gap:
                continue
            db.upsert_sleep(conn, day, 480, 420 + (k % 3) * 10, commit=False)
            db.upsert_rhr(conn, day, 52.0 + (k % 4), commit=False)
            db.upsert_hrv(conn, day, 60.0 + (k % 5), commit=False)
            db.insert_workout(
                conn, day, f"{day.isoformat()}T07:00:00", RUN_MIN, RUN_HR, 170.0, "running", commit=False
            )
        conn.commit()


# --- Auth ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Token {TOKEN}"}]
)
def test_routes_require_bearer(db_path: Path, route: str, headers: dict[str, str]) -> None:
    resp = TestClient(app).get(route, headers=headers)
    assert resp.status_code == 401
    assert resp.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize("route", ROUTES)
def test_routes_fail_closed_without_server_token(
    db_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    monkeypatch.delenv("FITBIT_AIR_API_TOKEN", raising=False)
    resp = TestClient(app).get(route, headers=AUTH)
    assert resp.status_code == 401
    assert resp.headers["WWW-Authenticate"] == "Bearer"


def test_routes_ok_and_health_public(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    for route in ROUTES:
        assert client.get(route).status_code == 200
    monkeypatch.delenv("FITBIT_AIR_API_TOKEN", raising=False)
    assert TestClient(app).get("/health").status_code == 200


# --- /trends validation ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "params",
    [
        {"range": "week"},
        {"metric": "bogus", "range": "week"},
        {"metric": "Recovery", "range": "week"},
        {"metric": "recovery"},
        {"metric": "recovery", "range": "year"},
        {"metric": "recovery", "range": "W"},
        {"metric": "recovery", "range": "week", "end": "2026-3-1"},
        {"metric": "recovery", "range": "week", "end": "2026-02-30"},
        {"metric": "recovery", "range": "week", "end": "yesterday"},
    ],
)
def test_trends_422(client: TestClient, params: dict[str, str]) -> None:
    assert client.get("/trends", params=params).status_code == 422


@pytest.mark.parametrize("route", ("/reports/weekly", "/reports/monthly"))
@pytest.mark.parametrize("bad", ["2026-3-1", "2026-02-30", "2026-03-01T00:00"])
def test_reports_malformed_end_422(client: TestClient, route: str, bad: str) -> None:
    assert client.get(route, params={"end": bad}).status_code == 422


def test_default_end_is_today_in_chicago(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # 03:30 UTC on Mar 2 is still Mar 1 (21:30 CST) in Chicago.
    monkeypatch.setattr(api, "_now_utc", lambda: datetime(2026, 3, 2, 3, 30, tzinfo=UTC))
    body = client.get("/trends", params={"metric": "steps", "range": "week"}).json()
    assert body["end_date"] == "2026-03-01" and body["start_date"] == "2026-02-23"
    weekly = client.get("/reports/weekly").json()
    assert weekly["period_end"] == "2026-03-01"
    monthly = client.get("/reports/monthly").json()
    assert monthly["period_end"] == "2026-03-01" and monthly["period_start"] == "2026-01-31"


# --- /trends contract -------------------------------------------------------------------------------


@pytest.mark.parametrize("metric", METRICS)
@pytest.mark.parametrize(("range_key", "length", "granularity"), [("week", 7, "daily"), ("month", 30, "daily"), ("6m", 26, "weekly")])
def test_all_metrics_all_ranges_lengths(
    client: TestClient, db_path: Path, metric: str, range_key: str, length: int, granularity: str
) -> None:
    seed_database(db_path, end_date=D)
    resp = client.get("/trends", params={"metric": metric, "range": range_key, "end": D.isoformat()})
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {
        "metric", "label", "unit", "chart_type", "range", "granularity", "start_date", "end_date",
        "status", "detail", "summary", "points",
    }
    assert body["metric"] == metric and body["range"] == range_key
    assert body["granularity"] == granularity
    assert len(body["points"]) == length
    assert body["end_date"] == D.isoformat()
    assert body["points"][-1]["bucket_end"] == D.isoformat()
    assert body["points"][0]["bucket_start"] == body["start_date"]
    assert body["summary"]["total_days"] == {"week": 7, "month": 30, "6m": 182}[range_key]
    if metric in ("azm", "steps", "vo2max"):  # seed writes no activity / VO2 max rows
        assert body["status"] == "missing_data"
        assert body["detail"]
        assert all(p["value"] is None and p["sample_days"] == 0 for p in body["points"])
    else:
        assert body["status"] == "ok"
        assert body["detail"] is None


def test_recovery_week_example_shape(client: TestClient, db_path: Path) -> None:
    seed_database(db_path, end_date=D)
    body = client.get("/trends", params={"metric": "recovery", "range": "week", "end": "2026-03-01"}).json()
    assert (body["label"], body["unit"], body["chart_type"]) == ("Recovery", "score", "line")
    assert (body["start_date"], body["end_date"]) == ("2026-02-23", "2026-03-01")
    assert [p["bucket_start"] for p in body["points"]] == [
        (D - timedelta(days=6 - i)).isoformat() for i in range(7)
    ]
    assert all(p["bucket_start"] == p["bucket_end"] for p in body["points"])
    assert set(body["summary"]) == {"average", "min", "max", "latest", "latest_date", "non_null_days", "total_days"}


def test_scores_match_today_and_readiness_exactly(client: TestClient, db_path: Path) -> None:
    seed_database(db_path, end_date=D)
    params = {"range": "month", "end": D.isoformat()}
    trends = {m: client.get("/trends", params={**params, "metric": m}).json() for m in ("recovery", "readiness", "strain", "sleep_score")}
    compared = 0
    for i in range(30):
        day = (D - timedelta(days=29 - i)).isoformat()
        today = client.get("/today", params={"date": day}).json()
        readiness = client.get("/readiness", params={"date": day}).json()["readiness"]
        expected = {
            "recovery": today["recovery"]["value"],
            "strain": today["strain"]["value"],
            "sleep_score": today["sleep"]["value"],
            "readiness": readiness["value"],
        }
        for metric, value in expected.items():
            point = trends[metric]["points"][i]
            assert point["bucket_start"] == day
            assert point["value"] == (None if value is None else float(value)), (metric, day)
            compared += value is not None
    assert compared > 60  # most days have scores (early days lack a recovery baseline)


def test_untracked_days_are_null_never_zero(client: TestClient, db_path: Path) -> None:
    gap = {D - timedelta(days=2), D - timedelta(days=3)}
    seed_controlled(db_path, gap=gap)
    rest_day = D - timedelta(days=5)
    with closing(db.get_connection(db_path)) as conn:
        conn.execute("DELETE FROM workouts WHERE date = ?", (rest_day.isoformat(),))
        conn.commit()
    params = {"range": "week", "end": D.isoformat()}
    for metric in ("strain", "workouts_count", "workouts_minutes", "recovery", "readiness", "sleep_score", "hrv", "rhr", "sleep_duration"):
        body = client.get("/trends", params={**params, "metric": metric}).json()
        by_day = {p["bucket_start"]: p for p in body["points"]}
        for g in gap:
            assert by_day[g.isoformat()]["value"] is None, (metric, g)
            assert by_day[g.isoformat()]["sample_days"] == 0
        assert body["summary"]["non_null_days"] <= 5
    # Tracked rest day -> real zeros (not None) for strain / workout totals.
    for metric in ("strain", "workouts_count", "workouts_minutes"):
        body = client.get("/trends", params={**params, "metric": metric}).json()
        by_day = {p["bucket_start"]: p for p in body["points"]}
        assert by_day[rest_day.isoformat()]["value"] == 0.0
        assert by_day[rest_day.isoformat()]["sample_days"] == 1
        assert body["summary"]["non_null_days"] == 5
    minutes = client.get("/trends", params={**params, "metric": "workouts_minutes"}).json()
    assert minutes["points"][-1]["value"] == RUN_MIN
    # Untracked gaps stay out of 6m weekly means (non-null denominator).
    six = client.get("/trends", params={"metric": "workouts_count", "range": "6m", "end": D.isoformat()}).json()
    assert six["points"][-1] == {
        "bucket_start": "2026-02-23", "bucket_end": "2026-03-01", "value": 0.8, "sample_days": 5,
    }


def test_activity_and_vo2_trends(client: TestClient, db_path: Path) -> None:
    with closing(db.get_connection(db_path)) as conn:
        ghdb.upsert_daily_steps(conn, D, 10234)
        ghdb.upsert_daily_azm(conn, D, total=31, fat_burn=20, cardio=8, peak=3)
        ghdb.upsert_daily_steps(conn, D - timedelta(days=1), 8000)  # steps only, azm NULL
        ghdb.upsert_daily_vo2_max(conn, D - timedelta(days=4), 48.24, "GOOD")
    params = {"range": "week", "end": D.isoformat()}
    steps = client.get("/trends", params={**params, "metric": "steps"}).json()
    assert [p["value"] for p in steps["points"]][-2:] == [8000.0, 10234.0]
    assert steps["summary"]["average"] == 9117.0 and steps["chart_type"] == "bar"
    azm = client.get("/trends", params={**params, "metric": "azm"}).json()
    assert [p["value"] for p in azm["points"]][-2:] == [None, 31.0]
    vo2 = client.get("/trends", params={**params, "metric": "vo2max"}).json()
    assert vo2["status"] == "ok" and vo2["summary"]["latest"] == 48.2
    assert vo2["unit"] == "mL/kg/min"


def test_missing_vo2max_detail(client: TestClient, db_path: Path) -> None:
    seed_database(db_path, end_date=D)
    body = client.get("/trends", params={"metric": "vo2max", "range": "week"}).json()
    assert body["status"] == "missing_data"
    assert body["detail"] == (
        "No VO2 max data recorded in this window (requires synced GPS runs or daily-vo2-max permission)."
    )
    assert body["summary"]["non_null_days"] == 0 and body["summary"]["average"] is None
    assert len(body["points"]) == 7
    assert all(p == {**p, "value": None, "sample_days": 0} for p in body["points"])


def test_today_contract_unchanged(client: TestClient, db_path: Path) -> None:
    seed_database(db_path, end_date=D)
    body = client.get("/today", params={"date": D.isoformat()}).json()
    assert set(body) == {"date", "recovery", "strain", "sleep", "acwr", "freshness"}


# --- /reports numbers --------------------------------------------------------------------------------


def test_weekly_report_rollups(client: TestClient, db_path: Path, spy: SpyProvider) -> None:
    seed_controlled(db_path)
    with closing(db.get_connection(db_path)) as conn:
        # Two extra workouts in the current week; VO2 max in both periods.
        db.insert_workout(conn, D, "2026-03-01T18:00:00", 20.0, 120.0, 140.0, "walking")
        db.insert_workout(conn, D - timedelta(days=1), "2026-02-28T18:00:00", 15.0, 120.0, 140.0, "walking")
        ghdb.upsert_daily_vo2_max(conn, date(2026, 2, 20), 48.2, "GOOD")
        ghdb.upsert_daily_vo2_max(conn, D, 49.1, "VERY_GOOD")
        ghdb.upsert_daily_steps(conn, D, 9000)

    resp = client.get("/reports/weekly", params={"end": D.isoformat()})
    assert resp.status_code == 200
    body = resp.json()
    assert (body["period_type"], body["period_start"], body["period_end"]) == ("weekly", "2026-02-23", "2026-03-01")
    assert (body["previous_period_start"], body["previous_period_end"]) == ("2026-02-16", "2026-02-22")
    assert list(body["metrics"]) == [
        "recovery", "readiness", "strain", "sleep_score", "sleep_duration", "hrv", "rhr", "azm", "steps",
    ]

    # Metric averages equal the mean of the /trends daily points for each period.
    for metric, out in body["metrics"].items():
        cur = client.get("/trends", params={"metric": metric, "range": "week", "end": "2026-03-01"}).json()
        prev = client.get("/trends", params={"metric": metric, "range": "week", "end": "2026-02-22"}).json()
        assert out["average"] == cur["summary"]["average"], metric
        assert out["previous_average"] == prev["summary"]["average"], metric
        assert out["days_with_data"] == cur["summary"]["non_null_days"]
        assert out["previous_days_with_data"] == prev["summary"]["non_null_days"]
        if out["average"] is not None and out["previous_average"] is not None:
            decimals = 2 if metric == "sleep_duration" else 1
            assert out["change"] == round(out["average"] - out["previous_average"], decimals)
    assert body["metrics"]["azm"]["status"] == "missing_data"
    assert body["metrics"]["steps"] == {
        "average": 9000.0, "previous_average": None, "change": None, "unit": "steps",
        "days_with_data": 1, "previous_days_with_data": 0, "status": "ok",
    }

    assert body["workouts"] == {
        "count": 9,
        "previous_count": 7,
        "count_change": 2,
        "total_minutes": 315.0,
        "previous_total_minutes": 280.0,
        "minutes_change": 35.0,
        "tracked_days": 7,
        "previous_tracked_days": 7,
        "status": "ok",
    }

    run = daily_trimp([SimpleNamespace(duration_min=RUN_MIN, avg_hr_bpm=RUN_HR)], 52.0, 190.0)
    assert run > 0
    cardio = body["cardio_load"]
    assert cardio["unit"] == "trimp"
    assert cardio["prior_weeks_counted"] == 4 and cardio["current_week_days"] == 7
    with closing(db.get_connection(db_path)) as conn:
        loads = trends_db.compute_daily_trimp_series(conn, D - timedelta(days=34), D)
    assert len(loads) == 35 and all(v is not None and v > 0 for v in loads)
    baseline = sum(loads[:28]) / 4
    assert cardio["baseline_weekly_load"] == round(baseline, 1)
    assert cardio["target_low"] == round(baseline * 0.85, 1)
    assert cardio["target_high"] == round(baseline * 1.15, 1)
    assert cardio["actual_load"] == round(sum(loads[28:]), 1)
    assert cardio["status"] == "in" and cardio["detail"] is None

    assert body["vo2max"] == {
        "latest": 49.1,
        "latest_date": "2026-03-01",
        "cardio_fitness_level": "VERY_GOOD",
        "previous_latest": 48.2,
        "previous_latest_date": "2026-02-20",
        "change": 0.9,
        "status": "ok",
        "detail": None,
    }
    assert body["summary_status"] == "ok"
    assert body["summary_created_at"] == "2026-03-01T14:00:00Z"
    assert body["summary"] == (
        "(fake coach) Report period: weekly 2026-02-23..2026-03-01 summary: steady progress across "
        "tracked metrics; keep training aligned with your target load and recovery."
    )
    assert len(spy.calls) == 1
    call = spy.calls[0]
    assert call["model"] == MODEL_ID and call["max_tokens"] == 1024
    prompt = call["messages"][0]["content"]
    assert "## Task: period report" in prompt
    assert "Report period: weekly 2026-02-23..2026-03-01" in prompt
    assert "## Task: answer question" not in prompt and "## Task: morning brief" not in prompt


def test_monthly_report_rollups(client: TestClient, db_path: Path, spy: SpyProvider) -> None:
    seed_controlled(db_path)
    body = client.get("/reports/monthly", params={"end": D.isoformat()}).json()
    assert (body["period_start"], body["period_end"]) == ("2026-01-31", "2026-03-01")
    assert (body["previous_period_start"], body["previous_period_end"]) == ("2026-01-01", "2026-01-30")
    assert body["cardio_load"] is None
    assert body["workouts"]["count"] == 30 and body["workouts"]["previous_count"] == 30
    assert body["workouts"]["count_change"] == 0 and body["workouts"]["minutes_change"] == 0.0
    assert body["workouts"]["tracked_days"] == 30
    assert body["metrics"]["hrv"]["days_with_data"] == 30
    assert body["vo2max"]["status"] == "missing_data"
    assert body["vo2max"]["detail"]
    assert body["summary_status"] == "ok"
    assert body["summary"].startswith("(fake coach) Report period: monthly 2026-01-31..2026-03-01 summary:")
    ledger = _ledger(db_path)
    assert [(r["source"], r["operation"], r["model"]) for r in ledger] == [("coach", "report_monthly", MODEL_ID)]


def test_monthly_report_missing_previous_period(client: TestClient, db_path: Path, spy: SpyProvider) -> None:
    with closing(db.get_connection(db_path)) as conn:
        db.upsert_hrv(conn, D, 60.0)
    body = client.get("/reports/monthly", params={"end": D.isoformat()}).json()
    hrv = body["metrics"]["hrv"]
    assert hrv["average"] == 60.0 and hrv["previous_average"] is None and hrv["change"] is None
    assert body["workouts"] == {
        "count": 0, "previous_count": None, "count_change": None, "total_minutes": 0.0,
        "previous_total_minutes": None, "minutes_change": None, "tracked_days": 1,
        "previous_tracked_days": 0, "status": "ok",
    }


# --- Lazy cached summaries ----------------------------------------------------------------------------


def test_env_fake_client_generates_then_caches(client: TestClient, db_path: Path) -> None:
    """``FITBIT_AIR_COACH_CLIENT=fake`` end to end, no API key, no provider override."""
    seed_controlled(db_path)
    first = client.get("/reports/weekly", params={"end": D.isoformat()}).json()
    assert first["summary_status"] == "ok"
    assert first["summary_detail"] is None
    ledger = _ledger(db_path)
    assert len(ledger) == 1
    row = ledger[0]
    assert (row["source"], row["operation"], row["model"]) == ("coach", "report_weekly", "claude-haiku-5-5")
    assert (row["input_tokens"], row["output_tokens"]) == (2500, 450)
    assert row["cost_usd"] == pytest.approx(0.000475)
    with closing(db.get_connection(db_path)) as conn:
        cached = trends_db.get_report_summary(conn, "weekly", "2026-02-23", "2026-03-01")
    assert cached is not None and cached.summary_text == first["summary"]
    assert cached.model == MODEL_ID and cached.created_at == "2026-03-01T14:00:00Z"

    second = client.get("/reports/weekly", params={"end": D.isoformat()}).json()
    assert second["summary_status"] == "cached"
    assert second["summary"] == first["summary"]
    assert second["summary_created_at"] == first["summary_created_at"]
    assert second["metrics"] == first["metrics"]
    assert len(_ledger(db_path)) == 1
    assert _count(db_path, "report_summaries") == 1


def test_cached_repeat_makes_zero_client_calls(client: TestClient, db_path: Path, spy: SpyProvider) -> None:
    seed_controlled(db_path)
    first = client.get("/reports/weekly", params={"end": D.isoformat()}).json()
    assert first["summary_status"] == "ok"
    assert (spy.resolved, len(spy.calls)) == (1, 1)
    for _ in range(3):
        again = client.get("/reports/weekly", params={"end": D.isoformat()}).json()
        assert again["summary_status"] == "cached" and again["summary"] == first["summary"]
    assert (spy.resolved, len(spy.calls)) == (1, 1)
    assert len(_ledger(db_path)) == 1
    # A different period is a different cache key.
    other = client.get("/reports/weekly", params={"end": "2026-02-28"}).json()
    assert other["summary_status"] == "ok"
    assert len(spy.calls) == 2 and _count(db_path, "report_summaries") == 2


def test_no_scheduler_job_registered() -> None:
    from fitbit_air import jobs

    source = Path(jobs.__file__).read_text(encoding="utf-8")
    assert "reports_service" not in source and "build_report" not in source


# --- Graceful degradation -------------------------------------------------------------------------------


def _spend(path: Path, cost: float, calls: int = 1) -> None:
    with closing(db.get_connection(path)) as conn:
        for _ in range(calls):
            coach_db.record_usage(conn, "coach", "brief", MODEL_ID, 0, 0, cost, now=NOW)


def test_monthly_budget_cap_pauses_but_cached_still_served(
    client: TestClient, db_path: Path, spy: SpyProvider
) -> None:
    seed_controlled(db_path)
    weekly = client.get("/reports/weekly", params={"end": D.isoformat()}).json()
    assert weekly["summary_status"] == "ok"
    calls_before = len(spy.calls)
    _spend(db_path, 5.0)
    ledger_before = len(_ledger(db_path))

    for _ in range(2):
        resp = client.get("/reports/monthly", params={"end": D.isoformat()})
        assert resp.status_code == 200
        body = resp.json()
        assert body["summary"] is None
        assert body["summary_status"] == "paused_budget"
        assert body["summary_detail"] == BUDGET_PAUSED_PHRASE
        assert body["summary_created_at"] is None
        assert body["metrics"]["hrv"]["status"] == "ok"  # full numeric rollups still returned
        assert body["workouts"]["count"] == 30
    assert _budget_cards(db_path) == 1  # deduplicated
    assert len(spy.calls) == calls_before
    assert len(_ledger(db_path)) == ledger_before
    with closing(db.get_connection(db_path)) as conn:
        assert trends_db.get_report_summary(conn, "monthly", "2026-01-31", "2026-03-01") is None

    cached = client.get("/reports/weekly", params={"end": D.isoformat()}).json()
    assert cached["summary_status"] == "cached" and cached["summary"] == weekly["summary"]
    assert len(spy.calls) == calls_before


def test_daily_limit_returns_200_without_budget_card(
    client: TestClient, db_path: Path, spy: SpyProvider
) -> None:
    seed_controlled(db_path)
    _spend(db_path, 0.0001, calls=20)
    for route in ("/reports/weekly", "/reports/monthly"):
        resp = client.get(route, params={"end": D.isoformat()})
        assert resp.status_code == 200
        body = resp.json()
        assert body["summary"] is None
        assert body["summary_status"] == "daily_limit"
        assert "Daily coach call limit reached (20/20" in body["summary_detail"]
        assert body["summary_created_at"] is None
    assert spy.calls == []
    assert _budget_cards(db_path) == 0
    assert len(_ledger(db_path)) == 20
    assert _count(db_path, "report_summaries") == 0


# --- Concurrency: serialized cache-miss generation ------------------------------------------------------


def _run_concurrently(
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: SpyProvider,
    period_types: list[str],
) -> list[Any]:
    """Run ``build_report`` in parallel threads, each on its own connection.

    A barrier on each thread's first (lock-free) cache lookup guarantees every thread misses the
    cache before any of them starts generating, i.e. the worst-case interleaving.
    """
    barrier = threading.Barrier(len(period_types), timeout=10)
    seen: set[int] = set()
    seen_lock = threading.Lock()
    real_get = trends_db.get_report_summary

    def racing_get(conn: Any, *args: Any, **kwargs: Any) -> Any:
        result = real_get(conn, *args, **kwargs)
        ident = threading.get_ident()
        with seen_lock:
            first = ident not in seen
            seen.add(ident)
        if first:
            barrier.wait()
        return result

    monkeypatch.setattr(trends_db, "get_report_summary", racing_get)
    # Slow the model call so an unserialized second thread would pass enforce_pre_call before
    # the first records usage.
    fake = provider.client
    real_create = fake.messages.create

    def slow_create(**kwargs: Any) -> Any:
        time.sleep(0.2)
        return real_create(**kwargs)

    monkeypatch.setattr(fake.messages, "create", slow_create)
    results: list[Any] = [None] * len(period_types)
    errors: list[BaseException] = []

    def worker(i: int, period_type: str) -> None:
        try:
            with closing(db.get_connection(db_path)) as conn:
                results[i] = reports_service.build_report(conn, period_type, D, NOW, provider)  # type: ignore[arg-type]
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i, p)) for i, p in enumerate(period_types)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors, errors
    return results


def test_concurrent_same_period_generates_once(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_controlled(db_path)
    provider = SpyProvider()
    results = _run_concurrently(db_path, monkeypatch, provider, ["weekly", "weekly"])
    statuses = sorted(r.summary_status for r in results)
    assert statuses == ["cached", "ok"]
    assert results[0].summary == results[1].summary is not None
    assert len(provider.calls) == 1
    assert len(_ledger(db_path)) == 1
    assert _count(db_path, "report_summaries") == 1


def test_concurrent_weekly_and_monthly_respect_daily_limit(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_controlled(db_path)
    _spend(db_path, 0.0001, calls=19)
    provider = SpyProvider()
    results = _run_concurrently(db_path, monkeypatch, provider, ["weekly", "monthly"])
    statuses = sorted(r.summary_status for r in results)
    assert statuses == ["daily_limit", "ok"]
    assert len(provider.calls) == 1
    assert len(_ledger(db_path)) == 20
    assert _count(db_path, "report_summaries") == 1


def test_live_mode_without_api_key_is_unavailable(
    client: TestClient, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("FITBIT_AIR_COACH_CLIENT", raising=False)
    seed_controlled(db_path)
    resp = client.get("/reports/weekly", params={"end": D.isoformat()})
    assert resp.status_code == 200
    body = resp.json()
    assert body["summary"] is None
    assert body["summary_status"] == "unavailable"
    assert "ANTHROPIC_API_KEY is not set" in body["summary_detail"]
    assert body["cardio_load"]["status"] == "in"
    assert _ledger(db_path) == []
    assert _count(db_path, "report_summaries") == 0


def test_invalid_client_mode_is_unavailable(
    client: TestClient, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FITBIT_AIR_COACH_CLIENT", "bogus")
    seed_controlled(db_path)
    body = client.get("/reports/monthly", params={"end": D.isoformat()}).json()
    assert body["summary_status"] == "unavailable" and body["summary"] is None


def _api_errors() -> list[Exception]:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return [
        anthropic.APIConnectionError(request=request),
        anthropic.InternalServerError("boom", response=httpx2.Response(500, request=request), body=None),
        anthropic.AuthenticationError("bad key", response=httpx2.Response(401, request=request), body=None),
    ]


@pytest.mark.parametrize("exc_index", range(3))
def test_upstream_errors_are_unavailable_and_not_cached(
    client: TestClient, db_path: Path, exc_index: int
) -> None:
    seed_controlled(db_path)
    failing = RaisingClient(_api_errors()[exc_index])
    app.dependency_overrides[trends_api.get_report_client_provider] = lambda: lambda: failing
    resp = client.get("/reports/weekly", params={"end": D.isoformat()})
    assert resp.status_code == 200
    body = resp.json()
    assert body["summary"] is None
    assert body["summary_status"] == "unavailable"
    assert body["summary_detail"] == "Coach service is temporarily unavailable."
    assert len(failing.calls) == 1
    assert _ledger(db_path) == []
    assert _count(db_path, "report_summaries") == 0

    # Once upstream recovers, the summary is generated (failure was never cached).
    app.dependency_overrides[trends_api.get_report_client_provider] = lambda: SpyProvider()
    assert client.get("/reports/weekly", params={"end": D.isoformat()}).json()["summary_status"] == "ok"


@pytest.mark.parametrize(
    ("text", "expected_status", "expected_summary"),
    [
        ('```json\n{"summary": "Fenced summary."}\n```', "ok", "Fenced summary."),
        ('{"body": "Body fallback."}', "ok", "Body fallback."),
        ("  Plain text summary.  ", "ok", "Plain text summary."),
        ('{"summary": "   "}', "unavailable", None),
        ("   ", "unavailable", None),
    ],
)
def test_summary_parsing(
    client: TestClient, db_path: Path, text: str, expected_status: str, expected_summary: str | None
) -> None:
    seed_controlled(db_path)
    fake = TextClient(text)
    app.dependency_overrides[trends_api.get_report_client_provider] = lambda: lambda: fake
    body = client.get("/reports/weekly", params={"end": D.isoformat()}).json()
    assert body["summary_status"] == expected_status
    assert body["summary"] == expected_summary
    assert _count(db_path, "report_summaries") == (1 if expected_status == "ok" else 0)
    if expected_status == "unavailable":
        assert body["summary_detail"] == "Coach returned an empty summary."


def test_empty_db_is_no_data(client: TestClient, db_path: Path, spy: SpyProvider) -> None:
    for route, cardio in (("/reports/weekly", "insufficient_data"), ("/reports/monthly", None)):
        resp = client.get(route, params={"end": D.isoformat()})
        assert resp.status_code == 200
        body = resp.json()
        assert body["summary"] is None
        assert body["summary_status"] == "no_data"
        assert body["summary_detail"] == "No data recorded in this period to summarize."
        assert body["summary_created_at"] is None
        assert all(m["status"] == "missing_data" for m in body["metrics"].values())
        assert body["workouts"]["status"] == "missing_data" and body["workouts"]["count"] is None
        assert body["vo2max"]["status"] == "missing_data"
        if cardio is None:
            assert body["cardio_load"] is None
        else:
            assert body["cardio_load"]["status"] == cardio
    assert spy.resolved == 0 and spy.calls == []
    assert _ledger(db_path) == []
    assert _count(db_path, "report_summaries") == 0


def test_prompt_contains_goals_and_constraints(client: TestClient, db_path: Path, spy: SpyProvider) -> None:
    seed_controlled(db_path)
    with closing(db.get_connection(db_path)) as conn:
        coach_db.create_goal(conn, "GOAL-sub20-5k", target_date="2026-04-18")
        coach_db.create_constraint(conn, "CONSTRAINT-left-knee", kind="injury")
    client.get("/reports/weekly", params={"end": D.isoformat()})
    prompt = spy.calls[0]["messages"][0]["content"]
    assert "GOAL-sub20-5k" in prompt and "CONSTRAINT-left-knee" in prompt
    assert len(prompt) + len(spy.calls[0]["system"]) < 12_000  # compact (~1-2K tokens)
    payload = json.loads(spy.client.messages.create(**spy.calls[0]).content[0].text)
    assert set(payload) == {"summary"}


def test_resolve_client_lookup_is_lazy(client: TestClient, db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The default provider resolves ``coach_client.resolve_client_from_env`` at request time."""
    seed_controlled(db_path)
    spy = SpyProvider()
    monkeypatch.setattr(coach_client, "resolve_client_from_env", spy)
    assert client.get("/reports/weekly", params={"end": D.isoformat()}).json()["summary_status"] == "ok"
    assert spy.resolved == 1 and len(spy.calls) == 1

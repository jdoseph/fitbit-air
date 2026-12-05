"""Slice 9 migration 008, Google Health v4 ``daily-vo2-max`` parsing and strict-mock sync (AC-1/2)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from test_google_health_sync import END, START, _build_fixture_transport, _write_valid_tokens

from fitbit_air import db
from fitbit_air import google_health_db as ghdb
from fitbit_air import google_health_sync as ghsync
from fitbit_air.api import app
from fitbit_air.google_health_client import DAILY_PAGE_SIZE
from fitbit_air.migrations import apply_migrations

TOKEN = "test-token-slice-09-vo2"
VO2_FILTER = 'daily_vo2_max.date >= "2026-03-01" AND daily_vo2_max.date < "2026-03-09"'


@pytest.fixture(autouse=True)
def _oauth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "test-client-secret")


@pytest.fixture
def token_path(tmp_path: Path) -> Path:
    return _write_valid_tokens(tmp_path / "tokens" / "google_tokens.json")


def _point(day: int, **payload: object) -> dict[str, object]:
    return {
        "dataPointName": f"users/me/dataTypes/daily-vo2-max/dataPoints/2026-03-{day:02d}",
        "dailyVo2Max": {"date": {"year": 2026, "month": 3, "day": day}, **payload},
    }


def _sync(db_path: Path, token_path: Path, transport: httpx.MockTransport) -> ghsync.GoogleHealthSyncResult:
    with httpx.Client(transport=transport) as http:
        return ghsync.run_google_health_sync(
            db_path,
            start_date=START,
            end_date=END,
            token_path=token_path,
            http_client=http,
            sleep_fn=lambda _: None,
        )


def _vo2_rows(db_path: Path) -> list[tuple]:
    with closing(db.get_connection(db_path)) as conn:
        return [
            tuple(r)
            for r in conn.execute(
                "SELECT date, vo2_max, cardio_fitness_level, estimated, vo2_max_covariance "
                "FROM daily_vo2_max ORDER BY date"
            )
        ]


# --- Migration 008 ---------------------------------------------------------------------------------


def test_migration_008_creates_tables_index_and_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "m.db"
    with closing(db.get_connection(path)) as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'index')")}
        assert {"daily_vo2_max", "report_summaries", "idx_report_summaries_created"} <= names
        assert apply_migrations(conn) == []
        db.init_db(conn)
        db.init_db(conn)
        count = conn.execute(
            "SELECT COUNT(*) FROM schema_migrations WHERE version = '008_trends_reports'"
        ).fetchone()[0]
        assert count == 1
        cols = [r[1] for r in conn.execute("PRAGMA table_info(daily_vo2_max)")]
        assert cols == ["date", "vo2_max", "cardio_fitness_level", "estimated", "vo2_max_covariance"]
        cols = [r[1] for r in conn.execute("PRAGMA table_info(report_summaries)")]
        assert cols == ["period_type", "period_start", "period_end", "summary_text", "model", "created_at"]
    # Re-opening an existing DB re-runs init_db without errors or duplicate rows.
    with closing(db.get_connection(path)) as conn:
        ghdb.upsert_daily_vo2_max(conn, "2026-03-01", 48.0)
        assert conn.execute("SELECT COUNT(*) FROM daily_vo2_max").fetchone()[0] == 1


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO daily_vo2_max (date, vo2_max) VALUES ('2026-03-01', 0)",
        "INSERT INTO daily_vo2_max (date, vo2_max) VALUES ('2026-03-01', -3.0)",
        "INSERT INTO daily_vo2_max (date, vo2_max) VALUES ('2026-03-01', 100.5)",
        "INSERT INTO daily_vo2_max (date, vo2_max, cardio_fitness_level) VALUES ('2026-03-01', 45, 'GREAT')",
        "INSERT INTO daily_vo2_max (date, vo2_max, estimated) VALUES ('2026-03-01', 45, 2)",
        "INSERT INTO daily_vo2_max (date, vo2_max, vo2_max_covariance) VALUES ('2026-03-01', 45, -0.1)",
        "INSERT INTO daily_vo2_max (date, vo2_max) VALUES ('2026-3-1', 45)",
        "INSERT INTO report_summaries VALUES ('daily', '2026-03-01', '2026-03-07', 'x', 'm', 't')",
        "INSERT INTO report_summaries VALUES ('weekly', '2026-03-01', '2026-03-07', '   ', 'm', 't')",
        "INSERT INTO report_summaries VALUES ('weekly', '2026-3-1', '2026-03-07', 'x', 'm', 't')",
    ],
)
def test_migration_008_check_constraints(tmp_path: Path, sql: str) -> None:
    with closing(db.get_connection(tmp_path / "c.db")) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)


def test_migration_008_accepts_valid_rows(tmp_path: Path) -> None:
    with closing(db.get_connection(tmp_path / "ok.db")) as conn:
        conn.execute(
            "INSERT INTO daily_vo2_max VALUES ('2026-03-01', 100, 'EXCELLENT', 1, 0)"
        )
        conn.execute("INSERT INTO daily_vo2_max (date, vo2_max) VALUES ('2026-03-02', 0.1)")
        conn.execute(
            "INSERT INTO report_summaries VALUES ('monthly', '2026-02-01', '2026-03-02', 'ok', 'm', 't')"
        )
        with pytest.raises(sqlite3.IntegrityError):  # composite primary key
            conn.execute(
                "INSERT INTO report_summaries VALUES ('monthly', '2026-02-01', '2026-03-02', 'dup', 'm', 't')"
            )


# --- Parser ---------------------------------------------------------------------------------------------


def test_parse_valid_payload_and_optional_fields() -> None:
    points = [
        _point(8, estimated=False, cardioFitnessLevel="VERY_GOOD", vo2Max=49.1, vo2MaxCovariance=0.7),
        _point(5, estimated=True, cardioFitnessLevel="CARDIO_FITNESS_LEVEL_UNSPECIFIED", vo2Max=48.6),
        _point(4, vo2Max="47.5"),
        _point(3, vo2Max=46.0, cardioFitnessLevel="excellent", estimated="yes", vo2MaxCovariance=-1.0),
        _point(2, vo2Max=45.0, cardioFitnessLevel="SUPERB", vo2MaxCovariance=float("nan")),
    ]
    assert ghdb.parse_daily_vo2_max(points) == {
        "2026-03-08": (49.1, "VERY_GOOD", False, 0.7),
        "2026-03-05": (48.6, None, True, None),
        "2026-03-04": (47.5, None, None, None),
        "2026-03-03": (46.0, "EXCELLENT", None, None),
        "2026-03-02": (45.0, None, None, None),
    }


def test_parse_accepts_upper_vo2_alias() -> None:
    point = {"dailyVO2Max": {"date": {"year": 2026, "month": 3, "day": 1}, "vo2Max": 44.0}}
    assert ghdb.parse_daily_vo2_max([point]) == {"2026-03-01": (44.0, None, None, None)}


@pytest.mark.parametrize("vo2", [0, 0.0, -1.0, 100.01, 250, None, True, float("nan"), float("inf"), "abc"])
def test_parse_skips_out_of_range_or_invalid_vo2(vo2: object) -> None:
    assert ghdb.parse_daily_vo2_max([_point(1, vo2Max=vo2)]) == {}


def test_parse_accepts_boundary_vo2() -> None:
    assert ghdb.parse_daily_vo2_max([_point(1, vo2Max=100)]) == {"2026-03-01": (100.0, None, None, None)}


@pytest.mark.parametrize(
    "bad_date",
    [None, {}, {"year": 2026, "month": 2, "day": 30}, {"year": 2026, "month": 13, "day": 1}, "2026-03-01"],
)
def test_parse_skips_invalid_dates(bad_date: object) -> None:
    point = {"dailyVo2Max": {"date": bad_date, "vo2Max": 45.0}}
    assert ghdb.parse_daily_vo2_max([point]) == {}


def test_parse_skips_points_without_payload() -> None:
    assert ghdb.parse_daily_vo2_max([{}, {"dailyVo2Max": None}, {"dailyRestingHeartRate": {}}]) == {}


def test_upsert_is_idempotent_and_maps_estimated(tmp_path: Path) -> None:
    with closing(db.get_connection(tmp_path / "u.db")) as conn:
        ghdb.upsert_daily_vo2_max(conn, "2026-03-01", 48.0, "GOOD", True, 0.5)
        ghdb.upsert_daily_vo2_max(conn, "2026-03-01", 48.4, None, False, None)
        ghdb.upsert_daily_vo2_max(conn, "2026-03-02", 48.5)
        rows = [tuple(r) for r in conn.execute("SELECT * FROM daily_vo2_max ORDER BY date")]
    assert rows == [("2026-03-01", 48.4, None, 0, None), ("2026-03-02", 48.5, None, None, None)]


# --- Strict-mock sync ---------------------------------------------------------------------------------


def test_registered_as_daily_vital_type() -> None:
    assert "daily-vo2-max" in ghsync.DAILY_VITAL_TYPES
    assert "daily-vo2-max" in ghsync.ALL_DATA_TYPES


def test_sync_uses_exact_closed_open_filter_and_upserts_idempotently(tmp_path: Path, token_path: Path) -> None:
    db_path = tmp_path / "sync.db"
    transport, captured = _build_fixture_transport()
    result = _sync(db_path, token_path, transport)
    assert result.status == "ok"
    assert result.data_types["daily-vo2-max"].status == "ok"
    assert result.data_types["daily-vo2-max"].fetched == 3
    assert result.data_types["daily-vo2-max"].written == 3

    vo2_reqs = [r for r in captured if "/dataTypes/daily-vo2-max/" in str(r.url)]
    assert len(vo2_reqs) == 1
    req = vo2_reqs[0]
    assert req.method == "GET"
    assert urlparse(str(req.url)).path == "/v4/users/me/dataTypes/daily-vo2-max/dataPoints:reconcile"
    query = parse_qs(urlparse(str(req.url)).query)
    assert query["filter"] == [VO2_FILTER]
    assert query["pageSize"] == [str(DAILY_PAGE_SIZE)]
    filt = query["filter"][0]
    assert "<=" not in filt and "daily-vo2-max" not in filt

    expected = [
        ("2026-03-02", 48.2, "GOOD", 0, 0.9),
        ("2026-03-05", 48.6, None, 1, None),
        ("2026-03-08", 49.1, "VERY_GOOD", 0, 0.7),
    ]
    assert _vo2_rows(db_path) == expected

    # Repeat sync over the same window: no duplicates, identical rows.
    transport2, _ = _build_fixture_transport()
    assert _sync(db_path, token_path, transport2).status == "ok"
    assert _vo2_rows(db_path) == expected
    with closing(db.get_connection(db_path)) as conn:
        state = ghdb.get_sync_state(conn, "daily-vo2-max")
    assert state is not None and state["last_status"] == "ok" and state["last_synced_date"] == "2026-03-08"


def test_sync_empty_response_records_zero(tmp_path: Path, token_path: Path) -> None:
    db_path = tmp_path / "empty.db"
    transport, _ = _build_fixture_transport(
        overrides={"daily-vo2-max": httpx.Response(200, json={"dataPoints": []})}
    )
    result = _sync(db_path, token_path, transport)
    assert result.status == "ok"
    summary = result.data_types["daily-vo2-max"]
    assert (summary.status, summary.fetched, summary.written) == ("ok", 0, 0)
    assert _vo2_rows(db_path) == []


def test_sync_403_marks_vo2_forbidden_partial_and_trends_missing_data(
    tmp_path: Path, token_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "forbidden.db"
    forbidden = httpx.Response(403, json={"error": {"status": "PERMISSION_DENIED"}})
    transport, _ = _build_fixture_transport(overrides={"daily-vo2-max": forbidden})
    result = _sync(db_path, token_path, transport)

    assert result.status == "partial"
    assert result.data_types["daily-vo2-max"].status == "forbidden"
    assert any(w.startswith("daily-vo2-max:") for w in result.warnings)
    others = {k: v.status for k, v in result.data_types.items() if k != "daily-vo2-max"}
    assert others and all(status == "ok" for status in others.values())
    assert _vo2_rows(db_path) == []
    with closing(db.get_connection(db_path)) as conn:
        state = ghdb.get_sync_state(conn, "daily-vo2-max")
        assert state is not None
        assert state["last_status"] == "forbidden"
        assert state["last_synced_date"] is None
        assert conn.execute("SELECT COUNT(*) FROM daily_rhr").fetchone()[0] == 8

    monkeypatch.setenv("FITBIT_AIR_DB", str(db_path))
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", TOKEN)
    resp = TestClient(app).get(
        "/trends",
        params={"metric": "vo2max", "range": "week", "end": END.isoformat()},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "missing_data"
    assert body["summary"]["non_null_days"] == 0
    assert all(p["value"] is None for p in body["points"])
    # The other synced vitals still trend normally.
    rhr = TestClient(app).get(
        "/trends",
        params={"metric": "rhr", "range": "week", "end": END.isoformat()},
        headers={"Authorization": f"Bearer {TOKEN}"},
    ).json()
    assert rhr["status"] == "ok" and rhr["summary"]["non_null_days"] == 7


def test_synced_vo2_feeds_trends(tmp_path: Path, token_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "trend.db"
    transport, _ = _build_fixture_transport()
    _sync(db_path, token_path, transport)
    monkeypatch.setenv("FITBIT_AIR_DB", str(db_path))
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", TOKEN)
    body = TestClient(app).get(
        "/trends",
        params={"metric": "vo2max", "range": "week", "end": END.isoformat()},
        headers={"Authorization": f"Bearer {TOKEN}"},
    ).json()
    assert body["status"] == "ok"
    assert [p["value"] for p in body["points"]] == [48.2, None, None, 48.6, None, None, 49.1]
    assert body["summary"]["latest"] == 49.1 and body["summary"]["latest_date"] == "2026-03-08"

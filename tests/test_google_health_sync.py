"""Offline tests for Slice 4 migration, Google Health v4 sync, CLI, and /today."""

from __future__ import annotations

import copy
import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from fitbit_air import db, google_auth, scoring
from fitbit_air import google_health_db as ghdb
from fitbit_air import google_health_sync as ghsync
from fitbit_air.api import app
from fitbit_air.google_health_client import (
    BASE_URL,
    DAILY_PAGE_SIZE,
    HEART_RATE_PAGE_SIZE,
    SESSION_PAGE_SIZE,
)
from fitbit_air.migrations.google_health_schema import NEW_TABLES

_MIDNIGHT = {"hours": 0, "minutes": 0, "seconds": 0, "nanos": 0}
FIXTURES_DIR = Path(__file__).parent / "fixtures" / "google_health"
START = date(2026, 3, 1)
END = date(2026, 3, 8)

FIXTURE_FILES: dict[str, str] = {
    "sleep": "sleep.json",
    "daily-resting-heart-rate": "daily_resting_heart_rate.json",
    "daily-heart-rate-variability": "daily_heart_rate_variability.json",
    "daily-respiratory-rate": "daily_respiratory_rate.json",
    "daily-oxygen-saturation": "daily_oxygen_saturation.json",
    "daily-sleep-temperature-derivations": "daily_sleep_temperature_derivations.json",
    "daily-vo2-max": "daily_vo2_max.json",
    "steps": "steps_daily_rollup.json",
    "active-zone-minutes": "active_zone_minutes_daily_rollup.json",
    "exercise": "exercise.json",
}

ALL_TABLES = (
    "daily_sleep",
    "sleep_stages",
    "daily_rhr",
    "daily_hrv",
    "daily_respiratory_rate",
    "daily_spo2",
    "daily_skin_temp",
    "daily_vo2_max",
    "daily_activity",
    "hr_samples",
    "workouts",
    "google_health_sync_state",
)


def _load_fixtures() -> dict[str, Any]:
    data = {k: json.loads((FIXTURES_DIR / fn).read_text(encoding="utf-8")) for k, fn in FIXTURE_FILES.items()}
    data["heart-rate-p1"] = json.loads((FIXTURES_DIR / "heart_rate_page1.json").read_text(encoding="utf-8"))
    data["heart-rate-p2"] = json.loads((FIXTURES_DIR / "heart_rate_page2.json").read_text(encoding="utf-8"))
    return data


def _write_valid_tokens(
    token_path: Path, *, access_token: str = "ya29.valid-access", expires_delta: timedelta = timedelta(hours=1)
) -> Path:
    return google_auth.save_tokens(
        token_path,
        {
            "access_token": access_token,
            "refresh_token": "1//test-refresh",
            "token_type": "Bearer",
            "scope": " ".join(google_auth.DEFAULT_SCOPES),
            "expires_at": (datetime.now(UTC) + expires_delta).isoformat(),
            "obtained_at": datetime.now(UTC).isoformat(),
        },
    )


def _hr_point(name: str, physical_time: str, bpm: int) -> dict[str, Any]:
    return {
        "dataPointName": f"users/me/dataTypes/heart-rate/dataPoints/{name}",
        "heartRate": {"sampleTime": {"physicalTime": physical_time, "utcOffset": "-21600s"}, "beatsPerMinute": str(bpm)},
    }


# 2026-03-06 ride is 22:00:00Z..22:40:00Z. Samples outside the ride (21:50Z, 22:50Z) are higher
# than any inside it, so a correct max_hr_bpm must be 162 (from 22:25Z), not 175 or avg 145.
RIDE_HR_0306 = {
    "dataPoints": [
        _hr_point("ride-pre", "2026-03-06T21:50:00Z", 170),
        _hr_point("ride-1", "2026-03-06T22:05:00Z", 138),
        _hr_point("ride-2", "2026-03-06T22:15:00Z", 151),
        _hr_point("ride-3", "2026-03-06T22:25:00Z", 162),
        _hr_point("ride-4", "2026-03-06T22:35:00Z", 149),
        _hr_point("ride-post", "2026-03-06T22:50:00Z", 175),
    ]
}


# --- Strict Google Health v4 filter grammar (https://developers.google.com/health/filters) ---

_PHYSICAL_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")
_CIVIL_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}:\d{2})?$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CLAUSE_RE = re.compile(r'^(?P<field>[^\s<>=!]+)\s*(?P<op>>=|<=|!=|<|>|=)\s*"(?P<lit>[^"]*)"$')
_DAILY_TYPES = (
    "daily-resting-heart-rate",
    "daily-heart-rate-variability",
    "daily-respiratory-rate",
    "daily-oxygen-saturation",
    "daily-sleep-temperature-derivations",
    "daily-vo2-max",
)
# data type -> {documented filter field: "physical" | "civil" | "date"}
DOCUMENTED_FILTER_FIELDS: dict[str, dict[str, str]] = {
    **{t: {f"{t.replace('-', '_')}.date": "date"} for t in _DAILY_TYPES},
    "sleep": {"sleep.interval.end_time": "physical", "sleep.interval.civil_end_time": "civil"},
    "exercise": {"exercise.interval.civil_start_time": "civil"},
    "heart-rate": {
        "heart_rate.sample_time.physical_time": "physical",
        "heart_rate.sample_time.civil_time": "civil",
    },
}


def filter_grammar_error(data_type: str, filt: str) -> str | None:
    """Official-style reason string if ``filt`` violates the documented v4 grammar, else ``None``.

    Requires ``<field> >= "<lit>" AND <field> < "<lit>"`` on one documented field for the
    path's data type, with literals matching that field's physical/civil format.
    """
    allowed = DOCUMENTED_FILTER_FIELDS.get(data_type)
    if allowed is None:
        return f"INVALID_DATA_POINT_FILTER: no filter fields documented for {data_type}"
    clauses = filt.split(" AND ")
    parsed = [_CLAUSE_RE.match(c.strip()) for c in clauses]
    if any(m is None for m in parsed):
        return f"INVALID_DATA_POINT_FILTER: cannot parse {filt!r}"
    matches = [m for m in parsed if m is not None]
    for m in matches:
        if m["op"] not in (">=", "<"):
            return f"INVALID_DATA_POINT_FILTER_RESTRICTION_COMPARATOR: {m['op']!r} in {filt!r}"
    for m in matches:
        if "-" in m["field"]:
            return f"INVALID_DATA_POINT_FILTER: hyphenated filter id {m['field']!r}"
        if m["field"] not in allowed:
            return f"INVALID_DATA_POINT_FILTER: unsupported field {m['field']!r} for {data_type}"
    if len(matches) != 2 or [m["op"] for m in matches] != [">=", "<"]:
        return f"INVALID_DATA_POINT_FILTER: expected '>= ... AND < ...' bounds, got {filt!r}"
    lower, upper = matches
    if lower["field"] != upper["field"]:
        return f"INVALID_DATA_POINT_FILTER: bounds on different fields in {filt!r}"
    kind = allowed[lower["field"]]
    pattern = {"physical": _PHYSICAL_RE, "civil": _CIVIL_RE, "date": _DATE_RE}[kind]
    for m in matches:
        if not pattern.match(m["lit"]):
            return f"INVALID_DATA_POINT_FILTER: {m['lit']!r} is not a valid {kind} time literal"
    try:
        lo, hi = (_filter_instant(kind, m["lit"]) for m in matches)
    except ValueError:
        return f"INVALID_DATA_POINT_FILTER: unparseable bound in {filt!r}"
    if not lo < hi:
        return f"INVALID_DATA_POINT_FILTER: empty range, lower bound not < upper bound in {filt!r}"
    return None


def _filter_instant(kind: str, lit: str) -> datetime:
    if kind == "physical":
        return datetime.fromisoformat(lit.replace("Z", "+00:00"))
    return datetime.fromisoformat(lit if "T" in lit else f"{lit}T00:00:00")


# --- Strict :dailyRollUp body (CivilTimeInterval of CivilDateTime) ----------------------------
# https://developers.google.com/health/reference/rest/v4/users.dataTypes.dataPoints
# https://developers.google.com/health/filters

_TIME_OF_DAY_KEYS = {"hours", "minutes", "seconds", "nanos"}


def _civil_date_time_value(value: Any) -> datetime | None:
    """``CivilDateTime`` JSON -> naive datetime, or ``None`` if not that shape (e.g. a flat Date)."""
    if not isinstance(value, dict) or set(value) - {"date", "time"} or not isinstance(value.get("date"), dict):
        return None
    d = value["date"]
    if set(d) != {"year", "month", "day"} or not all(isinstance(d[k], int) for k in d):
        return None
    t = value.get("time", {})
    if not isinstance(t, dict) or set(t) - _TIME_OF_DAY_KEYS or not all(isinstance(v, int) for v in t.values()):
        return None
    try:
        return datetime(
            d["year"], d["month"], d["day"], t.get("hours", 0), t.get("minutes", 0), t.get("seconds", 0),
            t.get("nanos", 0) // 1000,
        )
    except ValueError:
        return None


def rollup_body_error(body: Any) -> str | None:
    """Reason string if a ``:dailyRollUp`` body is not a valid closed-open CivilDateTime range."""
    if not isinstance(body, dict) or not isinstance(body.get("range"), dict):
        return "INVALID_ARGUMENT: missing range"
    rng = body["range"]
    bounds = {}
    for key in ("start", "end"):
        v = _civil_date_time_value(rng.get(key))
        if v is None:
            return f"INVALID_ARGUMENT: range.{key} must be a CivilDateTime {{date, time}}, got {rng.get(key)!r}"
        bounds[key] = v
    if not bounds["start"] < bounds["end"]:
        return "INVALID_ARGUMENT: range.start must be before range.end"
    if body.get("windowSizeDays") != 1:
        return f"INVALID_ARGUMENT: windowSizeDays {body.get('windowSizeDays')!r}"
    return None


def _bad_request(reason: str) -> httpx.Response:
    return httpx.Response(
        400,
        json={"error": {"code": 400, "message": f"Invalid request: {reason}.", "status": "INVALID_ARGUMENT"}},
    )


def _filter_400(reason: str) -> httpx.Response:
    return httpx.Response(
        400,
        json={
            "error": {
                "code": 400,
                "message": f"Invalid data point filter: {reason}.",
                "status": "INVALID_ARGUMENT",
            }
        },
    )


def _build_fixture_transport(
    fixtures: dict[str, Any] | None = None,
    *,
    overrides: dict[str, Any] | None = None,
    token_handler=None,
    extra_hr: dict[str, dict[str, Any]] | None = None,
) -> tuple[httpx.MockTransport, list[httpx.Request]]:
    """Serve committed Google Health v4 fixtures offline while recording every request.

    ``extra_hr`` maps a chunk's start instant (e.g. ``"2026-03-06T06:00:00Z"``) to an extra
    heart-rate payload served for that one-day chunk.
    """
    fx = copy.deepcopy(fixtures if fixtures is not None else _load_fixtures())
    ov = overrides or {}
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if str(request.url) == google_auth.TOKEN_URL:
            if token_handler is not None:
                return token_handler(request)
            return httpx.Response(
                200,
                json={"access_token": "ya29.refreshed", "expires_in": 3600, "token_type": "Bearer"},
            )

        assert str(request.url).startswith(f"{BASE_URL}/v4/users/me/dataTypes/")
        path = urlparse(str(request.url)).path
        # /v4/users/me/dataTypes/{data_type}/dataPoints:{method}
        tail = path.split("/dataTypes/", 1)[1]
        data_type, method = tail.split("/dataPoints:", 1)

        # Reject (like real Google Health) any :reconcile filter outside the documented grammar,
        # before any fixture or override is served.
        if method == "reconcile":
            filt = parse_qs(urlparse(str(request.url)).query).get("filter", [""])[0]
            reason = filter_grammar_error(data_type, filt)
            if reason is not None:
                return _filter_400(reason)
        # Likewise reject any :dailyRollUp body whose range is not a CivilDateTime interval.
        if method == "dailyRollUp":
            try:
                rollup_body = json.loads(request.content or b"null")
            except ValueError:
                rollup_body = None
            reason = rollup_body_error(rollup_body)
            if reason is not None:
                return _bad_request(reason)

        if data_type in ov:
            custom = ov[data_type]
            return custom(request) if callable(custom) else custom

        if data_type == "heart-rate":
            params = parse_qs(urlparse(str(request.url)).query)
            filt = params.get("filter", [""])[0]
            page_token = params.get("pageToken", [None])[0]
            # Fixtures hold 2026-03-08 America/Chicago samples ([2026-03-08T06:00:00Z, 2026-03-09T05:00:00Z)).
            if 'physical_time >= "2026-03-08T06:00:00Z"' in filt:
                if page_token == "hr-page-2":
                    return httpx.Response(200, json=fx["heart-rate-p2"])
                return httpx.Response(200, json=fx["heart-rate-p1"])
            for chunk_start, payload in (extra_hr or {}).items():
                if f'physical_time >= "{chunk_start}"' in filt:
                    return httpx.Response(200, json=payload)
            return httpx.Response(200, json={"dataPoints": []})

        return httpx.Response(200, json=fx[data_type])

    return httpx.MockTransport(handler), captured


def _table_counts(db_path: Path) -> dict[str, int]:
    with closing(db.get_connection(db_path)) as conn:
        return {
            table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in ALL_TABLES
        }


@pytest.fixture(autouse=True)
def _oauth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "test-client-secret")


@pytest.fixture
def token_path(tmp_path: Path) -> Path:
    return _write_valid_tokens(tmp_path / "tokens" / "google_tokens.json")


# --- 1. Additive migration on a pre-Slice-4 DB -------------------------------------------


def test_additive_migration_preserves_slice_1_data_and_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    # Build a strict pre-Slice-4 DB using only original Slice 1 DDL + rows.
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    with closing(conn):
        conn.executescript(db.DDL)
        db.upsert_sleep(conn, "2026-02-28", 470, 430, 480)
        db.upsert_rhr(conn, "2026-02-28", 54.0)
        db.upsert_hrv(conn, "2026-02-28", 65.0)
        db.insert_workout(conn, "2026-02-28", "2026-02-28T07:00:00", 40.0, 155.0, 175.0, "running")
        db.insert_workout(conn, "2026-02-28", "2026-02-28T17:00:00", 25.0, 115.0, 128.0, "walking")

        pre_cols = {r[1] for r in conn.execute("PRAGMA table_info(workouts)").fetchall()}
        assert not ({"external_id", "trimp", "strain"} & pre_cols)
        pre_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert not (set(NEW_TABLES) & pre_tables)

        # Upgrade twice via db.init_db (must be completely idempotent).
        db.init_db(conn)
        db.init_db(conn)

        post_cols = {r[1] for r in conn.execute("PRAGMA table_info(workouts)").fetchall()}
        assert {"external_id", "trimp", "strain"} <= post_cols
        post_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert set(NEW_TABLES) <= post_tables
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        assert {"idx_workouts_external_id", "idx_hr_samples_date"} <= indexes

        # Pre-existing rows survived intact, including multiple NULL external_id workouts.
        assert db.get_sleep(conn, "2026-02-28") == db.SleepRecord("2026-02-28", 470, 430, 480)
        assert db.get_rhr(conn, "2026-02-28") == 54.0
        assert db.get_hrv(conn, "2026-02-28") == 65.0
        workouts = db.get_workouts(conn, "2026-02-28")
        assert len(workouts) == 2
        assert all(w.external_id is None and w.trimp is None and w.strain is None for w in workouts)


# --- 2. Full fixture sync, API contract, and all 10 data types ---------------------------


def test_full_fixture_sync_api_contract_and_all_ten_data_types(tmp_path: Path, token_path: Path) -> None:
    db_path = tmp_path / "sync.db"
    transport, captured = _build_fixture_transport(extra_hr={"2026-03-06T06:00:00Z": RIDE_HR_0306})
    with httpx.Client(transport=transport) as http:
        result = ghsync.run_google_health_sync(
            db_path,
            start_date=START,
            end_date=END,
            token_path=token_path,
            http_client=http,
            sleep_fn=lambda _: None,
        )

    assert result.status == "ok"
    assert result.warnings == []
    assert len(result.workouts) == 3

    # --- API contract checks on captured requests ---
    assert all("api.fitbit.com" not in str(r.url) for r in captured)
    assert all(r.headers["Authorization"] == "Bearer ya29.valid-access" for r in captured)

    by_type: dict[str, list[httpx.Request]] = {}
    for req in captured:
        tail = urlparse(str(req.url)).path.split("/dataTypes/", 1)[1]
        dt, _ = tail.split("/dataPoints:", 1)
        by_type.setdefault(dt, []).append(req)

    # Sleep MUST filter by sleep.interval.end_time (never start_time), pageSize=25.
    assert len(by_type["sleep"]) == 1
    sleep_q = parse_qs(urlparse(str(by_type["sleep"][0].url)).query)
    assert by_type["sleep"][0].method == "GET"
    assert sleep_q["pageSize"] == [str(SESSION_PAGE_SIZE)]
    assert "sleep.interval.end_time >=" in sleep_q["filter"][0]
    assert "sleep.interval.end_time <" in sleep_q["filter"][0]
    assert "start_time" not in sleep_q["filter"][0]
    # 2026-03-01 00:00 CST -> 06:00Z; 2026-03-09 00:00 CDT (after DST) -> 05:00Z.
    assert '"2026-03-01T06:00:00Z"' in sleep_q["filter"][0]
    assert '"2026-03-09T05:00:00Z"' in sleep_q["filter"][0]

    # Daily vitals: kebab-case URL path, snake_case filter prefix, pageSize=1440.
    for dt in ghsync.DAILY_VITAL_TYPES:
        assert len(by_type[dt]) == 1
        req = by_type[dt][0]
        assert req.method == "GET"
        assert f"/dataTypes/{dt}/dataPoints:reconcile" in str(req.url)
        q = parse_qs(urlparse(str(req.url)).query)
        prefix = dt.replace("-", "_")
        assert q["pageSize"] == [str(DAILY_PAGE_SIZE)]
        # Closed-open civil window: inclusive 03-01..03-08 -> [03-01, 03-09).
        assert q["filter"] == [f'{prefix}.date >= "2026-03-01" AND {prefix}.date < "2026-03-09"']

    # Rollups: POST :dailyRollUp with closed-open CivilTimeInterval [03-01, 03-09) and no pageToken on p1.
    for dt in ("steps", "active-zone-minutes"):
        assert len(by_type[dt]) == 1
        req = by_type[dt][0]
        assert req.method == "POST"
        assert f"/dataTypes/{dt}/dataPoints:dailyRollUp" in str(req.url)
        body = json.loads(req.content)
        assert body == {
            "range": {
                "start": {"date": {"year": 2026, "month": 3, "day": 1}, "time": _MIDNIGHT},
                "end": {"date": {"year": 2026, "month": 3, "day": 9}, "time": _MIDNIGHT},
            },
            "windowSizeDays": 1,
            "pageSize": 14,
        }

    # Exercise: GET :reconcile, pageSize=25, documented civil_start_time with civil dates.
    ex_q = parse_qs(urlparse(str(by_type["exercise"][0].url)).query)
    assert ex_q["pageSize"] == [str(SESSION_PAGE_SIZE)]
    assert ex_q["filter"] == [
        'exercise.interval.civil_start_time >= "2026-03-01" AND exercise.interval.civil_start_time < "2026-03-09"'
    ]

    # Heart-rate: 1-day chunks (8 days) + page 2 via nextPageToken -> 9 total requests, pageSize=10000.
    assert len(by_type["heart-rate"]) == 9
    page2_reqs = [
        r for r in by_type["heart-rate"] if parse_qs(urlparse(str(r.url)).query).get("pageToken") == ["hr-page-2"]
    ]
    assert len(page2_reqs) == 1
    for r in by_type["heart-rate"]:
        q = parse_qs(urlparse(str(r.url)).query)
        assert q["pageSize"] == [str(HEART_RATE_PAGE_SIZE)]
        assert "heart_rate.sample_time.physical_time >=" in q["filter"][0]

    # --- Verify all 10 data types + sync state landed in SQLite ---
    assert _table_counts(db_path) == {
        "daily_sleep": 2,
        "sleep_stages": 2,
        "daily_rhr": 8,
        "daily_hrv": 8,
        "daily_respiratory_rate": 8,
        "daily_spo2": 7,  # intentional gap on 2026-03-05
        "daily_skin_temp": 8,
        "daily_vo2_max": 3,
        "daily_activity": 8,
        "hr_samples": 18,  # 12 on 2026-03-08 + 6 around the 2026-03-06 ride
        "workouts": 3,
        "google_health_sync_state": 12,  # 11 types + "all"
    }

    with closing(db.get_connection(db_path)) as conn:
        # Sleep: main sleep beat afternoon nap on 2026-03-08.
        sleep = db.get_sleep(conn, "2026-03-08")
        assert sleep == db.SleepRecord("2026-03-08", 460, 420, None)
        stages = dict(conn.execute("SELECT * FROM sleep_stages WHERE date = '2026-03-08'").fetchone())
        assert stages["external_id"] == "users/me/dataTypes/sleep/dataPoints/sleep-2026-03-08-main"
        assert (stages["awake_min"], stages["light_min"], stages["deep_min"], stages["rem_min"]) == (40, 225, 90, 105)
        assert (stages["to_fall_asleep_min"], stages["after_wake_up_min"]) == (12, 8)

        # Daily vitals (including HRV deep-sleep RMSSD fallback on 2026-03-06 & SpO2 gap on 2026-03-05).
        assert db.get_rhr(conn, "2026-03-08") == 55.0
        assert db.get_hrv(conn, "2026-03-06") == 57.0
        assert db.get_hrv(conn, "2026-03-08") == 69.0
        rr = conn.execute("SELECT breaths_per_min FROM daily_respiratory_rate WHERE date = '2026-03-08'").fetchone()
        assert rr[0] == pytest.approx(14.6)
        assert conn.execute("SELECT 1 FROM daily_spo2 WHERE date = '2026-03-05'").fetchone() is None
        spo2 = dict(conn.execute("SELECT * FROM daily_spo2 WHERE date = '2026-03-08'").fetchone())
        assert (spo2["avg_pct"], spo2["lower_bound_pct"], spo2["upper_bound_pct"], spo2["stddev_pct"]) == (
            97.2,
            95.0,
            99.0,
            0.9,
        )
        temp = dict(conn.execute("SELECT * FROM daily_skin_temp WHERE date = '2026-03-08'").fetchone())
        assert (temp["nightly_c"], temp["baseline_c"], temp["delta_c"], temp["relative_stddev_30d"]) == (
            34.12,
            33.95,
            0.17,
            0.23,
        )

        # Daily activity: steps + AZM (including omitted zero zones defaulting to 0).
        # AZM fields are already credit-weighted by Google (1/min fat burn, 2/min cardio & peak;
        # see parse_azm_rollup), so the total is the plain sum 24 + 18 + 6 = 48 -- NOT
        # 24 + 2*18 + 2*6 = 72, which would double-count the high-intensity zones.
        act_01 = dict(conn.execute("SELECT * FROM daily_activity WHERE date = '2026-03-01'").fetchone())
        assert act_01 == {
            "date": "2026-03-01",
            "steps": 9037,
            "azm_total": 48,
            "azm_fat_burn": 24,
            "azm_cardio": 18,
            "azm_peak": 6,
        }
        act_02 = dict(conn.execute("SELECT * FROM daily_activity WHERE date = '2026-03-02'").fetchone())
        assert (act_02["steps"], act_02["azm_total"], act_02["azm_fat_burn"], act_02["azm_cardio"], act_02["azm_peak"]) == (
            7412,
            31,
            19,
            12,
            0,
        )
        act_04 = dict(conn.execute("SELECT * FROM daily_activity WHERE date = '2026-03-04'").fetchone())
        assert (act_04["azm_total"], act_04["azm_fat_burn"], act_04["azm_cardio"], act_04["azm_peak"]) == (
            14,
            14,
            0,
            0,
        )

        # HR samples: the 12 fixture samples are attributed to 2026-03-08 America/Chicago (even
        # UTC 2026-03-09T00:05..04:30Z); the 6 ride samples to 2026-03-06.
        hr_by_date = dict(conn.execute("SELECT date, COUNT(*) FROM hr_samples GROUP BY date").fetchall())
        assert hr_by_date == {"2026-03-06": 6, "2026-03-08": 12}

        # Workouts & exact per-activity Banister TRIMP / Strain (hand-checked literals).
        w_06 = db.get_workouts(conn, "2026-03-06")
        assert len(w_06) == 1
        assert w_06[0].external_id == "users/me/dataTypes/exercise/dataPoints/ex-2026-03-06-ride"
        assert w_06[0].sport == "cycling"
        # avg = Google's summary 145; max = highest in-ride sample 162 (22:25Z); the 170/175
        # samples just outside 22:00..22:40Z are excluded.
        assert (w_06[0].duration_min, w_06[0].avg_hr_bpm, w_06[0].max_hr_bpm) == (40.0, 145.0, 162.0)
        # rhr 59, max 190: ratio = 86/131 = 0.656489; TRIMP = 40 * 0.656489 * 0.64 * e^(1.92*0.656489)
        # = 59.28; strain = 6 * ln(1 + 59.28/15) = 9.598 -> 9.6.
        assert (w_06[0].trimp, w_06[0].strain) == (59.28, 9.6)

        w_08 = db.get_workouts(conn, "2026-03-08")
        assert len(w_08) == 2
        run, walk = w_08[0], w_08[1]
        assert run.external_id == "users/me/dataTypes/exercise/dataPoints/ex-2026-03-08-run"
        assert run.start_time == "2026-03-08T08:00:00"
        assert (run.sport, run.duration_min, run.avg_hr_bpm, run.max_hr_bpm) == ("running", 45.0, 163.0, 178.0)
        assert (run.trimp, run.strain) == (107.04, 12.6)

        assert walk.external_id == "users/me/dataTypes/exercise/dataPoints/ex-2026-03-08-walk"
        assert walk.start_time == "2026-03-08T19:00:00"  # UTC 2026-03-09T00:00:00Z in CDT
        assert (walk.sport, walk.duration_min, walk.avg_hr_bpm, walk.max_hr_bpm) == ("walking", 30.0, 109.0, 114.0)
        assert (walk.trimp, walk.strain) == (16.55, 4.5)

        state_all = ghdb.get_sync_state(conn, "all")
        assert state_all is not None
        assert state_all["last_status"] == "ok"
        assert state_all["last_synced_date"] == "2026-03-08"


# --- 3. Idempotency & in-place updates ---------------------------------------------------


def test_resync_is_idempotent_and_updates_modified_values_in_place(tmp_path: Path, token_path: Path) -> None:
    db_path = tmp_path / "idem.db"
    fixtures = _load_fixtures()
    transport, _ = _build_fixture_transport(fixtures)
    with httpx.Client(transport=transport) as http:
        ghsync.run_google_health_sync(db_path, start_date=START, end_date=END, token_path=token_path, http_client=http)
        counts_first = _table_counts(db_path)
        ghsync.run_google_health_sync(db_path, start_date=START, end_date=END, token_path=token_path, http_client=http)
        counts_second = _table_counts(db_path)

    assert counts_first == counts_second

    # Modify upstream fixture values and re-sync -> row counts stay identical, values update in place.
    modified = copy.deepcopy(fixtures)
    modified["steps"]["rollupDataPoints"][-1]["steps"]["countSum"] = "12345"
    modified["daily-resting-heart-rate"]["dataPoints"][-1]["dailyRestingHeartRate"]["beatsPerMinute"] = "52"
    modified["exercise"]["dataPoints"][1]["exercise"]["activeDuration"] = "3000s"  # 50 min instead of 45
    transport2, _ = _build_fixture_transport(modified)
    with httpx.Client(transport=transport2) as http:
        ghsync.run_google_health_sync(db_path, start_date=START, end_date=END, token_path=token_path, http_client=http)

    assert _table_counts(db_path) == counts_first
    with closing(db.get_connection(db_path)) as conn:
        assert conn.execute("SELECT steps FROM daily_activity WHERE date = '2026-03-08'").fetchone()[0] == 12345
        assert db.get_rhr(conn, "2026-03-08") == 52.0
        run = [w for w in db.get_workouts(conn, "2026-03-08") if w.sport == "running"][0]
        expected = scoring.score_strain([scoring.WorkoutLoadInput(50.0, 163.0)], rhr_bpm=52.0, max_hr_bpm=190.0)
        assert run.duration_min == 50.0
        assert (run.trimp, run.strain) == (expected.total_trimp, expected.value)


# --- 4. Edge cases -----------------------------------------------------------------------


def test_sleep_selection_main_beats_nap_in_any_order_and_tiebreaks() -> None:
    fx = _load_fixtures()["sleep"]["dataPoints"]
    # Reversed order (nap before main) still chooses main sleep.
    selected = ghsync.select_primary_sleep(list(reversed(fx)))
    assert selected["2026-03-08"].external_id.endswith("sleep-2026-03-08-main")
    assert selected["2026-03-08"].time_asleep_min == 420

    # When neither session has mainSleep=true, longest minutesAsleep wins.
    two_naps = [
        {
            "dataPointName": "nap-short",
            "sleep": {
                "interval": {"startTime": "2026-03-08T19:00:00Z", "endTime": "2026-03-08T19:30:00Z"},
                "metadata": {"mainSleep": False},
                "summary": {"minutesInSleepPeriod": "30", "minutesAsleep": "25"},
            },
        },
        {
            "dataPointName": "nap-long",
            "sleep": {
                "interval": {"startTime": "2026-03-08T15:00:00Z", "endTime": "2026-03-08T16:15:00Z"},
                "metadata": {"mainSleep": False},
                "summary": {"minutesInSleepPeriod": "75", "minutesAsleep": "65"},
            },
        },
    ]
    assert ghsync.select_primary_sleep(two_naps)["2026-03-08"].external_id == "nap-long"


def test_workout_crossing_midnight_extends_hr_fetch_and_subsecond_hr_bounds(
    tmp_path: Path, token_path: Path
) -> None:
    # Workout starts 2026-03-08 23:40 CDT (2026-03-09T04:40:00Z) and ends 2026-03-09 00:10 CDT (05:10:00Z).
    midnight_ex = {
        "dataPoints": [
            {
                "dataPointName": "users/me/dataTypes/exercise/dataPoints/ex-midnight",
                "exercise": {
                    "interval": {
                        "startTime": "2026-03-09T04:40:00Z",
                        "endTime": "2026-03-09T05:10:00Z",
                    },
                    "exerciseType": "OTHER",
                    "displayName": "Rowing",
                },
            }
        ]
    }
    hr_after_midnight = {
        "dataPoints": [
            {
                "heartRate": {
                    "sampleTime": {"physicalTime": "2026-03-09T04:40:00.500Z"},
                    "beatsPerMinute": "140",
                }
            },
            {
                "heartRate": {
                    "sampleTime": {"physicalTime": "2026-03-09T05:05:00Z"},
                    "beatsPerMinute": "150",
                }
            },
            {
                # 0.5s AFTER workout end -> must be excluded despite '.' < 'Z' in ASCII!
                "heartRate": {
                    "sampleTime": {"physicalTime": "2026-03-09T05:10:00.500Z"},
                    "beatsPerMinute": "200",
                }
            },
        ]
    }

    def hr_override(req: httpx.Request) -> httpx.Response:
        filt = parse_qs(urlparse(str(req.url)).query)["filter"][0]
        if "2026-03-09T05:00:00Z" in filt and "2026-03-09T05:10:01Z" in filt:
            return httpx.Response(200, json=hr_after_midnight)
        return httpx.Response(200, json={"dataPoints": []})

    transport, captured = _build_fixture_transport(
        overrides={
            "exercise": httpx.Response(200, json=midnight_ex),
            "heart-rate": hr_override,
        }
    )
    db_path = tmp_path / "midnight.db"
    with httpx.Client(transport=transport) as http:
        ghsync.run_google_health_sync(
            db_path,
            start_date=END,
            end_date=END,
            data_types=("exercise", "heart-rate"),
            token_path=token_path,
            http_client=http,
        )

    hr_reqs = [r for r in captured if "/dataTypes/heart-rate/" in str(r.url)]
    assert len(hr_reqs) == 2  # day chunk + post-midnight extension chunk
    with closing(db.get_connection(db_path)) as conn:
        workouts = db.get_workouts(conn, "2026-03-08")
        assert len(workouts) == 1
        assert workouts[0].sport == "rowing"
        assert workouts[0].avg_hr_bpm == 145.0  # mean(140, 150); 200 at 05:10:00.500Z excluded
        assert workouts[0].max_hr_bpm == 150.0


def test_rollup_chunks_windows_longer_than_14_days(tmp_path: Path, token_path: Path) -> None:
    transport, captured = _build_fixture_transport(
        overrides={"steps": httpx.Response(200, json={"rollupDataPoints": []})}
    )
    with httpx.Client(transport=transport) as http:
        ghsync.run_google_health_sync(
            tmp_path / "chunk.db",
            start_date=date(2026, 2, 15),
            end_date=date(2026, 3, 6),  # 20 inclusive days -> 14d + 6d
            data_types=("steps",),
            token_path=token_path,
            http_client=http,
        )

    assert len(captured) == 2
    b1, b2 = json.loads(captured[0].content), json.loads(captured[1].content)
    assert b1["range"] == {
        "start": {"date": {"year": 2026, "month": 2, "day": 15}, "time": _MIDNIGHT},
        "end": {"date": {"year": 2026, "month": 3, "day": 1}, "time": _MIDNIGHT},
    }
    assert b2["range"] == {
        "start": {"date": {"year": 2026, "month": 3, "day": 1}, "time": _MIDNIGHT},
        "end": {"date": {"year": 2026, "month": 3, "day": 7}, "time": _MIDNIGHT},
    }


def test_default_initial_14d_window_and_catchup_overlap(tmp_path: Path, token_path: Path) -> None:
    db_path = tmp_path / "window.db"
    transport, _ = _build_fixture_transport()
    with httpx.Client(transport=transport) as http:
        first = ghsync.run_google_health_sync(
            db_path,
            end_date=date(2026, 3, 8),
            data_types=("daily-resting-heart-rate",),
            token_path=token_path,
            http_client=http,
        )
        assert (first.start_date, first.end_date) == (date(2026, 2, 23), date(2026, 3, 8))  # 14 inclusive days

        # Second run without start_date starts at last_synced_date - 1d (2026-03-07).
        second = ghsync.run_google_health_sync(
            db_path,
            end_date=date(2026, 3, 10),
            data_types=("daily-resting-heart-rate",),
            token_path=token_path,
            http_client=http,
        )
        assert (second.start_date, second.end_date) == (date(2026, 3, 7), date(2026, 3, 10))


def test_dry_run_leaves_sqlite_unmodified_and_computes_workouts(tmp_path: Path, token_path: Path) -> None:
    # 1) Non-existent DB file is never created on dry run.
    absent_db = tmp_path / "never_created.db"
    transport, _ = _build_fixture_transport()
    with httpx.Client(transport=transport) as http:
        res = ghsync.run_google_health_sync(
            absent_db,
            start_date=START,
            end_date=END,
            dry_run=True,
            token_path=token_path,
            http_client=http,
        )
    assert not absent_db.exists()
    assert res.dry_run is True
    assert len(res.workouts) == 3
    assert all(s.written == 0 for s in res.data_types.values())
    walk = [w for w in res.workouts if w.sport == "walking"][0]
    assert (walk.avg_hr_bpm, walk.max_hr_bpm, walk.strain) == (109.0, 114.0, 4.5)

    # 2) Existing DB has zero rows added or sync state mutated.
    existing_db = tmp_path / "existing.db"
    with closing(db.get_connection(existing_db)):
        pass
    before = _table_counts(existing_db)
    with httpx.Client(transport=transport) as http:
        ghsync.run_google_health_sync(
            existing_db,
            start_date=START,
            end_date=END,
            dry_run=True,
            token_path=token_path,
            http_client=http,
        )
    assert _table_counts(existing_db) == before


def test_401_triggers_single_refresh_and_retry_then_fails_on_second_401(
    tmp_path: Path, token_path: Path
) -> None:
    calls = {"rhr": 0, "token": 0}

    def rhr_override(req: httpx.Request) -> httpx.Response:
        calls["rhr"] += 1
        if calls["rhr"] == 1:
            assert req.headers["Authorization"] == "Bearer ya29.valid-access"
            return httpx.Response(401, json={"error": {"status": "UNAUTHENTICATED"}})
        assert req.headers["Authorization"] == "Bearer ya29.fresh-after-401"
        return httpx.Response(200, json=_load_fixtures()["daily-resting-heart-rate"])

    def token_handler(_req: httpx.Request) -> httpx.Response:
        calls["token"] += 1
        return httpx.Response(200, json={"access_token": "ya29.fresh-after-401", "expires_in": 3600})

    transport, _ = _build_fixture_transport(
        overrides={"daily-resting-heart-rate": rhr_override},
        token_handler=token_handler,
    )
    with httpx.Client(transport=transport) as http:
        res = ghsync.run_google_health_sync(
            tmp_path / "r401.db",
            start_date=START,
            end_date=END,
            data_types=("daily-resting-heart-rate",),
            token_path=token_path,
            http_client=http,
        )
    assert res.status == "ok"
    assert calls == {"rhr": 2, "token": 1}

    # Persistent 401 even after refresh raises GoogleTokenExpiredError.
    always_401, _ = _build_fixture_transport(
        overrides={"daily-resting-heart-rate": httpx.Response(401, json={"error": {"status": "UNAUTHENTICATED"}})},
        token_handler=token_handler,
    )
    with httpx.Client(transport=always_401) as http:
        with pytest.raises(google_auth.GoogleTokenExpiredError):
            ghsync.run_google_health_sync(
                tmp_path / "r401_fail.db",
                start_date=START,
                end_date=END,
                data_types=("daily-resting-heart-rate",),
                token_path=token_path,
                http_client=http,
            )


def test_429_retries_with_injectable_sleep_without_waiting(tmp_path: Path, token_path: Path) -> None:
    attempts = 0
    sleeps: list[float] = []

    def rhr_override(_req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "2"}, json={"error": {"status": "RESOURCE_EXHAUSTED"}})
        if attempts == 2:
            return httpx.Response(503, json={"error": {"status": "UNAVAILABLE"}})
        return httpx.Response(200, json=_load_fixtures()["daily-resting-heart-rate"])

    transport, _ = _build_fixture_transport(overrides={"daily-resting-heart-rate": rhr_override})
    with httpx.Client(transport=transport) as http:
        res = ghsync.run_google_health_sync(
            tmp_path / "retry.db",
            start_date=START,
            end_date=END,
            data_types=("daily-resting-heart-rate",),
            token_path=token_path,
            http_client=http,
            sleep_fn=sleeps.append,
        )
    assert res.status == "ok"
    assert attempts == 3
    assert len(sleeps) == 2
    assert sleeps[0] == 2.0  # honored Retry-After
    assert sleeps[1] >= 2.0  # exponential backoff on 2nd retry


def test_partial_403_syncs_remaining_types_and_all_403_raises_auth_error(
    tmp_path: Path, token_path: Path
) -> None:
    forbidden = httpx.Response(403, json={"error": {"status": "PERMISSION_DENIED"}})
    transport, _ = _build_fixture_transport(overrides={"sleep": forbidden})
    db_path = tmp_path / "partial.db"
    with httpx.Client(transport=transport) as http:
        res = ghsync.run_google_health_sync(
            db_path,
            start_date=START,
            end_date=END,
            token_path=token_path,
            http_client=http,
        )
    assert res.status == "partial"
    assert res.data_types["sleep"].status == "forbidden"
    assert res.data_types["daily-resting-heart-rate"].status == "ok"
    assert any("sleep" in w for w in res.warnings)
    with closing(db.get_connection(db_path)) as conn:
        assert ghdb.get_sync_state(conn, "sleep")["last_status"] == "forbidden"
        assert ghdb.get_sync_state(conn, "all")["last_status"] == "partial"
        assert db.get_rhr(conn, "2026-03-08") == 55.0

    # A later default catch-up (sleep re-granted) must backfill sleep from its own cursor,
    # not from "all".last_synced_date - 1d (2026-03-07), which would skip 03-01..03-06.
    transport_ok, captured_ok = _build_fixture_transport()
    with httpx.Client(transport=transport_ok) as http:
        catchup = ghsync.run_google_health_sync(
            db_path,
            end_date=date(2026, 3, 10),
            data_types=("sleep", "daily-resting-heart-rate"),
            token_path=token_path,
            http_client=http,
        )
    assert catchup.status == "ok"
    # Sleep never succeeded -> 14-day initial lookback (02-25..03-10), covering 03-01..03-08.
    assert catchup.windows == {
        "sleep": (date(2026, 2, 25), date(2026, 3, 10)),
        "daily-resting-heart-rate": (date(2026, 3, 7), date(2026, 3, 10)),
    }
    sleep_reqs = [r for r in captured_ok if "/dataTypes/sleep/" in str(r.url)]
    assert len(sleep_reqs) == 1
    sleep_filter = parse_qs(urlparse(str(sleep_reqs[0].url)).query)["filter"][0]
    assert 'sleep.interval.end_time >= "2026-02-25T06:00:00Z"' in sleep_filter
    with closing(db.get_connection(db_path)) as conn:
        assert db.get_sleep(conn, "2026-03-08") == db.SleepRecord("2026-03-08", 460, 420, None)
        assert db.get_sleep(conn, "2026-03-07") is not None
        assert ghdb.get_sync_state(conn, "sleep")["last_synced_date"] == "2026-03-10"
        assert ghdb.get_sync_state(conn, "sleep")["last_status"] == "ok"

    # If every requested data type returns 403, raise GoogleAuthError.
    all_forbidden, _ = _build_fixture_transport(
        overrides={dt: forbidden for dt in ("sleep", "daily-resting-heart-rate")}
    )
    with httpx.Client(transport=all_forbidden) as http:
        with pytest.raises(google_auth.GoogleAuthError):
            ghsync.run_google_health_sync(
                tmp_path / "all403.db",
                start_date=START,
                end_date=END,
                data_types=("sleep", "daily-resting-heart-rate"),
                token_path=token_path,
                http_client=http,
            )


def test_steps_and_azm_upserts_preserve_each_other(tmp_path: Path) -> None:
    with closing(db.get_connection(tmp_path / "act.db")) as conn:
        ghdb.upsert_daily_steps(conn, "2026-03-08", 11000)
        ghdb.upsert_daily_azm(conn, "2026-03-08", total=50, fat_burn=20, cardio=20, peak=10)
        ghdb.upsert_daily_steps(conn, "2026-03-08", 11850)
        row = dict(conn.execute("SELECT * FROM daily_activity WHERE date = '2026-03-08'").fetchone())
    assert row == {
        "date": "2026-03-08",
        "steps": 11850,
        "azm_total": 50,
        "azm_fat_burn": 20,
        "azm_cardio": 20,
        "azm_peak": 10,
    }


def test_workout_without_any_hr_is_skipped_with_warning(tmp_path: Path, token_path: Path) -> None:
    no_hr_ex = {
        "dataPoints": [
            {
                "dataPointName": "users/me/dataTypes/exercise/dataPoints/no-hr",
                "exercise": {
                    "interval": {"startTime": "2026-03-08T15:00:00Z", "endTime": "2026-03-08T15:30:00Z"},
                    "exerciseType": "YOGA",
                },
            }
        ]
    }
    transport, _ = _build_fixture_transport(
        overrides={
            "exercise": httpx.Response(200, json=no_hr_ex),
            "heart-rate": httpx.Response(200, json={"dataPoints": []}),
        }
    )
    with httpx.Client(transport=transport) as http:
        res = ghsync.run_google_health_sync(
            tmp_path / "nohr.db",
            start_date=END,
            end_date=END,
            data_types=("exercise", "heart-rate"),
            token_path=token_path,
            http_client=http,
        )
    assert res.workouts == []
    assert any("no-hr" in w for w in res.warnings)


# --- 5. CLI (`fitbit-air-sync`) ----------------------------------------------------------


def test_cli_exits_0_against_mocked_http(
    tmp_path: Path, token_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "cli.db"
    transport, _ = _build_fixture_transport()
    with httpx.Client(transport=transport) as http:
        rc = ghsync.main(
            [
                "--db",
                str(db_path),
                "--from",
                "2026-03-01",
                "--to",
                "2026-03-08",
                "--token-path",
                str(token_path),
            ],
            http_client=http,
            sleep_fn=lambda _: None,
        )
    captured = capsys.readouterr()
    assert rc == 0
    assert "status=ok" in captured.out
    assert "workouts imported: 3" in captured.out
    assert captured.err == ""


def test_cli_exits_3_on_missing_tokens_and_invalid_grant(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Missing token file -> exit 3 with /auth/google/start instructions on stderr.
    rc_missing = ghsync.main(
        [
            "--db",
            str(tmp_path / "cli_missing.db"),
            "--from",
            "2026-03-08",
            "--to",
            "2026-03-08",
            "--token-path",
            str(tmp_path / "missing.json"),
        ]
    )
    err_missing = capsys.readouterr().err
    assert rc_missing == 3
    assert "/auth/google/start" in err_missing

    # Expired token returning invalid_grant -> exit 3 with 7-day Testing-mode message on stderr.
    expired_path = _write_valid_tokens(tmp_path / "expired.json", expires_delta=timedelta(days=-8))
    transport, _ = _build_fixture_transport(
        token_handler=lambda _req: httpx.Response(
            400,
            json={"error": "invalid_grant", "error_description": "Token has been expired or revoked."},
        )
    )
    with httpx.Client(transport=transport) as http:
        rc_expired = ghsync.main(
            [
                "--db",
                str(tmp_path / "cli_expired.db"),
                "--from",
                "2026-03-08",
                "--to",
                "2026-03-08",
                "--token-path",
                str(expired_path),
            ],
            http_client=http,
        )
    err_expired = capsys.readouterr().err
    assert rc_expired == 3
    assert "7 days" in err_expired
    assert "/auth/google/start" in err_expired


def test_cli_exits_2_on_bad_date_range_and_1_on_api_error(
    tmp_path: Path, token_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        ghsync.main(["--from", "2026-03-09", "--to", "2026-03-08"])
    assert exc_info.value.code == 2

    transport, _ = _build_fixture_transport(
        overrides={"daily-resting-heart-rate": httpx.Response(500, json={"error": {"message": "boom"}})}
    )
    with httpx.Client(transport=transport) as http:
        rc = ghsync.main(
            [
                "--db",
                str(tmp_path / "cli_500.db"),
                "--from",
                "2026-03-08",
                "--to",
                "2026-03-08",
                "--token-path",
                str(token_path),
            ],
            http_client=http,
            sleep_fn=lambda _: None,
        )
    assert rc == 1
    assert "sync failed" in capsys.readouterr().err


# --- 6. End-to-end GET /today?date=2026-03-08 score change (AC-10) -----------------------


def test_today_endpoint_transitions_from_empty_to_hand_verified_scores(
    tmp_path: Path, token_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "e2e.db"
    monkeypatch.setenv("FITBIT_AIR_DB", str(db_path))
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", "test-token-slice-04")
    api_client = TestClient(app, headers={"Authorization": "Bearer test-token-slice-04"})

    # Before sync: empty DB -> sleep/recovery missing, strain 0.0, top-level schema intact.
    before = api_client.get("/today", params={"date": "2026-03-08"})
    assert before.status_code == 200
    before_body = before.json()
    assert set(before_body.keys()) == {"date", "recovery", "strain", "sleep", "acwr", "freshness"}
    assert before_body["sleep"]["status"] == "missing_data"
    assert before_body["recovery"]["status"] == "missing_data"
    assert before_body["strain"] == {"value": 0.0, "total_trimp": 0.0, "status": "ok", "detail": None}
    assert before_body["acwr"]["status"] == "insufficient_baseline"

    # Run fixture sync (2026-03-01 .. 2026-03-08).
    transport, _ = _build_fixture_transport()
    with httpx.Client(transport=transport) as http:
        sync_res = ghsync.run_google_health_sync(
            db_path,
            start_date=START,
            end_date=END,
            token_path=token_path,
            http_client=http,
            sleep_fn=lambda _: None,
        )
    assert sync_res.status == "ok"

    # Hand-verified expected values via pure scoring.py:
    # Sleep: 420/480 = 0.875, eff = 420/460 -> 70*0.875 + 30*(420/460) = 88.6413 -> 89
    expected_sleep = scoring.score_sleep(460, 420, 480)
    assert expected_sleep.value == 89
    # Strain: 45m @ 163 bpm + 30m @ 109 bpm with rhr=55, max_hr=190 -> 123.60 TRIMP -> 13.3
    expected_strain = scoring.score_strain(
        [scoring.WorkoutLoadInput(45.0, 163.0), scoring.WorkoutLoadInput(30.0, 109.0)],
        rhr_bpm=55.0,
        max_hr_bpm=190.0,
    )
    assert (expected_strain.value, expected_strain.total_trimp) == (13.3, 123.6)
    # Recovery: HRV baseline [60,63,54,66,51,57,69] (mean=60, sd=6 -> z=+1.5 -> sub=80);
    #           RHR baseline [58,56,60,57,61,59,55] (mean=58, sd=2 -> z=+1.5 -> sub=80);
    #           Sleep=89 -> 0.5*80 + 0.25*80 + 0.25*89 = 82.25 -> 82 (green).
    expected_recovery = scoring.score_recovery(
        hrv_today=69.0,
        rhr_today=55.0,
        sleep_score=89,
        hrv_baseline=[60.0, 63.0, 54.0, 66.0, 51.0, 57.0, 69.0],
        rhr_baseline=[58.0, 56.0, 60.0, 57.0, 61.0, 59.0, 55.0],
    )
    assert (expected_recovery.value, expected_recovery.zone) == (82, "green")

    after = api_client.get("/today", params={"date": "2026-03-08"})
    assert after.status_code == 200
    after_body = after.json()
    assert set(after_body.keys()) == {"date", "recovery", "strain", "sleep", "acwr", "freshness"}
    assert after_body["date"] == "2026-03-08"
    assert after_body["sleep"] == {"value": 89, "status": "ok", "detail": None}
    assert after_body["strain"] == {"value": 13.3, "total_trimp": 123.6, "status": "ok", "detail": None}
    assert after_body["recovery"] == {"value": 82, "zone": "green", "status": "ok", "detail": None}
    assert after_body["acwr"]["status"] == "insufficient_baseline"


def test_partial_403_keeps_previous_per_type_cursor_for_backfill(tmp_path: Path, token_path: Path) -> None:
    """A type that once synced keeps its old cursor through a 403 and resumes from it."""
    db_path = tmp_path / "cursor.db"
    types = ("sleep", "daily-resting-heart-rate")
    forbidden = httpx.Response(403, json={"error": {"status": "PERMISSION_DENIED"}})
    ok_transport, _ = _build_fixture_transport()
    denied_transport, _ = _build_fixture_transport(overrides={"sleep": forbidden})
    with httpx.Client(transport=ok_transport) as ok_http, httpx.Client(transport=denied_transport) as denied_http:
        ghsync.run_google_health_sync(
            db_path, end_date=date(2026, 2, 20), data_types=types, token_path=token_path, http_client=ok_http
        )
        partial = ghsync.run_google_health_sync(
            db_path, end_date=date(2026, 3, 8), data_types=types, token_path=token_path, http_client=denied_http
        )
        assert partial.status == "partial"
        with closing(db.get_connection(db_path)) as conn:
            assert ghdb.get_sync_state(conn, "sleep")["last_synced_date"] == "2026-02-20"
            assert ghdb.get_sync_state(conn, "all")["last_synced_date"] == "2026-03-08"
            windows = ghsync.resolve_type_windows(conn, types, None, date(2026, 3, 10))
        assert windows == {
            "sleep": (date(2026, 2, 19), date(2026, 3, 10)),
            "daily-resting-heart-rate": (date(2026, 3, 7), date(2026, 3, 10)),
        }
        resumed = ghsync.run_google_health_sync(
            db_path, end_date=date(2026, 3, 10), data_types=types, token_path=token_path, http_client=ok_http
        )
    assert resumed.windows["sleep"] == (date(2026, 2, 19), date(2026, 3, 10))
    assert (resumed.start_date, resumed.end_date) == (date(2026, 2, 19), date(2026, 3, 10))


def test_exercise_and_heart_rate_windows_share_the_earlier_cursor(tmp_path: Path) -> None:
    """Workouts need HR samples: if heart-rate was 403, exercise re-fetches its window too."""
    with closing(db.get_connection(tmp_path / "coupled.db")) as conn:
        ghdb.update_sync_state(conn, "exercise", last_status="ok", last_synced_date="2026-03-08")
        ghdb.update_sync_state(conn, "heart-rate", last_status="ok", last_synced_date="2026-03-01")
        ghdb.update_sync_state(conn, "heart-rate", last_status="forbidden", last_error="403")
        ghdb.update_sync_state(conn, "steps", last_status="ok", last_synced_date="2026-03-08")
        windows = ghsync.resolve_type_windows(
            conn, ("steps", "exercise", "heart-rate"), None, date(2026, 3, 10)
        )
        explicit = ghsync.resolve_type_windows(conn, ("steps", "sleep"), date(2026, 3, 1), date(2026, 3, 2))
    assert windows == {
        "steps": (date(2026, 3, 7), date(2026, 3, 10)),
        "exercise": (date(2026, 2, 28), date(2026, 3, 10)),
        "heart-rate": (date(2026, 2, 28), date(2026, 3, 10)),
    }
    assert explicit == {t: (date(2026, 3, 1), date(2026, 3, 2)) for t in ("steps", "sleep")}


def test_parse_azm_rollup_sums_already_weighted_zone_credits() -> None:
    """Google's zone sums are already 1x (fat burn) / 2x (cardio, peak) credits: no re-doubling."""
    points = [
        {
            "civilStartTime": {"date": {"year": 2026, "month": 3, "day": 1}, "time": _MIDNIGHT},
            "activeZoneMinutes": {
                "sumInFatBurnHeartZone": "24",
                "sumInCardioHeartZone": "18",
                "sumInPeakHeartZone": "6",
            },
        }
    ]
    assert ghsync.parse_azm_rollup(points) == {"2026-03-01": (48, 24, 18, 6)}
    assert ghsync.parse_azm_rollup(points)["2026-03-01"][0] != 24 + 2 * 18 + 2 * 6


def test_cli_exits_3_with_env_file_hint_when_oauth_client_env_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_SECRET", raising=False)
    empty_env = tmp_path / "env"
    empty_env.write_text("", encoding="utf-8")
    expired = _write_valid_tokens(tmp_path / "expired.json", expires_delta=timedelta(minutes=-5))
    transport = httpx.MockTransport(lambda req: pytest.fail(f"no HTTP expected, got {req.url}"))
    with httpx.Client(transport=transport) as http:
        rc = ghsync.main(
            [
                "--db",
                str(tmp_path / "cli_unconfigured.db"),
                "--from",
                "2026-03-08",
                "--to",
                "2026-03-08",
                "--token-path",
                str(expired),
                "--env-file",
                str(empty_env),
            ],
            http_client=http,
        )
    err = capsys.readouterr().err
    assert rc == 3
    assert "GOOGLE_OAUTH_CLIENT_ID" in err and "GOOGLE_OAUTH_CLIENT_SECRET" in err
    assert "~/.config/fitbit-air/env" in err
    assert "restart" in err
    assert "Open /auth/google/start to re-authorize" not in err
    assert "Google authorization required" not in err


# --- Filter grammar (https://developers.google.com/health/filters) -----------------------


def test_filter_helpers_emit_documented_closed_open_grammar() -> None:
    from fitbit_air.google_health_client import (
        daily_date_filter,
        exercise_filter,
        heart_rate_filter,
        sleep_filter,
    )

    s, e = date(2026, 3, 1), date(2026, 3, 8)
    assert daily_date_filter("daily-resting-heart-rate", s, e) == (
        'daily_resting_heart_rate.date >= "2026-03-01" AND daily_resting_heart_rate.date < "2026-03-09"'
    )
    # Month/year rollover on the exclusive upper bound.
    assert daily_date_filter("daily-heart-rate-variability", date(2026, 12, 1), date(2026, 12, 31)).endswith(
        'daily_heart_rate_variability.date < "2027-01-01"'
    )
    assert exercise_filter(s, e) == (
        'exercise.interval.civil_start_time >= "2026-03-01" AND exercise.interval.civil_start_time < "2026-03-09"'
    )
    lo = datetime(2026, 3, 1, 6, tzinfo=UTC)
    hi = datetime(2026, 3, 9, 5, tzinfo=UTC)
    assert sleep_filter(lo, hi) == (
        'sleep.interval.end_time >= "2026-03-01T06:00:00Z" AND sleep.interval.end_time < "2026-03-09T05:00:00Z"'
    )

    for dt in ghsync.DAILY_VITAL_TYPES:
        f = daily_date_filter(dt, s, e)
        assert "<=" not in f and "-" not in f.split(" ", 1)[0]
        assert filter_grammar_error(dt, f) is None
    assert filter_grammar_error("exercise", exercise_filter(s, e)) is None
    assert filter_grammar_error("sleep", sleep_filter(lo, hi)) is None
    assert filter_grammar_error("heart-rate", heart_rate_filter(lo, hi)) is None


@pytest.mark.parametrize(
    ("data_type", "filt", "reason"),
    [
        # Illegal comparators.
        (
            "daily-resting-heart-rate",
            'daily_resting_heart_rate.date >= "2026-03-01" AND daily_resting_heart_rate.date <= "2026-03-08"',
            "INVALID_DATA_POINT_FILTER_RESTRICTION_COMPARATOR",
        ),
        (
            "daily-resting-heart-rate",
            'daily_resting_heart_rate.date > "2026-03-01" AND daily_resting_heart_rate.date < "2026-03-08"',
            "INVALID_DATA_POINT_FILTER_RESTRICTION_COMPARATOR",
        ),
        (
            "daily-resting-heart-rate",
            'daily_resting_heart_rate.date = "2026-03-01"',
            "INVALID_DATA_POINT_FILTER_RESTRICTION_COMPARATOR",
        ),
        # Hyphenated (kebab-case) filter id.
        (
            "daily-resting-heart-rate",
            'daily-resting-heart-rate.date >= "2026-03-01" AND daily-resting-heart-rate.date < "2026-03-09"',
            "INVALID_DATA_POINT_FILTER",
        ),
        # Undocumented fields.
        (
            "exercise",
            'exercise.interval.start_time >= "2026-03-01T06:00:00Z" AND exercise.interval.start_time < "2026-03-09T05:00:00Z"',
            "INVALID_DATA_POINT_FILTER",
        ),
        (
            "sleep",
            'sleep.interval.start_time >= "2026-03-01T06:00:00Z" AND sleep.interval.start_time < "2026-03-09T05:00:00Z"',
            "INVALID_DATA_POINT_FILTER",
        ),
        # Wrong literal kind: date-only physical bound; Z on a civil bound.
        (
            "heart-rate",
            'heart_rate.sample_time.physical_time >= "2026-03-01" AND heart_rate.sample_time.physical_time < "2026-03-02"',
            "INVALID_DATA_POINT_FILTER",
        ),
        (
            "exercise",
            'exercise.interval.civil_start_time >= "2026-03-01T06:00:00Z" AND exercise.interval.civil_start_time < "2026-03-09"',
            "INVALID_DATA_POINT_FILTER",
        ),
        # Missing upper bound / OR / mixed fields.
        ("daily-respiratory-rate", 'daily_respiratory_rate.date >= "2026-03-01"', "INVALID_DATA_POINT_FILTER"),
        (
            "daily-respiratory-rate",
            'daily_respiratory_rate.date >= "2026-03-01" OR daily_respiratory_rate.date < "2026-03-09"',
            "INVALID_DATA_POINT_FILTER",
        ),
        (
            "sleep",
            'sleep.interval.end_time >= "2026-03-01T06:00:00Z" AND sleep.interval.civil_end_time < "2026-03-09"',
            "INVALID_DATA_POINT_FILTER",
        ),
        # Daily `.date` fields take date-only literals.
        (
            "daily-resting-heart-rate",
            'daily_resting_heart_rate.date >= "2026-03-01T00:00:00" AND daily_resting_heart_rate.date < "2026-03-09"',
            "INVALID_DATA_POINT_FILTER",
        ),
        # Empty / inverted ranges (lower must be < upper).
        (
            "daily-resting-heart-rate",
            'daily_resting_heart_rate.date >= "2026-03-09" AND daily_resting_heart_rate.date < "2026-03-09"',
            "INVALID_DATA_POINT_FILTER",
        ),
        (
            "heart-rate",
            'heart_rate.sample_time.physical_time >= "2026-03-02T06:00:00Z" AND heart_rate.sample_time.physical_time < "2026-03-02T00:00:00-06:00"',
            "INVALID_DATA_POINT_FILTER",
        ),
    ],
)
def test_strict_mock_filter_validator_rejects_illegal_filters(data_type: str, filt: str, reason: str) -> None:
    err = filter_grammar_error(data_type, filt)
    assert err is not None and err.startswith(reason)


@pytest.mark.parametrize(
    ("data_type", "filt"),
    [
        ("daily-heart-rate-variability", 'daily_heart_rate_variability.date >= "2026-03-01" AND daily_heart_rate_variability.date < "2026-03-08"'),
        ("exercise", 'exercise.interval.civil_start_time >= "2026-03-01" AND exercise.interval.civil_start_time < "2026-03-08"'),
        ("sleep", 'sleep.interval.civil_end_time >= "2026-03-04T05:00:00" AND sleep.interval.civil_end_time < "2026-03-04T12:00:00"'),
        ("heart-rate", 'heart_rate.sample_time.physical_time >= "2026-03-01T00:00:00-08:00" AND heart_rate.sample_time.physical_time < "2026-03-02T00:00:00Z"'),
        ("heart-rate", 'heart_rate.sample_time.civil_time >= "2026-03-01T08:00:00" AND heart_rate.sample_time.civil_time < "2026-03-01T09:00:00"'),
    ],
)
def test_strict_mock_filter_validator_accepts_documented_filters(data_type: str, filt: str) -> None:
    assert filter_grammar_error(data_type, filt) is None


def test_strict_mock_returns_400_for_inclusive_daily_upper_bound(token_path: Path) -> None:
    from fitbit_air.google_health_client import GoogleHealthApiError, GoogleHealthClient

    transport, captured = _build_fixture_transport()
    bad = 'daily_resting_heart_rate.date >= "2026-03-01" AND daily_resting_heart_rate.date <= "2026-03-08"'
    with httpx.Client(transport=transport) as http:
        client = GoogleHealthClient(http, token_path=token_path, sleep_fn=lambda _s: None)
        with pytest.raises(GoogleHealthApiError) as exc:
            client.reconcile("daily-resting-heart-rate", filter=bad, page_size=DAILY_PAGE_SIZE)
    assert exc.value.status_code == 400
    assert "INVALID_DATA_POINT_FILTER_RESTRICTION_COMPARATOR" in str(exc.value)
    # Fixture was never served: exactly one reconcile call, rejected.
    assert sum("/dataPoints:reconcile" in str(r.url) for r in captured) == 1


def test_strict_mock_returns_400_for_undocumented_exercise_start_time(token_path: Path) -> None:
    from fitbit_air.google_health_client import GoogleHealthApiError, GoogleHealthClient

    transport, captured = _build_fixture_transport()
    bad = 'exercise.interval.start_time >= "2026-03-01T06:00:00Z" AND exercise.interval.start_time < "2026-03-09T05:00:00Z"'
    with httpx.Client(transport=transport) as http:
        client = GoogleHealthClient(http, token_path=token_path, sleep_fn=lambda _s: None)
        with pytest.raises(GoogleHealthApiError) as exc:
            client.reconcile("exercise", filter=bad, page_size=SESSION_PAGE_SIZE)
    assert exc.value.status_code == 400
    assert "unsupported field 'exercise.interval.start_time'" in str(exc.value)
    assert len(captured) == 1


# --- :dailyRollUp CivilDateTime contract ---------------------------------------------------


def test_civil_date_time_helper_emits_official_shape() -> None:
    from fitbit_air.google_health_client import civil_date_time

    assert civil_date_time(date(2026, 12, 31)) == {
        "date": {"year": 2026, "month": 12, "day": 31},
        "time": {"hours": 0, "minutes": 0, "seconds": 0, "nanos": 0},
    }


@pytest.mark.parametrize(
    "rng",
    [
        # Flat google.type.Date is not a CivilDateTime.
        {"start": {"year": 2026, "month": 3, "day": 1}, "end": {"year": 2026, "month": 3, "day": 9}},
        {"start": {"date": {"year": 2026, "month": 3, "day": 1}}, "end": {"year": 2026, "month": 3, "day": 9}},
        # ISO strings / missing bounds / empty range.
        {"start": "2026-03-01", "end": "2026-03-09"},
        {"start": {"date": {"year": 2026, "month": 3, "day": 1}}},
        {"start": {"date": {"year": 2026, "month": 3, "day": 9}}, "end": {"date": {"year": 2026, "month": 3, "day": 9}}},
    ],
)
def test_strict_mock_rollup_validator_rejects_non_civil_date_time_ranges(rng: dict[str, Any]) -> None:
    assert rollup_body_error({"range": rng, "windowSizeDays": 1}) is not None


def test_strict_mock_rollup_validator_accepts_official_shape() -> None:
    body = {
        "range": {
            # `time` is optional and defaults to midnight.
            "start": {"date": {"year": 2026, "month": 3, "day": 1}},
            "end": {"date": {"year": 2026, "month": 3, "day": 9}, "time": _MIDNIGHT},
        },
        "windowSizeDays": 1,
    }
    assert rollup_body_error(body) is None


def test_strict_mock_returns_400_for_flat_date_rollup_range(token_path: Path) -> None:
    from fitbit_air.google_health_client import GoogleHealthApiError, GoogleHealthClient

    transport, captured = _build_fixture_transport(
        overrides={"steps": lambda _req: pytest.fail("fixture must not be served for a flat Date range")}
    )
    flat = {
        "range": {"start": {"year": 2026, "month": 3, "day": 1}, "end": {"year": 2026, "month": 3, "day": 9}},
        "windowSizeDays": 1,
        "pageSize": 14,
    }
    with httpx.Client(transport=transport) as http:
        client = GoogleHealthClient(http, token_path=token_path, sleep_fn=lambda _s: None)
        with pytest.raises(GoogleHealthApiError) as exc:
            client._request("POST", client._url("steps", "dailyRollUp"), "steps", json_body=flat)
    assert exc.value.status_code == 400
    assert "CivilDateTime" in str(exc.value)
    assert len(captured) == 1


def test_rollup_parsers_read_official_civil_date_time() -> None:
    nested = {"date": {"year": 2026, "month": 3, "day": 2}, "time": _MIDNIGHT}
    assert ghsync.parse_steps_rollup([{"civilStartTime": nested, "steps": {"countSum": "7412"}}]) == {
        "2026-03-02": 7412
    }
    # `time` omitted -> still the same civil date; flat Date accepted as a lenient fallback.
    assert ghsync.parse_steps_rollup(
        [{"civilStartTime": {"date": {"year": 2026, "month": 3, "day": 3}}, "steps": {"countSum": "1"}}]
    ) == {"2026-03-03": 1}
    assert ghsync.parse_steps_rollup(
        [{"civilStartTime": {"year": 2026, "month": 3, "day": 4}, "steps": {"countSum": "2"}}]
    ) == {"2026-03-04": 2}

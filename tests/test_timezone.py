"""America/Chicago "today" tests with frozen UTC clocks (Slice 3 AC-3)."""

from __future__ import annotations

import time as time_mod
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from fitbit_air import api
from fitbit_air.timeutil import (
    APP_TIMEZONE_NAME,
    format_utc_iso,
    now_chicago,
    parse_utc_iso,
    today_chicago,
)

TOKEN = "tz-token"

CASES = [
    # (frozen UTC instant, expected Chicago date, naive UTC date)
    (datetime(2026, 3, 2, 5, 30, tzinfo=UTC), date(2026, 3, 1), date(2026, 3, 2)),  # CST: 23:30 Mar 1
    (datetime(2026, 3, 2, 6, 30, tzinfo=UTC), date(2026, 3, 2), date(2026, 3, 2)),  # CST: 00:30 Mar 2
    (datetime(2026, 7, 2, 4, 30, tzinfo=UTC), date(2026, 7, 1), date(2026, 7, 2)),  # CDT: 23:30 Jul 1
    (datetime(2026, 7, 2, 5, 30, tzinfo=UTC), date(2026, 7, 2), date(2026, 7, 2)),  # CDT: 00:30 Jul 2
]


@pytest.fixture(params=["UTC", "America/New_York", "Asia/Tokyo"])
def host_tz(request, monkeypatch):
    """Run under several host TZs to prove the result never depends on the machine TZ."""
    if not hasattr(time_mod, "tzset"):
        pytest.skip("time.tzset unavailable")
    monkeypatch.setenv("TZ", request.param)
    time_mod.tzset()
    yield request.param
    monkeypatch.undo()
    time_mod.tzset()


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setenv("FITBIT_AIR_DB", str(tmp_path / "tz.db"))
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", TOKEN)
    return TestClient(app=api.app, headers={"Authorization": f"Bearer {TOKEN}"})


def test_app_timezone_constant() -> None:
    assert APP_TIMEZONE_NAME == "America/Chicago"


@pytest.mark.parametrize(("instant", "chicago", "utc_day"), CASES)
def test_today_chicago_helper(instant, chicago, utc_day, host_tz) -> None:
    assert today_chicago(lambda: instant) == chicago
    assert instant.date() == utc_day
    assert now_chicago(lambda: instant).utcoffset() is not None


def test_new_york_differs_from_chicago_near_midnight() -> None:
    from zoneinfo import ZoneInfo

    instant = CASES[0][0]
    assert instant.astimezone(ZoneInfo("America/New_York")).date() == date(2026, 3, 2)
    assert today_chicago(lambda: instant) == date(2026, 3, 1)


@pytest.mark.parametrize(("instant", "chicago", "utc_day"), CASES)
def test_get_today_without_date_uses_chicago(client, monkeypatch, host_tz, instant, chicago, utc_day) -> None:
    monkeypatch.setattr(api, "_now_utc", lambda: instant)
    resp = client.get("/today")
    assert resp.status_code == 200
    assert resp.json()["date"] == chicago.isoformat()


def test_explicit_date_param_wins(client, monkeypatch) -> None:
    monkeypatch.setattr(api, "_now_utc", lambda: CASES[0][0])
    assert client.get("/today?date=2025-12-25").json()["date"] == "2025-12-25"


def test_today_is_monkeypatchable(client, monkeypatch) -> None:
    monkeypatch.setattr(api, "_today", lambda: date(2026, 1, 15))
    assert client.get("/today").json()["date"] == "2026-01-15"


def test_utc_iso_roundtrip() -> None:
    dt = datetime(2026, 3, 1, 13, 0, 0, 987654, tzinfo=UTC)
    assert format_utc_iso(dt) == "2026-03-01T13:00:00Z"
    assert parse_utc_iso("2026-03-01T13:00:00Z") == datetime(2026, 3, 1, 13, tzinfo=UTC)
    assert parse_utc_iso("2026-03-01T07:00:00-06:00") == datetime(2026, 3, 1, 13, tzinfo=UTC)
    with pytest.raises(ValueError):
        format_utc_iso(datetime(2026, 3, 1, 13))  # naive

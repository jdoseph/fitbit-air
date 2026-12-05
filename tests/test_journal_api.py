"""Slice 7 ``/journal*`` HTTP contract tests (AC-4, AC-5)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fitbit_air import api, db, journal_db
from fitbit_air.api import app
from fitbit_air.seed import seed_database

TOKEN = "test-token-slice-07"
ROUTES = [
    ("GET", "/journal/tags", None),
    ("GET", "/journal", None),
    ("PUT", "/journal", {"entries": []}),
    ("GET", "/journal/impact", None),
]
SLUGS = [
    "alcohol",
    "late_caffeine",
    "late_meal",
    "screens_before_bed",
    "magnesium",
    "melatonin",
    "reading_before_bed",
    "stretching_mobility",
    "high_stress_day",
    "travel",
]
FROZEN = datetime(2026, 3, 1, 15, 30, 0, tzinfo=UTC)  # 09:30 CST on 2026-03-01


@pytest.fixture
def db_path(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "journal.db"
    monkeypatch.setenv("FITBIT_AIR_DB", str(path))
    return path


@pytest.fixture
def client(monkeypatch, db_path) -> TestClient:
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", TOKEN)
    monkeypatch.delenv("FITBIT_AIR_STALE_HOURS", raising=False)
    monkeypatch.setattr(api, "_now_utc", lambda: FROZEN)
    return TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"})


def _rows(path: Path) -> list[tuple]:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(
            "SELECT date, tag_id, value, logged_at FROM journal_entries ORDER BY date, tag_id"
        ).fetchall()


def _entry(body: dict, slug: str) -> dict:
    return next(e for e in body["entries"] if e["tag_slug"] == slug)


# --- Auth ------------------------------------------------------------------------------


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Token " + TOKEN},
        {"Authorization": "Bearer"},
        {"Authorization": TOKEN},
        {"Authorization": "Bearer wrong-token"},
    ],
    ids=["missing", "wrong-scheme", "empty-bearer", "no-scheme", "wrong-token"],
)
def test_journal_routes_require_token(monkeypatch, db_path, method, path, body, headers) -> None:
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", TOKEN)
    resp = TestClient(app).request(method, path, json=body, headers=headers)
    assert resp.status_code == 401
    assert resp.headers["WWW-Authenticate"] == "Bearer"
    assert not db_path.exists() or _rows(db_path) == []


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
@pytest.mark.parametrize("token_env", [None, "", "   "], ids=["unset", "empty", "blank"])
def test_journal_routes_fail_closed_without_server_token(
    monkeypatch, db_path, method, path, body, token_env
) -> None:
    if token_env is None:
        monkeypatch.delenv("FITBIT_AIR_API_TOKEN", raising=False)
    else:
        monkeypatch.setenv("FITBIT_AIR_API_TOKEN", token_env)
    for auth in (None, "Bearer ", f"Bearer {TOKEN}"):
        headers = {} if auth is None else {"Authorization": auth}
        resp = TestClient(app).request(method, path, json=body, headers=headers)
        assert resp.status_code == 401
        assert resp.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
def test_journal_routes_ok_with_token(client, method, path, body) -> None:
    assert client.request(method, path, json=body).status_code == 200


def test_health_stays_public(monkeypatch) -> None:
    monkeypatch.delenv("FITBIT_AIR_API_TOKEN", raising=False)
    c = TestClient(app)
    assert c.get("/health").status_code == 200
    assert c.head("/health").status_code == 200


# --- GET /journal/tags -----------------------------------------------------------------


def test_tags_on_fresh_unseeded_db(client, db_path) -> None:
    resp = client.get("/journal/tags")
    assert resp.status_code == 200
    tags = resp.json()["tags"]
    assert [t["slug"] for t in tags] == SLUGS
    assert [t["id"] for t in tags] == list(range(1, 11))
    assert [t["sort_order"] for t in tags] == list(range(10, 110, 10))
    assert all(t["active"] is True for t in tags)
    assert tags[0] == {
        "id": 1,
        "slug": "alcohol",
        "display_name": "Alcohol",
        "sort_order": 10,
        "active": True,
    }
    assert tags[7]["display_name"] == "Stretching / Mobility"


def test_tags_hide_inactive(client, db_path) -> None:
    client.get("/journal/tags")
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("UPDATE journal_tags SET active = 0 WHERE slug = 'travel'")
        conn.commit()
    slugs = [t["slug"] for t in client.get("/journal/tags").json()["tags"]]
    assert slugs == SLUGS[:-1]
    assert [e["tag_slug"] for e in client.get("/journal").json()["entries"]] == SLUGS[:-1]


# --- GET /journal -----------------------------------------------------------------------


def test_get_journal_defaults_to_chicago_today_all_unlogged(client) -> None:
    body = client.get("/journal").json()
    assert body["date"] == "2026-03-01"
    assert [e["tag_slug"] for e in body["entries"]] == SLUGS
    assert all(e["value"] is None and e["logged_at"] is None for e in body["entries"])
    assert body["entries"][0] == {
        "tag_id": 1,
        "tag_slug": "alcohol",
        "display_name": "Alcohol",
        "sort_order": 10,
        "value": None,
        "logged_at": None,
    }


@pytest.mark.parametrize(
    ("instant", "expected"),
    [
        # CST (UTC-6): 2026-03-08 05:59Z is 23:59 on Mar 7; 06:00Z is midnight Mar 8.
        (datetime(2026, 3, 8, 5, 59, tzinfo=UTC), "2026-03-07"),
        (datetime(2026, 3, 8, 6, 0, tzinfo=UTC), "2026-03-08"),
        # CDT (UTC-5): 2026-07-04 04:59Z is 23:59 on Jul 3; 05:00Z is midnight Jul 4.
        (datetime(2026, 7, 4, 4, 59, tzinfo=UTC), "2026-07-03"),
        (datetime(2026, 7, 4, 5, 0, tzinfo=UTC), "2026-07-04"),
    ],
)
def test_default_date_is_america_chicago(client, monkeypatch, instant, expected) -> None:
    monkeypatch.setattr(api, "_now_utc", lambda: instant)
    assert client.get("/journal").json()["date"] == expected
    put = client.put("/journal", json={"entries": [{"tag_slug": "alcohol", "value": True}]})
    assert put.json()["date"] == expected
    assert _entry(put.json(), "alcohol")["logged_at"] == instant.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_get_journal_explicit_date(client) -> None:
    client.put(
        "/journal",
        json={"date": "2026-02-14", "entries": [{"tag_slug": "late_meal", "value": False}]},
    )
    body = client.get("/journal", params={"date": "2026-02-14"}).json()
    assert body["date"] == "2026-02-14"
    assert _entry(body, "late_meal")["value"] is False
    assert _entry(body, "late_meal")["logged_at"] == "2026-03-01T15:30:00Z"
    assert client.get("/journal").json()["date"] == "2026-03-01"
    assert _entry(client.get("/journal").json(), "late_meal")["value"] is None


@pytest.mark.parametrize("bad", ["2026-02-30", "2026-3-1", "bad", "2026-03-01T00:00", ""])
def test_get_journal_malformed_date_422(client, bad) -> None:
    assert client.get("/journal", params={"date": bad}).status_code == 422


# --- PUT /journal -----------------------------------------------------------------------


def test_put_partial_upsert_preserves_omitted(client, db_path) -> None:
    r1 = client.put(
        "/journal",
        json={
            "date": "2026-03-01",
            "entries": [
                {"tag_slug": "late_meal", "value": False},
                {"tag_slug": "screens_before_bed", "value": True},
            ],
        },
    )
    assert r1.status_code == 200
    r2 = client.put("/journal", json={"entries": [{"tag_slug": "alcohol", "value": True}]})
    body = r2.json()
    assert body["date"] == "2026-03-01"
    assert [e["tag_slug"] for e in body["entries"]] == SLUGS
    assert _entry(body, "alcohol")["value"] is True
    assert _entry(body, "late_meal")["value"] is False
    assert _entry(body, "screens_before_bed")["value"] is True
    assert _entry(body, "magnesium")["value"] is None
    assert _rows(db_path) == [
        ("2026-03-01", 1, 1, "2026-03-01T15:30:00Z"),
        ("2026-03-01", 3, 0, "2026-03-01T15:30:00Z"),
        ("2026-03-01", 4, 1, "2026-03-01T15:30:00Z"),
    ]


def test_put_flip_updates_logged_at(client, monkeypatch, db_path) -> None:
    client.put("/journal", json={"entries": [{"tag_slug": "alcohol", "value": True}]})
    later = FROZEN + timedelta(hours=2, seconds=5, microseconds=123)
    monkeypatch.setattr(api, "_now_utc", lambda: later)
    body = client.put("/journal", json={"entries": [{"tag_slug": "alcohol", "value": False}]}).json()
    assert _entry(body, "alcohol") == {
        "tag_id": 1,
        "tag_slug": "alcohol",
        "display_name": "Alcohol",
        "sort_order": 10,
        "value": False,
        "logged_at": "2026-03-01T17:30:05Z",
    }
    body = client.put("/journal", json={"entries": [{"tag_slug": "alcohol", "value": True}]}).json()
    assert _entry(body, "alcohol")["value"] is True
    assert _rows(db_path) == [("2026-03-01", 1, 1, "2026-03-01T17:30:05Z")]


def test_put_null_deletes_row(client, db_path) -> None:
    client.put(
        "/journal",
        json={"entries": [{"tag_slug": "alcohol", "value": True}, {"tag_slug": "travel", "value": False}]},
    )
    body = client.put("/journal", json={"entries": [{"tag_slug": "alcohol", "value": None}]}).json()
    assert _entry(body, "alcohol")["value"] is None
    assert _entry(body, "alcohol")["logged_at"] is None
    assert _entry(body, "travel")["value"] is False
    assert _rows(db_path) == [("2026-03-01", 10, 0, "2026-03-01T15:30:00Z")]
    # Clearing an absent row is a no-op.
    again = client.put("/journal", json={"entries": [{"tag_slug": "alcohol", "value": None}]})
    assert again.status_code == 200
    assert _rows(db_path) == [("2026-03-01", 10, 0, "2026-03-01T15:30:00Z")]


def test_put_empty_entries_is_noop(client, db_path) -> None:
    client.put("/journal", json={"entries": [{"tag_slug": "magnesium", "value": True}]})
    before = _rows(db_path)
    resp = client.put("/journal", json={"entries": []})
    assert resp.status_code == 200
    assert _entry(resp.json(), "magnesium")["value"] is True
    assert _rows(db_path) == before


def test_put_null_date_defaults_to_today(client) -> None:
    resp = client.put("/journal", json={"date": None, "entries": []})
    assert resp.status_code == 200 and resp.json()["date"] == "2026-03-01"


@pytest.mark.parametrize(
    ("entries", "detail"),
    [
        (
            [{"tag_slug": "alcohol", "value": True}, {"tag_slug": "kombucha", "value": True}],
            "Unknown or inactive tag_slug: 'kombucha'",
        ),
        (
            [{"tag_slug": "alcohol", "value": True}, {"tag_slug": "", "value": False}],
            "Unknown or inactive tag_slug: ''",
        ),
        (
            [{"tag_slug": "alcohol", "value": True}, {"tag_slug": "alcohol", "value": False}],
            "Duplicate tag_slug in entries: 'alcohol'",
        ),
        (
            [{"tag_slug": "magnesium", "value": None}, {"tag_slug": "magnesium", "value": None}],
            "Duplicate tag_slug in entries: 'magnesium'",
        ),
    ],
    ids=["unknown", "blank", "duplicate", "duplicate-null"],
)
def test_put_400_writes_nothing(client, db_path, entries, detail) -> None:
    client.put("/journal", json={"entries": [{"tag_slug": "magnesium", "value": True}]})
    before = _rows(db_path)
    resp = client.put("/journal", json={"entries": entries})
    assert resp.status_code == 400
    assert resp.json() == {"detail": detail}
    assert _rows(db_path) == before


def test_put_inactive_tag_400(client, db_path) -> None:
    client.get("/journal/tags")
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("UPDATE journal_tags SET active = 0 WHERE slug = 'travel'")
        conn.commit()
    resp = client.put(
        "/journal",
        json={"entries": [{"tag_slug": "alcohol", "value": True}, {"tag_slug": "travel", "value": True}]},
    )
    assert resp.status_code == 400
    assert resp.json() == {"detail": "Unknown or inactive tag_slug: 'travel'"}
    assert _rows(db_path) == []


@pytest.mark.parametrize(
    "payload",
    [
        {"date": "2026-02-30", "entries": [{"tag_slug": "alcohol", "value": True}]},
        {"date": "2026-3-1", "entries": [{"tag_slug": "alcohol", "value": True}]},
        {"date": "bad", "entries": [{"tag_slug": "alcohol", "value": True}]},
        {"entries": [{"tag_slug": "alcohol", "value": "yes"}]},
        {"entries": [{"tag_slug": "alcohol", "value": 2}]},
        {"entries": [{"tag_slug": "alcohol", "value": 1}]},
        {"entries": [{"tag_slug": "alcohol", "value": "true"}]},
        {"entries": [{"tag_slug": "alcohol"}]},
        {"entries": [{"value": True}]},
        {"date": "2026-03-01"},
        {},
    ],
)
def test_put_422_writes_nothing(client, db_path, payload) -> None:
    resp = client.put("/journal", json=payload)
    assert resp.status_code == 422
    assert not db_path.exists() or _rows(db_path) == []


def test_put_malformed_json_422(client) -> None:
    resp = client.put(
        "/journal", content=b"{not json", headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 422


# --- GET /journal/impact ----------------------------------------------------------------


def test_impact_empty_db(client) -> None:
    body = client.get("/journal/impact").json()
    assert body["min_group_days"] == 5
    assert body["window"] == "all"
    assert [i["tag_slug"] for i in body["impacts"]] == SLUGS
    for item in body["impacts"]:
        for metric in ("recovery", "sleep"):
            m = item[metric]
            assert m == {
                "status": "insufficient_data",
                "delta": None,
                "yes_mean": None,
                "no_mean": None,
                "yes_days": 0,
                "no_days": 0,
                "detail": "Need at least 5 yes and 5 no days with a score (have 0 yes, 0 no).",
            }


def _hand_seed(path: Path) -> None:
    """10 days of HRV 60 / RHR 55 baseline, then 10 scored days (Recovery ok)."""
    d0 = date(2026, 2, 1)
    with closing(db.get_connection(path)) as conn:
        for i in range(20):
            asleep = 192 if i < 15 else 384  # Sleep 58 / Recovery 52 vs Sleep 86 / Recovery 59
            db.upsert_sleep(conn, d0 + timedelta(days=i), asleep, asleep, 480, commit=False)
            db.upsert_hrv(conn, d0 + timedelta(days=i), 60.0, commit=False)
            db.upsert_rhr(conn, d0 + timedelta(days=i), 55.0, commit=False)
        conn.commit()
        tags = journal_db.get_tags_by_slug(conn)
        for i in range(10, 20):
            journal_db.apply_day_updates(
                conn,
                d0 + timedelta(days=i),
                [(tags["alcohol"].id, i < 15), (tags["late_meal"].id, i < 14)],
                "2026-02-01T14:00:00Z",
            )


def test_impact_pinned_hand_seeded(client, db_path) -> None:
    _hand_seed(db_path)
    body = client.get("/journal/impact").json()
    assert body["min_group_days"] == 5 and body["window"] == "all"
    first = body["impacts"][0]
    assert first["tag_slug"] == "alcohol"
    assert first["recovery"] == {
        "status": "ok",
        "delta": -7.0,
        "yes_mean": 52.0,
        "no_mean": 59.0,
        "yes_days": 5,
        "no_days": 5,
        "detail": None,
    }
    assert first["sleep"] == {
        "status": "ok",
        "delta": -28.0,
        "yes_mean": 58.0,
        "no_mean": 86.0,
        "yes_days": 5,
        "no_days": 5,
        "detail": None,
    }
    late_meal = next(i for i in body["impacts"] if i["tag_slug"] == "late_meal")
    # 4 yes (days 10-13) / 6 no: late_meal's "no" group mixes one low day with five high days.
    assert late_meal["recovery"]["status"] == "insufficient_data"
    assert late_meal["recovery"]["delta"] is None
    assert (late_meal["recovery"]["yes_days"], late_meal["recovery"]["no_days"]) == (4, 6)
    assert late_meal["sleep"]["detail"] == (
        "Need at least 5 yes and 5 no days with a score (have 4 yes, 6 no)."
    )
    assert [i["tag_slug"] for i in body["impacts"]] == SLUGS  # alcohol first; rest by sort_order


def test_impact_on_seeded_db(client, db_path) -> None:
    seed_database(db_path)
    by_slug = {i["tag_slug"]: i for i in client.get("/journal/impact").json()["impacts"]}
    assert by_slug["alcohol"]["recovery"]["delta"] == -32.3
    assert by_slug["late_caffeine"]["sleep"]["delta"] == -16.4
    assert by_slug["magnesium"]["sleep"]["delta"] == 18.4


# --- GET /today is untouched ------------------------------------------------------------


def test_today_unchanged_by_journal_writes(client, db_path) -> None:
    seed_database(db_path, end_date=date(2026, 3, 1))
    before = client.get("/today")
    assert before.status_code == 200
    assert set(before.json()) == {"date", "recovery", "strain", "sleep", "acwr", "freshness"}
    # Log a habit far before the earliest data date: ACWR onboarding must not move.
    client.put(
        "/journal",
        json={"date": "2025-01-01", "entries": [{"tag_slug": "alcohol", "value": True}]},
    )
    client.put("/journal", json={"entries": [{"tag_slug": "travel", "value": False}]})
    after = client.get("/today")
    assert after.json() == before.json()
    with closing(db.get_connection(db_path)) as conn:
        assert db.get_earliest_data_date(conn) == date(2026, 1, 1)
    assert "journal_entries" not in db.DATA_TABLES

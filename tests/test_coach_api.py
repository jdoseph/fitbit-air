"""Coach HTTP API tests: /feed, /coach/brief, /coach/ask (Slice 6, AC-3/4/9). Zero network."""

from __future__ import annotations

import json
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

from fitbit_air import coach_api, coach_db, db
from fitbit_air.api import app
from fitbit_air.coach_client import FakeAnthropicClient

TOKEN = "test-token-slice-06"
AUTH = {"Authorization": f"Bearer {TOKEN}"}

D = date(2026, 3, 1)
NOW = datetime(2026, 3, 1, 14, 0, tzinfo=UTC)  # 08:00 CST on D


class MockClient:
    """Injected stand-in for ``anthropic.Anthropic``; returns queued replies."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.replies: list[Any] = []
        self.messages = self
        self.usage = SimpleNamespace(input_tokens=2500, output_tokens=450)

    def queue(self, reply: dict[str, Any] | str | Exception) -> None:
        self.replies.append(reply)

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        reply = (
            self.replies.pop(0) if self.replies else {"title": "Default", "body": "Default body."}
        )
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return SimpleNamespace(
            content=[
                SimpleNamespace(type="thinking", thinking=""),
                SimpleNamespace(type="text", text=text),
            ],
            usage=self.usage,
        )

    @property
    def prompt(self) -> str:
        return self.calls[-1]["messages"][0]["content"]


def seed_memory_and_metrics(path: Path) -> None:
    with closing(db.get_connection(path)) as conn:
        for offset in range(75):
            day = D - timedelta(days=offset)
            db.upsert_sleep(conn, day, 480, 440, commit=False)
            db.upsert_rhr(conn, day, 52.0 + (offset % 5), commit=False)
            db.upsert_hrv(conn, day, 60.0 + (offset % 7), commit=False)
            if offset % 2 == 0:
                db.insert_workout(
                    conn, day, f"{day.isoformat()}T07:00:00", 45, 150, 172, "running", commit=False
                )
        conn.commit()
        coach_db.create_goal(conn, "GOAL-sub20-5k", detail="Spring race", target_date="2026-04-18")
        archived = coach_db.create_goal(conn, "GOAL-archived-marathon")
        coach_db.update_goal_status(conn, archived.id, "archived")
        coach_db.set_active_plan(conn, "PLAN-old", "old plan summary")
        coach_db.set_active_plan(conn, "PLAN-base-build", "Four easy runs and one tempo per week")
        coach_db.create_constraint(conn, "CONSTRAINT-left-knee-tendinitis", kind="injury")
        resolved = coach_db.create_constraint(conn, "CONSTRAINT-resolved-ankle")
        coach_db.update_constraint_status(conn, resolved.id, "resolved")
        coach_db.add_coach_note(conn, D - timedelta(days=15), "NOTE-too-old-15d")
        coach_db.add_coach_note(conn, D - timedelta(days=14), "NOTE-too-old-14d")
        coach_db.add_coach_note(conn, D - timedelta(days=13), "NOTE-edge-13d")
        coach_db.add_coach_note(conn, D, "NOTE-today")


@pytest.fixture
def db_path(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "coach_api.db"
    monkeypatch.setenv("FITBIT_AIR_DB", str(path))
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", TOKEN)
    monkeypatch.delenv("FITBIT_AIR_COACH_CLIENT", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return path


@pytest.fixture
def mock_client() -> MockClient:
    return MockClient()


@pytest.fixture
def client(db_path, mock_client) -> Iterator[TestClient]:
    app.dependency_overrides[coach_api.get_coach_client_provider] = lambda: lambda: mock_client
    app.dependency_overrides[coach_api.get_now] = lambda: NOW
    try:
        yield TestClient(app, headers=AUTH)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def env_client(db_path) -> Iterator[TestClient]:
    """Client using the real env-based client resolution (no provider override)."""
    app.dependency_overrides[coach_api.get_now] = lambda: NOW
    try:
        yield TestClient(app, headers=AUTH)
    finally:
        app.dependency_overrides.clear()


def _rows(path: Path, sql: str) -> list[Any]:
    with closing(db.get_connection(path)) as conn:
        return conn.execute(sql).fetchall()


CARD_KEYS = {"id", "card_type", "title", "body", "question", "target_date", "created_at"}


# --- GET /feed -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [("GET", "/feed", None), ("POST", "/coach/brief", {}), ("POST", "/coach/ask", {"question": "Hi?"})],
)
def test_coach_routes_require_bearer_token(db_path, mock_client, method, path, body) -> None:
    app.dependency_overrides[coach_api.get_coach_client_provider] = lambda: lambda: mock_client
    try:
        anon = TestClient(app)
        resp = anon.request(method, path, json=body)
        wrong = anon.request(method, path, json=body, headers={"Authorization": "Bearer wrong"})
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 401
    assert wrong.status_code == 401
    assert mock_client.calls == []
    assert _rows(db_path, "SELECT COUNT(*) FROM coach_feed")[0][0] == 0


def test_feed_empty(client) -> None:
    resp = client.get("/feed")
    assert resp.status_code == 200
    assert resp.json() == {
        "cards": [],
        "budget": {
            "chicago_month": "2026-03",
            "month_spend_usd": 0.0,
            "monthly_cap_usd": 5.0,
            "chicago_date": "2026-03-01",
            "daily_calls_used": 0,
            "daily_call_limit": 20,
            "paused": False,
        },
    }


@pytest.mark.parametrize("limit", [0, 201, -1, "abc"])
def test_feed_invalid_limit_422(client, limit) -> None:
    assert client.get("/feed", params={"limit": limit}).status_code == 422


def test_feed_limit_and_order(client, db_path) -> None:
    with closing(db.get_connection(db_path)) as conn:
        for i in range(5):
            coach_db.insert_feed_card(conn, "insight", f"c{i}", "b", now=NOW + timedelta(minutes=i))
    cards = client.get("/feed", params={"limit": 3}).json()["cards"]
    assert [c["title"] for c in cards] == ["c4", "c3", "c2"]
    assert set(cards[0]) == CARD_KEYS
    assert cards[0]["created_at"] == "2026-03-01T14:04:00Z"


# --- POST /coach/brief -------------------------------------------------------------------------


def test_brief_calls_model_with_full_prompt(client, db_path, mock_client) -> None:
    seed_memory_and_metrics(db_path)
    mock_client.queue(
        {
            "card_type": "insight",
            "title": "Morning Brief — 2026-03-01",
            "body": "Recovery is solid.",
            "coach_note": "Knee felt fine on easy runs.",
            "plan_update": None,
        }
    )
    resp = client.post("/coach/brief", json={"date": "2026-03-01"})
    assert resp.status_code == 200, resp.text
    data = resp.json()

    call = mock_client.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    assert call["max_tokens"] == 4096
    assert "coach" in call["system"].lower() and "JSON" in call["system"]
    assert call["messages"][0]["role"] == "user"
    prompt = mock_client.prompt

    # Profile and today's scores (via build_today).
    assert "Joseph Do" in prompt and "max_hr_bpm: 190" in prompt
    with closing(db.get_connection(db_path)) as conn:
        from fitbit_air.api import build_today

        assert build_today(conn, D).model_dump_json() in prompt
    # Rolling 60-day window [D - 59d, D].
    assert "Rolling 60-day metrics (2026-01-01 to 2026-03-01)" in prompt
    assert "2026-01-01 |" in prompt and "2025-12-31 |" not in prompt
    assert "running 45min avgHR 150" in prompt
    assert "7-day avg" in prompt and "30-day avg" in prompt
    # Structured memory.
    assert "GOAL-sub20-5k" in prompt and "GOAL-archived-marathon" not in prompt
    assert "PLAN-base-build" in prompt and "PLAN-old" not in prompt
    assert "CONSTRAINT-left-knee-tendinitis" in prompt and "CONSTRAINT-resolved-ankle" not in prompt
    assert "NOTE-edge-13d" in prompt and "NOTE-today" in prompt
    assert "NOTE-too-old-14d" not in prompt and "NOTE-too-old-15d" not in prompt

    card = data["card"]
    assert set(card) == CARD_KEYS
    assert card["card_type"] == "insight"
    assert card["title"] == "Morning Brief — 2026-03-01"
    assert card["target_date"] == "2026-03-01" and card["question"] is None
    assert card["created_at"] == "2026-03-01T14:00:00Z"
    assert data["usage"] == {
        "model": "claude-haiku-5-5",
        "input_tokens": 2500,
        "output_tokens": 450,
        "cost_usd": pytest.approx(0.000475),
    }

    feed = client.get("/feed").json()
    assert [c["id"] for c in feed["cards"]] == [card["id"]]
    assert feed["budget"]["daily_calls_used"] == 1
    assert feed["budget"]["month_spend_usd"] == pytest.approx(0.000475)

    notes = _rows(
        db_path, "SELECT note_date, content, source_card_id FROM coach_notes WHERE id > 4"
    )
    assert [tuple(n) for n in notes] == [("2026-03-01", "Knee felt fine on easy runs.", card["id"])]
    ledger = _rows(db_path, "SELECT source, operation, model, cost_usd FROM api_usage_ledger")
    assert [tuple(r) for r in ledger] == [
        ("coach", "brief", "claude-haiku-5-5", pytest.approx(0.000475))
    ]


@pytest.mark.parametrize("kwargs", [{}, {"json": {}}, {"json": None}])
def test_brief_body_optional_defaults_to_chicago_today(client, mock_client, kwargs) -> None:
    resp = client.post("/coach/brief", **kwargs)
    assert resp.status_code == 200, resp.text
    assert resp.json()["card"]["target_date"] == "2026-03-01"
    assert "Target date: 2026-03-01" in mock_client.prompt


def test_brief_chicago_default_date_differs_from_utc(db_path, mock_client) -> None:
    late = datetime(2026, 3, 2, 3, 0, tzinfo=UTC)  # 2026-03-01 21:00 CST
    app.dependency_overrides[coach_api.get_coach_client_provider] = lambda: lambda: mock_client
    app.dependency_overrides[coach_api.get_now] = lambda: late
    try:
        resp = TestClient(app, headers=AUTH).post("/coach/brief")
    finally:
        app.dependency_overrides.clear()
    assert resp.json()["card"]["target_date"] == "2026-03-01"


@pytest.mark.parametrize("bad", ["2026-3-1", "2026-02-30", "tomorrow", 20260301])
def test_brief_malformed_date_422(client, mock_client, bad) -> None:
    assert client.post("/coach/brief", json={"date": bad}).status_code == 422
    assert mock_client.calls == []


def test_brief_plan_update_writes_plan_change_card(client, db_path, mock_client) -> None:
    seed_memory_and_metrics(db_path)
    mock_client.queue(
        {
            "card_type": "insight",
            "title": "Shift today to Zone 2",
            "body": "HRV dipped; swap intervals for easy aerobic work.",
            "coach_note": None,
            "plan_update": {"title": "PLAN-deload", "summary": "Easy week, no intervals."},
        }
    )
    card = client.post("/coach/brief").json()["card"]
    assert card["card_type"] == "plan_change"
    plans = _rows(db_path, "SELECT title, status FROM coach_plans ORDER BY id")
    assert [tuple(p) for p in plans] == [
        ("PLAN-old", "superseded"),
        ("PLAN-base-build", "superseded"),
        ("PLAN-deload", "active"),
    ]


def test_brief_card_type_plan_change_without_update(client, db_path, mock_client) -> None:
    mock_client.queue(
        {"card_type": "plan_change", "title": "Tweak", "body": "Rest day.", "plan_update": None}
    )
    assert client.post("/coach/brief").json()["card"]["card_type"] == "plan_change"
    assert _rows(db_path, "SELECT COUNT(*) FROM coach_plans")[0][0] == 0


def test_brief_plain_text_fallback(client, db_path, mock_client) -> None:
    mock_client.queue("  Sleep was short; keep it easy today.  ")
    card = client.post("/coach/brief", json={"date": "2026-03-01"}).json()["card"]
    assert card["card_type"] == "insight"
    assert card["title"] == "Morning Brief — 2026-03-01"
    assert card["body"] == "Sleep was short; keep it easy today."
    assert _rows(db_path, "SELECT COUNT(*) FROM coach_notes")[0][0] == 0


def test_brief_parses_fenced_json(client, mock_client) -> None:
    payload = {"card_type": "insight", "title": "Fenced", "body": "From a fence."}
    mock_client.queue(f"```json\n{json.dumps(payload)}\n```")
    card = client.post("/coach/brief").json()["card"]
    assert (card["title"], card["body"]) == ("Fenced", "From a fence.")


# --- POST /coach/ask ------------------------------------------------------------------------------


def test_ask_stores_qa_card(client, db_path, mock_client) -> None:
    seed_memory_and_metrics(db_path)
    mock_client.queue(
        {
            "card_type": "qa",
            "title": "Intervals today",
            "body": "Recovery is green, so intervals fit today.",
            "coach_note": None,
            "plan_update": None,
        }
    )
    resp = client.post(
        "/coach/ask", json={"question": "  Should I run intervals today?  ", "date": "2026-03-01"}
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["question"] == "Should I run intervals today?"
    assert data["answer"] == "Recovery is green, so intervals fit today."
    assert data["plan_change_card"] is None
    assert data["card"]["card_type"] == "qa"
    assert data["card"]["question"] == "Should I run intervals today?"
    assert data["card"]["body"] == data["answer"]
    assert data["usage"]["model"] == "claude-haiku-5-5"
    assert data["usage"]["cost_usd"] == pytest.approx(0.000475)

    call = mock_client.calls[0]
    assert call["model"] == "claude-haiku-5-5" and call["max_tokens"] == 4096
    prompt = mock_client.prompt
    assert "Should I run intervals today?" in prompt
    assert "Today's scores (2026-03-01)" in prompt and "Rolling 60-day metrics" in prompt
    assert "GOAL-sub20-5k" in prompt and "PLAN-base-build" in prompt
    assert "CONSTRAINT-left-knee-tendinitis" in prompt
    assert "NOTE-edge-13d" in prompt and "NOTE-too-old-14d" not in prompt

    feed = client.get("/feed").json()["cards"]
    assert feed == [data["card"]]


def test_ask_plan_update_updates_plan_and_writes_plan_change_card(
    client, db_path, mock_client
) -> None:
    seed_memory_and_metrics(db_path)
    mock_client.queue(
        {
            "card_type": "qa",
            "title": "Knee-friendly week",
            "body": "Swap running for cycling this week.",
            "coach_note": "Knee flared; cycling swap for 7 days.",
            "plan_update": {"title": "PLAN-knee-rehab", "summary": "Cycling Z2 x4, no running."},
        }
    )
    data = client.post("/coach/ask", json={"question": "Adjust my plan for a sore knee"}).json()
    plan_card = data["plan_change_card"]
    assert plan_card["card_type"] == "plan_change"
    assert plan_card["title"] == "PLAN-knee-rehab"
    assert plan_card["body"] == "Cycling Z2 x4, no running."
    assert plan_card["question"] is None

    active = _rows(db_path, "SELECT title FROM coach_plans WHERE status = 'active'")
    assert [r[0] for r in active] == ["PLAN-knee-rehab"]
    assert _rows(db_path, "SELECT COUNT(*) FROM coach_plans")[0][0] == 3

    types = [c["card_type"] for c in client.get("/feed").json()["cards"]]
    assert types == ["plan_change", "qa"]
    note = _rows(
        db_path, "SELECT content, source_card_id FROM coach_notes ORDER BY id DESC LIMIT 1"
    )[0]
    assert tuple(note) == ("Knee flared; cycling swap for 7 days.", data["card"]["id"])
    assert _rows(db_path, "SELECT COUNT(*) FROM api_usage_ledger")[0][0] == 1


def test_ask_incomplete_plan_update_is_ignored(client, db_path, mock_client) -> None:
    mock_client.queue({"title": "A", "body": "B", "plan_update": {"title": "X", "summary": " "}})
    data = client.post("/coach/ask", json={"question": "Q?"}).json()
    assert data["plan_change_card"] is None
    assert _rows(db_path, "SELECT COUNT(*) FROM coach_plans")[0][0] == 0


def test_ask_plain_text_fallback(client, mock_client) -> None:
    mock_client.queue("Just rest today.")
    data = client.post("/coach/ask", json={"question": "Rest?"}).json()
    assert data["card"]["title"] == "Coach Answer"
    assert data["answer"] == "Just rest today."
    assert data["card"]["card_type"] == "qa"


@pytest.mark.parametrize(
    "body",
    [
        {"question": ""},
        {"question": "   \n\t "},
        {"question": "x" * 4001},
        {},
        {"question": None},
        {"question": "ok", "date": "03/01/2026"},
        {"question": "ok", "date": "2026-13-01"},
    ],
)
def test_ask_invalid_requests_422(client, db_path, mock_client, body) -> None:
    assert client.post("/coach/ask", json=body).status_code == 422
    assert mock_client.calls == []
    assert _rows(db_path, "SELECT COUNT(*) FROM coach_feed")[0][0] == 0


def test_ask_accepts_4000_char_question(client, mock_client) -> None:
    assert client.post("/coach/ask", json={"question": " " + "q" * 4000 + " "}).status_code == 200


def test_upstream_error_returns_503(client, db_path, mock_client) -> None:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    mock_client.queue(anthropic.APIConnectionError(request=request))
    resp = client.post("/coach/ask", json={"question": "Hello?"})
    assert resp.status_code == 503
    assert resp.json()["code"] == "upstream_error"
    assert _rows(db_path, "SELECT COUNT(*) FROM api_usage_ledger")[0][0] == 0
    assert _rows(db_path, "SELECT COUNT(*) FROM coach_feed")[0][0] == 0

    status_err = anthropic.InternalServerError(
        "boom", response=httpx2.Response(500, request=request), body=None
    )
    mock_client.queue(status_err)
    resp = client.post("/coach/brief")
    assert resp.status_code == 503 and resp.json()["code"] == "upstream_error"


# --- Client resolution: live (missing key) & fake ---------------------------------------------


@pytest.mark.parametrize("mode", [None, "", "live", "LIVE"])
@pytest.mark.parametrize("key", [None, "", "   "])
def test_live_mode_missing_api_key_returns_503(env_client, db_path, monkeypatch, mode, key) -> None:
    if mode is not None:
        monkeypatch.setenv("FITBIT_AIR_COACH_CLIENT", mode)
    if key is not None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    for path, body in (("/coach/ask", {"question": "Hi?"}), ("/coach/brief", None)):
        resp = env_client.post(path, json=body)
        assert resp.status_code == 503
        data = resp.json()
        assert data["code"] == "missing_api_key"
        assert "ANTHROPIC_API_KEY" in data["detail"]
    assert env_client.get("/feed").status_code == 200
    assert _rows(db_path, "SELECT COUNT(*) FROM coach_feed")[0][0] == 0


def test_unknown_client_mode_returns_503(env_client, monkeypatch) -> None:
    monkeypatch.setenv("FITBIT_AIR_COACH_CLIENT", "openai")
    resp = env_client.post("/coach/brief")
    assert resp.status_code == 503
    assert "FITBIT_AIR_COACH_CLIENT" in resp.json()["detail"]


def test_live_mode_builds_sdk_client_without_network(monkeypatch) -> None:
    from fitbit_air import coach_client

    monkeypatch.setenv("FITBIT_AIR_COACH_CLIENT", "live")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    built = coach_client.resolve_client_from_env()
    assert isinstance(built, anthropic.Anthropic)


def test_fake_mode_end_to_end_without_api_key(env_client, db_path, monkeypatch) -> None:
    monkeypatch.setenv("FITBIT_AIR_COACH_CLIENT", "fake")
    seed_memory_and_metrics(db_path)

    brief = env_client.post("/coach/brief")
    assert brief.status_code == 200, brief.text
    assert brief.json()["card"]["card_type"] == "insight"
    assert "2026-03-01" in brief.json()["card"]["title"]
    assert brief.json()["usage"] == {
        "model": "claude-haiku-5-5",
        "input_tokens": 2500,
        "output_tokens": 450,
        "cost_usd": pytest.approx(0.000475),
    }

    qa = env_client.post("/coach/ask", json={"question": "Should I lift today?"}).json()
    assert qa["card"]["card_type"] == "qa" and qa["plan_change_card"] is None
    assert "Should I lift today?" in qa["answer"]

    plan = env_client.post("/coach/ask", json={"question": "Adjust my PLAN for a sore knee"}).json()
    assert plan["plan_change_card"]["card_type"] == "plan_change"

    feed = env_client.get("/feed").json()
    assert [c["card_type"] for c in feed["cards"]] == ["plan_change", "qa", "qa", "insight"]
    assert feed["budget"]["daily_calls_used"] == 3
    assert feed["budget"]["month_spend_usd"] == pytest.approx(3 * 0.000475)

    ledger = _rows(
        db_path, "SELECT operation, input_tokens, output_tokens, cost_usd FROM api_usage_ledger"
    )
    assert [tuple(r) for r in ledger] == [
        ("brief", 2500, 450, pytest.approx(0.000475)),
        ("ask", 2500, 450, pytest.approx(0.000475)),
        ("ask", 2500, 450, pytest.approx(0.000475)),
    ]

    # Deterministic: same input -> same output text.
    again = env_client.post("/coach/ask", json={"question": "Should I lift today?"}).json()
    assert again["answer"] == qa["answer"]


def test_fake_client_records_calls_and_matches_sdk_shape() -> None:
    fake = FakeAnthropicClient()
    resp = fake.messages.create(
        model="claude-haiku-5-5",
        max_tokens=4096,
        system="sys",
        messages=[{"role": "user", "content": "Target date: 2026-03-01\n## Task: morning brief"}],
    )
    assert fake.calls[0]["model"] == "claude-haiku-5-5"
    assert resp.content[0].type == "text"
    assert json.loads(resp.content[0].text)["card_type"] == "insight"
    assert (resp.usage.input_tokens, resp.usage.output_tokens) == (2500, 450)


def test_get_today_contract_unchanged(env_client, db_path) -> None:
    resp = env_client.get("/today", params={"date": "2026-03-01"})
    assert resp.status_code == 200
    assert set(resp.json()) == {"date", "recovery", "strain", "sleep", "acwr", "freshness"}


def test_prompt_shrinks_to_30_days_and_trims_notes_above_soft_target(
    client, db_path, mock_client
) -> None:
    seed_memory_and_metrics(db_path)
    with closing(db.get_connection(db_path)) as conn:
        for offset in range(10):
            coach_db.add_coach_note(
                conn, D - timedelta(days=offset), f"LONG-{offset} " + "z" * 12_000
            )
    assert client.post("/coach/brief").status_code == 200
    prompt = mock_client.prompt
    assert "Rolling 30-day metrics (2026-01-31 to 2026-03-01)" in prompt
    assert "Rolling 60-day" not in prompt
    assert "LONG-0" in prompt and "z" * 12_000 not in prompt
    assert len(mock_client.calls) == 1

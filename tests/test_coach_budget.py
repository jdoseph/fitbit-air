"""Coach cost formula & budget guard tests (Slice 6, AC-5 to AC-8). Zero network."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fitbit_air import coach_api, coach_budget, coach_db, db
from fitbit_air.api import app
from fitbit_air.coach_budget import (
    BUDGET_PAUSED_PHRASE,
    DAILY_COACH_CALL_LIMIT,
    MAX_OUTPUT_TOKENS,
    MODEL_ID,
    PROMPT_TOKEN_HARD_LIMIT,
    compute_cost_usd,
    estimate_prompt_tokens,
    usage_cost,
)

# 2026-03-10 12:00 CDT
NOW = datetime(2026, 3, 10, 17, 0, tzinfo=UTC)
TOKEN = "test-token-slice-06"


class MockClient:
    """Injected stand-in for ``anthropic.Anthropic`` that records calls."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        payload = {
            "card_type": "qa",
            "title": "Answer",
            "body": "Ok.",
            "coach_note": None,
            "plan_update": None,
        }
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(payload))],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=100),
        )


@pytest.fixture
def db_path(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "budget.db"
    monkeypatch.setenv("FITBIT_AIR_DB", str(path))
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", TOKEN)
    with closing(db.get_connection(path)):
        pass
    return path


@pytest.fixture
def mock_client() -> MockClient:
    return MockClient()


@pytest.fixture
def clock() -> dict[str, datetime]:
    return {"now": NOW}


@pytest.fixture
def client(db_path, mock_client, clock) -> Iterator[TestClient]:
    app.dependency_overrides[coach_api.get_coach_client_provider] = lambda: lambda: mock_client
    app.dependency_overrides[coach_api.get_now] = lambda: clock["now"]
    try:
        yield TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"})
    finally:
        app.dependency_overrides.clear()


def _record(path: Path, cost: float, when: datetime, source: str = "coach", n: int = 1) -> None:
    with closing(db.get_connection(path)) as conn:
        for _ in range(n):
            coach_db.record_usage(conn, source, "ask", MODEL_ID, 0, 0, cost, now=when)


def _count(path: Path, sql: str, params: tuple = ()) -> int:
    with closing(db.get_connection(path)) as conn:
        return int(conn.execute(sql, params).fetchone()[0])


def _paused_cards(path: Path) -> int:
    return _count(path, "SELECT COUNT(*) FROM coach_feed WHERE card_type = 'budget_paused'")


# --- Constants & cost math ---------------------------------------------------------------


def test_verified_constants() -> None:
    assert MODEL_ID == "claude-haiku-5-5"
    assert coach_budget.INPUT_RATE_USD_PER_MTOK == 0.10
    assert coach_budget.OUTPUT_RATE_USD_PER_MTOK == 0.50
    assert coach_budget.MONTHLY_BUDGET_CAP_USD == 5.00
    assert DAILY_COACH_CALL_LIMIT == 20
    assert PROMPT_TOKEN_HARD_LIMIT == 100_000
    assert coach_budget.PROMPT_TOKEN_TARGET == 30_000
    assert MAX_OUTPUT_TOKENS == 4096
    assert str(coach_budget.CHICAGO_TZ) == "America/Chicago"
    assert BUDGET_PAUSED_PHRASE == "coach paused: budget reached"


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"input_tokens": 20_000, "output_tokens": 4_000}, 0.004),
        ({"input_tokens": 1_000_000, "output_tokens": 1_000_000}, 0.60),
        (
            {
                "input_tokens": 10_000,
                "cache_creation_input_tokens": 5_000,
                "cache_read_input_tokens": 5_000,
                "output_tokens": 2_000,
                "thinking_tokens": 1_000,
            },
            0.0035,
        ),
        ({"input_tokens": 2500, "output_tokens": 450}, 0.000475),
        ({"input_tokens": 0, "output_tokens": 0}, 0.0),
    ],
)
def test_cost_formula_worked_examples(kwargs, expected) -> None:
    assert compute_cost_usd(**kwargs) == pytest.approx(expected, rel=1e-12, abs=1e-15)


def test_usage_cost_defaults_missing_or_none_fields_to_zero() -> None:
    bare = usage_cost(SimpleNamespace(input_tokens=20_000, output_tokens=4_000))
    assert (
        bare.cache_creation_input_tokens
        == bare.cache_read_input_tokens
        == bare.thinking_tokens
        == 0
    )
    assert bare.cost_usd == pytest.approx(0.004)
    nones = usage_cost(
        SimpleNamespace(
            input_tokens=10_000,
            output_tokens=2_000,
            cache_creation_input_tokens=None,
            cache_read_input_tokens=None,
            thinking_tokens=None,
        )
    )
    assert nones.cost_usd == pytest.approx(0.002)
    full = usage_cost(
        SimpleNamespace(
            input_tokens=10_000,
            output_tokens=2_000,
            cache_creation_input_tokens=5_000,
            cache_read_input_tokens=5_000,
            thinking_tokens=1_000,
        )
    )
    assert full.cost_usd == pytest.approx(0.0035)


def test_ledger_stores_unrounded_cost(client, db_path, mock_client) -> None:
    mock_client_usage = SimpleNamespace(
        input_tokens=1234, output_tokens=567, cache_read_input_tokens=89, thinking_tokens=10
    )
    original = mock_client.create

    def create(**kwargs: Any) -> Any:
        resp = original(**kwargs)
        resp.usage = mock_client_usage
        return resp

    mock_client.create = create  # type: ignore[method-assign]
    assert client.post("/coach/ask", json={"question": "hi"}).status_code == 200
    with closing(db.get_connection(db_path)) as conn:
        row = conn.execute("SELECT * FROM api_usage_ledger").fetchone()
    assert row["cache_read_input_tokens"] == 89 and row["thinking_tokens"] == 10
    assert row["cost_usd"] == compute_cost_usd(1234, 567, 0, 89, 10)
    assert row["source"] == "coach" and row["model"] == MODEL_ID


def test_estimate_prompt_tokens() -> None:
    assert estimate_prompt_tokens("", "") == 256
    assert estimate_prompt_tokens("abc", "d") == 256 + 2
    assert estimate_prompt_tokens("é", "") == 256 + 1  # UTF-8 bytes, not chars


def test_chicago_month_and_date_keys() -> None:
    late_march = datetime(2026, 4, 1, 4, 30, tzinfo=UTC)  # 2026-03-31 23:30 CDT
    assert coach_budget.chicago_month_key(late_march) == "2026-03"
    assert coach_budget.chicago_date_key(late_march) == "2026-03-31"
    april = datetime(2026, 4, 1, 5, 5, tzinfo=UTC)  # 2026-04-01 00:05 CDT
    assert coach_budget.chicago_month_key(april) == "2026-04"
    assert coach_budget.to_utc_iso(april) == "2026-04-01T05:05:00Z"


# --- Monthly $5 cap -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path, body", [("/coach/ask", {"question": "Intervals?"}), ("/coach/brief", None)]
)
def test_monthly_cap_blocks_and_dedupes_paused_card(
    client, db_path, mock_client, path, body
) -> None:
    _record(db_path, 5.00, NOW - timedelta(days=2))

    first = client.post(path, json=body)
    assert first.status_code == 429
    data = first.json()
    assert data["code"] == "monthly_budget_reached"
    assert data["detail"] == BUDGET_PAUSED_PHRASE
    assert BUDGET_PAUSED_PHRASE in data["card"]["title"]
    assert BUDGET_PAUSED_PHRASE in data["card"]["body"]
    assert data["card"]["card_type"] == "budget_paused"
    assert mock_client.calls == []

    feed = client.get("/feed").json()
    paused = [c for c in feed["cards"] if c["card_type"] == "budget_paused"]
    assert len(paused) == 1 and paused[0]["title"] == BUDGET_PAUSED_PHRASE
    assert paused[0]["target_date"] == "2026-03-10"
    assert feed["budget"]["paused"] is True
    assert feed["budget"]["month_spend_usd"] == pytest.approx(5.0)

    second = client.post("/coach/ask", json={"question": "Again?"})
    third = client.post("/coach/brief")
    assert second.status_code == third.status_code == 429
    assert second.json()["card"]["id"] == data["card"]["id"]
    assert _paused_cards(db_path) == 1
    assert mock_client.calls == []
    # Blocked calls never write ledger rows.
    assert _count(db_path, "SELECT COUNT(*) FROM api_usage_ledger") == 1


def test_projected_spend_over_cap_blocks(client, db_path, mock_client) -> None:
    _record(db_path, 4.999, NOW - timedelta(hours=1))
    resp = client.post("/coach/ask", json={"question": "Can I squeeze one more?"})
    assert resp.status_code == 429
    assert resp.json()["code"] == "monthly_budget_reached"
    assert mock_client.calls == []
    assert _paused_cards(db_path) == 1


def test_under_cap_with_headroom_allows_call(client, db_path, mock_client) -> None:
    _record(db_path, 4.90, NOW - timedelta(hours=1))
    resp = client.post("/coach/ask", json={"question": "Easy run?"})
    assert resp.status_code == 200
    assert len(mock_client.calls) == 1
    assert _paused_cards(db_path) == 0
    assert client.get("/feed").json()["budget"]["paused"] is False


def test_eval_spend_counts_toward_monthly_cap(client, db_path, mock_client) -> None:
    _record(db_path, 5.00, NOW - timedelta(days=1), source="eval")
    resp = client.post("/coach/brief")
    assert resp.status_code == 429 and resp.json()["code"] == "monthly_budget_reached"
    assert mock_client.calls == []


# --- Chicago calendar-month reset --------------------------------------------------------------


def test_chicago_month_boundary(client, db_path, mock_client, clock) -> None:
    spent_at = datetime.fromisoformat("2026-03-31T23:30:00-05:00")  # 2026-04-01T04:30Z
    assert spent_at.astimezone(UTC) == datetime(2026, 4, 1, 4, 30, tzinfo=UTC)
    _record(db_path, 5.00, spent_at)

    # Already April in UTC, still March in Chicago -> blocked.
    clock["now"] = datetime.fromisoformat("2026-03-31T23:45:00-05:00").astimezone(UTC)
    blocked = client.post("/coach/ask", json={"question": "Still March?"})
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "monthly_budget_reached"
    assert blocked.json()["card"]["target_date"] == "2026-03-31"
    assert mock_client.calls == []
    with closing(db.get_connection(db_path)) as conn:
        paused = conn.execute("SELECT chicago_month FROM coach_feed").fetchall()
    assert [r[0] for r in paused] == ["2026-03"]

    # New Chicago month starts at $0.00.
    clock["now"] = datetime.fromisoformat("2026-04-01T00:05:00-05:00").astimezone(UTC)
    budget = client.get("/feed").json()["budget"]
    assert budget["chicago_month"] == "2026-04"
    assert budget["month_spend_usd"] == 0.0
    assert budget["paused"] is False
    allowed = client.post("/coach/ask", json={"question": "New month?"})
    assert allowed.status_code == 200
    assert len(mock_client.calls) == 1
    assert allowed.json()["card"]["target_date"] == "2026-04-01"


# --- Daily 20-call ceiling ----------------------------------------------------------------------


def test_daily_limit_blocks_21st_call_without_paused_card(client, db_path, mock_client) -> None:
    _record(db_path, 0.001, NOW - timedelta(hours=2), n=DAILY_COACH_CALL_LIMIT - 1)
    ok = client.post("/coach/ask", json={"question": "Call 20"})
    assert ok.status_code == 200
    assert len(mock_client.calls) == 1

    blocked = client.post("/coach/ask", json={"question": "Call 21"})
    assert blocked.status_code == 429
    data = blocked.json()
    assert data["code"] == "daily_limit_reached"
    assert isinstance(data["detail"], str) and data["detail"]
    assert "card" not in data
    assert client.post("/coach/brief").json()["code"] == "daily_limit_reached"
    assert len(mock_client.calls) == 1
    assert _paused_cards(db_path) == 0
    assert client.get("/feed").json()["budget"]["daily_calls_used"] == 20
    assert client.get("/feed").json()["budget"]["paused"] is False


def test_prior_day_and_eval_rows_do_not_trigger_daily_limit(client, db_path, mock_client) -> None:
    _record(db_path, 0.001, NOW - timedelta(days=1), n=25)
    _record(db_path, 0.001, NOW - timedelta(hours=1), source="eval", n=25)
    resp = client.post("/coach/brief")
    assert resp.status_code == 200
    assert len(mock_client.calls) == 1
    assert client.get("/feed").json()["budget"]["daily_calls_used"] == 1


def test_daily_limit_uses_chicago_day(client, db_path, mock_client, clock) -> None:
    # 20 calls on 2026-03-10 Chicago; 2026-03-11T03:00Z is still 03-10 in Chicago (22:00 CDT).
    _record(db_path, 0.001, NOW, n=20)
    clock["now"] = datetime(2026, 3, 11, 3, 0, tzinfo=UTC)
    assert client.post("/coach/brief").json()["code"] == "daily_limit_reached"
    clock["now"] = datetime(2026, 3, 11, 5, 30, tzinfo=UTC)  # 00:30 CDT on 03-11
    assert client.post("/coach/brief").status_code == 200


# --- <100K prompt guard -------------------------------------------------------------------------


def test_prompt_too_large_blocked_before_client(client, db_path, mock_client) -> None:
    with closing(db.get_connection(db_path)) as conn:
        coach_db.create_goal(conn, "Huge goal", detail="x" * 320_000)
    resp = client.post("/coach/ask", json={"question": "Too big?"})
    assert resp.status_code == 400
    data = resp.json()
    assert data["code"] == "prompt_too_large"
    assert isinstance(data["detail"], str)
    assert mock_client.calls == []
    assert _count(db_path, "SELECT COUNT(*) FROM api_usage_ledger") == 0
    assert _count(db_path, "SELECT COUNT(*) FROM coach_feed") == 0
    assert client.post("/coach/brief").status_code == 400


def test_prompt_guard_threshold_is_inclusive(db_path) -> None:
    with closing(db.get_connection(db_path)) as conn:
        # (100_000 - 256) * 3 bytes -> exactly 100_000 estimated tokens.
        user = "x" * ((PROMPT_TOKEN_HARD_LIMIT - 256) * 3)
        assert estimate_prompt_tokens("", user) == PROMPT_TOKEN_HARD_LIMIT
        with pytest.raises(coach_budget.PromptTooLargeError):
            coach_budget.enforce_pre_call(conn, "", user, NOW)
        assert (
            coach_budget.enforce_pre_call(conn, "", user[:-3], NOW) == PROMPT_TOKEN_HARD_LIMIT - 1
        )

"""FastAPI router: ``GET /feed``, ``POST /coach/ask``, ``POST /coach/brief``."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import JSONResponse

from fitbit_air import coach_db, db
from fitbit_air.coach_budget import (
    BUDGET_PAUSED_PHRASE,
    CoachBudgetError,
    MonthlyBudgetReachedError,
    UsageCost,
    chicago_today,
    get_budget_status,
    utc_now,
)
from fitbit_air.coach_client import (
    CoachClient,
    CoachClientConfigError,
    resolve_client_from_env,
)
from fitbit_air.coach_models import (
    AskRequest,
    AskResponse,
    BriefRequest,
    BriefResponse,
    BudgetOut,
    FeedCardOut,
    FeedResponse,
    UsageOut,
)
from fitbit_air.coach_service import CoachUpstreamError, run_ask, run_brief

router = APIRouter()

ClientProvider = Callable[[], CoachClient]


# --- Dependencies (overridable in tests) ------------------------------------------------


def get_coach_db_path() -> str:
    """Resolve ``FITBIT_AIR_DB`` per request via the existing ``api.get_db_path``."""
    from fitbit_air import api  # lazy: api.py imports this module

    return api.get_db_path()


def get_coach_client_provider() -> ClientProvider:
    """Return a factory so client config errors surface as structured 503 responses."""
    return resolve_client_from_env


def get_now() -> datetime:
    return utc_now()


def _connection(
    db_path: Annotated[str, Depends(get_coach_db_path)],
) -> Iterator[sqlite3.Connection]:
    with closing(db.get_connection(db_path)) as conn:
        yield conn


Conn = Annotated[sqlite3.Connection, Depends(_connection)]
Now = Annotated[datetime, Depends(get_now)]
Provider = Annotated[ClientProvider, Depends(get_coach_client_provider)]


# --- Helpers ---------------------------------------------------------------------------------


def _error(status: int, code: str, detail: str, **extra: Any) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail, "code": code, **extra})


def _usage_out(model: str, usage: UsageCost) -> UsageOut:
    return UsageOut(
        model=model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cost_usd=usage.cost_usd,
    )


def _guard_error(exc: CoachBudgetError) -> JSONResponse:
    if isinstance(exc, MonthlyBudgetReachedError):
        return _error(
            429,
            exc.code,
            BUDGET_PAUSED_PHRASE,
            card=FeedCardOut.from_card(exc.card).model_dump(),
        )
    status = 400 if exc.code == "prompt_too_large" else 429
    return _error(status, exc.code, str(exc))


def _resolve_client(provider: ClientProvider) -> CoachClient | JSONResponse:
    try:
        return provider()
    except CoachClientConfigError as exc:
        return _error(503, exc.code, exc.detail)


def _target(value: str | None, now: datetime) -> date:
    return date.fromisoformat(value) if value is not None else chicago_today(now)


# --- Routes ------------------------------------------------------------------------------------


@router.get("/feed", response_model=FeedResponse)
def get_feed(
    conn: Conn,
    now: Now,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> FeedResponse:
    cards = coach_db.list_feed_cards(conn, limit=limit)
    budget = get_budget_status(conn, now)
    return FeedResponse(
        cards=[FeedCardOut.from_card(c) for c in cards],
        budget=BudgetOut(
            chicago_month=budget.chicago_month,
            month_spend_usd=budget.month_spend_usd,
            monthly_cap_usd=budget.monthly_cap_usd,
            chicago_date=budget.chicago_date,
            daily_calls_used=budget.daily_calls_used,
            daily_call_limit=budget.daily_call_limit,
            paused=budget.paused,
        ),
    )


@router.post(
    "/coach/ask",
    response_model=AskResponse,
    responses={400: {}, 429: {}, 503: {}},
)
def coach_ask(request: AskRequest, conn: Conn, now: Now, provider: Provider) -> Any:
    client = _resolve_client(provider)
    if isinstance(client, JSONResponse):
        return client
    target = _target(request.date, now)
    try:
        result = run_ask(conn, client, request.question, target, now)
    except CoachBudgetError as exc:
        return _guard_error(exc)
    except CoachUpstreamError as exc:
        return _error(503, exc.code, str(exc))
    return AskResponse(
        question=result.question,
        answer=result.answer,
        card=FeedCardOut.from_card(result.card),
        plan_change_card=(
            None
            if result.plan_change_card is None
            else FeedCardOut.from_card(result.plan_change_card)
        ),
        usage=_usage_out(result.model, result.usage),
    )


@router.post(
    "/coach/brief",
    response_model=BriefResponse,
    responses={400: {}, 429: {}, 503: {}},
)
def coach_brief(
    conn: Conn,
    now: Now,
    provider: Provider,
    request: Annotated[BriefRequest | None, Body()] = None,
) -> Any:
    client = _resolve_client(provider)
    if isinstance(client, JSONResponse):
        return client
    target = _target(request.date if request is not None else None, now)
    try:
        result = run_brief(conn, client, target, now)
    except CoachBudgetError as exc:
        return _guard_error(exc)
    except CoachUpstreamError as exc:
        return _error(503, exc.code, str(exc))
    return BriefResponse(
        card=FeedCardOut.from_card(result.card),
        usage=_usage_out(result.model, result.usage),
    )

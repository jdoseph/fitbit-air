"""Haiku 5.5 cost math, America/Chicago time helpers, token estimator and budget guards."""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from fitbit_air.coach_models import BudgetStatus, FeedCard

# --- Verified Anthropic constants ------------------------------------------------------
# https://platform.claude.com/docs/en/about-claude/pricing
# https://platform.claude.com/docs/en/models/haiku-5-5/overview

MODEL_ID = "claude-haiku-5-5"
# <= 100K-token prompt rates. Prompts > 100K jump 5x ($0.50 in / $2.50 out), so every
# prompt MUST stay < 100,000 tokens.
INPUT_RATE_USD_PER_MTOK = 0.10
OUTPUT_RATE_USD_PER_MTOK = 0.50
MONTHLY_BUDGET_CAP_USD = 5.00
DAILY_COACH_CALL_LIMIT = 20
PROMPT_TOKEN_HARD_LIMIT = 100_000
PROMPT_TOKEN_TARGET = 30_000
MAX_OUTPUT_TOKENS = 4096
CHICAGO_TZ = ZoneInfo("America/Chicago")
BUDGET_PAUSED_PHRASE = "coach paused: budget reached"


# --- Time helpers --------------------------------------------------------------------


def utc_now() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def to_utc_iso(dt: datetime) -> str:
    """Fixed-width ``YYYY-MM-DDTHH:MM:SSZ`` UTC timestamp."""
    return _aware(dt).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_chicago(dt: datetime) -> datetime:
    return _aware(dt).astimezone(CHICAGO_TZ)


def chicago_month_key(dt: datetime) -> str:
    return to_chicago(dt).strftime("%Y-%m")


def chicago_date_key(dt: datetime) -> str:
    return to_chicago(dt).strftime("%Y-%m-%d")


def chicago_today(dt: datetime) -> date:
    return to_chicago(dt).date()


# --- Cost & token math ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UsageCost:
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int
    thinking_tokens: int
    cost_usd: float


def compute_cost_usd(
    input_tokens: int,
    output_tokens: int,
    cache_creation_input_tokens: int = 0,
    cache_read_input_tokens: int = 0,
    thinking_tokens: int = 0,
) -> float:
    """Unrounded USD cost at the verified <= 100K Haiku 5.5 rates."""
    billable_input_tokens = input_tokens + cache_creation_input_tokens + cache_read_input_tokens
    billable_output_tokens = output_tokens + thinking_tokens
    return (
        billable_input_tokens * INPUT_RATE_USD_PER_MTOK
        + billable_output_tokens * OUTPUT_RATE_USD_PER_MTOK
    ) / 1_000_000.0


def _tok(usage: Any, name: str) -> int:
    value = getattr(usage, name, None)
    return 0 if value is None else int(value)


def usage_cost(usage: Any) -> UsageCost:
    """Extract token counts from an SDK ``response.usage`` (missing/None -> 0) and price them."""
    counts = {
        name: _tok(usage, name)
        for name in (
            "input_tokens",
            "output_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
            "thinking_tokens",
        )
    }
    return UsageCost(**counts, cost_usd=compute_cost_usd(**counts))


def estimate_prompt_tokens(system_prompt: str, user_prompt: str) -> int:
    """Conservative zero-network estimate: UTF-8 bytes / 3 plus 256 framing tokens."""
    total_bytes = len(system_prompt.encode("utf-8")) + len(user_prompt.encode("utf-8"))
    return 256 + math.ceil(total_bytes / 3)


# --- Errors -----------------------------------------------------------------------------


class CoachBudgetError(Exception):
    """Base class for pre-call guard refusals."""

    code: str = "budget_error"


class MonthlyBudgetReachedError(CoachBudgetError):
    code = "monthly_budget_reached"

    def __init__(self, card: FeedCard, month_spend_usd: float) -> None:
        super().__init__(BUDGET_PAUSED_PHRASE)
        self.card = card
        self.month_spend_usd = month_spend_usd


class DailyLimitReachedError(CoachBudgetError):
    code = "daily_limit_reached"

    def __init__(self, daily_calls: int, chicago_date: str) -> None:
        super().__init__(
            f"Daily coach call limit reached ({daily_calls}/{DAILY_COACH_CALL_LIMIT} calls on "
            f"{chicago_date}, America/Chicago). Try again tomorrow."
        )
        self.daily_calls = daily_calls


class PromptTooLargeError(CoachBudgetError):
    code = "prompt_too_large"

    def __init__(self, estimated_tokens: int) -> None:
        super().__init__(
            f"Estimated prompt size {estimated_tokens} tokens exceeds the "
            f"{PROMPT_TOKEN_HARD_LIMIT}-token limit."
        )
        self.estimated_tokens = estimated_tokens


# --- Guards ------------------------------------------------------------------------------


def budget_paused_body(month_key: str, month_spend: float) -> str:
    return (
        f"Monthly coach budget cap ($5.00 USD for {month_key}, America/Chicago) reached "
        f"(${month_spend:.2f} spent). coach paused: budget reached — resumes on the 1st of "
        "next month (America/Chicago)."
    )


def _pause(conn: sqlite3.Connection, month_key: str, day_key: str, spend: float, now: datetime):
    from fitbit_air import coach_db

    card = coach_db.ensure_budget_paused_card(
        conn, month_key, day_key, budget_paused_body(month_key, spend), now=now
    )
    return MonthlyBudgetReachedError(card=card, month_spend_usd=spend)


def enforce_pre_call(
    conn: sqlite3.Connection, system_prompt: str, user_prompt: str, now: datetime
) -> int:
    """Run all pre-call guards in spec order; return the estimated prompt tokens.

    Raises ``MonthlyBudgetReachedError``, ``DailyLimitReachedError`` or
    ``PromptTooLargeError`` without the client ever being called.
    """
    from fitbit_air import coach_db

    month_key = chicago_month_key(now)
    day_key = chicago_date_key(now)

    month_spend = coach_db.get_month_spend_usd(conn, month_key)
    if month_spend >= MONTHLY_BUDGET_CAP_USD:
        raise _pause(conn, month_key, day_key, month_spend, now)

    daily_calls = coach_db.get_daily_coach_call_count(conn, day_key)
    if daily_calls >= DAILY_COACH_CALL_LIMIT:
        raise DailyLimitReachedError(daily_calls, day_key)

    est_tokens = estimate_prompt_tokens(system_prompt, user_prompt)
    if est_tokens >= PROMPT_TOKEN_HARD_LIMIT:
        raise PromptTooLargeError(est_tokens)

    max_call_cost = compute_cost_usd(est_tokens, MAX_OUTPUT_TOKENS)
    if month_spend + max_call_cost > MONTHLY_BUDGET_CAP_USD:
        raise _pause(conn, month_key, day_key, month_spend, now)

    return est_tokens


def get_budget_status(conn: sqlite3.Connection, now: datetime) -> BudgetStatus:
    from fitbit_air import coach_db

    month_key = chicago_month_key(now)
    day_key = chicago_date_key(now)
    spend = coach_db.get_month_spend_usd(conn, month_key)
    paused = spend >= MONTHLY_BUDGET_CAP_USD or coach_db.has_budget_paused_card(conn, month_key)
    return BudgetStatus(
        chicago_month=month_key,
        month_spend_usd=spend,
        monthly_cap_usd=MONTHLY_BUDGET_CAP_USD,
        chicago_date=day_key,
        daily_calls_used=coach_db.get_daily_coach_call_count(conn, day_key),
        daily_call_limit=DAILY_COACH_CALL_LIMIT,
        paused=paused,
    )

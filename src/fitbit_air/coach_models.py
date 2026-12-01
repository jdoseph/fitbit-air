"""Coach records (frozen dataclasses) and Pydantic request/response schemas (Slice 6)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import BaseModel, field_validator

CardType = Literal["insight", "plan_change", "qa", "budget_paused"]
CARD_TYPES: tuple[str, ...] = ("insight", "plan_change", "qa", "budget_paused")

QUESTION_MAX_CHARS = 4000
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# --- Repository records ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CoachGoal:
    id: int
    title: str
    detail: str
    target_date: str | None
    status: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class CoachPlan:
    id: int
    title: str
    summary: str
    status: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class CoachConstraint:
    id: int
    kind: str
    description: str
    status: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class CoachNote:
    id: int
    note_date: str
    content: str
    source_card_id: int | None
    created_at: str


@dataclass(frozen=True, slots=True)
class FeedCard:
    id: int
    card_type: str
    title: str
    body: str
    question: str | None
    target_date: str | None
    chicago_month: str | None
    created_at: str


@dataclass(frozen=True, slots=True)
class UsageRecord:
    id: int
    source: str
    operation: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int
    thinking_tokens: int
    cost_usd: float
    chicago_date: str
    chicago_month: str
    created_at: str


@dataclass(frozen=True, slots=True)
class BudgetStatus:
    chicago_month: str
    month_spend_usd: float
    monthly_cap_usd: float
    chicago_date: str
    daily_calls_used: int
    daily_call_limit: int
    paused: bool


# --- Validation helpers ------------------------------------------------------------


def _validate_date(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
        raise ValueError("date must be formatted YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"invalid date: {value}") from exc
    return value


# --- API request schemas -------------------------------------------------------------


class AskRequest(BaseModel):
    question: str
    date: str | None = None

    @field_validator("question")
    @classmethod
    def _question_trimmed(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("question must not be blank")
        if len(trimmed) > QUESTION_MAX_CHARS:
            raise ValueError(f"question must be at most {QUESTION_MAX_CHARS} characters")
        return trimmed

    @field_validator("date")
    @classmethod
    def _date_format(cls, value: str | None) -> str | None:
        return _validate_date(value)


class BriefRequest(BaseModel):
    date: str | None = None

    @field_validator("date")
    @classmethod
    def _date_format(cls, value: str | None) -> str | None:
        return _validate_date(value)


# --- API response schemas ------------------------------------------------------------


class FeedCardOut(BaseModel):
    id: int
    card_type: str
    title: str
    body: str
    question: str | None
    target_date: str | None
    created_at: str

    @classmethod
    def from_card(cls, card: FeedCard) -> FeedCardOut:
        return cls(
            id=card.id,
            card_type=card.card_type,
            title=card.title,
            body=card.body,
            question=card.question,
            target_date=card.target_date,
            created_at=card.created_at,
        )


class BudgetOut(BaseModel):
    chicago_month: str
    month_spend_usd: float
    monthly_cap_usd: float
    chicago_date: str
    daily_calls_used: int
    daily_call_limit: int
    paused: bool


class FeedResponse(BaseModel):
    cards: list[FeedCardOut]
    budget: BudgetOut


class UsageOut(BaseModel):
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float


class AskResponse(BaseModel):
    question: str
    answer: str
    card: FeedCardOut
    plan_change_card: FeedCardOut | None
    usage: UsageOut


class BriefResponse(BaseModel):
    card: FeedCardOut
    usage: UsageOut

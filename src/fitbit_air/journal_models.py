"""Slice 7 journal record dataclasses and Pydantic API schemas."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, StrictBool

# --- Repository records ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class JournalTag:
    id: int
    slug: str
    display_name: str
    sort_order: int
    active: bool


@dataclass(frozen=True, slots=True)
class JournalEntryRecord:
    date: str
    tag_id: int
    value: int  # 1 = yes, 0 = no
    logged_at: str


# --- API schemas -------------------------------------------------------------------


class JournalTagOut(BaseModel):
    id: int
    slug: str
    display_name: str
    sort_order: int
    active: bool


class JournalTagsResponse(BaseModel):
    tags: list[JournalTagOut]


class JournalEntryOut(BaseModel):
    tag_id: int
    tag_slug: str
    display_name: str
    sort_order: int
    value: bool | None  # true = yes, false = no, null = not logged / skipped
    logged_at: str | None  # UTC ISO-8601 (YYYY-MM-DDTHH:MM:SSZ) or null


class JournalDayResponse(BaseModel):
    date: str  # YYYY-MM-DD (America/Chicago)
    entries: list[JournalEntryOut]


class JournalEntryUpsert(BaseModel):
    tag_slug: str
    value: StrictBool | None  # required; JSON true, false, or null


class JournalDayUpdate(BaseModel):
    date: str | None = None  # optional YYYY-MM-DD; defaults to today in America/Chicago
    entries: list[JournalEntryUpsert]


class MetricImpactOut(BaseModel):
    status: Literal["ok", "insufficient_data"]
    delta: float | None
    yes_mean: float | None
    no_mean: float | None
    yes_days: int
    no_days: int
    detail: str | None


class TagImpactOut(BaseModel):
    tag_id: int
    tag_slug: str
    display_name: str
    sort_order: int
    recovery: MetricImpactOut
    sleep: MetricImpactOut


class JournalImpactResponse(BaseModel):
    min_group_days: int  # 5
    window: str  # "all"
    impacts: list[TagImpactOut]

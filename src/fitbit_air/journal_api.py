"""Slice 7 ``/journal*`` routes, mounted onto ``fitbit_air.api.app`` via ``include_router``.

``fitbit_air.api`` is imported lazily inside helpers (never at module top level) so the
router can be included at the bottom of ``api.py`` without an import cycle, while still
honoring tests that monkeypatch ``api._now_utc`` / ``api._today``.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from fitbit_air import config, db, journal_db
from fitbit_air.auth import require_bearer_token
from fitbit_air.journal_impact import MIN_GROUP_DAYS, WINDOW, MetricImpactResult, compute_journal_impacts
from fitbit_air.journal_models import (
    JournalDayResponse,
    JournalDayUpdate,
    JournalEntryOut,
    JournalImpactResponse,
    JournalTagOut,
    JournalTagsResponse,
    MetricImpactOut,
    TagImpactOut,
)
from fitbit_air.timeutil import format_utc_iso

router = APIRouter(dependencies=[Depends(require_bearer_token)])


def get_db_path() -> str:
    return config.db_path()


def _now_utc() -> datetime:
    from fitbit_air import api

    return api._now_utc()


def _today() -> date:
    from fitbit_air import api

    return api._today()


def _parse_date(value: str | None) -> date:
    """Same rules as ``GET /today``: ``None`` -> today (America/Chicago); else strict YYYY-MM-DD."""
    from fitbit_air import api

    if value is None:
        return _today()
    return api._parse_target_date(value)


def _day_response(conn: sqlite3.Connection, day: date) -> JournalDayResponse:
    saved = journal_db.get_day_entries(conn, day)
    entries: list[JournalEntryOut] = []
    for tag in journal_db.list_tags(conn, active_only=True):
        rec = saved.get(tag.id)
        entries.append(
            JournalEntryOut(
                tag_id=tag.id,
                tag_slug=tag.slug,
                display_name=tag.display_name,
                sort_order=tag.sort_order,
                value=None if rec is None else bool(rec.value),
                logged_at=None if rec is None else rec.logged_at,
            )
        )
    return JournalDayResponse(date=day.isoformat(), entries=entries)


def _metric_out(m: MetricImpactResult) -> MetricImpactOut:
    return MetricImpactOut(
        status=m.status,
        delta=m.delta,
        yes_mean=m.yes_mean,
        no_mean=m.no_mean,
        yes_days=m.yes_days,
        no_days=m.no_days,
        detail=m.detail,
    )


@router.get("/journal/tags", response_model=JournalTagsResponse)
def get_journal_tags(db_path: Annotated[str, Depends(get_db_path)]) -> JournalTagsResponse:
    with closing(db.get_connection(db_path)) as conn:
        tags = journal_db.list_tags(conn, active_only=True)
    return JournalTagsResponse(
        tags=[
            JournalTagOut(
                id=t.id,
                slug=t.slug,
                display_name=t.display_name,
                sort_order=t.sort_order,
                active=t.active,
            )
            for t in tags
        ]
    )


@router.get("/journal", response_model=JournalDayResponse)
def get_journal_day(
    db_path: Annotated[str, Depends(get_db_path)],
    date_param: Annotated[
        str | None,
        Query(alias="date", description="Check-in day, YYYY-MM-DD (default: today in America/Chicago)"),
    ] = None,
) -> JournalDayResponse:
    day = _parse_date(date_param)
    with closing(db.get_connection(db_path)) as conn:
        return _day_response(conn, day)


@router.put("/journal", response_model=JournalDayResponse)
def put_journal_day(
    update: JournalDayUpdate, db_path: Annotated[str, Depends(get_db_path)]
) -> JournalDayResponse:
    day = _parse_date(update.date)
    with closing(db.get_connection(db_path)) as conn:
        tags = journal_db.get_tags_by_slug(conn, active_only=True)
        # Validate every entry before any write so a bad request never writes partial rows.
        seen: set[str] = set()
        updates: list[tuple[int, bool | None]] = []
        for entry in update.entries:
            slug = entry.tag_slug
            tag = tags.get(slug)
            if tag is None:
                raise HTTPException(status_code=400, detail=f"Unknown or inactive tag_slug: '{slug}'")
            if slug in seen:
                raise HTTPException(status_code=400, detail=f"Duplicate tag_slug in entries: '{slug}'")
            seen.add(slug)
            updates.append((tag.id, entry.value))
        if updates:
            journal_db.apply_day_updates(conn, day, updates, format_utc_iso(_now_utc()))
        return _day_response(conn, day)


@router.get("/journal/impact", response_model=JournalImpactResponse)
def get_journal_impact(db_path: Annotated[str, Depends(get_db_path)]) -> JournalImpactResponse:
    with closing(db.get_connection(db_path)) as conn:
        results = compute_journal_impacts(conn)
    return JournalImpactResponse(
        min_group_days=MIN_GROUP_DAYS,
        window=WINDOW,
        impacts=[
            TagImpactOut(
                tag_id=r.tag.id,
                tag_slug=r.tag.slug,
                display_name=r.tag.display_name,
                sort_order=r.tag.sort_order,
                recovery=_metric_out(r.recovery),
                sleep=_metric_out(r.sleep),
            )
            for r in results
        ],
    )

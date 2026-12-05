"""Bearer-authenticated ``GET /trends``, ``GET /reports/weekly`` and ``GET /reports/monthly``."""

from __future__ import annotations

from contextlib import closing
from dataclasses import asdict
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query

from fitbit_air import coach_client, db, reports_service, trends_db
from fitbit_air import trends_scoring as ts
from fitbit_air.auth import require_bearer_token
from fitbit_air.trends_models import TrendPointOut, TrendResponse, TrendSummaryOut, ReportResponse

router = APIRouter(dependencies=[Depends(require_bearer_token)])

MetricParam = Literal[
    "recovery",
    "readiness",
    "strain",
    "sleep_score",
    "sleep_duration",
    "hrv",
    "rhr",
    "azm",
    "steps",
    "workouts_count",
    "workouts_minutes",
    "vo2max",
]
RangeParam = Literal["week", "month", "6m"]

EndQuery = Annotated[
    str | None,
    Query(alias="end", description="Window end date, YYYY-MM-DD (default: today in America/Chicago)"),
]


def _api():  # noqa: ANN202
    """Lazy import: ``api.py`` includes this router at import time (avoid a cycle)."""
    from fitbit_air import api

    return api


def _db_path() -> str:
    return _api().get_db_path()


def get_report_client_provider() -> reports_service.ClientProvider:
    """Factory resolved lazily so client config errors degrade to ``summary_status="unavailable"``."""
    return lambda: coach_client.resolve_client_from_env()


# --- Assembly -----------------------------------------------------------------------------------


def build_trend(conn, metric: str, range_key: RangeParam, end_date) -> TrendResponse:  # noqa: ANN001
    spec = ts.TREND_METRICS[metric]
    start, end = ts.trend_window_bounds(end_date, range_key)
    daily = trends_db.compute_daily_metric_series(conn, metric, start, end)
    series = ts.build_trend_series(start, end, range_key, daily, decimals=spec.decimals)
    return TrendResponse(
        metric=spec.key,
        label=spec.label,
        unit=spec.unit,
        chart_type=spec.chart_type,
        range=series.range,
        granularity=series.granularity,
        start_date=series.start_date,
        end_date=series.end_date,
        status=series.status,
        detail=None if series.status == "ok" else ts.missing_data_detail(metric),
        summary=TrendSummaryOut(**asdict(series.summary)),
        points=[TrendPointOut(**asdict(p)) for p in series.points],
    )


# --- Routes ---------------------------------------------------------------------------------------


@router.get("/trends", response_model=TrendResponse)
def get_trends(
    db_path: Annotated[str, Depends(_db_path)],
    metric: Annotated[MetricParam, Query(description="Canonical trend metric key")],
    range_key: Annotated[RangeParam, Query(alias="range", description="week | month | 6m")],
    end: EndQuery = None,
) -> TrendResponse:
    end_date = _api()._parse_target_date(end)
    with closing(db.get_connection(db_path)) as conn:
        return build_trend(conn, metric, range_key, end_date)


def _report(
    period_type: ts.PeriodType,
    db_path: str,
    end: str | None,
    provider: reports_service.ClientProvider,
) -> ReportResponse:
    api = _api()
    end_date = api._parse_target_date(end)
    now = api._now_utc()
    with closing(db.get_connection(db_path)) as conn:
        return reports_service.build_report(conn, period_type, end_date, now, provider)


@router.get("/reports/weekly", response_model=ReportResponse)
def get_weekly_report(
    db_path: Annotated[str, Depends(_db_path)],
    provider: Annotated[reports_service.ClientProvider, Depends(get_report_client_provider)],
    end: EndQuery = None,
) -> ReportResponse:
    return _report("weekly", db_path, end, provider)


@router.get("/reports/monthly", response_model=ReportResponse)
def get_monthly_report(
    db_path: Annotated[str, Depends(_db_path)],
    provider: Annotated[reports_service.ClientProvider, Depends(get_report_client_provider)],
    end: EndQuery = None,
) -> ReportResponse:
    return _report("monthly", db_path, end, provider)

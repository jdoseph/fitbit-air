"""Google Health API v4 HTTP client (``:reconcile`` and ``:dailyRollUp`` only).

Targets ``https://health.googleapis.com`` exclusively. Follows ``nextPageToken``,
retries ``429``/``503``/``504`` with exponential backoff + jitter (injectable
sleep), and on ``401`` force-refreshes the OAuth token and retries once.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from fitbit_air.google_auth import GoogleTokenExpiredError, ensure_valid_access_token

BASE_URL = "https://health.googleapis.com"
DATA_TYPES_PATH = "/v4/users/me/dataTypes"

RETRY_STATUSES = frozenset({429, 503, 504})
MAX_RETRIES = 3
BACKOFF_BASE_S = 1.0
BACKOFF_MAX_S = 30.0
MAX_PAGES = 500
MAX_ROLLUP_DAYS = 14

SESSION_PAGE_SIZE = 25  # sleep / exercise: default and max
HEART_RATE_PAGE_SIZE = 10000
DAILY_PAGE_SIZE = 1440
ROLLUP_PAGE_SIZE = 14


class GoogleHealthApiError(RuntimeError):
    """Non-retryable (or retries exhausted) Google Health API failure."""

    def __init__(self, message: str, *, status_code: int | None = None, data_type: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.data_type = data_type


class GoogleHealthForbiddenError(GoogleHealthApiError):
    """HTTP 403 PERMISSION_DENIED (scope not granted / partial consent)."""


# --- Filter helpers (snake_case prefixes; kebab-case stays in the URL path) -----------------
#
# Grammar source of truth: https://developers.google.com/health/filters
#   * AIP-160 filters; ONLY two comparators: ``>=`` (inclusive lower) and ``<`` (exclusive
#     upper). ``<=``, ``>`` or ``=`` -> HTTP 400 INVALID_DATA_POINT_FILTER_RESTRICTION_COMPARATOR.
#   * Bounds combine with ``AND`` only; never mix physical and civil bounds in one filter.
#   * Physical time literals: RFC 3339 ending in ``Z`` or a UTC offset.
#   * Civil time literals: ``YYYY-MM-DD`` or ``YYYY-MM-DDTHH:mm:ss`` (no ``Z``).
#   * Documented fields: Daily -> ``{type}.date``; Sleep -> ``sleep.interval.end_time`` /
#     ``civil_end_time``; Exercise -> ``exercise.interval.civil_start_time`` ONLY;
#     Sample (heart-rate) -> ``{type}.sample_time.physical_time`` / ``civil_time``.


def filter_prefix(data_type: str) -> str:
    return data_type.replace("-", "_")


def format_utc(dt: datetime) -> str:
    """RFC 3339 UTC timestamp, ``YYYY-MM-DDTHH:MM:SSZ`` (milliseconds kept if present)."""
    dt = dt.astimezone(UTC)
    base = dt.strftime("%Y-%m-%dT%H:%M:%S")
    if dt.microsecond:
        base += f".{dt.microsecond // 1000:03d}"
    return base + "Z"


def civil_date_range_filter(field: str, start: date, end: date) -> str:
    """Closed-open civil-date filter covering the inclusive dates ``start..end``.

    See https://developers.google.com/health/filters (only ``>=`` / ``<`` are legal).
    """
    upper = end + timedelta(days=1)
    return f'{field} >= "{start.isoformat()}" AND {field} < "{upper.isoformat()}"'


def daily_date_filter(data_type: str, start: date, end: date) -> str:
    """Daily record types filter on ``{snake}.date`` (https://developers.google.com/health/filters)."""
    return civil_date_range_filter(f"{filter_prefix(data_type)}.date", start, end)


def time_range_filter(field: str, start_utc: datetime, end_utc: datetime) -> str:
    """Closed-open physical-time filter (https://developers.google.com/health/filters)."""
    return f'{field} >= "{format_utc(start_utc)}" AND {field} < "{format_utc(end_utc)}"'


def sleep_filter(start_utc: datetime, end_utc: datetime) -> str:
    # `sleep` only supports filtering by interval END time (physical or civil).
    return time_range_filter("sleep.interval.end_time", start_utc, end_utc)


def exercise_filter(start: date, end: date) -> str:
    """Inclusive local dates ``start..end`` on ``exercise.interval.civil_start_time``.

    Exercise only documents the civil start-time field
    (https://developers.google.com/health/filters), so the bounds are civil dates.
    """
    return civil_date_range_filter("exercise.interval.civil_start_time", start, end)


def heart_rate_filter(start_utc: datetime, end_utc: datetime) -> str:
    return time_range_filter("heart_rate.sample_time.physical_time", start_utc, end_utc)


def civil_date(d: date) -> dict[str, int]:
    """``google.type.Date`` JSON (``{year, month, day}``)."""
    return {"year": d.year, "month": d.month, "day": d.day}


def civil_date_time(d: date) -> dict[str, Any]:
    """``CivilDateTime`` JSON at local midnight of ``d``.

    ``:dailyRollUp`` ``range`` is a ``CivilTimeInterval`` whose ``start`` / ``end`` are
    ``CivilDateTime`` (``{"date": Date, "time": TimeOfDay}``), not a flat ``Date``. See
    https://developers.google.com/health/reference/rest/v4/users.dataTypes.dataPoints and the
    ``:dailyRollUp`` example in https://developers.google.com/health/filters.
    """
    return {"date": civil_date(d), "time": {"hours": 0, "minutes": 0, "seconds": 0, "nanos": 0}}


# --- Client -------------------------------------------------------------------------------------


class GoogleHealthClient:
    def __init__(
        self,
        http_client: httpx.Client,
        *,
        token_path: Path | str | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        jitter_fn: Callable[[], float] = random.random,
        base_url: str = BASE_URL,
    ) -> None:
        self._http = http_client
        self._token_path = token_path
        self._sleep = sleep_fn
        self._jitter = jitter_fn
        self._base_url = base_url.rstrip("/")
        self._access_token: str | None = None

    # -- auth --
    def authenticate(self, *, force_refresh: bool = False) -> str:
        self._access_token = ensure_valid_access_token(
            token_path=self._token_path, http_client=self._http, force_refresh=force_refresh
        )
        return self._access_token

    def _url(self, data_type: str, method: str) -> str:
        return f"{self._base_url}{DATA_TYPES_PATH}/{data_type}/dataPoints:{method}"

    def _backoff(self, attempt: int, response: httpx.Response | None) -> float:
        if response is not None:
            retry_after = response.headers.get("Retry-After")
            if retry_after and retry_after.strip().isdigit():
                return min(float(retry_after.strip()), BACKOFF_MAX_S)
        return min(BACKOFF_BASE_S * (2**attempt), BACKOFF_MAX_S) + self._jitter()

    def _request(
        self,
        method: str,
        url: str,
        data_type: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self._access_token is None:
            self.authenticate()
        refreshed = False
        attempt = 0
        while True:
            response: httpx.Response | None
            try:
                response = self._http.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers={"Authorization": f"Bearer {self._access_token}"},
                )
            except httpx.TransportError as exc:
                if attempt >= MAX_RETRIES:
                    raise GoogleHealthApiError(
                        f"Network error calling Google Health ({data_type}): {type(exc).__name__}",
                        data_type=data_type,
                    ) from exc
                self._sleep(self._backoff(attempt, None))
                attempt += 1
                continue

            status = response.status_code
            if status == 401:
                if refreshed:
                    raise GoogleTokenExpiredError(
                        "Google Health API rejected the refreshed access token (HTTP 401). "
                        "Re-authorize at /auth/google/start (GCP Testing-mode tokens expire after 7 days)."
                    )
                self.authenticate(force_refresh=True)
                refreshed = True
                continue
            if status in RETRY_STATUSES:
                if attempt >= MAX_RETRIES:
                    raise GoogleHealthApiError(
                        f"Google Health {data_type} request failed after {MAX_RETRIES} retries "
                        f"(HTTP {status}).",
                        status_code=status,
                        data_type=data_type,
                    )
                self._sleep(self._backoff(attempt, response))
                attempt += 1
                continue
            if status == 403:
                raise GoogleHealthForbiddenError(
                    f"Google Health denied access to {data_type} (HTTP 403 PERMISSION_DENIED); "
                    "the matching scope was probably not granted.",
                    status_code=403,
                    data_type=data_type,
                )
            if not 200 <= status < 300:
                raise GoogleHealthApiError(
                    f"Google Health {data_type} request failed (HTTP {status}): {_error_message(response)}",
                    status_code=status,
                    data_type=data_type,
                )
            try:
                body = response.json()
            except ValueError as exc:
                raise GoogleHealthApiError(
                    f"Google Health {data_type} returned invalid JSON.", status_code=status, data_type=data_type
                ) from exc
            return body if isinstance(body, dict) else {}

    # -- methods --
    def reconcile(self, data_type: str, *, filter: str, page_size: int) -> list[dict[str, Any]]:
        """``GET .../dataPoints:reconcile``, following ``nextPageToken`` (capped)."""
        url = self._url(data_type, "reconcile")
        points: list[dict[str, Any]] = []
        token: str | None = None
        for _ in range(MAX_PAGES):
            params: dict[str, Any] = {"filter": filter, "pageSize": page_size}
            if token:
                params["pageToken"] = token
            body = self._request("GET", url, data_type, params=params)
            points.extend(p for p in body.get("dataPoints") or [] if isinstance(p, dict))
            token = body.get("nextPageToken") or None
            if not token:
                return points
        raise GoogleHealthApiError(
            f"Google Health {data_type} pagination exceeded {MAX_PAGES} pages.", data_type=data_type
        )

    def daily_rollup(self, data_type: str, start: date, end: date) -> list[dict[str, Any]]:
        """``POST .../dataPoints:dailyRollUp`` over inclusive local dates in <= 14-day chunks."""
        url = self._url(data_type, "dailyRollUp")
        points: list[dict[str, Any]] = []
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(chunk_start + timedelta(days=MAX_ROLLUP_DAYS - 1), end)
            token: str | None = None
            for _ in range(MAX_PAGES):
                body: dict[str, Any] = {
                    "range": {
                        # Closed-open CivilTimeInterval of CivilDateTime (see civil_date_time).
                        "start": civil_date_time(chunk_start),
                        "end": civil_date_time(chunk_end + timedelta(days=1)),
                    },
                    "windowSizeDays": 1,
                    "pageSize": ROLLUP_PAGE_SIZE,
                }
                if token:
                    body["pageToken"] = token
                resp = self._request("POST", url, data_type, json_body=body)
                points.extend(p for p in resp.get("rollupDataPoints") or [] if isinstance(p, dict))
                token = resp.get("nextPageToken") or None
                if not token:
                    break
            else:
                raise GoogleHealthApiError(
                    f"Google Health {data_type} pagination exceeded {MAX_PAGES} pages.", data_type=data_type
                )
            chunk_start = chunk_end + timedelta(days=1)
        return points


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return "no details"
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        err = body["error"]
        return str(err.get("message") or err.get("status") or "no details")[:300]
    return "no details"

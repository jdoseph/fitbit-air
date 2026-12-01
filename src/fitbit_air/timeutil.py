"""``America/Chicago`` clock helpers and UTC ISO-8601 formatting/parsing.

Every time-sensitive operation uses :data:`APP_TZ`, never the host's local ``TZ``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

APP_TIMEZONE_NAME = "America/Chicago"
APP_TZ = ZoneInfo(APP_TIMEZONE_NAME)

Clock = Callable[[], datetime]


def _ensure_aware_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("naive datetimes are not allowed; attach a timezone")
    return dt.astimezone(UTC)


def now_utc(clock: Clock | None = None) -> datetime:
    """Current time as an aware UTC datetime (``clock`` overrides the system clock)."""
    return _ensure_aware_utc(clock() if clock is not None else datetime.now(UTC))


def now_chicago(clock: Clock | None = None) -> datetime:
    return now_utc(clock).astimezone(APP_TZ)


def today_chicago(clock: Clock | None = None) -> date:
    return now_chicago(clock).date()


def format_utc_iso(dt: datetime) -> str:
    """Whole-second UTC ISO-8601 string, e.g. ``2026-03-01T13:00:00Z``."""
    return _ensure_aware_utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc_iso(s: str) -> datetime:
    """Parse an ISO-8601 timestamp (``Z`` or offset suffix) into an aware UTC datetime."""
    value = s.strip()
    if value.endswith(("Z", "z")):
        value = value[:-1] + "+00:00"
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)

"""Shared station opening-hours helpers."""

from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

from mazda_fuel_advisor.models import ensure_utc

_WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def minutes_until_close(
    hours: dict[str, str] | None,
    now: datetime,
    tz_name: str,
) -> int | None:
    """Return integer minutes until close if station is open at `now`, else None."""
    if not hours:
        return None
    local_now = ensure_utc(now).astimezone(ZoneInfo(tz_name))
    day_key = _WEEKDAY_KEYS[local_now.weekday()]
    span = hours.get(day_key)
    if not span or "-" not in span:
        return None

    open_str, close_str = span.split("-", 1)
    open_h, open_m = (int(p) for p in open_str.strip().split(":"))
    close_h, close_m = (int(p) for p in close_str.strip().split(":"))

    open_dt = local_now.replace(hour=open_h, minute=open_m, second=0, microsecond=0)
    close_dt = local_now.replace(hour=close_h, minute=close_m, second=0, microsecond=0)
    if close_dt <= open_dt:
        # Handle midnight or overnight closing if ever configured.
        return None

    if open_dt <= local_now < close_dt:
        return int((close_dt - local_now).total_seconds() // 60)
    return None


def is_station_open(
    hours: dict[str, str] | None,
    now: datetime,
    tz_name: str,
) -> bool | None:
    """Return True/False if hours are known, or None if hours are unknown."""
    if hours is None:
        return None
    return minutes_until_close(hours, now, tz_name) is not None

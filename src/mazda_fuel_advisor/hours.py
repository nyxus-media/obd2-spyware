"""Shared station opening-hours helpers."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from mazda_fuel_advisor.models import ensure_utc

_WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _parse_hhmm(raw: str) -> tuple[int, int]:
    hour_s, min_s = raw.strip().split(":", 1)
    hour = int(hour_s)
    minute = int(min_s)
    if hour == 24 and minute == 0:
        return 24, 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Invalid HH:MM time: {raw!r}")
    return hour, minute


def _parse_span(span: str | None) -> tuple[tuple[int, int], tuple[int, int]] | None:
    if not span or "-" not in span:
        return None
    open_str, close_str = span.split("-", 1)
    return _parse_hhmm(open_str), _parse_hhmm(close_str)


def minutes_until_close(
    hours: dict[str, str] | None,
    now: datetime,
    tz_name: str,
) -> int | None:
    """Return integer minutes until close if station is open at `now`, else None."""
    if not hours:
        return None
    local_now = ensure_utc(now).astimezone(ZoneInfo(tz_name))
    day_idx = local_now.weekday()

    # Check yesterday's overnight spillover into today's early morning first.
    prev_span = _parse_span(hours.get(_WEEKDAY_KEYS[(day_idx - 1) % 7]))
    if prev_span is not None:
        (prev_open_h, prev_open_m), (prev_close_h, prev_close_m) = prev_span
        if (prev_close_h, prev_close_m) < (24, 0) and (
            prev_close_h,
            prev_close_m,
        ) <= (prev_open_h, prev_open_m):
            if (prev_close_h, prev_close_m) != (0, 0):
                spill_close_dt = local_now.replace(
                    hour=prev_close_h, minute=prev_close_m, second=0, microsecond=0
                )
                if local_now < spill_close_dt:
                    return int((spill_close_dt - local_now).total_seconds() // 60)

    span = _parse_span(hours.get(_WEEKDAY_KEYS[day_idx]))
    if span is None:
        return None
    (open_h, open_m), (close_h, close_m) = span
    if open_h == 24:
        return None

    open_dt = local_now.replace(hour=open_h, minute=open_m, second=0, microsecond=0)
    if close_h == 24 and close_m == 0:
        close_dt = local_now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    else:
        close_dt = local_now.replace(hour=close_h, minute=close_m, second=0, microsecond=0)
        if close_dt <= open_dt:
            close_dt += timedelta(days=1)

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

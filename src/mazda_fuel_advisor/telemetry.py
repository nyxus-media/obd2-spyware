"""Telemetry signal smoothing, range estimation, and alert hysteresis."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Sequence
from zoneinfo import ZoneInfo

from mazda_fuel_advisor.config import AppConfig
from mazda_fuel_advisor.hours import minutes_until_close
from mazda_fuel_advisor.models import (
    AlertLevel,
    AlertState,
    TelemetryEvaluation,
    TelemetryReading,
    ensure_utc,
)

_EARTH_RADIUS_MILES = 3958.7613


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in miles between two WGS84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return _EARTH_RADIUS_MILES * c


def evaluate_telemetry(
    reading: TelemetryReading,
    history: Sequence[TelemetryReading],
    alert_state: AlertState,
    config: AppConfig,
    mpg: float,
    now: datetime | None = None,
) -> TelemetryEvaluation:
    """Evaluate a fuel telemetry reading against recent history and alert state."""
    ref_now = ensure_utc(now) if now is not None else reading.timestamp
    max_age = timedelta(minutes=config.smoothing.max_reading_age_minutes)
    if (ref_now - reading.timestamp) > max_age:
        estimated_range = (reading.fuel_pct / 100.0) * config.vehicle.tank_gallons * mpg
        return TelemetryEvaluation(
            smoothed_fuel_pct=reading.fuel_pct,
            estimated_range_miles=estimated_range,
            mpg_used=mpg,
            new_state=alert_state,
            should_notify=False,
            staleness_ignored=True,
            refuel_detected=False,
            reason="stale_reading",
        )

    window_start = reading.timestamp - timedelta(minutes=config.smoothing.window_minutes)
    window_readings = [
        r for r in history if window_start <= r.timestamp <= reading.timestamp
    ]
    window_readings.append(reading)

    gap = (
        (reading.timestamp - alert_state.last_reading_at)
        if alert_state.last_reading_at is not None
        else None
    )
    has_gap = gap is not None and gap > timedelta(minutes=config.smoothing.window_minutes)
    readings_since_gap = 1 if has_gap else alert_state.readings_since_gap + 1

    refuel_detected = (
        alert_state.last_smoothed_fuel_pct is not None
        and (reading.fuel_pct - alert_state.last_smoothed_fuel_pct)
        >= config.alerts.refuel_jump_pct
    )
    if refuel_detected:
        # Exclude pre-refuel history so the moving average jumps cleanly to the new tank level.
        smoothed_pct = reading.fuel_pct
    else:
        raw_smoothed_pct = sum(r.fuel_pct for r in window_readings) / len(window_readings)
        is_short_stop_warmup = (
            gap is not None
            and gap <= timedelta(minutes=config.smoothing.short_stop_gap_minutes)
            and readings_since_gap < config.smoothing.min_readings_after_gap
            and alert_state.last_smoothed_fuel_pct is not None
        )
        if is_short_stop_warmup:
            smoothed_pct = (alert_state.last_smoothed_fuel_pct + raw_smoothed_pct) / 2.0
        else:
            smoothed_pct = raw_smoothed_pct

    estimated_range = (smoothed_pct / 100.0) * config.vehicle.tank_gallons * mpg

    is_critical = (
        smoothed_pct <= config.alerts.critical_fuel_pct
        or estimated_range <= config.alerts.critical_range_miles
    )
    is_low = (
        smoothed_pct <= config.alerts.low_fuel_pct
        or estimated_range <= config.alerts.low_range_miles
    )
    new_level = alert_state.level
    should_notify = False
    last_alert_at = alert_state.last_alert_at
    last_alert_lat = alert_state.last_alert_lat
    last_alert_lon = alert_state.last_alert_lon
    reason = "ok"

    if refuel_detected or (
        alert_state.level != AlertLevel.OK
        and smoothed_pct > config.alerts.reset_fuel_pct
    ):
        new_level = AlertLevel.OK
        last_alert_at = None
        last_alert_lat = None
        last_alert_lon = None
        reason = "refuel_detected" if refuel_detected else "reset_to_ok"
    elif readings_since_gap >= config.smoothing.min_readings_after_gap:
        if is_critical:
            if alert_state.level != AlertLevel.CRITICAL:
                new_level = AlertLevel.CRITICAL
                should_notify = True
                reason = "entered_critical"
            elif alert_state.last_alert_at is None or (
                reading.timestamp - alert_state.last_alert_at
                >= timedelta(minutes=config.alerts.critical_cooldown_minutes)
            ):
                should_notify = True
                reason = "critical_cooldown_elapsed"
        elif alert_state.level == AlertLevel.OK and is_low:
            new_level = AlertLevel.LOW
            should_notify = True
            reason = "entered_low"
        elif alert_state.level == AlertLevel.LOW:
            time_elapsed = (
                alert_state.last_alert_at is None
                or (reading.timestamp - alert_state.last_alert_at)
                >= timedelta(minutes=config.alerts.low_cooldown_minutes)
            )
            moved_far = (
                alert_state.last_alert_lat is not None
                and alert_state.last_alert_lon is not None
                and haversine_miles(
                    alert_state.last_alert_lat,
                    alert_state.last_alert_lon,
                    reading.lat,
                    reading.lon,
                )
                > config.alerts.low_retrigger_distance_miles
            )
            if time_elapsed or moved_far:
                should_notify = True
                reason = "low_retrigger"

    if should_notify:
        last_alert_at = reading.timestamp
        last_alert_lat = reading.lat
        last_alert_lon = reading.lon

    opportunity_station_id: str | None = None
    opportunity_minutes_to_close: int | None = None
    last_costco_date = alert_state.last_costco_closing_alert_date

    if (
        config.costco_closing.enabled
        and readings_since_gap >= config.smoothing.min_readings_after_gap
        and not should_notify
        and new_level == AlertLevel.OK
        and not refuel_detected
        and smoothed_pct <= config.costco_closing.max_fuel_pct
    ):
        local_date = (
            reading.timestamp.astimezone(ZoneInfo(config.vehicle.timezone))
            .date()
            .isoformat()
        )
        if last_costco_date != local_date:
            for station in config.pinned_stations:
                if not station.is_costco:
                    continue
                dist = haversine_miles(
                    reading.lat, reading.lon, station.lat, station.lon
                )
                if dist > config.costco_closing.max_distance_miles:
                    continue
                mins_left = minutes_until_close(
                    station.hours, reading.timestamp, config.vehicle.timezone
                )
                if (
                    mins_left is not None
                    and config.costco_closing.min_minutes_before_close
                    <= mins_left
                    <= config.costco_closing.max_minutes_before_close
                ):
                    should_notify = True
                    reason = "costco_closing_soon"
                    opportunity_station_id = station.place_id
                    opportunity_minutes_to_close = mins_left
                    last_costco_date = local_date
                    break

    next_state = AlertState(
        level=new_level,
        last_alert_at=last_alert_at,
        last_alert_lat=last_alert_lat,
        last_alert_lon=last_alert_lon,
        readings_since_gap=readings_since_gap,
        last_reading_at=reading.timestamp,
        last_smoothed_fuel_pct=smoothed_pct,
        last_costco_closing_alert_date=last_costco_date,
    )

    return TelemetryEvaluation(
        smoothed_fuel_pct=smoothed_pct,
        estimated_range_miles=estimated_range,
        mpg_used=mpg,
        new_state=next_state,
        should_notify=should_notify,
        staleness_ignored=False,
        refuel_detected=refuel_detected,
        reason=reason,
        opportunity_station_id=opportunity_station_id,
        opportunity_minutes_to_close=opportunity_minutes_to_close,
    )

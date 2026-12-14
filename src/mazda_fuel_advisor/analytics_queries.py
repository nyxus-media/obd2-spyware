"""Shared query and aggregation layer for FastAPI /api/v1/* and Antigravity MCP tools."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

from mazda_fuel_advisor.config import AppConfig, RuntimeSettings
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.earnings_analytics import _cluster_shifts
from mazda_fuel_advisor.models import (
    TelemetryReading,
    TripSummary,
    ensure_utc,
)
from mazda_fuel_advisor.trip_analytics import (
    compute_calibration_factor,
    compute_open_tank_obd_summary,
    compute_refuel_obd_comparisons,
    evaluate_vehicle_health,
    segment_trips_and_cycles,
)


def resolve_home_geofence(settings: RuntimeSettings) -> tuple[float, float, float] | None:
    """Return (home_lat, home_lon, home_radius_miles) if configured in .env."""
    if settings.home_lat is not None and settings.home_lon is not None:
        return (settings.home_lat, settings.home_lon, settings.home_radius_miles)
    return None


def _load_reconciled_shifts(
    store: FuelAdvisorStore,
    config: AppConfig,
    since: datetime,
    until: datetime,
) -> list[tuple[datetime, datetime]]:
    statements = store.list_weekly_statements(limit=12)
    windows: list[tuple[datetime, datetime]] = []
    for stmt in statements:
        if stmt.period_end_utc < since or stmt.period_start_utc > until:
            continue
        for sh in _cluster_shifts(stmt.transactions, config.earnings.shift_gap_minutes):
            windows.append((sh["start_utc"], sh["end_utc"]))
    return windows


def _lookup_cached_elevations(
    store: FuelAdvisorStore, telemetry: Sequence[TelemetryReading]
) -> dict[datetime, float]:
    out: dict[datetime, float] = {}
    for pt in telemetry:
        elev = store.get_cached_elevation(pt.lat, pt.lon)
        if elev is not None:
            out[pt.timestamp] = elev
    return out


def _attach_cached_weather(
    store: FuelAdvisorStore,
    trips: Sequence[TripSummary],
    station_or_grid: str = "default_grid",
) -> list[TripSummary]:
    enriched: list[TripSummary] = []
    for t in trips:
        hour_utc = t.start_utc.replace(minute=0, second=0, microsecond=0)
        wx = store.get_cached_weather(hour_utc, station_or_grid)
        if wx is None:
            enriched.append(t)
        else:
            enriched.append(
                t.model_copy(
                    update={
                        "weather_temp_c": wx.temp_c,
                        "weather_precip_mm": wx.precip_mm,
                        "weather_wind_kph": wx.wind_kph,
                    }
                )
            )
    return enriched


def _compute_trips_and_calibration(
    store: FuelAdvisorStore,
    config: AppConfig,
    days: int,
    home_geofence: tuple[float, float, float] | None,
    as_of: datetime,
) -> tuple[list[TripSummary], Any, list[TelemetryReading]]:
    now_utc = ensure_utc(as_of)
    since = now_utc - timedelta(days=max(1, days))
    refuels = store.get_refuels_between()
    telemetry = store.get_telemetry_between(since, now_utc, include_stale=False)
    # Calibration uses up to 90 days of telemetry so rolling full-tank windows stay populated.
    cal_since = min(since, now_utc - timedelta(days=90))
    cal_tel = (
        telemetry
        if cal_since == since
        else store.get_telemetry_between(cal_since, now_utc, include_stale=False)
    )
    calibration = compute_calibration_factor(refuels, cal_tel, config)
    samples = store.get_companion_samples_between(since, now_utc)
    shifts = _load_reconciled_shifts(store, config, since, now_utc)
    visits = store.get_timeline_visits_between(since, now_utc)
    elevations = _lookup_cached_elevations(store, telemetry)
    aliases = store.get_place_aliases()

    trips = segment_trips_and_cycles(
        telemetry=telemetry,
        companion_samples=samples,
        shifts=shifts,
        timeline_visits=visits,
        home_geofence=home_geofence,
        elevations_by_ts=elevations,
        calibration_factor=calibration.calibration_factor,
        config=config,
        place_aliases=aliases,
    )
    trips = _attach_cached_weather(store, trips)
    return (trips, calibration, telemetry)


def build_trips_report(
    store: FuelAdvisorStore,
    config: AppConfig,
    days: int = 30,
    category: str | None = None,
    home_geofence: tuple[float, float, float] | None = None,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Return segmented trips newest-first alongside active MAF calibration."""
    now_utc = ensure_utc(as_of) if as_of is not None else datetime.now(timezone.utc)
    trips, calibration, _ = _compute_trips_and_calibration(
        store, config, days=days, home_geofence=home_geofence, as_of=now_utc
    )
    if category:
        trips = [t for t in trips if t.trip_category.value == category]
    trips_sorted = sorted(trips, key=lambda t: t.start_utc, reverse=True)
    return {
        "calibration": calibration.model_dump(mode="json"),
        "total_trips": len(trips_sorted),
        "trips": [t.model_dump(mode="json") for t in trips_sorted],
    }


def build_trip_detail(
    store: FuelAdvisorStore,
    config: AppConfig,
    start_utc: datetime,
    home_geofence: tuple[float, float, float] | None = None,
    as_of: datetime | None = None,
) -> dict[str, Any] | None:
    """Return a single TripSummary plus route points with cached elevations for map rendering."""
    target = ensure_utc(start_utc)
    now_utc = ensure_utc(as_of) if as_of is not None else max(
        datetime.now(timezone.utc), target + timedelta(minutes=1)
    )
    days_back = max(1, int((now_utc - target).total_seconds() // 86400) + 2)
    trips, _, telemetry = _compute_trips_and_calibration(
        store, config, days=days_back, home_geofence=home_geofence, as_of=now_utc
    )
    matched = next(
        (t for t in trips if abs((t.start_utc - target).total_seconds()) <= 2.0),
        None,
    )
    if matched is None:
        return None

    route_points = [
        {
            "timestamp": pt.timestamp.isoformat(),
            "lat": pt.lat,
            "lon": pt.lon,
            "speed_mph": pt.speed_mph,
            "elevation_m": store.get_cached_elevation(pt.lat, pt.lon),
            "coolant_temp_c": pt.coolant_temp_c,
            "maf_gps": pt.maf_gps,
        }
        for pt in telemetry
        if matched.start_utc <= pt.timestamp <= matched.end_utc
    ]
    return {
        "trip": matched.model_dump(mode="json"),
        "route_points": route_points,
    }


def build_efficiency_breakdown(
    store: FuelAdvisorStore,
    config: AppConfig,
    days: int = 30,
    home_geofence: tuple[float, float, float] | None = None,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Aggregate fuel-burn decomposition across speed bands, trip categories, and weather."""
    now_utc = ensure_utc(as_of) if as_of is not None else datetime.now(timezone.utc)
    trips, calibration, _ = _compute_trips_and_calibration(
        store, config, days=days, home_geofence=home_geofence, as_of=now_utc
    )

    by_band: dict[str, dict[str, float]] = {}
    by_cat: dict[str, dict[str, Any]] = {}
    tot_miles = tot_gal = tot_idle_gal = tot_idle_sec = tot_cold_gal = tot_mov_gal = tot_climb = 0.0
    tot_restarts = tot_cold_starts = 0
    weather_points: list[dict[str, Any]] = []

    for t in trips:
        tot_miles += t.distance_miles
        tot_gal += t.fuel_gallons
        tot_idle_gal += t.idle_gallons
        tot_idle_sec += t.idle_seconds
        tot_cold_gal += t.cold_start_gallons
        tot_mov_gal += t.moving_gallons
        tot_climb += t.climb_meters
        tot_restarts += t.restart_count
        tot_cold_starts += t.cold_start_count

        cat_key = t.trip_category.value
        cat_slot = by_cat.setdefault(
            cat_key,
            {
                "trips": 0,
                "miles": 0.0,
                "gallons": 0.0,
                "idle_gallons": 0.0,
                "cold_start_gallons": 0.0,
            },
        )
        cat_slot["trips"] += 1
        cat_slot["miles"] += t.distance_miles
        cat_slot["gallons"] += t.fuel_gallons
        cat_slot["idle_gallons"] += t.idle_gallons
        cat_slot["cold_start_gallons"] += t.cold_start_gallons

        for sb in t.speed_bands:
            b_slot = by_band.setdefault(
                sb.band, {"miles": 0.0, "gallons": 0.0, "seconds": 0.0}
            )
            b_slot["miles"] += sb.miles
            b_slot["gallons"] += sb.gallons
            b_slot["seconds"] += sb.seconds

        if t.weather_temp_c is not None:
            weather_points.append(
                {
                    "start_utc": t.start_utc.isoformat(),
                    "temp_c": t.weather_temp_c,
                    "precip_mm": t.weather_precip_mm,
                    "wind_kph": t.weather_wind_kph,
                    "mpg": t.mpg,
                    "miles": t.distance_miles,
                }
            )

    band_out = {
        k: {
            "miles": round(v["miles"], 2),
            "gallons": round(v["gallons"], 4),
            "mpg": round(v["miles"] / v["gallons"], 2) if v["gallons"] > 0 else None,
            "seconds": round(v["seconds"], 1),
        }
        for k, v in sorted(by_band.items())
    }
    cat_out = {
        k: {
            "trips": v["trips"],
            "miles": round(v["miles"], 2),
            "gallons": round(v["gallons"], 4),
            "mpg": round(v["miles"] / v["gallons"], 2) if v["gallons"] > 0 else None,
            "idle_gallons": round(v["idle_gallons"], 4),
            "cold_start_gallons": round(v["cold_start_gallons"], 4),
        }
        for k, v in sorted(by_cat.items())
    }

    return {
        "days": days,
        "calibration": calibration.model_dump(mode="json"),
        "totals": {
            "trips": len(trips),
            "miles": round(tot_miles, 2),
            "gallons": round(tot_gal, 4),
            "mpg": round(tot_miles / tot_gal, 2) if tot_gal > 0 else None,
            "idle_gallons": round(tot_idle_gal, 4),
            "idle_seconds": round(tot_idle_sec, 1),
            "cold_start_gallons": round(tot_cold_gal, 4),
            "moving_gallons": round(tot_mov_gal, 4),
            "climb_meters": round(tot_climb, 2),
            "restart_count": tot_restarts,
            "cold_start_count": tot_cold_starts,
        },
        "by_speed_band": band_out,
        "by_category": cat_out,
        "weather_points": weather_points,
    }


def build_vehicle_health_report(
    store: FuelAdvisorStore,
    config: AppConfig,
    days: int = 30,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Return active health anomalies, alert history, and LTFT / voltage / warmup series."""
    now_utc = ensure_utc(as_of) if as_of is not None else datetime.now(timezone.utc)
    trips, _, telemetry = _compute_trips_and_calibration(
        store, config, days=days, home_geofence=None, as_of=now_utc
    )
    cycles = [c for t in trips for c in t.cycles]
    history = store.get_health_alert_history()
    anomalies = evaluate_vehicle_health(
        recent_telemetry=telemetry[-200:],
        recent_cycles=cycles,
        recent_trips=trips,
        alert_history={},
        now=now_utc,
    )
    return {
        "active_anomalies": [a.model_dump(mode="json") for a in anomalies],
        "alert_history": {k: v.isoformat() for k, v in history.items()},
        "ltft_series": [
            {
                "timestamp": t.start_utc.isoformat(),
                "median_warm_ltft_pct": t.median_warm_ltft_pct,
            }
            for t in trips
            if t.median_warm_ltft_pct is not None
        ],
        "voltage_series": [
            {
                "timestamp": c.start_utc.isoformat(),
                "resting_voltage_v": c.resting_voltage_v,
                "avg_charging_voltage_v": c.avg_charging_voltage_v,
            }
            for c in cycles
            if c.resting_voltage_v is not None or c.avg_charging_voltage_v is not None
        ],
        "warmup_series": [
            {
                "timestamp": c.start_utc.isoformat(),
                "start_coolant_c": c.start_coolant_c,
                "warmup_seconds": c.warmup_seconds,
            }
            for c in cycles
            if c.is_cold_start
        ],
    }


def build_overview_payload(
    store: FuelAdvisorStore,
    config: AppConfig,
    home_geofence: tuple[float, float, float] | None = None,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Return live vehicle snapshot + 7-day calibrated efficiency & health summary."""
    now_utc = ensure_utc(as_of) if as_of is not None else datetime.now(timezone.utc)
    latest = store.get_latest_telemetry()
    alert_state = store.get_alert_state()
    eff_mpg = store.get_effective_mpg(
        config.vehicle.baseline_mpg,
        window_fillups=config.vehicle.mpg_window_fillups,
        since_date=config.vehicle.mpg_since_date,
        safety_factor=config.vehicle.mpg_safety_factor,
    )
    trips_7d, calibration, _ = _compute_trips_and_calibration(
        store, config, days=7, home_geofence=home_geofence, as_of=now_utc
    )
    samples_recent = store.get_companion_samples_between(
        now_utc - timedelta(hours=24), now_utc
    )
    latest_sample = samples_recent[-1] if samples_recent else None

    miles_7d = round(sum(t.distance_miles for t in trips_7d), 2)
    gal_7d = round(sum(t.fuel_gallons for t in trips_7d), 4)
    mpg_7d = round(miles_7d / gal_7d, 2) if gal_7d > 0 else None

    health = build_vehicle_health_report(store, config, days=14, as_of=now_utc)
    smoothed_pct = (
        alert_state.last_smoothed_fuel_pct
        if alert_state.last_smoothed_fuel_pct is not None
        else (latest.fuel_pct if latest else None)
    )
    est_range = (
        round((smoothed_pct / 100.0) * config.vehicle.tank_gallons * eff_mpg, 1)
        if smoothed_pct is not None
        else None
    )
    refuel_summary = build_refuel_summary_payload(
        store=store, config=config, as_of=now_utc, limit=25
    )

    return {
        "alert_level": alert_state.level.value,
        "smoothed_fuel_pct": round(smoothed_pct, 2) if smoothed_pct is not None else None,
        "estimated_range_miles": est_range,
        "rolling_tank_mpg": eff_mpg,
        "latest_reading": latest.model_dump(mode="json") if latest is not None else None,
        "shift_mode_active": latest_sample.shift_mode_active if latest_sample else False,
        "trip_category": (
            latest_sample.trip_category.value
            if latest_sample
            else "personal_errand"
        ),
        "calibration": calibration.model_dump(mode="json"),
        "active_anomaly_count": len(health["active_anomalies"]),
        "summary_7d": {
            "trips": len(trips_7d),
            "miles": miles_7d,
            "fuel_gallons": gal_7d,
            "mpg": mpg_7d,
        },
        "refuel_comparisons": refuel_summary["recent_comparisons"],
    }


def build_refuel_summary_payload(
    store: FuelAdvisorStore,
    config: AppConfig,
    as_of: datetime | None = None,
    limit: int = 15,
) -> dict[str, Any]:
    """Return latest refuel state, live open-tank OBD2 progress, and recent tank comparisons."""
    now_utc = ensure_utc(as_of) if as_of is not None else datetime.now(timezone.utc)
    refuels = store.get_refuels_between()
    cal_since = now_utc - timedelta(days=180)
    if refuels:
        cal_since = min(cal_since, refuels[0].timestamp)
    telemetry = store.get_telemetry_between(cal_since, now_utc, include_stale=False)
    calibration = compute_calibration_factor(refuels, telemetry, config)
    comparisons = compute_refuel_obd_comparisons(
        refuels=refuels,
        telemetry=telemetry,
        config=config,
        calibration_factor=calibration.calibration_factor,
    )
    open_tank = compute_open_tank_obd_summary(
        refuels=refuels,
        telemetry=telemetry,
        config=config,
        calibration_factor=calibration.calibration_factor,
        now=now_utc,
    )
    latest_refuel = refuels[-1] if refuels else None
    recent = list(reversed(comparisons[-max(1, limit) :]))
    return {
        "last_odometer": latest_refuel.odometer if latest_refuel else None,
        "last_refuel_timestamp": (
            latest_refuel.timestamp.isoformat() if latest_refuel else None
        ),
        "calibration": calibration.model_dump(mode="json"),
        "open_tank": open_tank.model_dump(mode="json"),
        "recent_comparisons": [c.model_dump(mode="json") for c in recent],
    }

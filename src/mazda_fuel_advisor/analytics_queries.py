"""Shared query and aggregation layer for FastAPI /api/v1/* and Antigravity MCP tools."""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Sequence

from mazda_fuel_advisor.config import AppConfig, RuntimeSettings
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.earnings_analytics import _cluster_shifts
from mazda_fuel_advisor.earnings_pipeline import build_earnings_summary
from mazda_fuel_advisor.models import (
    RefuelEvent,
    TelemetryReading,
    TripSummary,
    YtdGasSpend,
    ensure_utc,
)
from mazda_fuel_advisor.sheet_import import normalize_card_name
from mazda_fuel_advisor.stations import select_best_card
from mazda_fuel_advisor.telemetry import haversine_miles
from mazda_fuel_advisor.trip_analytics import (
    _WARM_ECT_C,
    _is_live_engine_point,
    _split_ignition_cycles,
    _summarize_cycle,
    compute_calibration_factor,
    compute_open_tank_obd_summary,
    compute_refuel_obd_comparisons,
    evaluate_vehicle_health,
    integrate_segment_fuel_gallons,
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
        enriched_cycles = []
        for c in t.cycles:
            c_hour_utc = c.start_utc.replace(minute=0, second=0, microsecond=0)
            c_wx = store.get_cached_weather(c_hour_utc, station_or_grid)
            if c_wx is None:
                enriched_cycles.append(c)
            else:
                enriched_cycles.append(
                    c.model_copy(
                        update={
                            "weather_temp_c": c_wx.temp_c,
                            "weather_precip_mm": c_wx.precip_mm,
                            "weather_wind_kph": c_wx.wind_kph,
                        }
                    )
                )

        hour_utc = t.start_utc.replace(minute=0, second=0, microsecond=0)
        wx = store.get_cached_weather(hour_utc, station_or_grid)
        updates: dict[str, Any] = {"cycles": enriched_cycles}
        if wx is not None:
            updates.update(
                {
                    "weather_temp_c": wx.temp_c,
                    "weather_precip_mm": wx.precip_mm,
                    "weather_wind_kph": wx.wind_kph,
                }
            )
        enriched.append(t.model_copy(update=updates))
    return enriched


def _build_gps_destination_resolver(
    store: FuelAdvisorStore,
    as_of: datetime,
) -> Callable[[float, float], str | None]:
    """Build a read-only GPS destination resolver from station_cache, geocode_cache, and area_aliases."""
    area_aliases = {k.lower(): v for k, v in store.get_area_aliases().items()}
    cached_stations = store.get_cached_stations(
        now=as_of,
        price_ttl_minutes=525600,
        station_ttl_days=365,
    )

    def _resolve(lat: float, lon: float) -> str | None:
        trip_place = store.get_cached_trip_place(lat, lon)
        if trip_place:
            return trip_place

        best_station: tuple[float, str] | None = None
        for st in cached_stations:
            dist = haversine_miles(lat, lon, st.lat, st.lon)
            if dist <= 0.10 and (best_station is None or dist < best_station[0]):
                best_station = (dist, st.name)
        if best_station is not None:
            return best_station[1]

        geo = store.get_cached_geocode(lat, lon)
        if geo is not None:
            aliased = area_aliases.get(geo.raw_area.lower()) if geo.raw_area else None
            return aliased or geo.neighborhood or geo.raw_area or geo.city
        return None

    return _resolve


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
        gps_destination_resolver=_build_gps_destination_resolver(store, now_utc),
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
                "max_coolant_c": c.max_coolant_c,
                "max_coolant_15m_c": c.max_coolant_15m_c,
                "ambient_temp_c": c.ambient_temp_c,
                "weather_temp_c": c.weather_temp_c,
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


def build_dashboard_payload(
    store: FuelAdvisorStore,
    config: AppConfig,
    days: int = 30,
    home_geofence: tuple[float, float, float] | None = None,
    as_of: datetime | None = None,
    spreadsheet_url: str = "",
    sheets_configured: bool = False,
) -> dict[str, Any]:
    """Build the 4-section native Dashboard JSON payload from local SQLite."""
    from zoneinfo import ZoneInfo

    now_utc = ensure_utc(as_of) if as_of is not None else datetime.now(timezone.utc)
    trips, calibration, _ = _compute_trips_and_calibration(
        store, config, days=days, home_geofence=home_geofence, as_of=now_utc
    )

    by_band: dict[str, dict[str, float]] = {}
    by_cat: dict[str, dict[str, Any]] = {}
    tot_miles = tot_gal = tot_idle_gal = tot_idle_sec = tot_cold_gal = tot_mov_gal = tot_climb = 0.0
    tot_restarts = tot_cold_starts = 0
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

        cat_slot = by_cat.setdefault(
            t.trip_category.value,
            {"trips": 0, "miles": 0.0, "gallons": 0.0, "idle_gallons": 0.0, "cold_start_gallons": 0.0},
        )
        cat_slot["trips"] += 1
        cat_slot["miles"] += t.distance_miles
        cat_slot["gallons"] += t.fuel_gallons
        cat_slot["idle_gallons"] += t.idle_gallons
        cat_slot["cold_start_gallons"] += t.cold_start_gallons

        for sb in t.speed_bands:
            b_slot = by_band.setdefault(sb.band, {"miles": 0.0, "gallons": 0.0, "seconds": 0.0})
            b_slot["miles"] += sb.miles
            b_slot["gallons"] += sb.gallons
            b_slot["seconds"] += sb.seconds

    band_defs = [
        ("urban_0_25", "0-25 mph Urban"),
        ("arterial_25_45", "25-45 mph Arterial"),
        ("highway_45_60", "45-60 mph Highway"),
        ("interstate_60_plus", "60+ mph Interstate"),
    ]
    speed_bands_out = [
        {
            "key": key,
            "label": label,
            "miles": round(by_band.get(key, {}).get("miles", 0.0), 2),
            "gallons": round(by_band.get(key, {}).get("gallons", 0.0), 4),
            "mpg": (
                round(by_band[key]["miles"] / by_band[key]["gallons"], 1)
                if key in by_band and by_band[key]["gallons"] > 0
                else None
            ),
            "minutes": round(by_band.get(key, {}).get("seconds", 0.0) / 60.0, 1),
        }
        for key, label in band_defs
    ]

    cat_out = [
        {
            "key": k,
            "label": k.replace("_", " ").title(),
            "trips": v["trips"],
            "miles": round(v["miles"], 2),
            "gallons": round(v["gallons"], 4),
            "mpg": round(v["miles"] / v["gallons"], 1) if v["gallons"] > 0 else None,
            "idle_gallons": round(v["idle_gallons"], 4),
            "cold_start_gallons": round(v["cold_start_gallons"], 4),
        }
        for k, v in sorted(by_cat.items())
    ]

    rolling_tank_mpg = store.get_effective_mpg(
        config.vehicle.baseline_mpg,
        window_fillups=config.vehicle.mpg_window_fillups,
        since_date=config.vehicle.mpg_since_date,
        safety_factor=config.vehicle.mpg_safety_factor,
    )
    health = build_vehicle_health_report(store, config, days=14, as_of=now_utc)
    anomalies = health.get("active_anomalies") or []
    anomaly_titles = [str(a.get("title", "")) for a in anomalies if a.get("title")]
    health_status = {
        "active_anomaly_count": len(anomalies),
        "is_all_clear": len(anomalies) == 0,
        "summary_label": "All clear" if not anomaly_titles else "; ".join(anomaly_titles),
        "anomaly_titles": anomaly_titles,
    }

    earnings = build_earnings_summary(store, config, weeks=6, include_shifts=False, as_of=now_utc)
    tz = ZoneInfo(config.vehicle.timezone)
    uber_eats_weeks = [
        {
            "week_start_local": rep["week_start_local"],
            "week_end_local": _local_iso_date(rep["period_end_utc"], tz),
            "delivery_count": rep["delivery_count"],
            "shift_count": rep["shift_count"],
            "active_hours": round(float(rep["active_hours"]), 2),
            "gross_earnings_usd": round(float(rep["gross_earnings_usd"]), 2),
            "base_fare_usd": round(float(rep["base_fare_usd"]), 2),
            "tip_usd": round(float(rep["tip_usd"]), 2),
            "oip_insurance_usd": round(float(rep["oip_insurance_usd"]), 2),
            "delivery_miles": rep.get("tax_deductible_miles"),
            "bookend_miles": rep.get("shift_bookend_miles"),
            "net_fuel_cost_usd": rep.get("net_fuel_cost_usd"),
            "cash_flow_net_usd": round(float(rep["cash_flow_net_usd"]), 2),
            "cash_flow_net_per_hr": round(float(rep["cash_flow_net_per_hr"]), 2),
            "economic_net_usd": rep.get("economic_net_usd"),
            "irs_mileage_deduction_usd": rep.get("irs_mileage_deduction_usd"),
            "estimated_tax_reserve_usd": rep.get("estimated_tax_reserve_usd"),
            "data_status": rep.get("data_status", ""),
        }
        for rep in earnings.get("reports", [])
    ]

    trips_sorted = sorted(trips, key=lambda t: t.start_utc, reverse=True)[:25]
    recent_trips = [
        {
            "start_utc": t.start_utc.isoformat(),
            "end_utc": t.end_utc.isoformat(),
            "duration_minutes": round(max(0.0, (t.end_utc - t.start_utc).total_seconds()) / 60.0, 1),
            "trip_category": t.trip_category.value,
            "category_label": t.trip_category.value.replace("_", " ").title(),
            "destination": (
                "Delivery Shift"
                if t.trip_category.value == "uber_eats_shift"
                else (t.place_label or "")
            ),
            "distance_miles": round(t.distance_miles, 2),
            "fuel_gallons": round(t.fuel_gallons, 3),
            "mpg": round(t.mpg, 1) if t.mpg is not None else None,
            "idle_gallons": round(t.idle_gallons, 3),
            "idle_minutes": round(t.idle_seconds / 60.0, 1),
            "restart_count": t.restart_count,
            "weather_temp_c": round(t.weather_temp_c, 1) if t.weather_temp_c is not None else None,
        }
        for t in trips_sorted
    ]

    refuel_summary = build_refuel_summary_payload(store=store, config=config, as_of=now_utc, limit=20)
    return {
        "generated_at_utc": now_utc.isoformat(),
        "sheets_configured": sheets_configured,
        "spreadsheet_url": spreadsheet_url,
        "fuel_efficiency": {
            "days": days,
            "totals": {
                "trips": len(trips),
                "miles": round(tot_miles, 2),
                "gallons": round(tot_gal, 4),
                "mpg": round(tot_miles / tot_gal, 1) if tot_gal > 0 else None,
                "moving_gallons": round(tot_mov_gal, 4),
                "idle_gallons": round(tot_idle_gal, 4),
                "idle_seconds": round(tot_idle_sec, 1),
                "cold_start_gallons": round(tot_cold_gal, 4),
                "climb_meters": round(tot_climb, 1),
                "restart_count": tot_restarts,
                "cold_start_count": tot_cold_starts,
            },
            "rolling_tank_mpg": rolling_tank_mpg,
            "calibration": calibration.model_dump(mode="json"),
            "by_speed_band": speed_bands_out,
            "by_category": cat_out,
            "health_status": health_status,
        },
        "uber_eats_weeks": uber_eats_weeks,
        "recent_trips": recent_trips,
        "refuel_history": {
            "open_tank": refuel_summary["open_tank"],
            "last_odometer": refuel_summary["last_odometer"],
            "recent_refuels": refuel_summary["recent_comparisons"],
        },
    }


def _local_iso_date(raw_iso: str, tz: Any) -> str:
    dt = datetime.fromisoformat(str(raw_iso).replace("Z", "+00:00"))
    return ensure_utc(dt).astimezone(tz).date().isoformat()


_BASELINE_WARM_RESTART_EXCESS_GAL = 0.00065


def compute_idle_vs_start_analysis(
    store: FuelAdvisorStore,
    config: AppConfig,
    days: int = 90,
    as_of: datetime | None = None,
    starter_wear_cost_usd: float = 0.015,
) -> dict[str, Any]:
    """Compute warm/cold idle fuel burn rates, warm-restart surge, break-even stop time, and cycle log."""
    now_utc = ensure_utc(as_of) if as_of is not None else datetime.now(timezone.utc)
    since = now_utc - timedelta(days=max(1, days))
    refuels = store.get_refuels_between()
    telemetry = store.get_telemetry_between(since, now_utc, include_stale=False)
    cal_since = min(since, now_utc - timedelta(days=90))
    cal_tel = (
        telemetry
        if cal_since == since
        else store.get_telemetry_between(cal_since, now_utc, include_stale=False)
    )
    calibration = compute_calibration_factor(refuels, cal_tel, config)
    cal_factor = calibration.calibration_factor

    recent_prices = [
        r.price_per_gal for r in refuels[-10:] if r.price_per_gal and r.price_per_gal > 0.0
    ]
    avg_gas_price_usd = (
        round(sum(recent_prices) / len(recent_prices), 3)
        if recent_prices
        else float(config.ranking.fallback_price_per_gal)
    )

    sorted_tel = sorted(telemetry, key=lambda r: r.timestamp)
    raw_cycles = _split_ignition_cycles(sorted_tel)

    warm_idle_gal = 0.0
    warm_idle_sec = 0.0
    steady_warm_idle_gal = 0.0
    steady_warm_idle_sec = 0.0
    cold_idle_gal = 0.0
    cold_idle_sec = 0.0
    total_idle_gal = 0.0
    total_idle_sec = 0.0
    total_fuel_gal = 0.0
    cold_start_extra_samples: list[float] = []
    warm_first15_observations: list[tuple[float, float]] = []
    cycle_rows: list[dict[str, Any]] = []
    ble_reconnect_count = 0

    for cyc_pts in raw_cycles:
        summary = _summarize_cycle(cyc_pts, cal_factor)
        cyc_has_maf = any(p.maf_gps is not None for p in cyc_pts)
        live_pts = [p for p in cyc_pts if _is_live_engine_point(p, cyc_has_maf)]
        cyc_start = live_pts[0].timestamp if live_pts else cyc_pts[0].timestamp
        start_run_time_sec = next(
            (p.run_time_sec for p in (live_pts or cyc_pts) if p.run_time_sec is not None),
            None,
        )
        is_ble_reconnect = (
            not summary.is_cold_start
            and start_run_time_sec is not None
            and start_run_time_sec > 30
        )
        if is_ble_reconnect:
            ble_reconnect_count += 1

        cyc_idle_gal = 0.0
        cyc_idle_sec = 0.0
        cyc_cold_gal = 0.0
        first15_gal = 0.0
        first15_sec = 0.0
        max_first15_speed = 0.0

        for i in range(1, len(cyc_pts)):
            p0, p1 = cyc_pts[i - 1], cyc_pts[i]
            dt = (p1.timestamp - p0.timestamp).total_seconds()
            if dt <= 0.0 or dt > 60.0:
                continue
            seg_gal = integrate_segment_fuel_gallons(p0, p1, cal_factor) or 0.0
            total_fuel_gal += seg_gal

            avg_spd = (p0.speed_mph + p1.speed_mph) / 2.0
            avg_ect = p0.coolant_temp_c if p0.coolant_temp_c is not None else p1.coolant_temp_c
            engine_running = (
                _is_live_engine_point(p0, cyc_has_maf)
                or _is_live_engine_point(p1, cyc_has_maf)
            )
            if not engine_running:
                continue

            if (p0.timestamp - cyc_start).total_seconds() >= 0.0 and (p1.timestamp - cyc_start).total_seconds() <= 15.5:
                first15_gal += seg_gal
                first15_sec += dt
                max_first15_speed = max(max_first15_speed, p0.speed_mph, p1.speed_mph)

            if avg_ect is not None and avg_ect < _WARM_ECT_C:
                cyc_cold_gal += seg_gal

            if avg_spd < 1.0:
                cyc_idle_gal += seg_gal
                cyc_idle_sec += dt
                total_idle_gal += seg_gal
                total_idle_sec += dt
                if avg_ect is not None and avg_ect < _WARM_ECT_C:
                    cold_idle_gal += seg_gal
                    cold_idle_sec += dt
                else:
                    warm_idle_gal += seg_gal
                    warm_idle_sec += dt
                    if (p0.timestamp - cyc_start).total_seconds() >= 15.5:
                        steady_warm_idle_gal += seg_gal
                        steady_warm_idle_sec += dt

        if summary.is_cold_start and cyc_cold_gal > 0.0:
            cold_start_extra_samples.append(cyc_cold_gal)
        elif (
            not summary.is_cold_start
            and start_run_time_sec is not None
            and start_run_time_sec <= 3
            and first15_sec >= 5.0
            and max_first15_speed < 1.0
            and first15_gal > 0.0
        ):
            warm_first15_observations.append((first15_gal, first15_sec))

        cycle_rows.append(
            {
                "start_utc": summary.start_utc.isoformat(),
                "end_utc": summary.end_utc.isoformat(),
                "duration_seconds": summary.duration_seconds,
                "start_type": "Cold" if summary.is_cold_start else ("Reconnect" if is_ble_reconnect else "Warm"),
                "start_coolant_c": summary.start_coolant_c,
                "end_coolant_c": summary.end_coolant_c,
                "warmup_seconds": summary.warmup_seconds,
                "distance_miles": summary.distance_miles,
                "fuel_gallons": summary.fuel_gallons,
                "idle_gallons": round(cyc_idle_gal, 5),
                "idle_seconds": round(cyc_idle_sec, 1),
                "first_15s_gallons": round(first15_gal, 6) if first15_sec > 0.0 else None,
                "resting_voltage_v": summary.resting_voltage_v,
                "avg_charging_voltage_v": summary.avg_charging_voltage_v,
            }
        )

    warm_idle_gph = (
        (steady_warm_idle_gal / steady_warm_idle_sec) * 3600.0
        if steady_warm_idle_sec > 0.0
        else ((warm_idle_gal / warm_idle_sec) * 3600.0 if warm_idle_sec > 0.0 else 0.0)
    )
    cold_idle_gph = (cold_idle_gal / cold_idle_sec) * 3600.0 if cold_idle_sec > 0.0 else 0.0
    overall_idle_gph = (total_idle_gal / total_idle_sec) * 3600.0 if total_idle_sec > 0.0 else 0.0

    warm_excess_list: list[float] = []
    if warm_idle_gph > 0.0:
        warm_idle_gps = warm_idle_gph / 3600.0
        for f15_gal, f15_sec in warm_first15_observations:
            warm_excess_list.append(max(0.0, f15_gal - warm_idle_gps * f15_sec))

    if warm_excess_list and statistics.median(warm_excess_list) >= 0.0002:
        warm_restart_excess_gal = statistics.median(warm_excess_list)
        warm_restart_excess_source = "observed"
    else:
        warm_restart_excess_gal = _BASELINE_WARM_RESTART_EXCESS_GAL
        warm_restart_excess_source = "benchmark_skyactiv_25l"

    effective_idle_gph = warm_idle_gph if warm_idle_gph > 0.0 else overall_idle_gph
    fuel_break_even_seconds = (
        warm_restart_excess_gal / (effective_idle_gph / 3600.0)
        if effective_idle_gph > 0.0
        else 0.0
    )
    idle_cost_per_sec = (effective_idle_gph * avg_gas_price_usd) / 3600.0
    economic_break_even_seconds = (
        ((warm_restart_excess_gal * avg_gas_price_usd) + starter_wear_cost_usd) / idle_cost_per_sec
        if idle_cost_per_sec > 0.0
        else 0.0
    )
    cold_start_penalty_gal = (
        statistics.median(cold_start_extra_samples)
        if cold_start_extra_samples
        else 0.0
    )
    cold_starts = sum(1 for c in cycle_rows if c["start_type"] == "Cold")
    warm_restarts = sum(1 for c in cycle_rows if c["start_type"] == "Warm")

    return {
        "days": days,
        "cycle_count": len(cycle_rows),
        "cold_start_count": cold_starts,
        "warm_restart_count": warm_restarts,
        "ble_reconnect_count": ble_reconnect_count,
        "avg_gas_price_usd": avg_gas_price_usd,
        "starter_wear_cost_usd": starter_wear_cost_usd,
        "total_fuel_gallons": round(total_fuel_gal, 4),
        "total_idle_gallons": round(total_idle_gal, 4),
        "total_idle_minutes": round(total_idle_sec / 60.0, 1),
        "warm_idle_gph": round(warm_idle_gph, 4),
        "cold_idle_gph": round(cold_idle_gph, 4),
        "overall_idle_gph": round(overall_idle_gph, 4),
        "warm_restart_excess_gal": round(warm_restart_excess_gal, 6),
        "warm_restart_excess_source": warm_restart_excess_source,
        "fuel_break_even_seconds": round(fuel_break_even_seconds, 1),
        "economic_break_even_seconds": round(economic_break_even_seconds, 1),
        "break_even_seconds": round(fuel_break_even_seconds, 1),
        "cold_start_penalty_gal": round(cold_start_penalty_gal, 4),
        "cycles": cycle_rows,
    }


@dataclass(frozen=True)
class RecordedRefuelResult:
    """Outcome of recording, normalizing, and optionally syncing a refuel event."""

    event: RefuelEvent
    odometer: float | None
    trip_miles: float | None
    effective_mpg: float
    synced_to_sheets: bool
    ytd_card_spend: YtdGasSpend


def record_and_sync_refuel(
    *,
    store: FuelAdvisorStore,
    config: AppConfig,
    gallons: float,
    price_per_gal: float,
    timestamp: datetime,
    station: str | None = None,
    odometer: float | None = None,
    trip_miles: float | None = None,
    displayed_mpg: float | None = None,
    card_used: str | None = None,
    is_full_tank: bool = True,
    refuel_sync: Any | None = None,
) -> RecordedRefuelResult:
    """Normalize card/station, derive odometer/trip miles, persist refuel, and sync."""
    ts_utc = ensure_utc(timestamp)
    existing_refuels = store.get_refuels_between()
    prev_odo = next(
        (r.odometer for r in reversed(existing_refuels) if r.odometer is not None),
        None,
    )

    derived_trip_miles = round(trip_miles, 1) if trip_miles is not None else None
    if odometer is not None:
        derived_odo: float | None = round(odometer, 1)
    elif (
        derived_trip_miles is not None
        and derived_trip_miles > 1000.0
        and prev_odo is not None
        and derived_trip_miles > prev_odo
    ):
        # Guard against total odometer accidentally typed into the Trip Miles field.
        derived_odo = derived_trip_miles
        delta = round(derived_odo - prev_odo, 1)
        derived_trip_miles = delta if delta <= 1000.0 else None
    elif prev_odo is not None and derived_trip_miles is not None:
        derived_odo = round(prev_odo + derived_trip_miles, 1)
    else:
        derived_odo = None

    if (
        derived_trip_miles is None
        and derived_odo is not None
        and prev_odo is not None
        and derived_odo > prev_odo
    ):
        delta = round(derived_odo - prev_odo, 1)
        derived_trip_miles = delta if delta <= 1000.0 else None

    raw_card = (card_used or "").strip()
    norm_card = normalize_card_name(raw_card) if raw_card else None
    station_name = (station or "").strip()
    is_costco = (
        "costco" in station_name.lower()
        if station_name
        else (norm_card == "costco_visa")
    )
    if not station_name:
        station_name = "Costco Gas" if is_costco else "Manual Entry"

    quarter = ((ts_utc.month - 1) // 3) + 1
    if not norm_card:
        ytd_before = store.get_ytd_gas_spend(year=ts_utc.year, quarter=quarter)
        norm_card, _ = select_best_card(is_costco, ytd_before, config)

    metadata: dict[str, Any] = {}
    if raw_card:
        metadata["card_label"] = raw_card
    if derived_trip_miles is not None:
        metadata["trip_miles"] = derived_trip_miles
    if displayed_mpg is not None:
        metadata["displayed_mpg"] = round(displayed_mpg, 1)

    total_cost = round(gallons * price_per_gal, 2)
    event = RefuelEvent(
        timestamp=ts_utc,
        gallons=round(gallons, 4),
        price_per_gal=round(price_per_gal, 4),
        station=station_name,
        odometer=derived_odo,
        card_used=norm_card,
        is_costco=is_costco,
        is_full_tank=is_full_tank,
        total_cost_usd=total_cost,
        metadata=metadata,
    )
    store.record_refuel(event)
    synced = bool(refuel_sync.sync_refuel(event)) if refuel_sync is not None else False
    eff_mpg = store.get_effective_mpg(
        config.vehicle.baseline_mpg,
        window_fillups=config.vehicle.mpg_window_fillups,
        since_date=config.vehicle.mpg_since_date,
        safety_factor=config.vehicle.mpg_safety_factor,
    )
    ytd_after = store.get_ytd_gas_spend(year=ts_utc.year, quarter=quarter)
    return RecordedRefuelResult(
        event=event,
        odometer=derived_odo,
        trip_miles=derived_trip_miles,
        effective_mpg=eff_mpg,
        synced_to_sheets=synced,
        ytd_card_spend=ytd_after,
    )

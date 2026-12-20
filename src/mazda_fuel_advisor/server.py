"""FastAPI telemetry ingestion server and alert orchestrator."""

from __future__ import annotations

import gzip
import json
import math
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

import uvicorn
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from mazda_fuel_advisor.analytics_queries import (
    build_efficiency_breakdown,
    build_overview_payload,
    build_refuel_summary_payload,
    build_trip_detail,
    build_trips_report,
    build_vehicle_health_report,
    resolve_home_geofence,
)
from mazda_fuel_advisor.config import AppConfig, RuntimeSettings, load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.earnings_pipeline import resolve_hourly_time_value
from mazda_fuel_advisor.enrichment import (
    ElevationProvider,
    OpenMeteoNwsWeatherAdapter,
    UsgsEpqsElevationAdapter,
    WeatherProvider,
    enrich_recent_trips,
    enrich_trip,
)
from mazda_fuel_advisor.models import (
    CompanionSample,
    NotificationEvent,
    OfferCapture,
    RankedStation,
    RefuelEvent,
    TelemetryReading,
    ensure_utc,
)
from mazda_fuel_advisor.notifier import (
    Notifier,
    NtfyNotifier,
    build_health_notification,
    build_notification,
)
from mazda_fuel_advisor.sheet_import import normalize_card_name
from mazda_fuel_advisor.sheets_sync import (
    GoogleSheetsObdTelemetrySync,
    GoogleSheetsRefuelSync,
    NoOpObdTelemetrySheetsSync,
    NoOpRefuelSync,
    ObdTelemetrySheetsSyncAdapter,
    RefuelSyncAdapter,
)
from mazda_fuel_advisor.stations import (
    GooglePlacesStationAdapter,
    StationProvider,
    pinned_candidates,
    rank_gas_stops,
    select_best_card,
)
from mazda_fuel_advisor.telemetry import evaluate_telemetry
from mazda_fuel_advisor.timeline_import import import_timeline_json
from mazda_fuel_advisor.trip_analytics import evaluate_vehicle_health


class CompanionBatchRequest(BaseModel):
    """Batched Pixel companion sensor samples, notification events, and offer captures."""

    samples: list[CompanionSample] = Field(default_factory=list)
    notifications: list[NotificationEvent] = Field(default_factory=list)
    offer_captures: list[OfferCapture] = Field(default_factory=list)


class TelemetryBatchRequest(BaseModel):
    """Batched high-resolution OBD-II + GPS readings from the Phase 2 Android app."""

    readings: list[TelemetryReading] = Field(default_factory=list)


class EnrichTripRequest(BaseModel):
    """Request to enrich a trip starting at trip_start_utc."""

    trip_start_utc: datetime


class PlaceAliasRequest(BaseModel):
    """Map an offline Google Timeline placeId to a human-readable alias."""

    place_id: str
    alias_name: str


class RefuelEntryRequest(BaseModel):
    """Manual gas fill-up entry from the obd2 spyware Android app."""

    timestamp: datetime | None = None
    gallons: float = Field(..., gt=0.0)
    price_per_gal: float = Field(..., gt=0.0)
    trip_miles: float | None = Field(default=None, gt=0.0)
    odometer: float | None = Field(default=None, gt=0.0)
    displayed_mpg: float | None = Field(default=None, gt=0.0)
    card_used: str | None = None
    station: str | None = None
    is_full_tank: bool = True


_KMH_TO_MPH = 0.621371
_MPS_TO_MPH = 2.23694


def _try_float(value: str | None) -> float | None:
    if value is None or value == "":
        return None
    try:
        parsed = float(value)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def _try_int(value: str | None) -> int | None:
    parsed = _try_float(value)
    return int(round(parsed)) if parsed is not None else None


def _parse_torque_params(
    raw_params: Mapping[str, str],
    config: AppConfig,
    fallback_now: datetime,
) -> TelemetryReading | None:
    """Map Torque Pro GET query parameters into a TelemetryReading, or None if incomplete."""
    params = {k.lower(): v for k, v in raw_params.items()}

    fuel_pct: float | None = None
    raw_pid: str | None = None
    for pid_key in config.vehicle.torque_fuel_pid_keys:
        val = _try_float(params.get(pid_key.lower()))
        if val is not None and 0.0 <= val <= 100.0:
            fuel_pct = val
            raw_pid = f"0x{pid_key[1:].upper()}" if pid_key.lower().startswith("k") else pid_key
            break

    # Torque Pro GPS pseudo-PIDs: kff1005 = Longitude, kff1006 = Latitude, kff1007 = Bearing
    lon = _try_float(params.get("kff1005"))
    lat = _try_float(params.get("kff1006"))
    if fuel_pct is None or lat is None or lon is None:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None

    epoch_ms = _try_float(params.get("time"))
    if epoch_ms is not None and epoch_ms > 0:
        ts = datetime.fromtimestamp(epoch_ms / 1000.0, tz=timezone.utc)
    else:
        ts = ensure_utc(fallback_now)

    bearing_raw = _try_float(params.get("kff1007"))
    bearing = (bearing_raw % 360.0) if bearing_raw is not None else None

    speed_kmh = _try_float(params.get("k0d"))
    if speed_kmh is not None and speed_kmh >= 0.0:
        speed_mph = speed_kmh * _KMH_TO_MPH
    else:
        gps_mps = _try_float(params.get("kff1001"))
        speed_mph = max(0.0, gps_mps * _MPS_TO_MPH) if gps_mps is not None else 0.0

    return TelemetryReading(
        timestamp=ts,
        fuel_pct=fuel_pct,
        lat=lat,
        lon=lon,
        bearing=bearing,
        speed_mph=speed_mph,
        source="torque_web_upload",
        raw_pid=raw_pid,
        maf_gps=_try_float(params.get("k10")),
        commanded_lambda=_try_float(params.get("k44")),
        stft_pct=_try_float(params.get("k06")),
        ltft_pct=_try_float(params.get("k07")),
        fuel_rate_lph=_try_float(params.get("k5e")),
        rpm=_try_float(params.get("k0c")),
        engine_load_pct=_try_float(params.get("k04")),
        coolant_temp_c=_try_float(params.get("k05")),
        intake_air_temp_c=_try_float(params.get("k0f")),
        ambient_temp_c=_try_float(params.get("k46")),
        throttle_pct=_try_float(params.get("k11")),
        run_time_sec=_try_int(params.get("k1f")),
        dist_since_clear_km=_try_float(params.get("k31")),
        odometer_km=_try_float(params.get("ka6")),
        control_module_v=_try_float(params.get("k42")),
        gps_altitude_m=_try_float(params.get("kff1010")),
        gps_accuracy_m=_try_float(params.get("kff1239")),
    )


def create_app(
    store: FuelAdvisorStore,
    station_provider: StationProvider,
    notifier: Notifier,
    config: AppConfig,
    api_key: str,
    now_fn: Callable[[], datetime] | None = None,
    elevation_provider: ElevationProvider | None = None,
    weather_provider: WeatherProvider | None = None,
    home_geofence: tuple[float, float, float] | None = None,
    obd_sheets_sync: ObdTelemetrySheetsSyncAdapter | None = None,
    refuel_sync: RefuelSyncAdapter | None = None,
) -> FastAPI:
    """Create configured FastAPI application for telemetry ingestion."""
    app = FastAPI(title="obd2 spyware", version="0.3.0")
    clock = now_fn or (lambda: datetime.now(timezone.utc))
    elev_adapter: ElevationProvider = elevation_provider or UsgsEpqsElevationAdapter()
    wx_adapter: WeatherProvider = weather_provider or OpenMeteoNwsWeatherAdapter()
    obd_sync: ObdTelemetrySheetsSyncAdapter = obd_sheets_sync or NoOpObdTelemetrySheetsSync()
    refuel_sheet_sync: RefuelSyncAdapter = refuel_sync or NoOpRefuelSync()

    def verify_api_key(x_api_key: str | None = Header(default=None)) -> None:
        if not x_api_key or not secrets.compare_digest(x_api_key, api_key):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing X-API-Key",
            )

    def verify_torque_api_key(
        request: Request,
        x_api_key: str | None = Header(default=None),
    ) -> None:
        candidate = (
            x_api_key
            or request.query_params.get("key")
            or request.query_params.get("api_key")
        )
        if not candidate or not secrets.compare_digest(candidate, api_key):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing API key",
            )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        alert_state = store.get_alert_state()
        latest = store.get_latest_telemetry()
        return {
            "status": "ok",
            "alert_level": alert_state.level.value,
            "last_reading_at": latest.timestamp.isoformat() if latest else None,
        }

    async def _process_reading(reading: TelemetryReading) -> dict[str, Any]:
        now_utc = ensure_utc(clock())
        window_since = reading.timestamp - timedelta(
            minutes=config.smoothing.window_minutes
        )
        history = store.get_recent_telemetry(since=window_since, include_stale=False)
        alert_state = store.get_alert_state()
        effective_mpg = store.get_effective_mpg(
            config.vehicle.baseline_mpg,
            window_fillups=config.vehicle.mpg_window_fillups,
            since_date=config.vehicle.mpg_since_date,
            safety_factor=config.vehicle.mpg_safety_factor,
        )

        evaluation = evaluate_telemetry(
            reading=reading,
            history=history,
            alert_state=alert_state,
            config=config,
            mpg=effective_mpg,
            now=now_utc,
        )
        store.record_telemetry(
            reading, staleness_ignored=evaluation.staleness_ignored
        )
        if evaluation.staleness_ignored:
            return {
                "accepted": True,
                "staleness_ignored": True,
                "alert_level": evaluation.new_state.level.value,
                "notified": False,
            }

        store.save_alert_state(evaluation.new_state)
        ranked: list[RankedStation] = []

        if evaluation.should_notify:
            quarter = ((now_utc.month - 1) // 3) + 1
            ytd_spend = store.get_ytd_gas_spend(year=now_utc.year, quarter=quarter)
            hourly_time_value = resolve_hourly_time_value(
                store=store, config=config, as_of=now_utc
            )

            if evaluation.opportunity_station_id is not None:
                # Opportunistic Costco closing alert: use pinned Costco + warm cache only (0 Places API calls).
                cached = store.get_cached_stations(
                    now=now_utc,
                    price_ttl_minutes=config.cache.price_ttl_minutes,
                    station_ttl_days=config.cache.station_ttl_days,
                )
                pinned = [
                    p
                    for p in pinned_candidates(config)
                    if p.place_id == evaluation.opportunity_station_id
                ]
                candidates = cached + pinned
                ranked = rank_gas_stops(
                    lat=reading.lat,
                    lon=reading.lon,
                    bearing=None,
                    speed_mph=0.0,
                    fuel_pct=evaluation.smoothed_fuel_pct,
                    mpg=effective_mpg,
                    ytd_spend=ytd_spend,
                    candidates=candidates,
                    config=config,
                    now=reading.timestamp,
                    hourly_time_value_override=hourly_time_value,
                )
                ranked = [
                    s for s in ranked if s.place_id == evaluation.opportunity_station_id
                ] or ranked
            else:
                candidates = await station_provider.get_candidates(
                    reading.lat, reading.lon, now=now_utc
                )
                ranked = rank_gas_stops(
                    lat=reading.lat,
                    lon=reading.lon,
                    bearing=reading.bearing,
                    speed_mph=reading.speed_mph,
                    fuel_pct=evaluation.smoothed_fuel_pct,
                    mpg=effective_mpg,
                    ytd_spend=ytd_spend,
                    candidates=candidates,
                    config=config,
                    now=reading.timestamp,
                    hourly_time_value_override=hourly_time_value,
                )

            payload = build_notification(evaluation, ranked, config)
            await notifier.send(payload)
            store.record_alert(
                timestamp=now_utc,
                level=evaluation.new_state.level,
                evaluation=evaluation,
                top_station=ranked[0] if ranked else None,
            )

        if (
            reading.coolant_temp_c is not None
            or reading.control_module_v is not None
            or reading.ltft_pct is not None
        ):
            recent_for_health = store.get_recent_telemetry(
                since=reading.timestamp - timedelta(minutes=15),
                include_stale=False,
            )
            health_anomalies = evaluate_vehicle_health(
                recent_telemetry=recent_for_health,
                recent_cycles=(),
                recent_trips=(),
                alert_history=store.get_health_alert_history(),
                now=now_utc,
            )
            for anomaly in health_anomalies:
                await notifier.send(build_health_notification(anomaly))
                store.record_health_alert(
                    anomaly_key=anomaly.anomaly_key,
                    timestamp=now_utc,
                    details=anomaly.details,
                )

        return {
            "accepted": True,
            "staleness_ignored": False,
            "smoothed_fuel_pct": round(evaluation.smoothed_fuel_pct, 2),
            "estimated_range_miles": round(evaluation.estimated_range_miles, 1),
            "alert_level": evaluation.new_state.level.value,
            "notified": evaluation.should_notify,
            "reason": evaluation.reason,
            "top_station": ranked[0].name if ranked else None,
        }

    @app.post("/telemetry", dependencies=[Depends(verify_api_key)])
    async def ingest_telemetry(reading: TelemetryReading) -> dict[str, Any]:
        return await _process_reading(reading)

    @app.get("/torque", dependencies=[Depends(verify_torque_api_key)])
    async def ingest_torque(request: Request) -> PlainTextResponse:
        reading = _parse_torque_params(
            request.query_params, config=config, fallback_now=clock()
        )
        if reading is not None:
            await _process_reading(reading)
        return PlainTextResponse("OK!")

    async def _decode_json_body(request: Request) -> dict[str, Any]:
        raw_body = await request.body()
        encoding = (request.headers.get("content-encoding") or "").lower()
        if "gzip" in encoding:
            try:
                raw_body = gzip.decompress(raw_body)
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid gzip payload",
                ) from exc
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid JSON payload",
            ) from exc
        if not isinstance(payload, dict):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Expected JSON object",
            )
        return payload

    @app.post("/api/v1/companion/batch", dependencies=[Depends(verify_api_key)])
    async def ingest_companion_batch(request: Request) -> dict[str, Any]:
        payload_dict = await _decode_json_body(request)
        batch = CompanionBatchRequest.model_validate(payload_dict)
        s_ins, s_skip = store.upsert_companion_samples_batch(batch.samples)
        n_ins, n_skip = store.upsert_notification_events_batch(batch.notifications)
        o_ins, o_skip = store.upsert_offer_captures_batch(batch.offer_captures)
        return {
            "status": "ok",
            "samples_inserted": s_ins,
            "samples_skipped": s_skip,
            "notifications_inserted": n_ins,
            "notifications_skipped": n_skip,
            "offers_inserted": o_ins,
            "offers_skipped": o_skip,
        }

    @app.get("/api/v1/companion/offers", dependencies=[Depends(verify_api_key)])
    async def list_companion_offers(limit: int = 100) -> dict[str, Any]:
        rows = store.list_offer_captures(limit=limit)
        return {
            "count": len(rows),
            "offers": [r.model_dump(mode="json") for r in rows],
        }

    def _sync_obd_sheets(days: int = 90) -> dict[str, Any]:
        now_utc = ensure_utc(clock())
        overview = build_overview_payload(
            store=store, config=config, home_geofence=home_geofence, as_of=now_utc
        )
        trips_rep = build_trips_report(
            store=store, config=config, days=days, home_geofence=home_geofence, as_of=now_utc
        )
        efficiency = build_efficiency_breakdown(
            store=store,
            config=config,
            days=min(days, 30),
            home_geofence=home_geofence,
            as_of=now_utc,
        )
        health = build_vehicle_health_report(
            store=store, config=config, days=min(days, 30), as_of=now_utc
        )
        return obd_sync.sync_obd_views(
            overview=overview,
            trips_report=trips_rep,
            efficiency=efficiency,
            health=health,
            tz_name=config.vehicle.timezone,
        )

    async def _enrich_and_sync_sheets(days: int = 90, enrich: bool = True) -> dict[str, Any]:
        if enrich:
            await enrich_recent_trips(
                store=store,
                config=config,
                days=min(days, 30),
                elevation_provider=elev_adapter,
                weather_provider=wx_adapter,
                home_geofence=home_geofence,
                as_of=ensure_utc(clock()),
            )
        return _sync_obd_sheets(days=days)

    @app.post("/api/v1/telemetry/batch", dependencies=[Depends(verify_api_key)])
    async def ingest_telemetry_batch(
        request: Request,
        background_tasks: BackgroundTasks,
    ) -> dict[str, Any]:
        payload_dict = await _decode_json_body(request)
        batch = TelemetryBatchRequest.model_validate(payload_dict)
        inserted = updated = skipped_duplicate = 0
        for reading in batch.readings:
            res = store.upsert_telemetry_dedup(reading, staleness_ignored=False)
            if res == "inserted":
                inserted += 1
            elif res == "updated":
                updated += 1
            else:
                skipped_duplicate += 1
        if inserted > 0 or updated > 0:
            background_tasks.add_task(_enrich_and_sync_sheets, 90, True)
        return {
            "status": "ok",
            "inserted": inserted,
            "updated": updated,
            "skipped_duplicate": skipped_duplicate,
        }

    @app.post("/api/v1/timeline/import", dependencies=[Depends(verify_api_key)])
    async def upload_timeline_json(request: Request) -> dict[str, Any]:
        payload = await _decode_json_body(request)
        res = import_timeline_json(payload, store=store)
        return res.model_dump(mode="json")

    async def _run_trip_enrichment(trip_start_utc: datetime) -> dict[str, Any]:
        target = ensure_utc(trip_start_utc)
        pts = store.get_telemetry_between(
            target - timedelta(seconds=5),
            target + timedelta(hours=6),
            include_stale=False,
        )
        res = await enrich_trip(
            trip_start_utc=target,
            telemetry=pts,
            store=store,
            elevation_provider=elev_adapter,
            weather_provider=wx_adapter,
        )
        return res.model_dump(mode="json")

    @app.post("/api/v1/trips/enrich", dependencies=[Depends(verify_api_key)])
    async def trigger_trip_enrichment(
        req: EnrichTripRequest,
        background_tasks: BackgroundTasks,
        sync: bool = False,
    ) -> dict[str, Any]:
        if sync:
            return await _run_trip_enrichment(req.trip_start_utc)
        background_tasks.add_task(_run_trip_enrichment, req.trip_start_utc)
        return {"status": "scheduled", "trip_start_utc": ensure_utc(req.trip_start_utc).isoformat()}

    @app.get("/api/v1/overview", dependencies=[Depends(verify_api_key)])
    async def api_overview() -> dict[str, Any]:
        return build_overview_payload(
            store=store, config=config, home_geofence=home_geofence, as_of=clock()
        )

    @app.get("/api/v1/trips", dependencies=[Depends(verify_api_key)])
    async def api_trips(days: int = 30, category: str | None = None) -> dict[str, Any]:
        return build_trips_report(
            store=store,
            config=config,
            days=days,
            category=category,
            home_geofence=home_geofence,
            as_of=clock(),
        )

    @app.get("/api/v1/trips/detail", dependencies=[Depends(verify_api_key)])
    async def api_trip_detail(start_utc: datetime) -> dict[str, Any]:
        detail = build_trip_detail(
            store=store,
            config=config,
            start_utc=start_utc,
            home_geofence=home_geofence,
            as_of=clock(),
        )
        if detail is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Trip not found",
            )
        return detail

    @app.get("/api/v1/efficiency", dependencies=[Depends(verify_api_key)])
    async def api_efficiency(days: int = 30) -> dict[str, Any]:
        return build_efficiency_breakdown(
            store=store,
            config=config,
            days=days,
            home_geofence=home_geofence,
            as_of=clock(),
        )

    @app.get("/api/v1/health", dependencies=[Depends(verify_api_key)])
    async def api_health(days: int = 30) -> dict[str, Any]:
        return build_vehicle_health_report(
            store=store, config=config, days=days, as_of=clock()
        )

    @app.post("/api/v1/places/alias", dependencies=[Depends(verify_api_key)])
    async def set_place_alias(req: PlaceAliasRequest) -> dict[str, Any]:
        store.upsert_place_alias(req.place_id, req.alias_name)
        return {"status": "ok", "place_id": req.place_id, "alias_name": req.alias_name}

    @app.post("/api/v1/sheets/sync", dependencies=[Depends(verify_api_key)])
    async def api_sync_sheets(days: int = 90, enrich: bool = True) -> dict[str, Any]:
        return await _enrich_and_sync_sheets(days=days, enrich=enrich)

    @app.get("/api/v1/sheets/preview", dependencies=[Depends(verify_api_key)])
    async def api_sheets_preview(
        tab: str | None = None,
        max_rows: int = 60,
    ) -> dict[str, Any]:
        return obd_sync.read_tab_preview(tab_name=tab, max_rows=max_rows)

    @app.get("/api/v1/refuels/summary", dependencies=[Depends(verify_api_key)])
    async def api_refuels_summary(limit: int = 15) -> dict[str, Any]:
        return build_refuel_summary_payload(
            store=store, config=config, as_of=clock(), limit=limit
        )

    @app.post("/api/v1/refuels", dependencies=[Depends(verify_api_key)])
    async def api_log_refuel(req: RefuelEntryRequest) -> dict[str, Any]:
        now_utc = ensure_utc(req.timestamp) if req.timestamp is not None else ensure_utc(clock())
        existing_refuels = store.get_refuels_between()
        prev_odo = next(
            (r.odometer for r in reversed(existing_refuels) if r.odometer is not None),
            None,
        )

        trip_miles = round(req.trip_miles, 1) if req.trip_miles is not None else None
        if req.odometer is not None:
            derived_odo = round(req.odometer, 1)
        elif (
            trip_miles is not None
            and trip_miles > 1000.0
            and prev_odo is not None
            and trip_miles > prev_odo
        ):
            # Guard against total odometer accidentally typed into the Trip Miles field.
            derived_odo = trip_miles
            delta = round(derived_odo - prev_odo, 1)
            trip_miles = delta if delta <= 1000.0 else None
        elif prev_odo is not None and trip_miles is not None:
            derived_odo = round(prev_odo + trip_miles, 1)
        else:
            derived_odo = None

        if trip_miles is None and derived_odo is not None and prev_odo is not None and derived_odo > prev_odo:
            delta = round(derived_odo - prev_odo, 1)
            trip_miles = delta if delta <= 1000.0 else None

        raw_card = (req.card_used or "").strip()
        norm_card = normalize_card_name(raw_card) if raw_card else None
        station_name = (req.station or "").strip()
        is_costco = (
            "costco" in station_name.lower()
            if station_name
            else (norm_card == "costco_visa")
        )
        if not station_name:
            station_name = "Costco Gas" if is_costco else "Manual Entry"

        if not norm_card:
            quarter = ((now_utc.month - 1) // 3) + 1
            ytd_before = store.get_ytd_gas_spend(year=now_utc.year, quarter=quarter)
            norm_card, _ = select_best_card(is_costco, ytd_before, config)

        metadata: dict[str, Any] = {}
        if raw_card:
            metadata["card_label"] = raw_card
        if trip_miles is not None:
            metadata["trip_miles"] = trip_miles
        if req.displayed_mpg is not None:
            metadata["displayed_mpg"] = round(req.displayed_mpg, 1)

        total_cost = round(req.gallons * req.price_per_gal, 2)
        event = RefuelEvent(
            timestamp=now_utc,
            gallons=round(req.gallons, 4),
            price_per_gal=round(req.price_per_gal, 4),
            station=station_name,
            odometer=derived_odo,
            card_used=norm_card,
            is_costco=is_costco,
            is_full_tank=req.is_full_tank,
            total_cost_usd=total_cost,
            metadata=metadata,
        )
        store.record_refuel(event)
        synced = refuel_sheet_sync.sync_refuel(event)
        dash_res = _sync_obd_sheets(days=90)

        summary = build_refuel_summary_payload(
            store=store, config=config, as_of=clock(), limit=5
        )
        latest_comp = summary["recent_comparisons"][0] if summary["recent_comparisons"] else None
        eff_mpg = store.get_effective_mpg(
            config.vehicle.baseline_mpg,
            window_fillups=config.vehicle.mpg_window_fillups,
            since_date=config.vehicle.mpg_since_date,
            safety_factor=config.vehicle.mpg_safety_factor,
        )
        return {
            "status": "logged",
            "timestamp": now_utc.isoformat(),
            "station": station_name,
            "odometer": derived_odo,
            "trip_miles": trip_miles,
            "card_used": norm_card,
            "is_full_tank": req.is_full_tank,
            "total_cost_usd": total_cost,
            "effective_mpg": eff_mpg,
            "synced_to_sheets": synced,
            "dashboard_synced": bool(dash_res.get("synced")),
            "comparison": latest_comp,
        }

    return app


def main() -> None:
    """Run the FastAPI telemetry server via Uvicorn."""
    settings = RuntimeSettings()
    config = load_app_config(settings.config_path)
    store = FuelAdvisorStore(settings.db_path)
    provider = GooglePlacesStationAdapter(
        api_key=settings.google_maps_api_key, store=store, config=config
    )
    notifier = NtfyNotifier(
        base_url=settings.ntfy_base_url,
        topic=settings.ntfy_topic,
        token=settings.ntfy_token,
    )
    has_sheets = bool(
        settings.google_sheets_spreadsheet_id
        and settings.google_sheets_credentials_path
    )
    obd_sheets_sync: ObdTelemetrySheetsSyncAdapter = (
        GoogleSheetsObdTelemetrySync(
            spreadsheet_id=settings.google_sheets_spreadsheet_id,
            credentials_path=settings.google_sheets_credentials_path,
        )
        if has_sheets
        else NoOpObdTelemetrySheetsSync()
    )
    refuel_sync: RefuelSyncAdapter = (
        GoogleSheetsRefuelSync(
            spreadsheet_id=settings.google_sheets_spreadsheet_id,
            credentials_path=settings.google_sheets_credentials_path,
            worksheet_name=settings.google_sheets_form_responses_tab,
            tz_name=config.vehicle.timezone,
        )
        if has_sheets
        else NoOpRefuelSync()
    )
    app = create_app(
        store=store,
        station_provider=provider,
        notifier=notifier,
        config=config,
        api_key=settings.telemetry_api_key,
        home_geofence=resolve_home_geofence(settings),
        obd_sheets_sync=obd_sheets_sync,
        refuel_sync=refuel_sync,
    )
    try:
        uvicorn.run(app, host=settings.server_host, port=settings.server_port)
    finally:
        store.close()

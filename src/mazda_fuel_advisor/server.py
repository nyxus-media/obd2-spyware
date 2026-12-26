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
    _compute_trips_and_calibration,
    build_dashboard_payload,
    build_efficiency_breakdown,
    build_overview_payload,
    build_refuel_summary_payload,
    build_trip_detail,
    build_trips_report,
    build_vehicle_health_report,
    record_and_sync_refuel,
    resolve_home_geofence,
)
from mazda_fuel_advisor.calendar_autostart import CachedCalendarShiftEndProvider
from pathlib import Path
from mazda_fuel_advisor.config import AppConfig, RuntimeSettings, load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.earnings_pipeline import resolve_hourly_time_value
from mazda_fuel_advisor.enrichment import (
    ElevationProvider,
    NominatimPlaceAdapter,
    OpenMeteoNwsWeatherAdapter,
    PlaceProvider,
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
from mazda_fuel_advisor.offer_advisor import evaluate_contextual_offer, query_nearby_area_stats
from mazda_fuel_advisor.order_tagging import NominatimReverseGeocoderAdapter, ReverseGeocoder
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
    enrich_and_sync_obd_sheets,
    sync_obd_sheets_from_store,
)
from mazda_fuel_advisor.stations import (
    GooglePlacesStationAdapter,
    StationProvider,
    pinned_candidates,
    rank_gas_stops,
)
from mazda_fuel_advisor.telemetry import evaluate_telemetry
from mazda_fuel_advisor.timeline_import import import_timeline_json
from mazda_fuel_advisor.trip_analytics import evaluate_vehicle_health, segment_trips_and_cycles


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


class OfferEvaluateRequest(BaseModel):
    """Payload from the Android OCR watcher requesting a context-aware $/mi verdict."""

    payout_usd: float = Field(gt=0.0)
    offer_miles: float = Field(gt=0.0)
    est_minutes: int | None = None
    dropoff_lat: float | None = None
    dropoff_lon: float | None = None
    dropoff_hint: str | None = None
    current_ar_pct: float | None = None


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
    shift_end_provider: Callable[[datetime], datetime | None] | None = None,
    reverse_geocoder: ReverseGeocoder | None = None,
    place_provider: PlaceProvider | None = None,
) -> FastAPI:
    """Create configured FastAPI application for telemetry ingestion."""
    app = FastAPI(title="obd2 spyware", version="0.3.0")
    clock = now_fn or (lambda: datetime.now(timezone.utc))
    elev_adapter: ElevationProvider = elevation_provider or UsgsEpqsElevationAdapter()
    wx_adapter: WeatherProvider = weather_provider or OpenMeteoNwsWeatherAdapter()
    obd_sync: ObdTelemetrySheetsSyncAdapter = obd_sheets_sync or NoOpObdTelemetrySheetsSync()
    refuel_sheet_sync: RefuelSyncAdapter = refuel_sync or NoOpRefuelSync()
    last_deep_health_check_at: datetime | None = None

    async def _check_and_notify_vehicle_health(
        anchor_ts: datetime,
        now_utc: datetime,
        *,
        force_deep: bool = False,
    ) -> None:
        nonlocal last_deep_health_check_at
        recent_for_health = store.get_recent_telemetry(
            since=anchor_ts - timedelta(minutes=15),
            include_stale=False,
        )
        run_deep = (
            force_deep
            or last_deep_health_check_at is None
            or abs((now_utc - last_deep_health_check_at).total_seconds()) >= 300.0
        )
        trips: list[Any] = []
        cycles: list[Any] = []
        if run_deep:
            last_deep_health_check_at = now_utc
            trips, _, _ = _compute_trips_and_calibration(
                store, config, days=14, home_geofence=home_geofence, as_of=now_utc
            )
            cycles = [c for t in trips for c in t.cycles]

        health_anomalies = evaluate_vehicle_health(
            recent_telemetry=recent_for_health,
            recent_cycles=cycles,
            recent_trips=trips,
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
                if reading.lat == 0.0 and reading.lon == 0.0:
                    ranked = []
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
            await _check_and_notify_vehicle_health(
                reading.timestamp, now_utc, force_deep=False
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

    @app.post("/api/v1/offers/evaluate", dependencies=[Depends(verify_api_key)])
    async def evaluate_live_offer(req: OfferEvaluateRequest) -> dict[str, Any]:
        now_utc = ensure_utc(clock())
        shift_end_utc: datetime | None = None
        if shift_end_provider is not None:
            try:
                shift_end_utc = shift_end_provider(now_utc)
            except Exception:
                shift_end_utc = None
        area_stats = query_nearby_area_stats(
            store, req.dropoff_lat, req.dropoff_lon, now_utc, config=config
        )
        home_lat = home_geofence[0] if home_geofence is not None else None
        home_lon = home_geofence[1] if home_geofence is not None else None
        evaluation = evaluate_contextual_offer(
            payout_usd=req.payout_usd,
            offer_miles=req.offer_miles,
            dropoff_lat=req.dropoff_lat,
            dropoff_lon=req.dropoff_lon,
            config=config.offer_advisor,
            now_utc=now_utc,
            est_minutes=req.est_minutes,
            shift_end_utc=shift_end_utc,
            home_lat=home_lat,
            home_lon=home_lon,
            area_stats=area_stats,
            current_ar_pct=req.current_ar_pct,
            timezone_name=config.vehicle.timezone,
        )
        return evaluation.model_dump(mode="json")

    def _sync_obd_sheets(days: int = 90) -> dict[str, Any]:
        return sync_obd_sheets_from_store(
            store=store,
            config=config,
            obd_sync=obd_sync,
            days=days,
            home_geofence=home_geofence,
            as_of=ensure_utc(clock()),
        )

    async def _enrich_and_sync_sheets(days: int = 90, enrich: bool = True) -> dict[str, Any]:
        res, _ = await enrich_and_sync_obd_sheets(
            store=store,
            config=config,
            obd_sync=obd_sync,
            days=days,
            enrich=enrich,
            home_geofence=home_geofence,
            as_of=ensure_utc(clock()),
            elevation_provider=elev_adapter,
            weather_provider=wx_adapter,
        )
        return res

    @app.post("/api/v1/telemetry/batch", dependencies=[Depends(verify_api_key)])
    async def ingest_telemetry_batch(
        request: Request,
        background_tasks: BackgroundTasks,
    ) -> dict[str, Any]:
        payload_dict = await _decode_json_body(request)
        batch = TelemetryBatchRequest.model_validate(payload_dict)
        inserted, updated, skipped_duplicate = store.upsert_telemetry_batch(
            batch.readings, staleness_ignored=False
        )
        if inserted > 0 or updated > 0:
            if any(
                r.coolant_temp_c is not None
                or r.control_module_v is not None
                or r.ltft_pct is not None
                for r in batch.readings
            ):
                anchor_ts = max(r.timestamp for r in batch.readings)
                await _check_and_notify_vehicle_health(
                    anchor_ts, ensure_utc(clock()), force_deep=True
                )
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
        win_start = target - timedelta(minutes=5)
        win_end = target + timedelta(hours=12)
        window_pts = store.get_telemetry_between(
            win_start, win_end, include_stale=False
        )
        samples = store.get_companion_samples_between(win_start, win_end)
        trips = segment_trips_and_cycles(
            telemetry=window_pts,
            companion_samples=samples,
            home_geofence=home_geofence,
            config=config,
        )
        matched = next(
            (t for t in trips if abs((t.start_utc - target).total_seconds()) <= 2.0),
            None,
        )
        if matched is not None:
            pts = [
                p
                for p in window_pts
                if matched.start_utc <= p.timestamp <= matched.end_utc
            ]
        else:
            pts = [
                p
                for p in window_pts
                if (target - timedelta(seconds=5)) <= p.timestamp <= (target + timedelta(hours=6))
            ]
        res = await enrich_trip(
            trip_start_utc=target,
            telemetry=pts,
            store=store,
            elevation_provider=elev_adapter,
            weather_provider=wx_adapter,
            reverse_geocoder=reverse_geocoder,
            place_provider=place_provider,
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

    @app.get("/api/v1/dashboard", dependencies=[Depends(verify_api_key)])
    async def api_dashboard(days: int = 30) -> dict[str, Any]:
        return build_dashboard_payload(
            store=store,
            config=config,
            days=days,
            home_geofence=home_geofence,
            as_of=clock(),
            spreadsheet_url=obd_sync.spreadsheet_url,
            sheets_configured=obd_sync.is_configured,
        )

    @app.get("/api/v1/refuels/summary", dependencies=[Depends(verify_api_key)])
    async def api_refuels_summary(limit: int = 15) -> dict[str, Any]:
        return build_refuel_summary_payload(
            store=store, config=config, as_of=clock(), limit=limit
        )

    @app.post("/api/v1/refuels", dependencies=[Depends(verify_api_key)])
    async def api_log_refuel(req: RefuelEntryRequest) -> dict[str, Any]:
        now_utc = ensure_utc(req.timestamp) if req.timestamp is not None else ensure_utc(clock())
        recorded = record_and_sync_refuel(
            store=store,
            config=config,
            gallons=req.gallons,
            price_per_gal=req.price_per_gal,
            timestamp=now_utc,
            station=req.station,
            odometer=req.odometer,
            trip_miles=req.trip_miles,
            displayed_mpg=req.displayed_mpg,
            card_used=req.card_used,
            is_full_tank=req.is_full_tank,
            refuel_sync=refuel_sheet_sync,
        )
        dash_res = _sync_obd_sheets(days=90)

        summary = build_refuel_summary_payload(
            store=store, config=config, as_of=clock(), limit=5
        )
        latest_comp = summary["recent_comparisons"][0] if summary["recent_comparisons"] else None
        return {
            "status": "logged",
            "timestamp": now_utc.isoformat(),
            "station": recorded.event.station,
            "odometer": recorded.odometer,
            "trip_miles": recorded.trip_miles,
            "card_used": recorded.event.card_used,
            "is_full_tank": req.is_full_tank,
            "total_cost_usd": recorded.event.total_cost_usd,
            "effective_mpg": recorded.effective_mpg,
            "synced_to_sheets": recorded.synced_to_sheets,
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
    cal_creds_raw = (
        settings.google_calendar_credentials_path
        or settings.google_sheets_credentials_path
    )
    cal_ids = [c.strip() for c in settings.google_calendar_ids.split(",") if c.strip()]
    shift_end_provider = CachedCalendarShiftEndProvider(
        calendar_ids=cal_ids,
        creds_path=Path(cal_creds_raw) if cal_creds_raw else None,
    )
    app = create_app(
        store=store,
        station_provider=provider,
        notifier=notifier,
        config=config,
        api_key=settings.telemetry_api_key,
        weather_provider=OpenMeteoNwsWeatherAdapter(nws_station=settings.nws_station),
        home_geofence=resolve_home_geofence(settings),
        obd_sheets_sync=obd_sheets_sync,
        refuel_sync=refuel_sync,
        shift_end_provider=shift_end_provider,
        reverse_geocoder=NominatimReverseGeocoderAdapter(),
        place_provider=NominatimPlaceAdapter(),
    )
    try:
        uvicorn.run(app, host=settings.server_host, port=settings.server_port)
    finally:
        store.close()

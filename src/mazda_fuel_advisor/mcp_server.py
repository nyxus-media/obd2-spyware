"""Stdio MCP server for Antigravity (agy) interactive vehicle & refuel queries."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from mcp.server.mcpserver import MCPServer

from mazda_fuel_advisor.analytics_queries import (
    build_efficiency_breakdown,
    build_overview_payload,
    build_trips_report,
    build_vehicle_health_report,
    resolve_home_geofence,
)
from mazda_fuel_advisor.config import AppConfig, RuntimeSettings, load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.enrichment import enrich_recent_trips
from mazda_fuel_advisor.earnings_pipeline import (
    build_earnings_summary,
    import_earnings_path,
    log_shift_mileage as persist_shift_mileage,
    resolve_hourly_time_value,
)
from mazda_fuel_advisor.models import RefuelEvent, ensure_utc
from mazda_fuel_advisor.notifier import Notifier, NtfyNotifier
from mazda_fuel_advisor.sheets_sync import (
    GoogleSheetsObdTelemetrySync,
    GoogleSheetsRefuelSync,
    GoogleSheetsWeeklyEarningsSync,
    NoOpObdTelemetrySheetsSync,
    NoOpRefuelSync,
    NoOpWeeklyEarningsSync,
    ObdTelemetrySheetsSyncAdapter,
    RefuelSyncAdapter,
    WeeklyEarningsSyncAdapter,
)
from mazda_fuel_advisor.stations import (
    GooglePlacesStationAdapter,
    StationProvider,
    rank_gas_stops,
    select_best_card,
)
from mazda_fuel_advisor.timeline_import import (
    import_timeline_json as run_timeline_json_import,
)
from mazda_fuel_advisor.carscanner_csv import (
    import_carscanner_csv as run_carscanner_csv_import,
)
from mazda_fuel_advisor.torque_csv import (
    import_torque_csv as run_torque_csv_import,
)


class FuelAdvisorMCPService:
    """Core logic behind the three MCP tools, testable without stdio transport."""

    def __init__(
        self,
        store: FuelAdvisorStore,
        station_provider: StationProvider,
        config: AppConfig,
        sync_adapter: RefuelSyncAdapter | None = None,
        earnings_sync_adapter: WeeklyEarningsSyncAdapter | None = None,
        notifier: Notifier | None = None,
        earnings_folder: str | None = None,
        now_fn: Callable[[], datetime] | None = None,
        home_geofence: tuple[float, float, float] | None = None,
        timeline_folder: str = "",
        torque_csv_folder: str = "",
        obd_sheets_sync: ObdTelemetrySheetsSyncAdapter | None = None,
    ) -> None:
        self._store = store
        self._provider = station_provider
        self._config = config
        self._sync = sync_adapter or NoOpRefuelSync()
        self._earnings_sync = earnings_sync_adapter or NoOpWeeklyEarningsSync()
        self._obd_sheets_sync = obd_sheets_sync or NoOpObdTelemetrySheetsSync()
        self._notifier = notifier
        self._earnings_folder = earnings_folder or config.earnings.folder_path
        self._clock = now_fn or (lambda: datetime.now(timezone.utc))
        self._home_geofence = home_geofence
        self._timeline_folder = timeline_folder
        self._torque_csv_folder = torque_csv_folder

    def _effective_mpg(self) -> float:
        return self._store.get_effective_mpg(
            self._config.vehicle.baseline_mpg,
            window_fillups=self._config.vehicle.mpg_window_fillups,
            since_date=self._config.vehicle.mpg_since_date,
            safety_factor=self._config.vehicle.mpg_safety_factor,
        )

    def get_live_vehicle_state(self) -> dict[str, Any]:
        now_utc = ensure_utc(self._clock())
        latest = self._store.get_latest_telemetry()
        alert_state = self._store.get_alert_state()
        mpg = self._effective_mpg()
        quarter = ((now_utc.month - 1) // 3) + 1
        ytd = self._store.get_ytd_gas_spend(year=now_utc.year, quarter=quarter)

        ytd_summary = {
            "costco_visa_usd": ytd.costco_visa_usd,
            "costco_visa_cap_usd": self._config.cards.costco_visa.annual_cap_usd,
            "usaa_amex_usd": ytd.usaa_amex_usd,
            "usaa_amex_cap_usd": self._config.cards.usaa_amex.annual_cap_usd,
            "discover_it_quarter_usd": ytd.discover_it_quarter_usd,
            "discover_it_cap_usd": self._config.cards.discover_it.quarterly_cap_usd,
        }

        eff_time_val = resolve_hourly_time_value(
            store=self._store, config=self._config, as_of=now_utc
        )

        if latest is None:
            return {
                "status": "no_telemetry",
                "alert_level": alert_state.level.value,
                "effective_mpg": mpg,
                "effective_hourly_time_value_usd": eff_time_val,
                "stale": True,
                "ytd_card_spend": ytd_summary,
            }

        window_since = latest.timestamp - timedelta(
            minutes=self._config.smoothing.window_minutes
        )
        recent = self._store.get_recent_telemetry(since=window_since, include_stale=False)
        if recent:
            smoothed_pct = sum(r.fuel_pct for r in recent) / len(recent)
        else:
            smoothed_pct = latest.fuel_pct
        estimated_range = (
            (smoothed_pct / 100.0) * self._config.vehicle.tank_gallons * mpg
        )
        stale = (now_utc - latest.timestamp) > timedelta(
            minutes=self._config.smoothing.max_reading_age_minutes
        )

        return {
            "status": "ok",
            "smoothed_fuel_pct": round(smoothed_pct, 2),
            "estimated_range_miles": round(estimated_range, 1),
            "effective_mpg": mpg,
            "effective_hourly_time_value_usd": eff_time_val,
            "stale": stale,
            "alert_level": alert_state.level.value,
            "last_costco_closing_alert_date": alert_state.last_costco_closing_alert_date,
            "latest_reading": {
                "timestamp": latest.timestamp.isoformat(),
                "fuel_pct": latest.fuel_pct,
                "lat": latest.lat,
                "lon": latest.lon,
                "bearing": latest.bearing,
                "speed_mph": latest.speed_mph,
                "active_destination": latest.active_destination,
                "source": latest.source,
                "raw_pid": latest.raw_pid,
            },
            "ytd_card_spend": ytd_summary,
        }

    async def find_optimal_gas_stops(
        self,
        max_detour_miles: float | None = None,
        destination_override: str | None = None,
    ) -> dict[str, Any]:
        now_utc = ensure_utc(self._clock())
        latest = self._store.get_latest_telemetry()
        if latest is None:
            return {"status": "no_telemetry", "stations": []}

        mpg = self._effective_mpg()
        quarter = ((now_utc.month - 1) // 3) + 1
        ytd = self._store.get_ytd_gas_spend(year=now_utc.year, quarter=quarter)
        candidates = await self._provider.get_candidates(
            latest.lat, latest.lon, now=now_utc
        )
        eff_time_val = resolve_hourly_time_value(
            store=self._store, config=self._config, as_of=now_utc
        )
        ranked = rank_gas_stops(
            lat=latest.lat,
            lon=latest.lon,
            bearing=latest.bearing,
            speed_mph=latest.speed_mph,
            fuel_pct=latest.fuel_pct,
            mpg=mpg,
            ytd_spend=ytd,
            candidates=candidates,
            config=self._config,
            now=now_utc,
            max_detour_miles_override=max_detour_miles,
            hourly_time_value_override=eff_time_val,
        )
        return {
            "status": "ok",
            "destination_used": destination_override or latest.active_destination,
            "stations": [s.model_dump() for s in ranked],
        }

    def log_refuel_event(
        self,
        gallons: float,
        price_per_gal: float,
        station: str,
        odometer: float | None = None,
        card_used: str | None = None,
        is_full_tank: bool = True,
    ) -> dict[str, Any]:
        now_utc = ensure_utc(self._clock())
        is_costco = "costco" in station.lower()
        quarter = ((now_utc.month - 1) // 3) + 1
        ytd_before = self._store.get_ytd_gas_spend(year=now_utc.year, quarter=quarter)

        chosen_card = card_used
        if not chosen_card:
            chosen_card, _ = select_best_card(is_costco, ytd_before, self._config)

        total_cost = round(gallons * price_per_gal, 2)
        event = RefuelEvent(
            timestamp=now_utc,
            gallons=gallons,
            price_per_gal=price_per_gal,
            station=station,
            odometer=odometer,
            card_used=chosen_card,
            is_costco=is_costco,
            is_full_tank=is_full_tank,
            total_cost_usd=total_cost,
        )
        self._store.record_refuel(event)
        synced = self._sync.sync_refuel(event)
        new_mpg = self._effective_mpg()
        ytd_after = self._store.get_ytd_gas_spend(year=now_utc.year, quarter=quarter)

        return {
            "status": "logged",
            "station": station,
            "is_costco": is_costco,
            "card_used": chosen_card,
            "total_cost_usd": total_cost,
            "effective_mpg": new_mpg,
            "synced_to_sheets": synced,
            "ytd_card_spend": ytd_after.model_dump(),
        }

    async def import_uber_earnings(
        self,
        path: str | None = None,
        sync_sheets: bool = True,
        notify: bool = False,
        resync_sheets: bool = False,
    ) -> dict[str, Any]:
        target = path or self._earnings_folder
        sync_adapter = (
            self._earnings_sync if sync_sheets else NoOpWeeklyEarningsSync()
        )
        now_utc = ensure_utc(self._clock())
        batch = await import_earnings_path(
            target=target,
            store=self._store,
            config=self._config,
            sheets_sync=sync_adapter,
            notifier=self._notifier,
            notify=notify,
            resync_sheets=resync_sheets,
            as_of=now_utc,
        )
        return batch.model_dump(mode="json")

    def get_earnings_summary(
        self,
        weeks: int = 4,
        include_shifts: bool = True,
    ) -> dict[str, Any]:
        now_utc = ensure_utc(self._clock())
        return build_earnings_summary(
            store=self._store,
            config=self._config,
            weeks=weeks,
            include_shifts=include_shifts,
            as_of=now_utc,
        )

    def log_shift_mileage(
        self,
        shift_date: str,
        miles: float,
        shift_index: int = 1,
        notes: str | None = None,
        sync_sheets: bool = True,
    ) -> dict[str, Any]:
        now_utc = ensure_utc(self._clock())
        sync_adapter = (
            self._earnings_sync if sync_sheets else NoOpWeeklyEarningsSync()
        )
        return persist_shift_mileage(
            shift_date_local=shift_date,
            miles=miles,
            store=self._store,
            config=self._config,
            shift_index=shift_index,
            notes=notes,
            sheets_sync=sync_adapter,
            as_of=now_utc,
        )

    def get_trip_summary(
        self,
        days: int = 14,
        category: str | None = None,
    ) -> dict[str, Any]:
        now_utc = ensure_utc(self._clock())
        return build_trips_report(
            store=self._store,
            config=self._config,
            days=days,
            category=category,
            home_geofence=self._home_geofence,
            as_of=now_utc,
        )

    def get_efficiency_breakdown(self, days: int = 30) -> dict[str, Any]:
        now_utc = ensure_utc(self._clock())
        return build_efficiency_breakdown(
            store=self._store,
            config=self._config,
            days=days,
            home_geofence=self._home_geofence,
            as_of=now_utc,
        )

    def get_vehicle_health(self, days: int = 30) -> dict[str, Any]:
        now_utc = ensure_utc(self._clock())
        return build_vehicle_health_report(
            store=self._store,
            config=self._config,
            days=days,
            as_of=now_utc,
        )

    def import_google_timeline(self, path: str | None = None) -> dict[str, Any]:
        target = path or self._timeline_folder
        if not target:
            raise ValueError("No Timeline.json path provided and TIMELINE_FOLDER is unset")
        return run_timeline_json_import(target, store=self._store).model_dump(mode="json")

    def import_torque_csv(self, path: str | None = None) -> dict[str, Any]:
        target = path or self._torque_csv_folder
        if not target:
            raise ValueError("No Torque CSV path provided and TORQUE_CSV_FOLDER is unset")
        return run_torque_csv_import(
            target, store=self._store, config=self._config
        ).model_dump(mode="json")

    def import_carscanner_csv(self, path: str, bucket_seconds: int = 5) -> dict[str, Any]:
        return run_carscanner_csv_import(
            path, store=self._store, config=self._config, bucket_seconds=bucket_seconds
        ).model_dump(mode="json")

    def set_place_alias(self, place_id: str, alias_name: str) -> dict[str, Any]:
        self._store.upsert_place_alias(place_id, alias_name)
        return {"status": "ok", "place_id": place_id, "alias_name": alias_name}

    async def sync_obd_sheets(self, days: int = 90, enrich: bool = True) -> dict[str, Any]:
        now_utc = ensure_utc(self._clock())
        if enrich:
            await enrich_recent_trips(
                store=self._store,
                config=self._config,
                days=min(days, 30),
                home_geofence=self._home_geofence,
                as_of=now_utc,
            )
        overview = build_overview_payload(
            store=self._store,
            config=self._config,
            home_geofence=self._home_geofence,
            as_of=now_utc,
        )
        trips_rep = build_trips_report(
            store=self._store,
            config=self._config,
            days=days,
            home_geofence=self._home_geofence,
            as_of=now_utc,
        )
        efficiency = build_efficiency_breakdown(
            store=self._store,
            config=self._config,
            days=min(days, 30),
            home_geofence=self._home_geofence,
            as_of=now_utc,
        )
        health = build_vehicle_health_report(
            store=self._store, config=self._config, days=min(days, 30), as_of=now_utc
        )
        return self._obd_sheets_sync.sync_obd_views(
            overview=overview,
            trips_report=trips_rep,
            efficiency=efficiency,
            health=health,
            tz_name=self._config.vehicle.timezone,
        )


def _build_runtime_service() -> tuple[FuelAdvisorMCPService, FuelAdvisorStore]:
    settings = RuntimeSettings()
    config = load_app_config(settings.config_path)
    store = FuelAdvisorStore(settings.db_path)
    provider = GooglePlacesStationAdapter(
        api_key=settings.google_maps_api_key, store=store, config=config
    )
    has_sheets = bool(
        settings.google_sheets_spreadsheet_id
        and settings.google_sheets_credentials_path
    )
    sync: RefuelSyncAdapter = (
        GoogleSheetsRefuelSync(
            spreadsheet_id=settings.google_sheets_spreadsheet_id,
            credentials_path=settings.google_sheets_credentials_path,
            worksheet_name=settings.google_sheets_form_responses_tab,
            tz_name=config.vehicle.timezone,
        )
        if has_sheets
        else NoOpRefuelSync()
    )
    earnings_sync: WeeklyEarningsSyncAdapter = (
        GoogleSheetsWeeklyEarningsSync(
            spreadsheet_id=settings.google_sheets_spreadsheet_id,
            credentials_path=settings.google_sheets_credentials_path,
            worksheet_name=config.earnings.sheets_worksheet_name,
        )
        if has_sheets
        else NoOpWeeklyEarningsSync()
    )
    notifier = (
        NtfyNotifier(
            base_url=settings.ntfy_base_url,
            topic=settings.ntfy_topic,
            token=settings.ntfy_token,
        )
        if settings.ntfy_topic
        else None
    )
    return (
        FuelAdvisorMCPService(
            store=store,
            station_provider=provider,
            config=config,
            sync_adapter=sync,
            earnings_sync_adapter=earnings_sync,
            notifier=notifier,
            earnings_folder=settings.earnings_folder or config.earnings.folder_path,
            home_geofence=resolve_home_geofence(settings),
            timeline_folder=settings.timeline_folder,
            torque_csv_folder=settings.torque_csv_folder,
            obd_sheets_sync=(
                GoogleSheetsObdTelemetrySync(
                    spreadsheet_id=settings.google_sheets_spreadsheet_id,
                    credentials_path=settings.google_sheets_credentials_path,
                )
                if has_sheets
                else NoOpObdTelemetrySheetsSync()
            ),
        ),
        store,
    )


mcp = MCPServer("mazda-fuel-advisor")
_SERVICE: FuelAdvisorMCPService | None = None


def _get_service() -> FuelAdvisorMCPService:
    global _SERVICE
    if _SERVICE is None:
        _SERVICE, _ = _build_runtime_service()
    return _SERVICE


@mcp.tool()
def get_live_vehicle_state() -> dict[str, Any]:
    """Return latest smoothed fuel %, raw PID reading, estimated range, GPS, and YTD card spend."""
    return _get_service().get_live_vehicle_state()


@mcp.tool()
async def find_optimal_gas_stops(
    max_detour_miles: float | None = None,
    destination_override: str | None = None,
) -> dict[str, Any]:
    """Find and rank optimal gas stops along the current route vector or parked radius."""
    return await _get_service().find_optimal_gas_stops(
        max_detour_miles=max_detour_miles,
        destination_override=destination_override,
    )


@mcp.tool()
def log_refuel_event(
    gallons: float,
    price_per_gal: float,
    station: str,
    odometer: float | None = None,
    card_used: str | None = None,
    is_full_tank: bool = True,
) -> dict[str, Any]:
    """Log a fuel fill-up, update rolling MPG & YTD card spend, and optionally sync to Google Sheets."""
    return _get_service().log_refuel_event(
        gallons=gallons,
        price_per_gal=price_per_gal,
        station=station,
        odometer=odometer,
        card_used=card_used,
        is_full_tank=is_full_tank,
    )


@mcp.tool()
async def import_uber_earnings(
    path: str | None = None,
    sync_sheets: bool = True,
    notify: bool = False,
    resync_sheets: bool = False,
) -> dict[str, Any]:
    """Import Uber Eats weekly statement PDFs, compute shift/mileage P&L, and optionally sync/notify."""
    return await _get_service().import_uber_earnings(
        path=path,
        sync_sheets=sync_sheets,
        notify=notify,
        resync_sheets=resync_sheets,
    )


@mcp.tool()
def get_earnings_summary(
    weeks: int = 4,
    include_shifts: bool = True,
) -> dict[str, Any]:
    """Return recent weekly Uber Eats P&L, GPS mileage attribution, tax estimates, and effective $/hr."""
    return _get_service().get_earnings_summary(
        weeks=weeks,
        include_shifts=include_shifts,
    )


@mcp.tool()
def log_shift_mileage(
    shift_date: str,
    miles: float,
    shift_index: int = 1,
    notes: str | None = None,
    sync_sheets: bool = True,
) -> dict[str, Any]:
    """Log manual Trip A / odometer miles for a delivery shift and recompute P&L and IRS deductions."""
    return _get_service().log_shift_mileage(
        shift_date=shift_date,
        miles=miles,
        shift_index=shift_index,
        notes=notes,
        sync_sheets=sync_sheets,
    )


@mcp.tool()
def get_trip_summary(
    days: int = 14,
    category: str | None = None,
) -> dict[str, Any]:
    """Return segmented Ignition Cycles & Trips with calibrated MAF fuel breakdown and place labels."""
    return _get_service().get_trip_summary(days=days, category=category)


@mcp.tool()
def get_efficiency_breakdown(days: int = 30) -> dict[str, Any]:
    """Return fuel-burn decomposition across speed bands, trip categories, cold starts, idle, and weather."""
    return _get_service().get_efficiency_breakdown(days=days)


@mcp.tool()
def get_vehicle_health(days: int = 30) -> dict[str, Any]:
    """Return persistent vehicle-health anomalies, alert history, and LTFT / 12V / warmup series."""
    return _get_service().get_vehicle_health(days=days)


@mcp.tool()
def import_google_timeline(path: str | None = None) -> dict[str, Any]:
    """Import TimelineVisit place labels from an on-device Google Maps Timeline.json export."""
    return _get_service().import_google_timeline(path=path)


@mcp.tool()
def import_torque_csv(path: str | None = None) -> dict[str, Any]:
    """Backfill and deduplicate Torque Pro CSV logs against live telemetry."""
    return _get_service().import_torque_csv(path=path)


@mcp.tool()
def import_carscanner_csv(path: str, bucket_seconds: int = 5) -> dict[str, Any]:
    """Import Car Scanner ELM OBD2 CSV exports into telemetry_log using N-second buckets."""
    return _get_service().import_carscanner_csv(path=path, bucket_seconds=bucket_seconds)


@mcp.tool()
def set_place_alias(place_id: str, alias_name: str) -> dict[str, Any]:
    """Map an offline Google Timeline place_id to a friendly name (e.g., 'Costco Gas')."""
    return _get_service().set_place_alias(place_id=place_id, alias_name=alias_name)


@mcp.tool()
async def sync_obd_sheets(days: int = 90, enrich: bool = True) -> dict[str, Any]:
    """Enrich recent GPS trips (USGS 3DEP + Open-Meteo) and sync OBD Trips/Dashboard to Google Sheets."""
    return await _get_service().sync_obd_sheets(days=days, enrich=enrich)


def main() -> None:
    """Run the stdio MCP server."""
    mcp.run(transport="stdio")

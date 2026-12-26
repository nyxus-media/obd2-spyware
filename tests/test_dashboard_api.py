"""Integration tests for GET /api/v1/dashboard."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.models import (
    CompanionSample,
    EarningsTransaction,
    GeocodeResult,
    NtfyPayload,
    ParsedWeeklyStatement,
    RefuelEvent,
    StationCandidate,
    TelemetryReading,
    TripCategory,
)
from mazda_fuel_advisor.server import create_app


class _DummyStationProvider:
    async def get_candidates(
        self, lat: float, lon: float, now: datetime, force_refresh: bool = False
    ) -> list[StationCandidate]:
        return []


class _DummyNotifier:
    async def send(self, payload: NtfyPayload) -> None:
        return None


class _DummyConfiguredSheets:
    is_configured = True
    spreadsheet_url = "https://docs.google.com/spreadsheets/d/test-sheet-123/edit"

    def sync_obd_views(self, overview, trips_report, efficiency, health, tz_name):
        return {"synced": True, "trips_synced": 0, "spreadsheet_url": self.spreadsheet_url}

    def read_tab_preview(self, tab_name=None, max_rows=60):
        return {"configured": True}


def test_dashboard_endpoint_requires_api_key_and_returns_all_four_sections(tmp_path: Path) -> None:
    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "dash.db")
    now = datetime(2026, 12, 25, 18, 0, tzinfo=timezone.utc)
    try:
        # 1. Refuels
        r0 = RefuelEvent(
            timestamp=now - timedelta(days=4),
            gallons=8.0,
            price_per_gal=3.20,
            station="Costco Gas",
            odometer=39800.0,
            card_used="costco_visa",
            is_costco=True,
            is_full_tank=True,
            metadata={"trip_miles": 250.0, "displayed_mpg": 31.5},
        )
        r1 = RefuelEvent(
            timestamp=now - timedelta(days=1),
            gallons=6.5,
            price_per_gal=3.15,
            station="Costco Gas",
            odometer=40010.0,
            card_used="costco_visa",
            is_costco=True,
            is_full_tank=True,
            metadata={"trip_miles": 210.0, "displayed_mpg": 32.3},
        )
        store.record_refuel(r0)
        store.record_refuel(r1)

        # 2. Telemetry for an Uber Eats shift trip + open tank
        t_trip = now - timedelta(hours=3)
        readings = [
            TelemetryReading(
                timestamp=t_trip + timedelta(minutes=i),
                fuel_pct=95.0 - i * 0.2,
                lat=38.30 + i * 0.004,
                lon=-77.50,
                speed_mph=35.0,
                rpm=1800.0,
                maf_gps=12.0,
                coolant_temp_c=85.0,
                odometer_km=64500.0 + i * 1.2,
                source="vlinker_fd_v2",
            )
            for i in range(15)
        ]
        store.upsert_telemetry_batch(readings)
        store.upsert_companion_samples_batch(
            [
                CompanionSample(
                    timestamp=t_trip + timedelta(minutes=2),
                    trip_category=TripCategory.UBER_EATS_SHIFT,
                    shift_mode_active=True,
                )
            ]
        )

        # 3. Weekly Uber Eats statement
        stmt = ParsedWeeklyStatement(
            week_start_utc=datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc),
            week_start_local="2026-12-21",
            period_start_utc=datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc),
            period_end_utc=datetime(2026, 12, 25, 8, 0, tzinfo=timezone.utc),
            starting_balance_usd=0.0,
            source_filename="stmt.pdf",
            file_sha256="abc123",
            gross_earnings_usd=150.0,
            base_fare_usd=70.0,
            tip_usd=80.0,
            oip_insurance_usd=2.0,
            ending_balance_usd=150.0,
            transactions=[
                EarningsTransaction(
                    processed_at=t_trip + timedelta(minutes=5),
                    event_at=t_trip + timedelta(minutes=5),
                    event_type="delivery_trip",
                    raw_label="Trip",
                    base_fare_usd=70.0,
                    tip_usd=80.0,
                    total_usd=150.0,
                    is_oip_adjustment=False,
                )
            ],
        )
        store.upsert_weekly_statement(stmt)

        app = create_app(
            store=store,
            station_provider=_DummyStationProvider(),
            notifier=_DummyNotifier(),
            config=cfg,
            api_key="dash-key",
            now_fn=lambda: now,
            obd_sheets_sync=_DummyConfiguredSheets(),
        )
        client = TestClient(app)

        assert client.get("/api/v1/dashboard").status_code == 401
        resp = client.get("/api/v1/dashboard", headers={"X-API-Key": "dash-key"})
        assert resp.status_code == 200
        data = resp.json()

        assert data["sheets_configured"] is True
        assert data["spreadsheet_url"] == "https://docs.google.com/spreadsheets/d/test-sheet-123/edit"

        fe = data["fuel_efficiency"]
        assert fe["days"] == 30
        assert fe["totals"]["trips"] >= 1
        assert fe["health_status"]["is_all_clear"] is True
        assert len(fe["by_speed_band"]) == 4

        assert len(data["uber_eats_weeks"]) == 1
        assert data["uber_eats_weeks"][0]["week_start_local"] == "2026-12-21"
        assert data["uber_eats_weeks"][0]["gross_earnings_usd"] == 150.0

        assert len(data["recent_trips"]) >= 1
        assert data["recent_trips"][0]["destination"] == "Delivery Shift"

        # Personal trip whose endpoint is in geocode_cache resolves its neighborhood as destination
        t_personal = now - timedelta(hours=1)
        personal_readings = [
            TelemetryReading(
                timestamp=t_personal + timedelta(minutes=i),
                fuel_pct=90.0 - i * 0.1,
                lat=38.2444,
                lon=-77.4996,
                speed_mph=30.0,
                rpm=1600.0,
                maf_gps=10.0,
                coolant_temp_c=85.0,
                odometer_km=64525.0 + i * 0.8,
                source="vlinker_fd_v2",
            )
            for i in range(5)
        ]
        store.upsert_telemetry_batch(personal_readings)
        store.upsert_cached_geocode(
            38.2444,
            -77.4996,
            GeocodeResult(raw_area="Lee's Hill", neighborhood="Lee's Hill", county="Spotsylvania County", postcode="22408"),
        )
        resp2 = client.get("/api/v1/dashboard", headers={"X-API-Key": "dash-key"})
        assert resp2.status_code == 200
        trips2 = resp2.json()["recent_trips"]
        assert trips2[0]["trip_category"] == "personal_errand"
        assert trips2[0]["destination"] == "Lee's Hill"

        # Fine-grained trip_place_cache overrides coarse geocode_cache with actual POI ("Denny's")
        store.upsert_cached_trip_place(38.2444, -77.4996, "Denny's", category="amenity")
        resp3 = client.get("/api/v1/dashboard", headers={"X-API-Key": "dash-key"})
        assert resp3.status_code == 200
        trips3 = resp3.json()["recent_trips"]
        assert trips3[0]["trip_category"] == "personal_errand"
        assert trips3[0]["destination"] == "Denny's"

        rh = data["refuel_history"]
        assert rh["open_tank"]["distance_source"] == "obd_odometer"
        assert len(rh["recent_refuels"]) == 1
        assert rh["recent_refuels"][0]["manual_trip_miles"] == 210.0
    finally:
        store.close()

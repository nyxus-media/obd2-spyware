"""Tests for FastAPI refuel entry and Manual-vs.-OBD2 summary endpoints."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.models import RefuelEvent, TelemetryReading
from mazda_fuel_advisor.server import create_app


class _StubStationProvider:
    async def get_candidates(self, lat: float, lon: float, now: datetime | None = None) -> list[Any]:
        return []


class _StubNotifier:
    async def send(self, payload: Any) -> None:
        return None


class _FakeRefuelSync:
    def __init__(self) -> None:
        self.synced_events: list[RefuelEvent] = []

    def sync_refuel(self, event: RefuelEvent) -> bool:
        self.synced_events.append(event)
        return True


class _FakeObdSheetsSync:
    def __init__(self) -> None:
        self.sync_calls: list[dict[str, Any]] = []

    def sync_obd_views(
        self,
        overview: dict[str, Any],
        trips_report: dict[str, Any],
        efficiency: dict[str, Any],
        health: dict[str, Any],
        tz_name: str,
    ) -> dict[str, Any]:
        self.sync_calls.append({"overview": overview, "tz_name": tz_name})
        return {
            "synced": True,
            "trips_synced": len(trips_report.get("trips") or []),
            "spreadsheet_url": "https://docs.google.com/spreadsheets/d/fake/edit#gid=1",
            "trips_tab": "OBD Trips",
            "dashboard_tab": "OBD Dashboard",
        }

    def read_tab_preview(self, tab_name: str | None = None, max_rows: int = 60) -> dict[str, Any]:
        return {"configured": True, "available_tabs": [], "rows": []}


def test_refuel_endpoints_auth_persistence_sheets_and_comparison(tmp_path: Path) -> None:
    store = FuelAdvisorStore(tmp_path / "refuel_api.db")
    cfg = load_app_config("config.example.yaml")
    t0 = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)
    now = t0 + timedelta(days=2)

    # Seed initial refuel + OBD2 telemetry over the tank window
    store.record_refuel(
        RefuelEvent(
            timestamp=t0,
            gallons=8.0,
            price_per_gal=3.00,
            station="Costco Gas",
            odometer=39000.0,
            card_used="costco_visa",
            is_costco=True,
            is_full_tank=True,
        )
    )
    # 60 min @ 45 mph = 45.0 miles; 1.5 gal/hr raw -> 1.5 gal raw
    dlat_total = 45.0 / 69.047
    steps = 120
    for i in range(steps + 1):
        frac = i / steps
        store.record_telemetry(
            TelemetryReading(
                timestamp=t0 + timedelta(minutes=10) + timedelta(seconds=i * 30),
                fuel_pct=96.0 - 12.0 * frac,
                lat=39.30 + dlat_total * frac,
                lon=-89.49,
                speed_mph=45.0,
                fuel_rate_lph=3.785411784 * 1.5,
                source="vlinker_fd_v2",
            )
        )

    fake_refuel_sync = _FakeRefuelSync()
    fake_obd_sync = _FakeObdSheetsSync()
    app = create_app(
        store=store,
        station_provider=_StubStationProvider(),  # type: ignore[arg-type]
        notifier=_StubNotifier(),  # type: ignore[arg-type]
        config=cfg,
        api_key="test-key",
        now_fn=lambda: now,
        refuel_sync=fake_refuel_sync,
        obd_sheets_sync=fake_obd_sync,
    )
    client = TestClient(app)

    # 1. Auth required
    unauth = client.get("/api/v1/refuels/summary")
    assert unauth.status_code == 401

    # 2. Summary before new refuel shows open-tank OBD2 progress
    summary_before = client.get("/api/v1/refuels/summary", headers={"X-API-Key": "test-key"})
    assert summary_before.status_code == 200
    sb = summary_before.json()
    assert sb["last_odometer"] == pytest.approx(39000.0)
    assert sb["open_tank"]["obd_miles"] == pytest.approx(45.0, abs=0.3)
    assert sb["open_tank"]["obd_cal_maf_gallons"] == pytest.approx(1.5, abs=0.05)

    # 3. POST /api/v1/refuels
    post_resp = client.post(
        "/api/v1/refuels",
        headers={"X-API-Key": "test-key"},
        json={
            "trip_miles": 46.2,
            "displayed_mpg": 31.4,
            "price_per_gal": 3.199,
            "gallons": 1.52,
            "card_used": "Citi Costco",
            "station": "Costco Gas",
            "is_full_tank": True,
        },
    )
    assert post_resp.status_code == 200
    body = post_resp.json()
    assert body["status"] == "logged"
    assert body["odometer"] == pytest.approx(39046.2)
    assert body["trip_miles"] == pytest.approx(46.2)
    assert body["card_used"] == "costco_visa"
    assert body["total_cost_usd"] == pytest.approx(4.86)
    assert body["synced_to_sheets"] is True
    assert body["dashboard_synced"] is True
    assert body["comparison"] is not None
    assert body["comparison"]["manual_trip_miles"] == pytest.approx(46.2)
    assert body["comparison"]["obd_miles"] == pytest.approx(45.0, abs=0.3)

    # Verify Form Responses 1 sync received card_label + trip_miles + displayed_mpg
    assert len(fake_refuel_sync.synced_events) == 1
    synced_ev = fake_refuel_sync.synced_events[0]
    assert synced_ev.odometer == pytest.approx(39046.2)
    assert synced_ev.card_used == "costco_visa"
    assert synced_ev.metadata["card_label"] == "Citi Costco"
    assert synced_ev.metadata["trip_miles"] == pytest.approx(46.2)
    assert synced_ev.metadata["displayed_mpg"] == pytest.approx(31.4)

    # Verify OBD Dashboard sync was triggered with refuel_comparisons in overview
    assert len(fake_obd_sync.sync_calls) == 1
    assert len(fake_obd_sync.sync_calls[0]["overview"]["refuel_comparisons"]) == 1

    # 4. Summary after new refuel shows 1 recent comparison & updated last_odometer
    summary_after = client.get("/api/v1/refuels/summary", headers={"X-API-Key": "test-key"})
    assert summary_after.status_code == 200
    sa = summary_after.json()
    assert sa["last_odometer"] == pytest.approx(39046.2)
    assert len(sa["recent_comparisons"]) == 1
    store.close()


def test_refuel_post_treats_odometer_typed_as_trip_miles_as_odometer(tmp_path: Path) -> None:
    store = FuelAdvisorStore(tmp_path / "refuel_odo_guard.db")
    cfg = load_app_config("config.example.yaml")
    t0 = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)
    now = t0 + timedelta(days=17)

    store.record_refuel(
        RefuelEvent(
            timestamp=t0,
            gallons=9.27,
            price_per_gal=2.899,
            station="Costco Gas",
            odometer=38327.4,
            card_used="costco_visa",
            is_costco=True,
            is_full_tank=True,
        )
    )

    app = create_app(
        store=store,
        station_provider=_StubStationProvider(),  # type: ignore[arg-type]
        notifier=_StubNotifier(),  # type: ignore[arg-type]
        config=cfg,
        api_key="test-key",
        now_fn=lambda: now,
        refuel_sync=_FakeRefuelSync(),
        obd_sheets_sync=_FakeObdSheetsSync(),
    )
    client = TestClient(app)

    post_resp = client.post(
        "/api/v1/refuels",
        headers={"X-API-Key": "test-key"},
        json={
            "trip_miles": 39608.0,
            "displayed_mpg": 29.7,
            "price_per_gal": 2.999,
            "gallons": 7.687,
            "card_used": "Citi Costco",
            "station": "Costco Gas",
            "is_full_tank": True,
        },
    )
    assert post_resp.status_code == 200
    body = post_resp.json()
    assert body["odometer"] == pytest.approx(39608.0)
    assert body["trip_miles"] is None
    store.close()

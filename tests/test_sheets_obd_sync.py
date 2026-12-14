from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.server import create_app
from mazda_fuel_advisor.sheets_sync import build_obd_dashboard_rows, build_obd_trip_row


class _StubStationProvider:
    async def find_nearby_stations(self, lat: float, lon: float, radius_miles: float):
        return []


class _StubNotifier:
    async def send(self, payload: Any) -> None:
        return None


class _StubElevationProvider:
    async def get_elevation_m(self, lat: float, lon: float) -> float | None:
        return 42.0 + (lat - 39.30) * 1000.0


class _StubWeatherProvider:
    async def get_hourly_weather(
        self, hour_utc: datetime, lat: float, lon: float, station_or_grid: str
    ) -> Any:
        return None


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
        self.sync_calls.append(
            {
                "trips_count": len(trips_report.get("trips") or []),
                "tz_name": tz_name,
            }
        )
        return {
            "synced": True,
            "trips_synced": len(trips_report.get("trips") or []),
            "spreadsheet_url": "https://docs.google.com/spreadsheets/d/fake/edit#gid=1",
            "trips_tab": "OBD Trips",
            "dashboard_tab": "OBD Dashboard",
        }

    def read_tab_preview(
        self, tab_name: str | None = None, max_rows: int = 60
    ) -> dict[str, Any]:
        return {
            "configured": True,
            "spreadsheet_title": "Gas mileage data",
            "active_tab": tab_name or "OBD Dashboard",
            "active_url": "https://docs.google.com/spreadsheets/d/fake/edit#gid=1",
            "available_tabs": [
                {"name": "OBD Dashboard", "gid": 1, "url": "https://docs.google.com/spreadsheets/d/fake/edit#gid=1"},
                {"name": "OBD Trips", "gid": 2, "url": "https://docs.google.com/spreadsheets/d/fake/edit#gid=2"},
            ],
            "rows": [["Metric", "Value"], ["Overall MPG", "35.1"]],
        }


def test_build_obd_trip_row_and_dashboard_rows() -> None:
    trip = {
        "start_utc": "2026-12-13T09:00:00+00:00",
        "end_utc": "2026-12-13T10:00:00+00:00",
        "trip_category": "uber_eats_shift",
        "place_label": "Home",
        "distance_miles": 50.123,
        "fuel_gallons": 1.4567,
        "mpg": 34.41,
        "moving_gallons": 1.35,
        "idle_gallons": 0.1067,
        "idle_seconds": 360.0,
        "cold_start_gallons": 0.25,
        "restart_count": 3,
        "climb_meters": 12.34,
        "median_warm_ltft_pct": 1.56,
        "weather_temp_c": 5.4,
    }
    row = build_obd_trip_row(trip, tz_name="America/New_York")
    assert row[0] == "2026-12-13"
    assert row[1] == "04:00"
    assert row[2] == "05:00"
    assert row[3] == 60.0
    assert row[4] == "Uber Eats Shift"
    assert row[5] == "Home"
    assert row[6] == 50.12
    assert row[7] == 1.457
    assert row[8] == 34.4
    assert row[11] == 6.0
    assert row[17] == "2026-12-13T09:00:00+00:00"

    dash = build_obd_dashboard_rows(
        overview={"rolling_tank_mpg": 32.5, "calibration": {"calibration_factor": 1.0, "is_calibrated": False}},
        efficiency={"totals": {"trips": 1, "miles": 50.12, "gallons": 1.457, "mpg": 34.4}, "by_speed_band": {}, "by_category": {}},
        health={"active_anomalies": [], "ltft_series": [], "voltage_series": [], "warmup_series": []},
        tz_name="America/New_York",
    )
    assert dash[0][0] == "obd2 spyware: Mazda3 OBD Telemetry Dashboard"
    assert any(r and r[0] == "Overall MPG" and r[1] == 34.4 for r in dash)


def test_sheets_sync_preview_and_telemetry_batch_auto_sync(tmp_path: Path) -> None:
    store = FuelAdvisorStore(tmp_path / "sheets.db")
    cfg = load_app_config("config.example.yaml")
    fake_sync = _FakeObdSheetsSync()
    now = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
    app = create_app(
        store=store,
        station_provider=_StubStationProvider(),  # type: ignore[arg-type]
        notifier=_StubNotifier(),  # type: ignore[arg-type]
        config=cfg,
        api_key="test-key",
        now_fn=lambda: now,
        elevation_provider=_StubElevationProvider(),
        weather_provider=_StubWeatherProvider(),
        obd_sheets_sync=fake_sync,
    )
    client = TestClient(app)

    # Batch upload triggers background OBD sheets sync
    payload = {
        "readings": [
            {
                "timestamp": (now - timedelta(seconds=30)).isoformat(),
                "fuel_pct": 80.0,
                "lat": 39.30,
                "lon": -89.49,
                "speed_mph": 35.0,
                "fuel_rate_lph": 3.5,
            },
            {
                "timestamp": now.isoformat(),
                "fuel_pct": 79.9,
                "lat": 39.305,
                "lon": -89.49,
                "speed_mph": 35.0,
                "fuel_rate_lph": 3.5,
            },
        ]
    }
    gz = gzip.compress(json.dumps(payload).encode("utf-8"))
    resp = client.post(
        "/api/v1/telemetry/batch",
        content=gz,
        headers={"X-API-Key": "test-key", "Content-Encoding": "gzip"},
    )
    assert resp.status_code == 200
    assert resp.json()["inserted"] == 2
    assert len(fake_sync.sync_calls) == 1

    # Explicit POST /api/v1/sheets/sync
    sync_resp = client.post("/api/v1/sheets/sync", headers={"X-API-Key": "test-key"})
    assert sync_resp.status_code == 200
    assert sync_resp.json()["synced"] is True
    assert len(fake_sync.sync_calls) == 2

    # GET /api/v1/sheets/preview
    prev_resp = client.get("/api/v1/sheets/preview?tab=OBD%20Trips", headers={"X-API-Key": "test-key"})
    assert prev_resp.status_code == 200
    body = prev_resp.json()
    assert body["configured"] is True
    assert body["active_tab"] == "OBD Trips"
    assert len(body["available_tabs"]) == 2
    store.close()

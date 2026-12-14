"""Tests for MCP server tool handlers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.mcp_server import FuelAdvisorMCPService
from mazda_fuel_advisor.models import RefuelEvent, StationCandidate, TelemetryReading


class FakeProvider:
    async def get_candidates(
        self, lat: float, lon: float, now: datetime, force_refresh: bool = False
    ) -> list[StationCandidate]:
        return [
            StationCandidate(
                place_id="pinned_costco_sample",
                name="Costco Gas - Sample",
                address="100 Main St, Springfield, IL 62701",
                lat=39.2905,
                lon=-89.5155,
                is_costco=True,
                price_per_gal=2.82,
                is_open=True,
            ),
            StationCandidate(
                place_id="sheetz_far",
                name="Sheetz OffRoute",
                address="999 Side Rd",
                lat=39.3400,
                lon=-89.5155,
                is_costco=False,
                price_per_gal=2.99,
                is_open=True,
            ),
        ]


class SpySync:
    def __init__(self) -> None:
        self.events: list[RefuelEvent] = []

    def sync_refuel(self, event: RefuelEvent) -> bool:
        self.events.append(event)
        return True


@pytest.fixture
def mcp_env(tmp_path: Path):
    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "mcp.db")
    sync = SpySync()
    now = datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc)
    svc = FuelAdvisorMCPService(
        store=store,
        station_provider=FakeProvider(),
        config=cfg,
        sync_adapter=sync,
        now_fn=lambda: now,
    )
    try:
        yield svc, store, sync, now
    finally:
        store.close()


def test_get_live_vehicle_state_returns_smoothed_range_and_caps(mcp_env) -> None:
    """Slice 5.4: get_live_vehicle_state returns smoothed fuel, raw PID, range, and YTD caps."""
    svc, store, _, now = mcp_env
    store.record_telemetry(
        TelemetryReading(
            timestamp=now - timedelta(minutes=1),
            fuel_pct=40.0,
            lat=39.2905,
            lon=-89.4900,
            bearing=270.0,
            speed_mph=30.0,
            raw_pid="0x2F",
        )
    )
    store.record_telemetry(
        TelemetryReading(
            timestamp=now,
            fuel_pct=38.0,
            lat=39.2905,
            lon=-89.4950,
            bearing=270.0,
            speed_mph=30.0,
            raw_pid="0x2F",
        )
    )

    state = svc.get_live_vehicle_state()
    assert state["status"] == "ok"
    assert state["smoothed_fuel_pct"] == pytest.approx(39.0)
    assert state["latest_reading"]["raw_pid"] == "0x2F"
    assert state["stale"] is False
    assert state["ytd_card_spend"]["usaa_amex_cap_usd"] == 3000.0


async def test_find_optimal_gas_stops_respects_max_detour(mcp_env) -> None:
    """Slice 5.5: find_optimal_gas_stops ranks from latest GPS and respects max_detour_miles."""
    svc, store, _, now = mcp_env
    store.record_telemetry(
        TelemetryReading(
            timestamp=now,
            fuel_pct=18.0,
            lat=39.2905,
            lon=-89.4950,
            bearing=270.0,
            speed_mph=30.0,
        )
    )

    res = await svc.find_optimal_gas_stops(max_detour_miles=1.0)
    assert len(res["stations"]) == 1
    assert res["stations"][0]["place_id"] == "pinned_costco_sample"
    assert res["stations"][0]["recommended_card"] == "costco_visa"


def test_log_refuel_event_infers_costco_card_updates_mpg_and_syncs(mcp_env) -> None:
    """Slice 5.6: log_refuel_event infers Costco Visa, updates rolling MPG, and calls sync adapter."""
    svc, store, sync, now = mcp_env
    res1 = svc.log_refuel_event(
        gallons=10.0,
        price_per_gal=2.80,
        station="Costco Gas - Sample",
        odometer=15000.0,
    )
    assert res1["card_used"] == "costco_visa"
    assert res1["synced_to_sheets"] is True

    res2 = svc.log_refuel_event(
        gallons=10.0,
        price_per_gal=3.00,
        station="Sheetz Main St",
        odometer=15280.0,
    )
    assert res2["card_used"] == "usaa_amex"
    assert res2["effective_mpg"] == pytest.approx(25.2)
    assert len(sync.events) == 2


async def test_mcp_import_uber_earnings_summary_and_dynamic_time_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slice 4.3: MCP imports earnings PDF, returns summary, logs manual miles, and updates $/hr."""
    import hashlib
    from mazda_fuel_advisor.models import (
        EarningsTransaction,
        ParsedWeeklyStatement,
        WeeklyEarningsReport,
    )

    sample_pdf = tmp_path / "statement_week2.pdf"
    sample_pdf.write_bytes(b"%PDF-1.4 synthetic-mcp-week2")
    ws_utc = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
    tx_at = datetime(2026, 12, 7, 22, 0, tzinfo=timezone.utc)
    synthetic = ParsedWeeklyStatement(
        week_start_utc=ws_utc,
        week_start_local="2026-12-07",
        period_start_utc=ws_utc,
        period_end_utc=datetime(2026, 12, 8, 14, 36, tzinfo=timezone.utc),
        starting_balance_usd=0.0,
        gross_earnings_usd=142.46,
        base_fare_usd=61.28,
        tip_usd=81.18,
        oip_insurance_usd=2.30,
        ending_balance_usd=140.16,
        source_filename=sample_pdf.name,
        file_sha256=hashlib.sha256(sample_pdf.read_bytes()).hexdigest(),
        transactions=[
            EarningsTransaction(
                processed_at=tx_at + timedelta(minutes=20),
                event_at=tx_at,
                event_type="delivery",
                raw_label="Delivery",
                earnings_usd=70.00,
                line_index=0,
            ),
            EarningsTransaction(
                processed_at=tx_at + timedelta(hours=4, minutes=20),
                event_at=tx_at + timedelta(hours=4),
                event_type="delivery",
                raw_label="Delivery",
                earnings_usd=72.46,
                line_index=1,
            ),
        ],
    )
    monkeypatch.setattr(
        "mazda_fuel_advisor.earnings_pipeline.parse_uber_statement_pdf",
        lambda p, tz_name="America/New_York": synthetic,
    )

    class SpyEarningsSync:
        def __init__(self) -> None:
            self.reports: list[WeeklyEarningsReport] = []

        def sync_weekly_report(self, report: WeeklyEarningsReport) -> bool:
            self.reports.append(report)
            return True

    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "mcp_earn.db")
    earn_sync = SpyEarningsSync()
    now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    svc = FuelAdvisorMCPService(
        store=store,
        station_provider=FakeProvider(),
        config=cfg,
        sync_adapter=SpySync(),
        earnings_sync_adapter=earn_sync,
        earnings_folder=str(sample_pdf.parent),
        now_fn=lambda: now,
    )
    try:
        imp = await svc.import_uber_earnings(path=str(sample_pdf), sync_sheets=True, notify=False)
        assert imp["inserted"] == 1
        assert len(earn_sync.reports) == 1

        summary = svc.get_earnings_summary(weeks=4, include_shifts=True)
        assert summary["status"] == "ok"
        assert summary["weeks_count"] == 1
        assert summary["reports"][0]["shift_count"] == 2

        logged = svc.log_shift_mileage(
            shift_date="2026-12-07",
            shift_index=2,
            miles=149.8,
            notes="Trip A",
            sync_sheets=True,
        )
        assert logged["status"] == "inserted"
        assert logged["sheets_synced"] is True
        assert logged["report"]["tax_deductible_miles"] == pytest.approx(149.8)
        assert logged["report"]["irs_mileage_deduction_usd"] == pytest.approx(149.8 * 0.760, abs=0.05)

        state = svc.get_live_vehicle_state()
        assert state["effective_hourly_time_value_usd"] == pytest.approx(
            logged["effective_hourly_time_value_usd"]
        )
    finally:
        store.close()


def test_mcp_trip_efficiency_health_and_importers_and_partial_refuel(
    mcp_env, tmp_path: Path
) -> None:
    """Slice 3.3: MCP tools expose partial refuels, CSV/Timeline importers, trips, efficiency, and health."""
    import json

    svc, store, _, now = mcp_env

    # Partial refuel persists is_full_tank=False
    ref_res = svc.log_refuel_event(
        gallons=4.5,
        price_per_gal=3.05,
        station="Sheetz",
        is_full_tank=False,
    )
    assert ref_res["status"] == "logged"
    assert store.get_refuels_between()[0].is_full_tank is False

    # Torque CSV import
    csv_file = tmp_path / "trackLog.csv"
    t_str = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    t_str2 = (now - timedelta(hours=1) + timedelta(seconds=15)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    csv_file.write_text(
        "\n".join(
            [
                "Device Time,Longitude,Latitude,Speed (OBD)(km/h),Fuel Level (From Engine ECU)(%),"
                "Mass Air Flow Rate(g/s),Engine Coolant Temperature(°C),Engine RPM(rpm)",
                f"{t_str},-89.4950,39.2905,48.0,60.0,4.5,85.0,1800",
                f"{t_str2},-89.4950,39.2930,48.0,59.9,4.5,86.0,1850",
            ]
        ),
        encoding="utf-8",
    )
    csv_res = svc.import_torque_csv(path=str(csv_file))
    assert csv_res["inserted"] == 2

    # Google Timeline.json import
    tl_file = tmp_path / "Timeline.json"
    tl_file.write_text(
        json.dumps(
            {
                "semanticSegments": [
                    {
                        "startTime": (now - timedelta(hours=1)).isoformat(),
                        "endTime": (now - timedelta(minutes=45)).isoformat(),
                        "visit": {
                            "topCandidate": {
                                "placeId": "p1",
                                "placeName": "Target",
                                "placeLocation": {"latLng": "39.2930°, -89.4950°"},
                            }
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    tl_res = svc.import_google_timeline(path=str(tl_file))
    assert tl_res["inserted"] == 1

    trips = svc.get_trip_summary(days=30)
    assert trips["total_trips"] == 1
    assert trips["trips"][0]["place_label"] == "Target"

    eff = svc.get_efficiency_breakdown(days=30)
    assert eff["totals"]["trips"] == 1
    assert eff["totals"]["miles"] > 0.0

    health = svc.get_vehicle_health(days=30)
    assert health["active_anomalies"] == []

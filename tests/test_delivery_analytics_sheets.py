"""Tests for idle-vs-start car analytics and the 8-tab Uber Eats & Mazda3 Analytics sheet sync."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from mazda_fuel_advisor.analytics_queries import compute_idle_vs_start_analysis
from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.mcp_server import FuelAdvisorMCPService
from mazda_fuel_advisor.models import (
    EarningsTransaction,
    OrderTagRecord,
    ParsedWeeklyStatement,
    RefuelEvent,
    TelemetryReading,
)
from mazda_fuel_advisor.sheets_sync import (
    GoogleSheetsDeliveryAnalyticsSync,
    build_analytics_dashboard_rows,
    build_area_aliases_rows,
    build_car_efficiency_rows,
    build_delivery_orders_rows,
    build_idle_vs_start_rows,
    build_shifts_and_weeks_rows,
    build_tip_metrics_rows,
    build_vehicle_health_rows,
    sync_delivery_analytics_workbook,
)


def test_compute_idle_vs_start_analysis_warm_and_cold_cycles(tmp_path: Path) -> None:
    """Step 2: Computes warm/cold idle rates, warm restart surge, break-even seconds, and cycle log."""
    store = FuelAdvisorStore(tmp_path / "idle_start.db")
    cfg = load_app_config("config.example.yaml")
    try:
        t0 = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)
        store.record_refuel(
            RefuelEvent(
                timestamp=t0 - timedelta(hours=2),
                gallons=10.0,
                price_per_gal=3.00,
                station="Costco",
                odometer=1000.0,
                is_full_tank=True,
            )
        )

        # Cycle 1: Cold start (18 C -> 75 C)
        # 0..10s: cold idle at maf=4.0 g/s; 10..20s: moving at 30 mph, maf=10.0 g/s
        for sec, ect, spd, maf in [
            (0, 18.0, 0.0, 4.0),
            (10, 22.0, 0.0, 4.0),
            (20, 75.0, 30.0, 10.0),
        ]:
            store.record_telemetry(
                TelemetryReading(
                    timestamp=t0 + timedelta(seconds=sec),
                    fuel_pct=80.0,
                    lat=39.29 + sec * 0.0001,
                    lon=-89.51,
                    speed_mph=spd,
                    rpm=900.0 if spd == 0 else 2000.0,
                    maf_gps=maf,
                    coolant_temp_c=ect,
                    control_module_v=12.4 if sec == 0 else 14.2,
                )
            )

        # Cycle 2: Warm restart (>10 min gap, ECT=82 C)
        # 0..15s: start surge maf=4.8 g/s; 15..75s: steady warm idle maf=2.4 g/s
        # Note: 1 g/s * 14.7 AFR * 2800 g/gal -> 1 gal/s = 1 / (14.7 * 2800) = 1 / 41160
        # Warm idle rate = 2.4 / 41160 * 3600 = 0.2099125... gal/hr
        # First-15s burn = ((4.8 + 4.8)/2) * 15 / 41160 = 72 / 41160 = 0.00174927 gal
        # Steady warm idle for 15s = 2.4 * 15 / 41160 = 36 / 41160 = 0.00087464 gal
        # Excess = 36 / 41160 = 0.00087464 gal
        # Break-even = excess / (warm_idle_gph / 3600) = (36 / 41160) / (2.4 / 41160) = 15.0 seconds!
        t1 = t0 + timedelta(minutes=20)
        for sec, maf in [
            (0, 4.8),
            (15, 4.8),
            (16, 2.4),
            (45, 2.4),
            (75, 2.4),
        ]:
            store.record_telemetry(
                TelemetryReading(
                    timestamp=t1 + timedelta(seconds=sec),
                    fuel_pct=79.5,
                    lat=39.30,
                    lon=-89.51,
                    speed_mph=0.0,
                    rpm=700.0,
                    maf_gps=maf,
                    coolant_temp_c=82.0,
                    run_time_sec=sec,
                    control_module_v=14.1,
                )
            )

        res = compute_idle_vs_start_analysis(
            store=store, config=cfg, days=30, as_of=t1 + timedelta(minutes=5)
        )
        assert res["cycle_count"] == 2
        assert res["cold_start_count"] == 1
        assert res["warm_restart_count"] == 1
        assert res["avg_gas_price_usd"] == pytest.approx(3.00)
        assert res["warm_idle_gph"] == pytest.approx(2.4 * 3600.0 / 39313.52, rel=1e-2)
        assert res["cold_idle_gph"] == pytest.approx(4.0 * 3600.0 / 39313.52, rel=1e-2)
        assert res["warm_restart_excess_source"] == "observed"
        # First-15s includes 0..15s at 4.8 g/s -> excess ~ 15.0s of warm idle
        assert res["fuel_break_even_seconds"] == pytest.approx(15.0, abs=1.5)
        assert res["break_even_seconds"] == pytest.approx(res["fuel_break_even_seconds"])
        assert res["economic_break_even_seconds"] > res["fuel_break_even_seconds"]
        assert len(res["cycles"]) == 2
        assert res["cycles"][0]["start_type"] == "Cold"
        assert res["cycles"][1]["start_type"] == "Warm"
    finally:
        store.close()


def test_compute_idle_vs_start_ignores_ble_reconnects_and_delayed_connects(tmp_path: Path) -> None:
    """Mid-drive BLE reconnects and post-crank delayed connects fall back to Skyactiv benchmark."""
    store = FuelAdvisorStore(tmp_path / "ble_gap.db")
    cfg = load_app_config("config.example.yaml")
    try:
        t0 = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)
        store.record_refuel(
            RefuelEvent(
                timestamp=t0 - timedelta(hours=1),
                gallons=10.0,
                price_per_gal=3.50,
                station="Costco",
                odometer=1000.0,
                is_full_tank=True,
            )
        )
        # Warm cycle 1: delayed BLE connect (run_time_sec=12) at steady warm idle (maf=2.4)
        for sec in (0, 20, 40):
            store.record_telemetry(
                TelemetryReading(
                    timestamp=t0 + timedelta(seconds=sec),
                    fuel_pct=80.0,
                    lat=39.29,
                    lon=-89.51,
                    speed_mph=0.0,
                    rpm=700.0,
                    maf_gps=2.4,
                    coolant_temp_c=82.0,
                    run_time_sec=12 + sec,
                )
            )
        # Warm cycle 2 (>60s later): mid-drive BLE dropout reconnect (run_time_sec=379)
        t1 = t0 + timedelta(minutes=5)
        for sec in (0, 20):
            store.record_telemetry(
                TelemetryReading(
                    timestamp=t1 + timedelta(seconds=sec),
                    fuel_pct=79.9,
                    lat=39.29,
                    lon=-89.51,
                    speed_mph=0.0,
                    rpm=700.0,
                    maf_gps=2.4,
                    coolant_temp_c=82.0,
                    run_time_sec=379 + sec,
                )
            )

        res = compute_idle_vs_start_analysis(
            store=store, config=cfg, days=30, as_of=t1 + timedelta(minutes=5)
        )
        assert res["warm_restart_count"] == 1
        assert res["ble_reconnect_count"] == 1
        assert res["warm_restart_excess_source"] == "benchmark_skyactiv_25l"
        assert res["warm_restart_excess_gal"] == pytest.approx(0.00065)
        # 0.00065 / (0.2198 / 3600) = ~10.6 s
        assert res["fuel_break_even_seconds"] == pytest.approx(10.6, abs=0.5)
        assert res["economic_break_even_seconds"] > 45.0
    finally:
        store.close()


def test_eight_tab_row_builders_and_formulas() -> None:
    """Step 3a: Pure row builders produce safe Sheets formulas, headers, and no street addresses."""
    orders_payload = {
        "orders": [
            {
                "order_event_at": "2026-12-11T23:30:00+00:00",
                "order_local": "2026-12-11 18:30",
                "time_of_day_block": "dinner",
                "season": "winter",
                "base_fare_usd": 4.50,
                "tip_usd": 5.50,
                "is_stacked": False,
                "pickup_area": "Westside Plaza",
                "pickup_source": "companion_gps",
                "dropoff_area": "Downtown",
                "dropoff_source": "companion_gps",
                "manual_notes": "",
            }
        ]
    }
    orders_rows = build_delivery_orders_rows(orders_payload, tz_name="America/New_York")
    assert orders_rows[0][0] == "Local Date"
    assert orders_rows[1][0] == "2026-12-11"
    assert orders_rows[1][2] == "Fri"
    assert orders_rows[1][3] == "Weekday"
    assert orders_rows[1][4] == "dinner"
    assert orders_rows[1][10] == "=I2+J2"

    tip_rows = build_tip_metrics_rows(
        dropoff_analytics={"buckets": [{"area": "Downtown", "time_of_day_block": "dinner", "season": "winter", "order_count": 4, "tipped_order_count": 3, "tip_rate_pct": 75.0, "avg_tip_usd": 3.5, "median_tip_usd": 3.0, "p75_tip_usd": 4.5, "total_tip_usd": 14.0, "avg_base_fare_usd": 4.0, "avg_total_payout_usd": 7.5, "tip_share_pct": 46.7}]},
        pickup_analytics={"buckets": []},
    )
    flat_tip = "\n".join(str(c) for r in tip_rows for c in r)
    assert "Dropoff Area x Block x Season" in flat_tip
    assert "=COUNTIF('Delivery Orders'!$E$2:$E" in flat_tip
    assert "IFERROR(" in flat_tip

    idle_rows = build_idle_vs_start_rows(
        {
            "days": 90,
            "cycle_count": 2,
            "cold_start_count": 1,
            "warm_restart_count": 1,
            "avg_gas_price_usd": 3.00,
            "total_fuel_gallons": 2.5,
            "total_idle_gallons": 0.4,
            "total_idle_minutes": 110.0,
            "warm_idle_gph": 0.22,
            "cold_idle_gph": 0.35,
            "overall_idle_gph": 0.25,
            "warm_restart_excess_gal": 0.0008,
            "warm_restart_excess_source": "observed",
            "break_even_seconds": 13.1,
            "cold_start_penalty_gal": 0.025,
            "cycles": [
                {
                    "start_utc": "2026-12-14T15:00:00+00:00",
                    "end_utc": "2026-12-14T15:20:00+00:00",
                    "duration_seconds": 1200.0,
                    "start_type": "Warm",
                    "start_coolant_c": 82.0,
                    "end_coolant_c": 88.0,
                    "warmup_seconds": None,
                    "distance_miles": 4.5,
                    "fuel_gallons": 0.18,
                    "idle_gallons": 0.04,
                    "idle_seconds": 600.0,
                    "first_15s_gallons": 0.0017,
                    "resting_voltage_v": 12.6,
                    "avg_charging_voltage_v": 14.1,
                }
            ],
        },
        tz_name="America/New_York",
    )
    flat_idle = "\n".join(str(c) for r in idle_rows for c in r)
    assert "Stop-Duration Decision Matrix" in flat_idle
    assert "Fuel-Only Break-Even" in flat_idle
    assert "Est. Starter & Battery Wear" in flat_idle
    assert "Economic Break-Even" in flat_idle
    assert "Keep Idling (wear > fuel)" in flat_idle
    assert '=IF(' in flat_idle
    assert "Shut Off" in flat_idle

    shifts_rows = build_shifts_and_weeks_rows({"reports": []}, tz_name="America/New_York")
    assert "Weekly Uber Eats P&L" in shifts_rows[0][0]

    eff_rows = build_car_efficiency_rows(
        efficiency={"totals": {"miles": 10.0, "gallons": 0.4}, "by_speed_band": {}, "by_category": {}, "weather_points": []},
        overview={"refuel_comparisons": []},
        tz_name="America/New_York",
    )
    assert "Speed-Band Fuel Efficiency" in eff_rows[0][0]

    health_rows = build_vehicle_health_rows(
        health={"active_anomalies": [], "ltft_series": [], "voltage_series": [], "warmup_series": []},
        trips_report={"trips": []},
        tz_name="America/New_York",
    )
    assert "Active Health Anomalies" in health_rows[0][0]

    alias_rows = build_area_aliases_rows({"Riverton 62707": "Riverton"}, ["Downtown", "Riverton 62707"])
    assert alias_rows[0][0] == "Configured Area Aliases"

    dash_rows = build_analytics_dashboard_rows(tz_name="America/New_York")
    flat_dash = "\n".join(str(c) for r in dash_rows for c in r)
    assert "'Delivery Orders'" in flat_dash
    assert "'Idle vs. Start'!B11" in flat_dash
    assert "'Idle vs. Start'!B14" in flat_dash
    assert "'Idle vs. Start'!B17" in flat_dash
    assert "'Idle vs. Start'!B19" in flat_dash


class _FakeWorksheet:
    def __init__(self, title: str, sheet_id: int) -> None:
        self.title = title
        self.id = sheet_id
        self.cleared = False
        self.updates: list[tuple[str, list[list[object]], str | None]] = []

    def clear(self) -> None:
        self.cleared = True

    def update(
        self,
        values: list[list[object]],
        range_name: str = "A1",
        value_input_option: str | None = None,
    ) -> None:
        self.updates.append((range_name, values, value_input_option))


class _FakeSpreadsheet:
    def __init__(self, initial_tabs: list[str]) -> None:
        self.sheets: dict[str, _FakeWorksheet] = {
            name: _FakeWorksheet(name, idx) for idx, name in enumerate(initial_tabs)
        }

    def worksheet(self, title: str) -> _FakeWorksheet:
        if title not in self.sheets:
            import gspread
            raise gspread.WorksheetNotFound(title)
        return self.sheets[title]

    def add_worksheet(self, title: str, rows: int = 100, cols: int = 20) -> _FakeWorksheet:
        ws = _FakeWorksheet(title, len(self.sheets))
        self.sheets[title] = ws
        return ws


def test_sync_delivery_analytics_workbook_creates_tabs_and_uses_user_entered(tmp_path: Path) -> None:
    """Step 3b: Sync adapter creates all 8 tabs and writes formulas with USER_ENTERED."""
    store = FuelAdvisorStore(tmp_path / "sync_book.db")
    cfg = load_app_config("config.example.yaml")
    fake_sh = _FakeSpreadsheet(initial_tabs=["Dashboard"])
    try:
        t0 = datetime(2026, 12, 11, 23, 0, tzinfo=timezone.utc)
        store.upsert_order_tag_auto(
            OrderTagRecord(
                order_event_at=t0,
                base_fare_usd=5.0,
                tip_usd=4.0,
                pickup_raw_area="Westside Plaza",
                pickup_source="companion_gps",
                dropoff_raw_area="Oakridge",
                dropoff_source="companion_gps",
            )
        )
        adapter = GoogleSheetsDeliveryAnalyticsSync(
            spreadsheet_id="sheet-123",
            credentials_path="unused.json",
            spreadsheet_loader=lambda: fake_sh,
        )
        res = sync_delivery_analytics_workbook(
            store=store,
            config=cfg,
            adapter=adapter,
            days=30,
            as_of=t0 + timedelta(hours=1),
        )
        assert res["synced"] is True
        assert res["orders_synced"] == 1
        assert len(res["tabs"]) == 8
        assert set(fake_sh.sheets.keys()) == {
            "Dashboard",
            "Tip Metrics",
            "Delivery Orders",
            "Shifts & Weeks",
            "Idle vs. Start",
            "Car Efficiency",
            "Vehicle Health",
            "Area Aliases",
        }
        assert fake_sh.sheets["Dashboard"].updates[0][2] == "USER_ENTERED"
    finally:
        store.close()


class _NullStations:
    async def get_candidates(self, lat: float, lon: float, now: datetime | None = None) -> list:
        return []


async def test_mcp_sync_delivery_analytics_sheet(tmp_path: Path) -> None:
    """Step 4: FuelAdvisorMCPService.sync_delivery_analytics_sheet delegates to adapter."""
    store = FuelAdvisorStore(tmp_path / "mcp_sync.db")
    cfg = load_app_config("config.example.yaml")
    fake_sh = _FakeSpreadsheet(initial_tabs=["Dashboard"])
    adapter = GoogleSheetsDeliveryAnalyticsSync(
        spreadsheet_id="sheet-mcp",
        credentials_path="unused.json",
        spreadsheet_loader=lambda: fake_sh,
    )
    svc = FuelAdvisorMCPService(
        store=store,
        station_provider=_NullStations(),  # type: ignore[arg-type]
        config=cfg,
        delivery_analytics_sync=adapter,
    )
    try:
        res = await svc.sync_delivery_analytics_sheet(days=30, enrich_orders=False)
        assert res["synced"] is True
        assert len(res["tabs"]) == 8
    finally:
        store.close()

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
    build_analytics_formatting_and_chart_requests,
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
                "miles": 8.0,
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
    assert orders_rows[0][17] == "Miles"
    assert orders_rows[0][18] == "$/mi"
    assert orders_rows[1][0] == "2026-12-11"
    assert orders_rows[1][2] == "Fri"
    assert orders_rows[1][3] == "Weekday"
    assert orders_rows[1][4] == "dinner"
    assert orders_rows[1][10] == "=I2+J2"
    assert orders_rows[1][17] == 8.0
    assert orders_rows[1][18] == '=IF(R2>0,K2/R2,"")'

    tip_rows = build_tip_metrics_rows(
        dropoff_analytics={"buckets": [{"area": "Downtown", "time_of_day_block": "dinner", "season": "winter", "order_count": 4, "tipped_order_count": 3, "tip_rate_pct": 75.0, "avg_tip_usd": 3.5, "median_tip_usd": 3.0, "p75_tip_usd": 4.5, "total_tip_usd": 14.0, "avg_base_fare_usd": 4.0, "avg_total_payout_usd": 7.5, "tip_share_pct": 46.7, "total_miles": 32.0, "earnings_per_mile_usd": 0.94}]},
        pickup_analytics={"buckets": []},
    )
    flat_tip = "\n".join(str(c) for r in tip_rows for c in r)
    assert "Dropoff Area x Block x Season" in flat_tip
    assert "$/mi (Excl. Incentives)" in flat_tip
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
    assert "Overall $/mi (Excl. Incentives)" in flat_dash
    assert "Avg Shift $/mi (Excl. Incentives)" in flat_dash
    assert "Best Time-of-Day Block ($/mi)" in flat_dash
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


def test_build_shifts_and_weeks_rows_sorts_newest_first_and_formats_overnight() -> None:
    """Individual Shifts are sorted newest-first across weeks and overnight shifts include end date."""
    # America/New_York in December is EST (UTC-5)
    earnings_summary = {
        "reports": [
            {
                "week_start_local": "2026-12-14",
                "delivery_count": 25,
                "shift_count": 2,
                "active_hours": 11.12,
                "gross_earnings_usd": 202.26,
                "base_fare_usd": 98.90,
                "tip_usd": 65.36,
                "oip_insurance_usd": 2.40,
                "cash_flow_net_usd": 178.73,
                "cash_flow_net_per_hr": 16.07,
                "data_status": "ok",
                "shifts": [
                    {
                        # 2026-12-16 17:24 EST -> 2026-12-17 00:18 EST (overnight)
                        "start_utc": "2026-12-16T22:24:00+00:00",
                        "end_utc": "2026-12-17T05:18:00+00:00",
                        "delivery_count": 15,
                        "gross_earnings_usd": 128.53,
                        "cash_flow_net_usd": 113.83,
                        "cash_flow_net_per_hr": 16.50,
                    },
                    {
                        # 2026-12-17 22:15 EST -> 2026-12-18 02:28 EST (overnight)
                        "start_utc": "2026-12-18T03:15:00+00:00",
                        "end_utc": "2026-12-18T07:28:00+00:00",
                        "delivery_count": 10,
                        "gross_earnings_usd": 73.73,
                        "cash_flow_net_usd": 64.90,
                        "cash_flow_net_per_hr": 15.39,
                    },
                ],
            },
            {
                "week_start_local": "2026-12-07",
                "delivery_count": 13,
                "shift_count": 1,
                "active_hours": 5.27,
                "gross_earnings_usd": 115.41,
                "base_fare_usd": 50.00,
                "tip_usd": 65.41,
                "oip_insurance_usd": 1.00,
                "cash_flow_net_usd": 103.59,
                "cash_flow_net_per_hr": 19.67,
                "data_status": "ok",
                "shifts": [
                    {
                        # 2026-12-13 17:06 EST -> 2026-12-13 22:22 EST (same-day)
                        "start_utc": "2026-12-13T22:06:00+00:00",
                        "end_utc": "2026-12-14T03:22:00+00:00",
                        "delivery_count": 13,
                        "gross_earnings_usd": 115.41,
                        "cash_flow_net_usd": 103.59,
                        "cash_flow_net_per_hr": 19.67,
                    },
                ],
            },
        ]
    }
    rows = build_shifts_and_weeks_rows(earnings_summary, tz_name="America/New_York")
    header_idx = next(i for i, r in enumerate(rows) if r and r[0] == "Shift Date")
    shift_rows = rows[header_idx + 1 :]
    assert len(shift_rows) == 3

    # Strictly newest-first across all weeks
    assert [r[0] for r in shift_rows] == ["2026-12-17", "2026-12-16", "2026-12-13"]
    assert shift_rows[0][1] == "22:15"
    assert shift_rows[0][2] == "2026-12-18 02:28"
    assert shift_rows[1][1] == "17:24"
    assert shift_rows[1][2] == "2026-12-17 00:18"
    # Same-day shift keeps HH:MM format
    assert shift_rows[2][1] == "17:06"
    assert shift_rows[2][2] == "22:22"
    # New $/mi columns on Shifts & Weeks
    assert rows[1][17] == "Incentives ($)"
    assert rows[1][18] == "$/mi (Excl. Incentives)"
    assert rows[2][17] == pytest.approx(38.00)
    assert rows[header_idx][12:16] == [
        "Order Earnings ($)",
        "Incentives ($)",
        "Total Miles",
        "$/mi (Excl. Incentives)",
    ]
    assert shift_rows[0][15] == f'=IF(O{header_idx + 2}>0,M{header_idx + 2}/O{header_idx + 2},"")'


def test_build_analytics_formatting_and_chart_requests_upserts_idempotently() -> None:
    """Formatting & chart builder emits addChart for new charts and updateChartSpec for existing ones."""
    dash_rows = build_analytics_dashboard_rows()
    tip_rows = build_tip_metrics_rows(
        dropoff_analytics={"buckets": [{"area": "Downtown", "time_of_day_block": "dinner", "season": "winter", "order_count": 2, "tipped_order_count": 2, "tip_rate_pct": 100.0, "avg_tip_usd": 4.0, "median_tip_usd": 4.0, "p75_tip_usd": 4.0, "total_tip_usd": 8.0, "avg_base_fare_usd": 4.0, "avg_total_payout_usd": 8.0, "tip_share_pct": 50.0, "total_miles": 10.0, "earnings_per_mile_usd": 1.60}]},
        pickup_analytics={"buckets": []},
    )
    order_rows = build_delivery_orders_rows({"orders": []})
    shift_rows = build_shifts_and_weeks_rows({"reports": []})

    meta = {
        "sheets": [
            {"properties": {"title": "Dashboard", "sheetId": 0, "gridProperties": {"columnCount": 26}}, "charts": []},
            {
                "properties": {"title": "Tip Metrics", "sheetId": 10, "gridProperties": {"columnCount": 26}},
                "charts": [{"chartId": 999, "spec": {"title": "Orders vs. Avg Tip ($) by Time-of-Day Block"}}],
            },
            {"properties": {"title": "Delivery Orders", "sheetId": 20, "gridProperties": {"columnCount": 26}}, "charts": []},
            {"properties": {"title": "Shifts & Weeks", "sheetId": 30, "gridProperties": {"columnCount": 26}}, "charts": []},
        ]
    }
    reqs = build_analytics_formatting_and_chart_requests(
        meta,
        dashboard_rows=dash_rows,
        tip_metrics_rows=tip_rows,
        delivery_orders_rows=order_rows,
        shifts_and_weeks_rows=shift_rows,
    )
    updated_ids = [r["updateChartSpec"]["chartId"] for r in reqs if "updateChartSpec" in r]
    added_titles = [r["addChart"]["chart"]["spec"]["title"] for r in reqs if "addChart" in r]
    assert updated_ids == [999]
    assert "$/mi (Excl. Incentives) by Time-of-Day Block" in added_titles
    assert "Order Distance (mi) vs. $/mi (Excl. Incentives)" in added_titles
    assert "Weekly $/mi (Excl. Incentives) & Tax Miles" in added_titles
    assert any(
        r.get("updateSheetProperties", {}).get("properties", {}).get("gridProperties", {}).get("columnCount", 0) >= 32
        for r in reqs
    )


def test_build_tip_metrics_rows_includes_day_of_week_day_type_and_dow_block_tables() -> None:
    """Slice 3: Tip Metrics includes live Day of Week, Day Type, and Day of Week x Time-of-Day Block tables."""
    dow_block = {
        "buckets": [
            {
                "day_of_week": "Sun",
                "time_of_day_block": "dinner",
                "order_count": 4,
                "tipped_order_count": 4,
                "tip_rate_pct": 100.0,
                "total_base_fare_usd": 16.0,
                "total_tip_usd": 24.0,
                "total_payout_usd": 40.0,
                "avg_tip_usd": 6.0,
                "median_tip_usd": 5.5,
                "p75_tip_usd": 7.0,
                "avg_total_payout_usd": 10.0,
                "tip_share_pct": 60.0,
                "total_miles": 20.0,
                "earnings_per_mile_usd": 2.00,
            },
            {
                "day_of_week": "Mon",
                "time_of_day_block": "lunch",
                "order_count": 2,
                "tipped_order_count": 1,
                "tip_rate_pct": 50.0,
                "total_base_fare_usd": 8.0,
                "total_tip_usd": 4.0,
                "total_payout_usd": 12.0,
                "avg_tip_usd": 2.0,
                "median_tip_usd": 2.0,
                "p75_tip_usd": 3.0,
                "avg_total_payout_usd": 6.0,
                "tip_share_pct": 33.33,
                "total_miles": 10.0,
                "earnings_per_mile_usd": 1.20,
            },
        ]
    }
    rows = build_tip_metrics_rows(
        dropoff_analytics={"buckets": []},
        pickup_analytics={"buckets": []},
        dow_block_analytics=dow_block,
    )

    assert rows[16] == [
        "Live Rollup by Day of Week",
        "Orders",
        "Tipped Orders",
        "Tip Rate (%)",
        "Total Base ($)",
        "Total Tips ($)",
        "Total Payout ($)",
        "Avg Base ($)",
        "Avg Tip ($)",
        "Median Tip ($)",
        "P75 Tip ($)",
        "Avg Total ($)",
        "Tip Share (%)",
        "GPS Miles",
        "$/mi (Excl. Incentives)",
    ]
    dow_rows = rows[17:24]
    assert [r[0] for r in dow_rows] == ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    assert dow_rows[0][1] == "=COUNTIF('Delivery Orders'!$C$2:$C, A18)"
    assert dow_rows[0][4] == "=SUMIF('Delivery Orders'!$C$2:$C, A18, 'Delivery Orders'!$I$2:$I)"
    assert dow_rows[0][5] == "=SUMIF('Delivery Orders'!$C$2:$C, A18, 'Delivery Orders'!$J$2:$J)"
    assert dow_rows[0][6] == "=SUMIF('Delivery Orders'!$C$2:$C, A18, 'Delivery Orders'!$K$2:$K)"
    assert dow_rows[0][9] == "=IFERROR(MEDIAN(FILTER('Delivery Orders'!$J$2:$J, 'Delivery Orders'!$C$2:$C=A18)),0)"
    assert dow_rows[0][10] == "=IFERROR(PERCENTILE(FILTER('Delivery Orders'!$J$2:$J, 'Delivery Orders'!$C$2:$C=A18), 0.75),0)"
    assert dow_rows[6][13] == "=SUMIF('Delivery Orders'!$C$2:$C, A24, 'Delivery Orders'!$R$2:$R)"
    assert dow_rows[6][14] == '=IF(N24>0,SUMIFS(\'Delivery Orders\'!$K$2:$K,\'Delivery Orders\'!$C$2:$C,A24,\'Delivery Orders\'!$R$2:$R,">0")/N24,"")'

    assert rows[25][0] == "Live Rollup by Day Type"
    assert [rows[26][0], rows[27][0]] == ["Weekday", "Weekend"]
    assert rows[26][1] == "=COUNTIF('Delivery Orders'!$D$2:$D, A27)"
    assert rows[27][9] == "=IFERROR(MEDIAN(FILTER('Delivery Orders'!$J$2:$J, 'Delivery Orders'!$D$2:$D=A28)),0)"

    dow_blk_title_idx = next(i for i, r in enumerate(rows) if r and r[0] == "Day of Week x Time-of-Day Block")
    assert rows[dow_blk_title_idx + 1] == [
        "Day",
        "Time Block",
        "Orders",
        "Tipped",
        "Tip Rate (%)",
        "Total Base ($)",
        "Total Tip ($)",
        "Total Payout ($)",
        "Avg Tip ($)",
        "Median Tip ($)",
        "P75 Tip ($)",
        "Avg Total ($)",
        "Tip Share (%)",
        "GPS Miles",
        "$/mi",
    ]
    # Mon/lunch sorted before Sun/dinner
    assert rows[dow_blk_title_idx + 2][:2] == ["Mon", "lunch"]
    assert rows[dow_blk_title_idx + 3][:2] == ["Sun", "dinner"]


def test_build_shifts_and_weeks_rows_includes_day_of_week_rollup_and_shift_tip_columns() -> None:
    """Slice 4: Shifts & Weeks includes live Day-of-Week shift rollup and shift Day/Base/Tip columns."""
    earnings_summary = {
        "reports": [
            {
                "week_start_local": "2026-12-14",
                "delivery_count": 10,
                "shift_count": 1,
                "active_hours": 4.0,
                "gross_earnings_usd": 100.0,
                "base_fare_usd": 35.0,
                "tip_usd": 45.0,
                "oip_insurance_usd": 1.0,
                "cash_flow_net_usd": 90.0,
                "cash_flow_net_per_hr": 22.5,
                "data_status": "ok",
                "shifts": [
                    {
                        # 2026-12-17 17:00 EST (Thu)
                        "start_utc": "2026-12-17T22:00:00+00:00",
                        "end_utc": "2026-12-18T02:00:00+00:00",
                        "delivery_count": 10,
                        "gross_earnings_usd": 100.0,
                        "base_fare_usd": 35.0,
                        "tip_usd": 45.0,
                        "order_earnings_usd": 80.0,
                        "incentives_usd": 20.0,
                        "tax_deductible_miles": 50.0,
                        "net_fuel_cost_usd": 9.0,
                        "cash_flow_net_usd": 90.0,
                        "cash_flow_net_per_hr": 22.5,
                    }
                ],
            },
            {
                "week_start_local": "2026-12-07",
                "delivery_count": 12,
                "shift_count": 1,
                "active_hours": 5.0,
                "gross_earnings_usd": 110.0,
                "base_fare_usd": 40.0,
                "tip_usd": 70.0,
                "oip_insurance_usd": 1.0,
                "cash_flow_net_usd": 98.0,
                "cash_flow_net_per_hr": 19.6,
                "data_status": "ok",
                "shifts": [
                    {
                        # 2026-12-13 17:00 EST (Sun)
                        "start_utc": "2026-12-13T22:00:00+00:00",
                        "end_utc": "2026-12-14T03:00:00+00:00",
                        "delivery_count": 12,
                        "gross_earnings_usd": 110.0,
                        "base_fare_usd": 40.0,
                        "tip_usd": 70.0,
                        "order_earnings_usd": 110.0,
                        "incentives_usd": 0.0,
                        "tax_deductible_miles": 55.0,
                        "net_fuel_cost_usd": 11.0,
                        "cash_flow_net_usd": 98.0,
                        "cash_flow_net_per_hr": 19.6,
                    }
                ],
            },
        ]
    }
    rows = build_shifts_and_weeks_rows(earnings_summary, tz_name="America/New_York")

    dow_title_idx = next(i for i, r in enumerate(rows) if r and r[0] == "Live Rollup: Shifts by Day of Week")
    assert rows[dow_title_idx + 1] == [
        "Day",
        "Shifts",
        "Hours",
        "Deliveries",
        "Deliveries/hr",
        "Gross ($)",
        "Base ($)",
        "Tips ($)",
        "Incentives ($)",
        "Tip Share (%)",
        "Avg Tips/Shift ($)",
        "Avg Tips/hr ($)",
        "Total Miles",
        "Net Fuel ($)",
        "Cash-Flow Net ($)",
        "Net $/hr",
        "$/mi (Excl. Incentives)",
    ]
    dow_rows = rows[dow_title_idx + 2 : dow_title_idx + 9]
    assert [r[0] for r in dow_rows] == ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

    shifts_header_idx = next(i for i, r in enumerate(rows) if r and r[0] == "Shift Date")
    assert dow_title_idx < shifts_header_idx
    assert rows[shifts_header_idx][16:21] == ["Day", "Day Type", "Base ($)", "Tips ($)", "Tip Share (%)"]

    s = shifts_header_idx + 2  # 1-based start row of Individual Shifts
    mon_r = dow_title_idx + 3  # 1-based row for Mon
    assert dow_rows[0][1] == f"=COUNTIF($Q${s}:$Q, A{mon_r})"
    assert dow_rows[0][6] == f"=SUMIF($Q${s}:$Q, A{mon_r}, $S${s}:$S)"
    assert dow_rows[0][7] == f"=SUMIF($Q${s}:$Q, A{mon_r}, $T${s}:$T)"
    assert dow_rows[0][16] == f'=IF(M{mon_r}>0,SUMIFS($M${s}:$M,$Q${s}:$Q,A{mon_r},$O${s}:$O,">0")/M{mon_r},"")'

    shift_rows = rows[shifts_header_idx + 1 :]
    assert shift_rows[0][16:21] == ["Thu", "Weekday", 35.0, 45.0, f"=IFERROR(T{s}/M{s},0)"]
    assert shift_rows[1][16:21] == ["Sun", "Weekend", 40.0, 70.0, f"=IFERROR(T{s + 1}/M{s + 1},0)"]


def test_build_analytics_dashboard_rows_includes_best_day_of_week_kpis() -> None:
    """Slice 5: Dashboard includes Best Day of Week KPIs referencing Tip Metrics and Shifts & Weeks."""
    rows = build_analytics_dashboard_rows(
        weeks_end_row=5,
        shifts_start_row=19,
        dow_shifts_start_row=9,
    )
    by_label = {r[0]: r[1] for r in rows if r}
    assert by_label["Best Day of Week (Avg Tip $)"] == '=IF(MAX(\'Tip Metrics\'!$I$18:$I$24)>0, INDEX(\'Tip Metrics\'!$A$18:$A$24, MATCH(MAX(\'Tip Metrics\'!$I$18:$I$24), \'Tip Metrics\'!$I$18:$I$24, 0)), "--")'
    assert by_label["Best Day of Week (Total Tips $)"] == '=IF(MAX(\'Tip Metrics\'!$F$18:$F$24)>0, INDEX(\'Tip Metrics\'!$A$18:$A$24, MATCH(MAX(\'Tip Metrics\'!$F$18:$F$24), \'Tip Metrics\'!$F$18:$F$24, 0)), "--")'
    assert by_label["Best Day of Week ($/mi)"] == '=IF(MAX(\'Tip Metrics\'!$O$18:$O$24)>0, INDEX(\'Tip Metrics\'!$A$18:$A$24, MATCH(MAX(\'Tip Metrics\'!$O$18:$O$24), \'Tip Metrics\'!$O$18:$O$24, 0)), "--")'
    assert by_label["Best Day of Week (Net $/hr)"] == '=IF(MAX(\'Shifts & Weeks\'!$P$9:$P$15)>0, INDEX(\'Shifts & Weeks\'!$A$9:$A$15, MATCH(MAX(\'Shifts & Weeks\'!$P$9:$P$15), \'Shifts & Weeks\'!$P$9:$P$15, 0)), "--")'
    assert "Total IRS Mileage Deduction ($)" in by_label
    assert "Car & Idle-vs.-Start KPIs" in by_label


def test_build_analytics_formatting_and_chart_requests_formats_and_charts_day_of_week() -> None:
    """Slice 6: Emits dynamic formatting, stale-format clear, and 6 Day-of-Week charts without column overlap."""
    dash_rows = build_analytics_dashboard_rows(weeks_end_row=4, shifts_start_row=18, dow_shifts_start_row=8)
    tip_rows = build_tip_metrics_rows(
        dropoff_analytics={"buckets": [{"area": "Downtown", "time_of_day_block": "dinner", "season": "winter", "order_count": 2, "tipped_order_count": 2, "tip_rate_pct": 100.0, "avg_tip_usd": 4.0, "median_tip_usd": 4.0, "p75_tip_usd": 4.0, "total_tip_usd": 8.0, "avg_base_fare_usd": 4.0, "avg_total_payout_usd": 8.0, "tip_share_pct": 50.0, "total_miles": 10.0, "earnings_per_mile_usd": 1.60}]},
        pickup_analytics={"buckets": []},
        dow_block_analytics={"buckets": [{"day_of_week": "Fri", "time_of_day_block": "dinner", "order_count": 2, "tipped_order_count": 2, "tip_rate_pct": 100.0, "total_base_fare_usd": 8.0, "total_tip_usd": 8.0, "total_payout_usd": 16.0, "avg_tip_usd": 4.0, "median_tip_usd": 4.0, "p75_tip_usd": 4.0, "avg_total_payout_usd": 8.0, "tip_share_pct": 50.0, "total_miles": 10.0, "earnings_per_mile_usd": 1.60}]},
    )
    order_rows = build_delivery_orders_rows({"orders": []})
    shift_rows = build_shifts_and_weeks_rows(
        {
            "reports": [
                {
                    "week_start_local": "2026-12-14",
                    "delivery_count": 2,
                    "shift_count": 1,
                    "active_hours": 1.0,
                    "gross_earnings_usd": 20.0,
                    "base_fare_usd": 8.0,
                    "tip_usd": 12.0,
                    "oip_insurance_usd": 0.1,
                    "cash_flow_net_usd": 18.0,
                    "cash_flow_net_per_hr": 18.0,
                    "data_status": "ok",
                    "shifts": [
                        {
                            "start_utc": "2026-12-18T22:00:00+00:00",
                            "end_utc": "2026-12-18T23:00:00+00:00",
                            "delivery_count": 2,
                            "gross_earnings_usd": 20.0,
                            "base_fare_usd": 8.0,
                            "tip_usd": 12.0,
                            "order_earnings_usd": 20.0,
                            "incentives_usd": 0.0,
                            "tax_deductible_miles": 10.0,
                            "net_fuel_cost_usd": 1.9,
                            "cash_flow_net_usd": 18.0,
                            "cash_flow_net_per_hr": 18.0,
                        }
                    ],
                }
            ]
        }
    )
    meta = {
        "sheets": [
            {"properties": {"title": "Dashboard", "sheetId": 0, "gridProperties": {"columnCount": 26}}, "charts": []},
            {"properties": {"title": "Tip Metrics", "sheetId": 10, "gridProperties": {"columnCount": 26}}, "charts": []},
            {"properties": {"title": "Delivery Orders", "sheetId": 20, "gridProperties": {"columnCount": 26}}, "charts": []},
            {"properties": {"title": "Shifts & Weeks", "sheetId": 30, "gridProperties": {"columnCount": 26}}, "charts": []},
        ]
    }
    reqs = build_analytics_formatting_and_chart_requests(
        meta,
        dashboard_rows=dash_rows,
        tip_metrics_rows=tip_rows,
        delivery_orders_rows=order_rows,
        shifts_and_weeks_rows=shift_rows,
    )

    added_charts = {
        r["addChart"]["chart"]["spec"]["title"]: r["addChart"]["chart"]
        for r in reqs
        if "addChart" in r
    }
    expected_titles = {
        "Total Tips ($) & Avg Tip ($) by Day of Week",
        "Shift Net $/hr & Hours by Day of Week",
        "Orders vs. Avg Tip ($) by Day of Week",
        "Total Tips ($) & $/mi (Excl. Incentives) by Day of Week",
        "Shift Base ($) & Tips ($) by Day of Week",
        "Shift Cash-Flow Net $/hr & Hours by Day of Week",
    }
    assert expected_titles.issubset(set(added_charts.keys()))

    # Shifts & Weeks charts must not overlap cols A-U (col index >= 22) and grid must expand to >= 36 cols
    shifts_charts = [
        ch for ch in added_charts.values()
        if ch["position"]["overlayPosition"]["anchorCell"]["sheetId"] == 30
    ]
    assert all(ch["position"]["overlayPosition"]["anchorCell"]["columnIndex"] >= 22 for ch in shifts_charts)
    assert any(
        r.get("updateSheetProperties", {}).get("properties", {}).get("sheetId") == 30
        and r["updateSheetProperties"]["properties"]["gridProperties"]["columnCount"] >= 36
        for r in reqs
    )

    # Dashboard IRS/Tax currency formatting targets dynamically shifted rows (idx 20..22), not hardcoded 16..18
    irs_idx = next(i for i, r in enumerate(dash_rows) if r and r[0] == "Total IRS Mileage Deduction ($)")
    assert irs_idx == 20
    assert any(
        rc.get("range", {}).get("sheetId") == 0
        and rc["range"]["startRowIndex"] == irs_idx
        and rc["range"]["endRowIndex"] == irs_idx + 2
        and rc["cell"]["userEnteredFormat"].get("numberFormat", {}).get("type") == "CURRENCY"
        for r in reqs
        if "repeatCell" in r
        for rc in [r["repeatCell"]]
    )

    # Tip Metrics and Shifts & Weeks emit a clear_fmt reset pass before applying headers
    assert any(
        r.get("repeatCell", {}).get("range", {}).get("sheetId") == 10
        and r["repeatCell"]["range"]["startRowIndex"] == 0
        and "numberFormat" in r["repeatCell"]["fields"]
        for r in reqs
    )
    assert any(
        r.get("repeatCell", {}).get("range", {}).get("sheetId") == 30
        and r["repeatCell"]["range"]["startRowIndex"] == 0
        and "numberFormat" in r["repeatCell"]["fields"]
        for r in reqs
    )


def test_sync_delivery_analytics_workbook_wires_day_of_week_analytics_and_shift_bounds(tmp_path: Path) -> None:
    """Slice 7: sync_delivery_analytics_workbook wires dow_block_analytics, shift Base/Tip, and exact Dashboard bounds."""
    store = FuelAdvisorStore(tmp_path / "dow_sync.db")
    cfg = load_app_config("config.example.yaml")
    fake_sh = _FakeSpreadsheet(initial_tabs=["Dashboard"])
    try:
        # 2026-12-11 is Fri (EST), 2026-12-13 is Sun (EST)
        t_fri = datetime(2026, 12, 11, 23, 0, tzinfo=timezone.utc)
        t_sun = datetime(2026, 12, 13, 18, 0, tzinfo=timezone.utc)
        ws = datetime(2026, 12, 7, 5, 0, tzinfo=timezone.utc)
        store.upsert_weekly_statement(
            ParsedWeeklyStatement(
                week_start_utc=ws,
                week_start_local="2026-12-07",
                period_start_utc=ws,
                period_end_utc=ws + timedelta(days=7),
                starting_balance_usd=0.0,
                gross_earnings_usd=30.0,
                base_fare_usd=12.0,
                tip_usd=18.0,
                oip_insurance_usd=0.20,
                ending_balance_usd=29.80,
                source_filename="dow.pdf",
                file_sha256="w" * 64,
                transactions=[
                    EarningsTransaction(processed_at=t_fri + timedelta(minutes=25), event_at=t_fri, event_type="delivery", raw_label="Delivery", earnings_usd=5.0, line_index=0),
                    EarningsTransaction(processed_at=t_fri + timedelta(minutes=30), event_at=t_fri, event_type="tip", raw_label="Tip", earnings_usd=8.0, line_index=1),
                    EarningsTransaction(processed_at=t_sun + timedelta(minutes=25), event_at=t_sun, event_type="delivery", raw_label="Delivery", earnings_usd=7.0, line_index=2),
                    EarningsTransaction(processed_at=t_sun + timedelta(minutes=30), event_at=t_sun, event_type="tip", raw_label="Tip", earnings_usd=10.0, line_index=3),
                ],
            )
        )
        for ev, base, tip in [(t_fri, 5.0, 8.0), (t_sun, 7.0, 10.0)]:
            store.upsert_order_tag_auto(
                OrderTagRecord(
                    order_event_at=ev,
                    base_fare_usd=base,
                    tip_usd=tip,
                    pickup_raw_area="Downtown",
                    pickup_source="companion_gps",
                    dropoff_raw_area="Oakridge",
                    dropoff_source="companion_gps",
                )
            )

        adapter = GoogleSheetsDeliveryAnalyticsSync(
            spreadsheet_id="sheet-dow",
            credentials_path="unused.json",
            spreadsheet_loader=lambda: fake_sh,
        )
        res = sync_delivery_analytics_workbook(
            store=store,
            config=cfg,
            adapter=adapter,
            days=30,
            as_of=t_sun + timedelta(hours=2),
        )
        assert res["synced"] is True

        tip_values = fake_sh.sheets["Tip Metrics"].updates[0][1]
        dow_blk_idx = next(i for i, r in enumerate(tip_values) if r and r[0] == "Day of Week x Time-of-Day Block")
        dropoff_idx = next(i for i, r in enumerate(tip_values) if r and r[0] == "Dropoff Area x Block x Season")
        dow_blk_data = tip_values[dow_blk_idx + 2 : dropoff_idx - 1]
        assert [(r[0], r[1]) for r in dow_blk_data] == [("Fri", "dinner"), ("Sun", "lunch")]

        shifts_values = fake_sh.sheets["Shifts & Weeks"].updates[0][1]
        shifts_hdr_idx = next(i for i, r in enumerate(shifts_values) if r and r[0] == "Shift Date")
        shift_data = shifts_values[shifts_hdr_idx + 1 :]
        # Newest-first: Sun (2026-12-13) then Fri (2026-12-11)
        assert shift_data[0][16:20] == ["Sun", "Weekend", 7.0, 10.0]
        assert shift_data[1][16:20] == ["Fri", "Weekday", 5.0, 8.0]

        dash_values = fake_sh.sheets["Dashboard"].updates[0][1]
        dash_by_label = {r[0]: r[1] for r in dash_values if r}
        # 1 week row at row 3 (1-based) -> weeks_end_row=3, NOT bloated by Day-of-Week table
        assert dash_by_label["Avg Weekly Net $/hr"] == "=IFERROR(AVERAGE('Shifts & Weeks'!$M$3:$M$3),0)"
        # dow_shifts_title_idx = 4 -> 1-based Mon row = 7, Sun row = 13
        assert dash_by_label["Best Day of Week (Net $/hr)"] == '=IF(MAX(\'Shifts & Weeks\'!$P$7:$P$13)>0, INDEX(\'Shifts & Weeks\'!$A$7:$A$13, MATCH(MAX(\'Shifts & Weeks\'!$P$7:$P$13), \'Shifts & Weeks\'!$P$7:$P$13, 0)), "--")'
    finally:
        store.close()

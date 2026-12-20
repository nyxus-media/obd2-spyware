"""Tests for shift clustering, GPS mileage attribution, fuel/tax math, and dynamic $/hr (Seam 2)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.earnings_analytics import (
    compute_dynamic_hourly_time_value,
    compute_order_mileage_map,
    compute_weekly_earnings_report,
)
from mazda_fuel_advisor.models import (
    CompanionSample,
    EarningsTransaction,
    ManualShiftMileage,
    ParsedWeeklyStatement,
    RefuelEvent,
    TelemetryReading,
    WeeklyEarningsReport,
)

_NY = ZoneInfo("America/New_York")


def _tx(
    ev_h: int,
    ev_m: int,
    pr_h: int,
    pr_m: int,
    event_type: str,
    amount: float,
    day: int = 6,
    idx: int = 0,
) -> EarningsTransaction:
    ev = datetime(2026, 12, day, ev_h, ev_m, tzinfo=_NY).astimezone(timezone.utc)
    pr = datetime(2026, 12, day, pr_h, pr_m, tzinfo=_NY).astimezone(timezone.utc)
    return EarningsTransaction(
        processed_at=pr,
        event_at=ev,
        event_type=event_type,
        raw_label=event_type,
        earnings_usd=amount if amount >= 0 else 0.0,
        refund_expense_usd=amount if amount < 0 else 0.0,
        line_index=idx,
    )


def _base_statement(transactions: list[EarningsTransaction], gross: float, base: float, tip: float, oip: float) -> ParsedWeeklyStatement:
    ws = datetime(2026, 11, 30, 4, 0, tzinfo=_NY).astimezone(timezone.utc)
    pe = datetime(2026, 12, 7, 1, 0, tzinfo=_NY).astimezone(timezone.utc)
    return ParsedWeeklyStatement(
        week_start_utc=ws,
        week_start_local="2026-11-30",
        period_start_utc=ws,
        period_end_utc=pe,
        starting_balance_usd=0.0,
        gross_earnings_usd=gross,
        base_fare_usd=base,
        tip_usd=tip,
        oip_insurance_usd=oip,
        refunds_expenses_usd=-oip,
        ending_balance_usd=round(gross - oip, 2),
        source_filename="test.pdf",
        file_sha256="d" * 64,
        transactions=transactions,
    )


def test_no_telemetry_report_uses_oip_reference_only_and_leaves_tax_fields_null() -> None:
    """Slice 2.1: Missing telemetry leaves GPS/tax fields None and exposes OIP reference miles."""
    cfg = load_app_config("config.example.yaml")
    txs = [
        _tx(18, 42, 19, 1, "delivery", 8.06, idx=0),
        _tx(18, 42, 19, 2, "oip_insurance", -0.05, idx=1),
        _tx(19, 24, 20, 4, "delivery", 5.71, idx=2),
        _tx(19, 24, 20, 4, "oip_insurance", -0.15, idx=3),
        _tx(19, 24, 20, 4, "tip", 5.00, idx=4),
        _tx(19, 38, 20, 11, "oip_insurance", -0.12, idx=5),
        _tx(19, 38, 20, 11, "tip", 7.70, idx=6),
        _tx(20, 48, 21, 25, "delivery", 2.58, idx=7),
        _tx(20, 48, 21, 25, "oip_insurance", -0.10, idx=8),
        _tx(22, 7, 22, 31, "delivery", 3.03, idx=9),
        _tx(22, 7, 22, 31, "oip_insurance", -0.04, idx=10),
        _tx(22, 7, 22, 31, "tip", 4.00, idx=11),
    ]
    stmt = _base_statement(txs, gross=36.08, base=19.38, tip=16.70, oip=0.46)

    report = compute_weekly_earnings_report(stmt, telemetry=[], refuels=[], config=cfg)

    assert report.has_telemetry is False
    assert report.data_status == "no_telemetry"
    assert report.shift_count == 1
    assert report.delivery_count == 5
    assert report.dispatch_count == 4
    assert report.active_hours == pytest.approx(229 / 60, abs=0.01)
    assert report.active_delivery_miles is None
    assert report.tax_deductible_miles is None
    assert report.net_fuel_cost_usd is None
    assert report.irs_mileage_deduction_usd is None
    assert report.estimated_tax_reserve_usd is None
    assert report.oip_estimated_miles == pytest.approx(0.46 / 0.0375, abs=0.1)
    assert report.cash_flow_net_usd == pytest.approx(35.62)
    assert report.cash_flow_net_per_hr == pytest.approx(35.62 / (229 / 60), abs=0.02)


def test_multi_shift_clustering_splits_gaps_over_ninety_minutes() -> None:
    """Slice 2.2: Orders <=90 min apart stay in one shift; >90 min apart split into distinct shifts."""
    cfg = load_app_config("config.example.yaml")
    txs = [
        # Shift 1: 11:00 -> 11:30 (0.5 hr)
        _tx(11, 0, 11, 30, "delivery", 10.00, day=5, idx=0),
        _tx(11, 0, 11, 30, "oip_insurance", -0.10, day=5, idx=1),
        # Gap = 120 min (> 90 min) -> new shift
        # Shift 2: 13:30 -> 14:00, then 71-min gap -> 15:11 -> 15:45 (stays in Shift 2 = 2.25 hr)
        _tx(13, 30, 14, 0, "delivery", 12.00, day=5, idx=2),
        _tx(13, 30, 14, 0, "oip_insurance", -0.10, day=5, idx=3),
        _tx(15, 11, 15, 45, "delivery", 8.00, day=5, idx=4),
        _tx(15, 11, 15, 45, "oip_insurance", -0.05, day=5, idx=5),
    ]
    stmt = _base_statement(txs, gross=30.00, base=30.00, tip=0.0, oip=0.25)

    report = compute_weekly_earnings_report(stmt, telemetry=[], refuels=[], config=cfg)

    assert report.shift_count == 2
    assert report.active_hours == pytest.approx(2.75, abs=0.01)
    assert report.shifts[0].active_hours == pytest.approx(0.5, abs=0.01)
    assert report.shifts[1].active_hours == pytest.approx(2.25, abs=0.01)


def _gps(dt_utc: datetime, lat: float, lon: float) -> TelemetryReading:
    return TelemetryReading(
        timestamp=dt_utc,
        fuel_pct=50.0,
        lat=lat,
        lon=lon,
        speed_mph=30.0,
    )


def test_four_bucket_gps_attribution_and_bookend_tax_toggle() -> None:
    """Slice 2.3: Telemetry splits active, deadhead, bookends (with park gap & 45m cap), and personal."""
    cfg = load_app_config("config.example.yaml")
    # 1 degree latitude ~= 69.07 miles (haversine_miles uses _EARTH_RADIUS_MILES = 3958.7613)
    # Use small steps along latitude at lon = -89.50: 0.01 deg lat ~= 0.691 mi
    txs = [
        _tx(18, 0, 18, 30, "delivery", 10.0, day=6, idx=0),
        _tx(18, 0, 18, 30, "oip_insurance", -0.10, day=6, idx=1),
        _tx(18, 50, 19, 20, "delivery", 10.0, day=6, idx=2),
        _tx(18, 50, 19, 20, "oip_insurance", -0.10, day=6, idx=3),
    ]
    stmt = _base_statement(txs, gross=20.0, base=20.0, tip=0.0, oip=0.20)

    def _ny(h: int, m: int) -> datetime:
        return datetime(2026, 12, 6, h, m, tzinfo=_NY).astimezone(timezone.utc)

    telemetry = [
        # Personal trip at noon: 0.02 deg lat
        _gps(_ny(12, 0), 39.20, -89.50),
        _gps(_ny(12, 10), 39.22, -89.50),
        # >20m park gap before pre-shift bookend
        # Pre-shift bookend: 17:45 -> 18:00 (0.01 deg lat)
        _gps(_ny(17, 45), 39.22, -89.50),
        _gps(_ny(18, 0), 39.23, -89.50),
        # Active delivery 1: 18:00 -> 18:30 (0.03 deg lat, points <=15m apart)
        _gps(_ny(18, 15), 39.245, -89.50),
        _gps(_ny(18, 30), 39.26, -89.50),
        # In-shift deadhead: 18:30 -> 18:50 (0.01 deg lat)
        _gps(_ny(18, 50), 39.27, -89.50),
        # Active delivery 2: 18:50 -> 19:20 (0.03 deg lat, points <=15m apart)
        _gps(_ny(19, 5), 39.285, -89.50),
        _gps(_ny(19, 20), 39.30, -89.50),
        # Post-shift bookend: 19:20 -> 19:35 (0.01 deg lat), then >20m park gap
        _gps(_ny(19, 35), 39.31, -89.50),
        # Parked 30 min, then another personal trip at 20:05 -> 20:15 (0.01 deg lat)
        _gps(_ny(20, 5), 39.31, -89.50),
        _gps(_ny(20, 15), 39.32, -89.50),
    ]

    rep_excl = compute_weekly_earnings_report(stmt, telemetry=telemetry, refuels=[], config=cfg)
    assert rep_excl.has_telemetry is True
    assert rep_excl.data_status == "open_tank_estimated_fuel"
    assert rep_excl.active_delivery_miles == pytest.approx(0.06 * 69.09, abs=0.1)
    assert rep_excl.in_shift_deadhead_miles == pytest.approx(0.01 * 69.09, abs=0.05)
    assert rep_excl.shift_bookend_miles == pytest.approx(0.02 * 69.09, abs=0.05)
    assert rep_excl.personal_miles == pytest.approx(0.03 * 69.09, abs=0.05)
    assert rep_excl.tax_deductible_miles == pytest.approx(
        rep_excl.active_delivery_miles + rep_excl.in_shift_deadhead_miles, abs=0.02
    )

    cfg_incl = cfg.model_copy(deep=True)
    cfg_incl.earnings.include_bookends_in_tax = True
    rep_incl = compute_weekly_earnings_report(stmt, telemetry=telemetry, refuels=[], config=cfg_incl)
    assert rep_incl.tax_deductible_miles == pytest.approx(
        rep_incl.active_delivery_miles + rep_incl.in_shift_deadhead_miles + rep_incl.shift_bookend_miles,
        abs=0.02,
    )


def test_implausible_low_gps_miles_for_deliveries_falls_back_to_none() -> None:
    """A shift with >=5 deliveries and <1 GPS mile total falls back to mileage_source='none'."""
    cfg = load_app_config("config.example.yaml")
    txs = [
        _tx(18, i * 10, 18, i * 10 + 5, "delivery", 10.0, day=6, idx=i * 2)
        for i in range(5)
    ] + [
        _tx(18, i * 10, 18, i * 10 + 6, "oip_insurance", -0.20, day=6, idx=i * 2 + 1)
        for i in range(5)
    ]
    stmt = _base_statement(txs, gross=50.0, base=50.0, tip=0.0, oip=1.0)

    def _ny(d: int, h: int, m: int) -> datetime:
        return datetime(2026, 12, d, h, m, tzinfo=_NY).astimezone(timezone.utc)

    # 0.01 deg lat = ~0.69 mi (< 1 mi total for 5 deliveries)
    telemetry = [
        _gps(_ny(6, 18, 0), 39.00, -89.50),
        _gps(_ny(6, 18, 5), 39.01, -89.50),
    ]
    report = compute_weekly_earnings_report(stmt, telemetry=telemetry, refuels=[], config=cfg)

    assert len(report.shifts) == 1
    assert report.shifts[0].mileage_source == "none"
    assert report.shifts[0].earnings_per_mile_usd is None
    assert report.shifts[0].oip_estimated_miles is not None


def test_tank_scaling_ignores_bad_mpg_and_partial_obd2_coverage() -> None:
    """Out-of-range tank MPG (>60) and partial OBD2 (<80% coverage) must not inflate GPS miles."""
    cfg = load_app_config("config.example.yaml")
    txs = [_tx(18, 0, 19, 0, "delivery", 50.0, day=6, idx=0)]
    stmt = _base_statement(txs, gross=50.0, base=50.0, tip=0.0, oip=0.0)

    def _ny(d: int, h: int, m: int) -> datetime:
        return datetime(2026, 12, d, h, m, tzinfo=_NY).astimezone(timezone.utc)

    # Case 1: Bad tank MPG (39608 odo miles on 7.687 gal = 5152 MPG) must be ignored.
    bad_mpg_refuels = [
        RefuelEvent(timestamp=_ny(5, 10, 0), gallons=9.0, price_per_gal=3.00, station="Costco Gas", odometer=38327.4),
        RefuelEvent(timestamp=_ny(7, 0, 30), gallons=7.687, price_per_gal=3.00, station="Costco Gas", odometer=77935.4),
    ]
    # Case 2: Valid MPG (300 odo mi / 10 gal = 30 MPG) but partial OBD2 (<80% coverage: ~27.6 mi GPS vs 300 odo mi).
    partial_refuels = [
        RefuelEvent(timestamp=_ny(5, 10, 0), gallons=10.0, price_per_gal=3.00, station="Costco Gas", odometer=38000.0),
        RefuelEvent(timestamp=_ny(7, 0, 30), gallons=10.0, price_per_gal=3.00, station="Costco Gas", odometer=38300.0),
    ]
    # 0.40 deg lat = ~27.62 mi over 60 min (27.6 mph)
    telemetry = [
        _gps(_ny(6, 18, 0) + timedelta(minutes=15 * i), 39.00 + 0.10 * i, -89.50)
        for i in range(5)
    ]

    rep_bad_mpg = compute_weekly_earnings_report(stmt, telemetry=telemetry, refuels=bad_mpg_refuels, config=cfg)
    rep_partial = compute_weekly_earnings_report(stmt, telemetry=telemetry, refuels=partial_refuels, config=cfg)

    assert rep_bad_mpg.tax_deductible_miles == pytest.approx(27.62, abs=0.2)
    assert rep_partial.tax_deductible_miles == pytest.approx(27.62, abs=0.2)


def test_mixed_tank_odometer_scaled_fuel_cashback_and_irs_views() -> None:
    """Slice 2.4 & 2.5: Odometer-scaled tank fuel, card cashback, wear, and effective IRS rate."""
    cfg = load_app_config("config.example.yaml")
    txs = [
        _tx(16, 0, 19, 0, "delivery", 50.0, day=6, idx=0),
        _tx(18, 0, 19, 0, "oip_insurance", -0.50, day=6, idx=1),
    ]
    stmt = _base_statement(txs, gross=50.0, base=50.0, tip=0.0, oip=0.50)

    def _ny(d: int, h: int, m: int) -> datetime:
        return datetime(2026, 12, d, h, m, tzinfo=_NY).astimezone(timezone.utc)

    # Bounded tank from Dec 5 10:00 (odo 38000) to Dec 7 00:30 (odo 38300 = 300 odo miles).
    # Refuel at end: 10.0 gal @ $3.00/gal = $30.00 on costco_visa (5% Costco) => $28.50 net => $0.095/mi.
    refuels = [
        RefuelEvent(
            timestamp=_ny(5, 10, 0),
            gallons=10.0,
            price_per_gal=3.00,
            station="Costco Gas",
            odometer=38000.0,
            card_used="costco_visa",
            is_costco=True,
            total_cost_usd=30.00,
        ),
        RefuelEvent(
            timestamp=_ny(7, 0, 30),
            gallons=10.0,
            price_per_gal=3.00,
            station="Costco Gas",
            odometer=38300.0,
            card_used="costco_visa",
            is_costco=True,
            total_cost_usd=30.00,
        ),
    ]

    # Put 2x as many GPS miles in delivery vs personal inside the tank window (points <=15m apart, <=120 mph, >=80% coverage).
    # Personal: 10 steps x 0.13759 deg over 100 min (~95.0 mi @ 57 mph).
    # Delivery: 18 steps x 0.15288 deg over 180 min (~190.0 mi @ 63.3 mph).
    # Total GPS ~285.0 mi vs 300 odo mi (95% coverage) -> scale ~1.0526 -> 100.0 personal / 200.0 delivery.
    telemetry = [
        _gps(_ny(5, 12, 0) + timedelta(minutes=10 * i), 39.00 + 0.13759 * i, -89.50)
        for i in range(11)
    ] + [
        _gps(_ny(6, 16, 0) + timedelta(minutes=10 * i), 39.00 + 0.15288 * i, -89.50)
        for i in range(19)
    ]

    report = compute_weekly_earnings_report(stmt, telemetry=telemetry, refuels=refuels, config=cfg)

    assert report.data_status == "complete"
    assert report.tax_deductible_miles == pytest.approx(200.0, abs=0.2)
    assert report.personal_miles == pytest.approx(100.0, abs=0.2)
    assert report.business_use_pct == pytest.approx(66.7, abs=0.2)
    assert report.net_fuel_cost_usd == pytest.approx(19.00, abs=0.05)
    assert report.cash_flow_net_usd == pytest.approx(50.0 - 0.50 - 19.00, abs=0.05)
    assert report.wear_cost_usd == pytest.approx(40.00, abs=0.05)
    assert report.economic_net_usd == pytest.approx(30.50 - 40.00, abs=0.05)
    assert report.irs_rate_per_mile_usd == pytest.approx(0.760)
    assert report.irs_mileage_deduction_usd == pytest.approx(200.0 * 0.760, abs=0.2)

    # Effective-date check: March 2026 week uses $0.725/mi
    mar_ws = datetime(2026, 3, 2, 4, 0, tzinfo=_NY).astimezone(timezone.utc)
    mar_stmt = stmt.model_copy(
        update={
            "week_start_utc": mar_ws,
            "week_start_local": "2026-03-02",
        }
    )
    mar_report = compute_weekly_earnings_report(mar_stmt, telemetry=[], refuels=[], config=cfg)
    assert mar_report.irs_rate_per_mile_usd == pytest.approx(0.725)


def test_dynamic_hourly_time_value_threshold_window_and_clamping() -> None:
    """Slice 2.6: Rolling 14-day $/hr requires >=3h, ignores older shifts, and clamps to $12-$45."""
    cfg = load_app_config("config.example.yaml")
    as_of = datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)

    def _make_report(end_days_ago: int, hours: float, net: float) -> WeeklyEarningsReport:
        end_dt = as_of - timedelta(days=end_days_ago)
        start_dt = end_dt - timedelta(hours=hours)
        tx = EarningsTransaction(
            processed_at=end_dt,
            event_at=start_dt,
            event_type="delivery",
            raw_label="Delivery",
            earnings_usd=net,
        )
        stmt = ParsedWeeklyStatement(
            week_start_utc=start_dt,
            week_start_local=start_dt.date().isoformat(),
            period_start_utc=start_dt,
            period_end_utc=end_dt,
            starting_balance_usd=0.0,
            gross_earnings_usd=net,
            base_fare_usd=net,
            tip_usd=0.0,
            ending_balance_usd=net,
            source_filename="s.pdf",
            file_sha256="e" * 64,
            transactions=[tx],
        )
        return compute_weekly_earnings_report(stmt, telemetry=[], refuels=[], config=cfg)

    # < 3.0 hours -> fallback $20.0
    short_rep = _make_report(end_days_ago=1, hours=2.5, net=75.0)
    assert compute_dynamic_hourly_time_value([short_rep], as_of, cfg) == pytest.approx(20.0)

    # 4.0 hours inside 14-day window ($100 -> $25/hr) + 5.0 hours 20 days ago (ignored)
    recent_rep = _make_report(end_days_ago=2, hours=4.0, net=100.0)
    old_rep = _make_report(end_days_ago=20, hours=5.0, net=50.0)
    assert compute_dynamic_hourly_time_value([recent_rep, old_rep], as_of, cfg) == pytest.approx(25.0)

    # Clamped to max $45/hr and min $12/hr
    high_rep = _make_report(end_days_ago=1, hours=4.0, net=240.0)
    assert compute_dynamic_hourly_time_value([high_rep], as_of, cfg) == pytest.approx(45.0)
    low_rep = _make_report(end_days_ago=1, hours=4.0, net=20.0)
    assert compute_dynamic_hourly_time_value([low_rep], as_of, cfg) == pytest.approx(12.0)


def test_manual_shift_mileage_partial_full_and_overrides_gps() -> None:
    """Manual Trip A mileage populates fuel, wear, and IRS math, and overrides GPS when present."""
    cfg = load_app_config("config.example.yaml")
    # 2 shifts on Dec 7: morning (04:07-05:26) and evening (16:48-23:09)
    txs = [
        _tx(4, 7, 5, 26, "delivery", 39.77, day=7, idx=0),
        _tx(4, 7, 5, 26, "oip_insurance", -0.60, day=7, idx=1),
        _tx(16, 48, 23, 9, "delivery", 102.69, day=7, idx=2),
        _tx(16, 48, 23, 9, "oip_insurance", -1.70, day=7, idx=3),
    ]
    ws = datetime(2026, 12, 7, 4, 0, tzinfo=_NY).astimezone(timezone.utc)
    pe = datetime(2026, 12, 8, 9, 0, tzinfo=_NY).astimezone(timezone.utc)
    stmt = ParsedWeeklyStatement(
        week_start_utc=ws,
        week_start_local="2026-12-07",
        period_start_utc=ws,
        period_end_utc=pe,
        starting_balance_usd=0.0,
        gross_earnings_usd=142.46,
        base_fare_usd=61.28,
        tip_usd=81.18,
        oip_insurance_usd=2.30,
        refunds_expenses_usd=-2.30,
        ending_balance_usd=140.16,
        source_filename="dec8.pdf",
        file_sha256="f" * 64,
        transactions=txs,
    )
    # Costco refuel at $2.989/gal with 5% Costco Visa => $2.83955/gal net; baseline 26.0 MPG
    refuel = RefuelEvent(
        timestamp=datetime(2026, 12, 1, 23, 54, tzinfo=timezone.utc),
        gallons=9.27,
        price_per_gal=2.989,
        station="Costco Gas",
        odometer=38327.4,
        card_used="costco_visa",
        is_costco=True,
        total_cost_usd=27.71,
    )

    partial = compute_weekly_earnings_report(
        stmt,
        telemetry=[],
        refuels=[refuel],
        config=cfg,
        manual_mileage=[
            ManualShiftMileage(shift_date_local="2026-12-07", shift_index=2, miles=149.8)
        ],
    )
    assert partial.data_status == "partial_manual_mileage"
    assert partial.shifts[0].shift_date_local == "2026-12-07"
    assert partial.shifts[0].day_shift_index == 1
    assert partial.shifts[0].mileage_source == "none"
    assert partial.shifts[0].tax_deductible_miles is None
    assert partial.shifts[1].day_shift_index == 2
    assert partial.shifts[1].mileage_source == "manual"
    assert partial.shifts[1].tax_deductible_miles == pytest.approx(149.8)
    assert partial.tax_deductible_miles == pytest.approx(149.8)
    assert partial.wear_cost_usd == pytest.approx(149.8 * 0.20, abs=0.05)
    assert partial.irs_mileage_deduction_usd == pytest.approx(149.8 * 0.760, abs=0.05)
    expected_fuel = round((149.8 / 26.0) * (2.989 * 0.95), 2)
    assert partial.net_fuel_cost_usd == pytest.approx(expected_fuel, abs=0.05)

    # Full manual mileage for both shifts
    full = compute_weekly_earnings_report(
        stmt,
        telemetry=[],
        refuels=[refuel],
        config=cfg,
        manual_mileage=[
            ManualShiftMileage(shift_date_local="2026-12-07", shift_index=1, miles=32.0),
            ManualShiftMileage(shift_date_local="2026-12-07", shift_index=2, miles=149.8),
        ],
    )
    assert full.data_status == "manual_mileage"
    assert full.tax_deductible_miles == pytest.approx(181.8)
    assert full.oip_estimated_miles is None

    # Manual overrides GPS when both exist for a shift
    gps = [
        _gps(datetime(2026, 12, 7, 17, 0, tzinfo=_NY).astimezone(timezone.utc), 38.20, -89.50),
        _gps(datetime(2026, 12, 7, 17, 10, tzinfo=_NY).astimezone(timezone.utc), 38.25, -89.50),
    ]
    overridden = compute_weekly_earnings_report(
        stmt,
        telemetry=gps,
        refuels=[refuel],
        config=cfg,
        manual_mileage=[
            ManualShiftMileage(shift_date_local="2026-12-07", shift_index=2, miles=149.8),
        ],
    )
    assert overridden.shifts[1].mileage_source == "manual"
    assert overridden.shifts[1].tax_deductible_miles == pytest.approx(149.8)


def test_calibrated_maf_fuel_replaces_tank_average_when_obd_coverage_complete() -> None:
    """Slice 2.6: Shifts with >=80% MAF coverage use calibrated MAF fuel ('obd_maf') over tank_avg."""
    cfg = load_app_config("config.example.yaml")

    def _ny_dt(day: int, hour: int, minute: int = 0) -> datetime:
        return datetime(2026, 12, day, hour, minute, tzinfo=_NY).astimezone(timezone.utc)

    ws = _ny_dt(1, 4, 0)
    shift_start = _ny_dt(3, 18, 0)
    shift_end = _ny_dt(3, 18, 30)

    stmt = ParsedWeeklyStatement(
        week_start_utc=ws,
        week_start_local="2026-12-01",
        period_start_utc=ws,
        period_end_utc=_ny_dt(8, 4, 0),
        starting_balance_usd=0.0,
        gross_earnings_usd=35.0,
        base_fare_usd=15.0,
        tip_usd=20.0,
        ending_balance_usd=35.0,
        source_filename="maf.pdf",
        file_sha256="f" * 64,
        transactions=[
            EarningsTransaction(
                processed_at=shift_end,
                event_at=shift_start,
                event_type="delivery",
                raw_label="Delivery",
                earnings_usd=35.0,
            ),
        ],
    )

    # Tank average MPG is 35.0 MPG at $3.00/gal net ($0.0857/mi -> ~$0.69 for ~8 mi).
    refuels = [
        RefuelEvent(
            timestamp=_ny_dt(2, 10, 0),
            gallons=10.0,
            price_per_gal=3.00,
            station="Sheetz",
            odometer=10000.0,
            is_full_tank=True,
            total_cost_usd=30.0,
        ),
        RefuelEvent(
            timestamp=_ny_dt(5, 10, 0),
            gallons=10.0,
            price_per_gal=3.00,
            station="Sheetz",
            odometer=10350.0,
            is_full_tank=True,
            total_cost_usd=30.0,
        ),
    ]

    # 30-minute shift driving ~6.9 miles (0.10 deg lat) while burning 0.50 gal via MAF (1.0 gal/hr)
    # 1.0 gal/hr at E10 = 10.9209 g/s -> 0.50 gal * $3.00/gal = $1.50 fuel cost
    raw_1gph_maf = (3.785411784 * 14.13 * 735.0) / 3600.0
    tel_with_maf = [
        TelemetryReading(
            timestamp=shift_start + timedelta(seconds=30 * i),
            fuel_pct=60.0,
            lat=38.20 + (0.10 * i / 60.0),
            lon=-89.50,
            speed_mph=14.0,
            maf_gps=raw_1gph_maf,
            commanded_lambda=1.0,
        )
        for i in range(61)
    ]
    # Add ~343 personal highway miles on day 4 inside the tank window so odometer scale ~= 1.0
    for i in range(50):
        tel_with_maf.append(
            TelemetryReading(
                timestamp=_ny_dt(4, 12, 0) + timedelta(minutes=6 * i),
                fuel_pct=50.0,
                lat=38.00 + 0.10 * i,
                lon=-89.50,
                speed_mph=69.0,
                maf_gps=raw_1gph_maf,
                commanded_lambda=1.0,
            )
        )

    rep_maf = compute_weekly_earnings_report(
        stmt, telemetry=tel_with_maf, refuels=refuels, config=cfg
    )
    assert rep_maf.shifts[0].fuel_source == "obd_maf"
    assert rep_maf.fuel_source == "obd_maf"
    assert rep_maf.shifts[0].net_fuel_cost_usd == pytest.approx(1.50, abs=0.05)

    # Without MAF -> cleanly falls back to tank_avg
    tel_no_maf = [r.model_copy(update={"maf_gps": None}) for r in tel_with_maf]
    rep_tank = compute_weekly_earnings_report(
        stmt, telemetry=tel_no_maf, refuels=refuels, config=cfg
    )
    assert rep_tank.shifts[0].fuel_source == "tank_avg"
    assert rep_tank.fuel_source == "tank_avg"
    assert rep_tank.shifts[0].net_fuel_cost_usd < 1.00


def test_delayed_settlement_order_does_not_bridge_overnight_shifts() -> None:
    """An order settled >120 min late (e.g. 18.8h later) must not merge overnight shifts."""
    cfg = load_app_config("config.example.yaml")

    def _ny_dt(day: int, hour: int, minute: int = 0) -> datetime:
        return datetime(2026, 12, day, hour, minute, tzinfo=_NY).astimezone(timezone.utc)

    ws = _ny_dt(7, 4, 0)
    stmt = ParsedWeeklyStatement(
        week_start_utc=ws,
        week_start_local="2026-12-07",
        period_start_utc=ws,
        period_end_utc=_ny_dt(14, 4, 0),
        starting_balance_usd=0.0,
        gross_earnings_usd=26.04,
        base_fare_usd=26.04,
        tip_usd=0.0,
        ending_balance_usd=26.04,
        source_filename="delayed.pdf",
        file_sha256="d" * 64,
        transactions=[
            # Shift 1 (Dec 10 evening)
            EarningsTransaction(
                processed_at=_ny_dt(10, 19, 40),
                event_at=_ny_dt(10, 19, 0),
                event_type="delivery",
                raw_label="Delivery",
                earnings_usd=10.0,
            ),
            # Delayed settlement: event_at Dec 10 19:57, settled Dec 11 14:45 (18.8h later!)
            EarningsTransaction(
                processed_at=_ny_dt(11, 14, 45),
                event_at=_ny_dt(10, 19, 57),
                event_type="delivery",
                raw_label="Delivery",
                earnings_usd=6.04,
            ),
            # Shift 2 (Dec 11 afternoon)
            EarningsTransaction(
                processed_at=_ny_dt(11, 16, 0),
                event_at=_ny_dt(11, 13, 30),
                event_type="delivery",
                raw_label="Delivery",
                earnings_usd=10.0,
            ),
        ],
    )

    report = compute_weekly_earnings_report(stmt, telemetry=[], refuels=[], config=cfg)
    assert report.shift_count == 2
    assert report.active_hours < 7.0
    assert report.shifts[0].gross_earnings_usd == pytest.approx(16.04)
    assert report.shifts[1].gross_earnings_usd == pytest.approx(10.00)


def test_incentives_excluded_from_shift_and_weekly_earnings_per_mile() -> None:
    """Uber Quest/promo incentives must be excluded from shift and weekly $/mi, and uncovered shifts excluded from weekly $/mi."""
    cfg = load_app_config("config.example.yaml")

    def _ny_dt(day: int, hour: int, minute: int = 0) -> datetime:
        return datetime(2026, 12, day, hour, minute, tzinfo=_NY).astimezone(timezone.utc)

    ws = _ny_dt(14, 4, 0)
    txs = [
        # Shift 1 (Dec 16): $90.53 order earnings + $38.00 Quest bonus = $128.53 gross
        EarningsTransaction(processed_at=_ny_dt(16, 18, 0), event_at=_ny_dt(16, 17, 24), event_type="delivery", raw_label="Delivery", earnings_usd=50.53, line_index=0),
        EarningsTransaction(processed_at=_ny_dt(16, 18, 5), event_at=_ny_dt(16, 17, 24), event_type="tip", raw_label="Tip", earnings_usd=40.00, line_index=1),
        EarningsTransaction(processed_at=_ny_dt(16, 18, 5), event_at=_ny_dt(16, 17, 24), event_type="oip_insurance", raw_label="Optional Injury Protection insurance", refund_expense_usd=-1.00, line_index=2),
        EarningsTransaction(processed_at=_ny_dt(16, 18, 5), event_at=_ny_dt(16, 18, 5), event_type="promotion", raw_label="Incentive - Quest", earnings_usd=38.00, line_index=3),
        # Shift 2 (Dec 17): $40.00 order earnings, NO telemetry/mileage -> excluded from weekly $/mi denominator & numerator
        EarningsTransaction(processed_at=_ny_dt(17, 23, 0), event_at=_ny_dt(17, 22, 15), event_type="delivery", raw_label="Delivery", earnings_usd=40.00, line_index=4),
        EarningsTransaction(processed_at=_ny_dt(17, 23, 0), event_at=_ny_dt(17, 22, 15), event_type="oip_insurance", raw_label="Optional Injury Protection insurance", refund_expense_usd=-0.50, line_index=5),
    ]
    stmt = ParsedWeeklyStatement(
        week_start_utc=ws,
        week_start_local="2026-12-14",
        period_start_utc=ws,
        period_end_utc=_ny_dt(18, 4, 0),
        starting_balance_usd=0.0,
        gross_earnings_usd=168.53,
        base_fare_usd=90.53,
        tip_usd=40.00,
        promo_other_earnings_usd=38.00,
        oip_insurance_usd=1.50,
        ending_balance_usd=167.03,
        source_filename="quest.pdf",
        file_sha256="q" * 64,
        transactions=txs,
    )
    # 0.1447 deg lat ~= 10.0 mi during Shift 1
    tel = [
        _gps(_ny_dt(16, 17, 24), 38.2000, -77.50),
        _gps(_ny_dt(16, 17, 42), 38.2724, -77.50),
        _gps(_ny_dt(16, 18, 0), 38.3447, -77.50),
    ]
    rep = compute_weekly_earnings_report(stmt, telemetry=tel, refuels=[], config=cfg)

    assert rep.promo_other_earnings_usd == pytest.approx(38.00)
    assert rep.order_earnings_usd == pytest.approx(130.53)
    sh1, sh2 = rep.shifts
    assert sh1.gross_earnings_usd == pytest.approx(128.53)
    assert sh1.order_earnings_usd == pytest.approx(90.53)
    assert sh1.incentives_usd == pytest.approx(38.00)
    assert sh1.tax_deductible_miles == pytest.approx(10.0, abs=0.1)
    assert sh1.earnings_per_mile_usd == pytest.approx(90.53 / sh1.tax_deductible_miles, abs=0.02)
    assert sh2.mileage_source == "none"
    assert sh2.earnings_per_mile_usd is None
    # Weekly $/mi uses only covered Shift 1 ($90.53 / ~10 mi), NOT ($130.53 / 10) and NOT ($168.53 / 10)
    assert rep.earnings_per_mile_usd == pytest.approx(sh1.earnings_per_mile_usd, abs=0.02)


def test_carscanner_zero_gps_uses_speed_integration_and_companion_fallback() -> None:
    """Zero-(0,0) GPS telemetry integrates speed_mph; missing OBD2 falls back to companion_samples."""
    cfg = load_app_config("config.example.yaml")

    def _ny_dt(day: int, hour: int, minute: int = 0) -> datetime:
        return datetime(2026, 12, day, hour, minute, tzinfo=_NY).astimezone(timezone.utc)

    ws = _ny_dt(7, 4, 0)
    txs = [
        # Shift 1 (Dec 11): companion GPS only
        _tx(18, 0, 18, 30, "delivery", 20.0, day=11, idx=0),
        _tx(18, 0, 18, 30, "oip_insurance", -0.20, day=11, idx=1),
        # Shift 2 (Dec 12): carscanner_csv with (0.0, 0.0) GPS at 60 mph for 30 min = 30.0 mi
        _tx(18, 0, 18, 30, "delivery", 30.0, day=12, idx=2),
        _tx(18, 0, 18, 30, "oip_insurance", -0.30, day=12, idx=3),
    ]
    stmt = ParsedWeeklyStatement(
        week_start_utc=ws,
        week_start_local="2026-12-07",
        period_start_utc=ws,
        period_end_utc=_ny_dt(14, 4, 0),
        starting_balance_usd=0.0,
        gross_earnings_usd=50.0,
        base_fare_usd=50.0,
        tip_usd=0.0,
        oip_insurance_usd=0.50,
        ending_balance_usd=49.50,
        source_filename="mixed.pdf",
        file_sha256="m" * 64,
        transactions=txs,
    )
    tel = [
        TelemetryReading(
            timestamp=_ny_dt(12, 18, 0) + timedelta(seconds=30 * i),
            fuel_pct=70.0,
            lat=0.0,
            lon=0.0,
            speed_mph=60.0,
        )
        for i in range(61)
    ]
    comp = [
        CompanionSample(timestamp=_ny_dt(11, 18, 0), lat=38.2000, lon=-77.50),
        CompanionSample(timestamp=_ny_dt(11, 18, 15), lat=38.2724, lon=-77.50),
        CompanionSample(timestamp=_ny_dt(11, 18, 30), lat=38.3447, lon=-77.50),
    ]
    rep = compute_weekly_earnings_report(
        stmt, telemetry=tel, refuels=[], config=cfg, companion_samples=comp
    )
    assert rep.shifts[0].mileage_source == "companion_gps"
    assert rep.shifts[0].tax_deductible_miles == pytest.approx(10.0, abs=0.1)
    assert rep.shifts[0].earnings_per_mile_usd == pytest.approx(2.00, abs=0.03)
    assert rep.shifts[1].mileage_source == "gps"
    assert rep.shifts[1].tax_deductible_miles == pytest.approx(30.0, abs=0.1)
    assert rep.shifts[1].earnings_per_mile_usd == pytest.approx(1.00, abs=0.01)


def test_compute_order_mileage_map_conserves_shift_miles_and_skips_oip_only() -> None:
    """Overlapping/stacked orders split active GPS miles without double-counting, and $0 OIP-only rows are excluded."""
    cfg = load_app_config("config.example.yaml")

    def _ny_dt(hour: int, minute: int = 0) -> datetime:
        return datetime(2026, 12, 16, hour, minute, tzinfo=_NY).astimezone(timezone.utc)

    ws = datetime(2026, 12, 14, 4, 0, tzinfo=_NY).astimezone(timezone.utc)
    o1 = _ny_dt(18, 0)
    o2 = _ny_dt(18, 10)
    o3_oip = _ny_dt(18, 20)
    stmt = ParsedWeeklyStatement(
        week_start_utc=ws,
        week_start_local="2026-12-14",
        period_start_utc=ws,
        period_end_utc=ws + timedelta(days=7),
        starting_balance_usd=0.0,
        gross_earnings_usd=20.0,
        base_fare_usd=12.0,
        tip_usd=8.0,
        oip_insurance_usd=0.30,
        ending_balance_usd=19.70,
        source_filename="stack.pdf",
        file_sha256="s" * 64,
        transactions=[
            EarningsTransaction(processed_at=_ny_dt(18, 30), event_at=o1, event_type="delivery", raw_label="Delivery", earnings_usd=6.0, line_index=0),
            EarningsTransaction(processed_at=_ny_dt(18, 30), event_at=o1, event_type="tip", raw_label="Tip", earnings_usd=4.0, line_index=1),
            EarningsTransaction(processed_at=_ny_dt(18, 40), event_at=o2, event_type="delivery", raw_label="Delivery", earnings_usd=6.0, line_index=2),
            EarningsTransaction(processed_at=_ny_dt(18, 40), event_at=o2, event_type="tip", raw_label="Tip", earnings_usd=4.0, line_index=3),
            # $0 OIP-only row (second leg of stack)
            EarningsTransaction(processed_at=_ny_dt(18, 35), event_at=o3_oip, event_type="oip_insurance", raw_label="Optional Injury Protection insurance", refund_expense_usd=-0.30, line_index=4),
        ],
    )
    # 0.1447 deg lat total = ~10.0 mi across 18:00 -> 18:40
    tel = [
        _gps(_ny_dt(18, 0), 38.2000, -77.50),
        _gps(_ny_dt(18, 20), 38.2724, -77.50),
        _gps(_ny_dt(18, 40), 38.3447, -77.50),
    ]
    order_map = compute_order_mileage_map(
        statements=[stmt],
        telemetry=tel,
        companion_samples=[],
        refuels=[],
        config=cfg,
        valid_order_events={o1, o2},
    )
    assert o3_oip not in order_map
    assert set(order_map.keys()) == {o1, o2}
    # Total miles across orders equals total in-shift GPS miles (~10.0 mi), not 2x!
    assert sum(order_map.values()) == pytest.approx(10.0, abs=0.1)


def test_compute_weekly_earnings_report_splits_shift_base_fare_and_tips() -> None:
    """Slice 1: ShiftSummary exposes exact base_fare_usd and tip_usd, excluding incentives and OIP."""
    cfg = load_app_config("config.example.yaml")
    txs = [
        # Shift 1 (day 5): base=10.25, tip=7.50, oip=-0.15
        _tx(11, 0, 11, 30, "delivery", 5.25, day=5, idx=0),
        _tx(11, 0, 11, 45, "tip", 4.00, day=5, idx=1),
        _tx(11, 0, 11, 30, "oip_insurance", -0.15, day=5, idx=2),
        _tx(11, 50, 12, 20, "delivery", 5.00, day=5, idx=3),
        _tx(11, 50, 12, 35, "tip", 3.50, day=5, idx=4),
        # Shift 2 (day 6): base=8.00, tip=6.00, oip=-0.10
        _tx(17, 0, 17, 30, "delivery", 8.00, day=6, idx=5),
        _tx(17, 0, 17, 45, "tip", 6.00, day=6, idx=6),
        _tx(17, 0, 17, 30, "oip_insurance", -0.10, day=6, idx=7),
    ]
    # Extra $15.00 promo/incentive in gross_earnings_usd (31.75 order earnings + 15.00 = 46.75)
    stmt = _base_statement(txs, gross=46.75, base=18.25, tip=13.50, oip=0.25)

    report = compute_weekly_earnings_report(stmt, telemetry=[], refuels=[], config=cfg)

    assert len(report.shifts) == 2
    assert report.shifts[0].base_fare_usd == pytest.approx(10.25)
    assert report.shifts[0].tip_usd == pytest.approx(7.50)
    assert report.shifts[0].incentives_usd == pytest.approx(15.00)
    assert report.shifts[1].base_fare_usd == pytest.approx(8.00)
    assert report.shifts[1].tip_usd == pytest.approx(6.00)
    assert report.shifts[1].incentives_usd == pytest.approx(0.00)

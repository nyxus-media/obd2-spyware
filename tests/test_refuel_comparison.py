"""Tests for Manual vs. OBD2 refuel tank-window comparisons and sheet row builders."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.models import RefuelEvent, TelemetryReading
from mazda_fuel_advisor.trip_analytics import (
    compute_open_tank_obd_summary,
    compute_refuel_obd_comparisons,
)


def _make_reading(
    ts: datetime,
    *,
    fuel_pct: float = 80.0,
    lat: float = 39.30,
    lon: float = -89.49,
    speed_mph: float = 40.0,
    fuel_rate_lph: float = 3.785411784,  # 1.0 gal/hr raw
) -> TelemetryReading:
    return TelemetryReading(
        timestamp=ts,
        fuel_pct=fuel_pct,
        lat=lat,
        lon=lon,
        speed_mph=speed_mph,
        fuel_rate_lph=fuel_rate_lph,
        source="vlinker_fd_v2",
    )


def _make_window_telemetry(
    t0: datetime,
    *,
    minutes: int = 60,
    step_sec: int = 30,
    start_fuel_pct: float = 95.0,
    end_fuel_pct: float = 25.0,
    speed_mph: float = 40.0,
    fuel_rate_lph: float = 3.785411784,
) -> list[TelemetryReading]:
    """Generate steady straight-line northward GPS + OBD readings over `minutes`."""
    steps = (minutes * 60) // step_sec
    # 1 deg lat ~ 69.047 miles -> dlat per hour at speed_mph
    total_hours = minutes / 60.0
    total_miles = speed_mph * total_hours
    dlat_total = total_miles / 69.047
    readings: list[TelemetryReading] = []
    for i in range(steps + 1):
        frac = i / steps if steps > 0 else 1.0
        ts = t0 + timedelta(seconds=i * step_sec)
        readings.append(
            _make_reading(
                ts,
                fuel_pct=start_fuel_pct + (end_fuel_pct - start_fuel_pct) * frac,
                lat=39.30 + dlat_total * frac,
                lon=-89.49,
                speed_mph=speed_mph,
                fuel_rate_lph=fuel_rate_lph,
            )
        )
    return readings


def test_compute_refuel_obd_comparisons_full_partial_and_no_obd() -> None:
    cfg = load_app_config("config.example.yaml")
    t0 = datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(days=3)
    t2 = t1 + timedelta(days=3)
    t3 = t2 + timedelta(days=3)

    r0 = RefuelEvent(
        timestamp=t0,
        gallons=9.0,
        price_per_gal=3.00,
        station="Costco Gas",
        odometer=38000.0,
        card_used="costco_visa",
        is_costco=True,
        is_full_tank=True,
    )
    # Window 1 (t0 -> t1): Full OBD2 coverage.
    # 120 min @ 45 mph = 90.0 miles; 1.5 gal/hr raw * 2 hr = 3.0 gal raw; cal_factor=1.05 -> 3.15 gal cal.
    # Fuel % drops 95% -> 70% = 25% of 13.2 gal = 3.30 gal.
    r1 = RefuelEvent(
        timestamp=t1,
        gallons=3.30,
        price_per_gal=3.10,
        station="Costco Gas",
        odometer=38092.0,
        card_used="costco_visa",
        is_costco=True,
        is_full_tank=True,
        total_cost_usd=10.23,
        metadata={"trip_miles": 92.0, "displayed_mpg": 29.0},
    )
    # Window 2 (t1 -> t2): Partial OBD2 coverage (< 80% of 200 manual miles).
    r2 = RefuelEvent(
        timestamp=t2,
        gallons=6.5,
        price_per_gal=3.20,
        station="Shell",
        odometer=38292.0,
        card_used="usaa_amex",
        is_costco=False,
        is_full_tank=True,
        total_cost_usd=20.80,
        metadata={"trip_miles": 200.0, "displayed_mpg": 31.5},
    )
    # Window 3 (t2 -> t3): No OBD2 telemetry at all.
    r3 = RefuelEvent(
        timestamp=t3,
        gallons=8.0,
        price_per_gal=3.25,
        station="Costco Gas",
        odometer=38532.0,
        card_used="costco_visa",
        is_costco=True,
        is_full_tank=True,
        total_cost_usd=26.00,
        metadata={"trip_miles": 240.0, "displayed_mpg": 30.8},
    )

    tel_w1 = _make_window_telemetry(
        t0 + timedelta(minutes=5),
        minutes=120,
        step_sec=30,
        start_fuel_pct=95.0,
        end_fuel_pct=70.0,
        speed_mph=45.0,
        fuel_rate_lph=3.785411784 * 1.5,
    )
    # Add a refuel-jump point right before t1 to verify fuel-% drop ignores end-of-window pump spike.
    tel_w1.append(
        _make_reading(
            t1 - timedelta(seconds=10),
            fuel_pct=98.0,
            lat=tel_w1[-1].lat,
            lon=tel_w1[-1].lon,
            speed_mph=0.0,
            fuel_rate_lph=0.0,
        )
    )
    tel_w2 = _make_window_telemetry(
        t1 + timedelta(minutes=5),
        minutes=60,
        step_sec=30,
        start_fuel_pct=90.0,
        end_fuel_pct=75.0,
        speed_mph=40.0,  # 40 miles vs 200 manual miles -> Partial OBD2
        fuel_rate_lph=3.785411784,
    )

    comparisons = compute_refuel_obd_comparisons(
        refuels=[r0, r1, r2, r3],
        telemetry=[*tel_w1, *tel_w2],
        config=cfg,
        calibration_factor=1.05,
    )
    assert len(comparisons) == 3

    c1, c2, c3 = comparisons
    assert c1.coverage_status == "Full OBD2"
    assert c1.manual_trip_miles == pytest.approx(92.0)
    assert c1.manual_gallons == pytest.approx(3.30)
    assert c1.manual_mpg == pytest.approx(92.0 / 3.30, abs=0.1)
    assert c1.displayed_mpg == pytest.approx(29.0)
    assert c1.manual_cost_usd == pytest.approx(10.23)
    assert c1.obd_miles == pytest.approx(90.0, abs=0.3)
    assert c1.obd_raw_maf_gallons == pytest.approx(3.0, abs=0.05)
    assert c1.obd_cal_maf_gallons == pytest.approx(3.15, abs=0.05)
    assert c1.obd_fuel_level_drop_gallons == pytest.approx(3.30, abs=0.15)
    assert c1.obd_mpg == pytest.approx(90.0 / 3.15, abs=0.4)
    assert c1.obd_est_cost_usd == pytest.approx(3.15 * 3.10, abs=0.2)
    assert c1.implied_calibration_factor == pytest.approx(3.30 / 3.0, abs=0.03)
    assert c1.gallons_delta == pytest.approx(c1.obd_cal_maf_gallons - 3.30, abs=0.02)
    assert c1.gallons_error_pct == pytest.approx(((c1.obd_cal_maf_gallons - 3.30) / 3.30) * 100.0, abs=0.3)

    assert c2.coverage_status == "Partial OBD2"
    assert c2.obd_miles == pytest.approx(40.0, abs=0.2)
    assert c2.obd_cal_maf_gallons == pytest.approx(1.05, abs=0.05)

    assert c3.coverage_status == "No OBD2"
    assert c3.obd_sample_count == 0
    assert c3.obd_miles == 0.0
    assert c3.obd_mpg is None
    assert c3.gallons_delta is None
    assert c3.mpg_delta is None


def test_compute_open_tank_obd_summary_since_latest_refuel() -> None:
    cfg = load_app_config("config.example.yaml")
    t0 = datetime(2026, 12, 12, 18, 0, tzinfo=timezone.utc)
    now = t0 + timedelta(hours=2)
    r0 = RefuelEvent(
        timestamp=t0,
        gallons=8.891,
        price_per_gal=3.359,
        station="Shell",
        odometer=39097.0,
        card_used="usaa_amex",
        is_full_tank=True,
    )
    tel = _make_window_telemetry(
        t0 + timedelta(minutes=10),
        minutes=60,
        step_sec=30,
        start_fuel_pct=96.0,
        end_fuel_pct=84.0,
        speed_mph=35.0,
        fuel_rate_lph=3.785411784,
    )
    summary = compute_open_tank_obd_summary(
        refuels=[r0],
        telemetry=tel,
        config=cfg,
        calibration_factor=1.0,
        now=now,
    )
    assert summary.since_refuel_utc == t0
    assert summary.obd_sample_count == len(tel)
    assert summary.obd_miles == pytest.approx(35.0, abs=0.2)
    assert summary.obd_raw_maf_gallons == pytest.approx(1.0, abs=0.03)
    assert summary.obd_cal_maf_gallons == pytest.approx(1.0, abs=0.03)
    assert summary.obd_mpg == pytest.approx(35.0, abs=0.4)


def test_build_form_response_row_matches_google_form_schema() -> None:
    from mazda_fuel_advisor.sheets_sync import build_form_response_row

    # 2026-12-13T02:02:38Z -> 2026-12-12 21:02:38 EST (America/New_York)
    ev = RefuelEvent(
        timestamp=datetime(2026, 12, 13, 2, 2, 38, tzinfo=timezone.utc),
        gallons=8.891,
        price_per_gal=3.359,
        station="Costco Gas",
        odometer=39097.0,  # Cumulative odometer must NOT leak into Col C!
        card_used="costco_visa",
        is_costco=True,
        is_full_tank=True,
        metadata={"trip_miles": 253.0, "displayed_mpg": 31.5},
    )
    row = build_form_response_row(ev, tz_name="America/New_York")
    assert row == ["12/12/2026 21:02:38", "Citi Costco", 253.0, 31.5, 3.359, 8.891]

    # Missing optional trip_miles & displayed_mpg -> empty strings, AmEx label preserved
    ev_minimal = RefuelEvent(
        timestamp=datetime(2026, 12, 14, 14, 5, 9, tzinfo=timezone.utc),
        gallons=7.5,
        price_per_gal=3.199,
        station="Shell",
        odometer=39350.0,
        card_used="usaa_amex",
        is_costco=False,
        metadata={"card_label": "AmEx"},
    )
    row_min = build_form_response_row(ev_minimal, tz_name="America/New_York")
    assert row_min == ["12/14/2026 9:05:09", "AmEx", "", "", 3.199, 7.5]


def test_build_obd_dashboard_rows_includes_manual_vs_obd_comparison_section() -> None:
    from mazda_fuel_advisor.sheets_sync import build_obd_dashboard_rows

    comparisons = [
        {
            "refuel_timestamp": "2026-12-12T22:02:38+00:00",
            "station": "Costco Gas",
            "is_full_tank": True,
            "manual_trip_miles": 253.0,
            "manual_gallons": 8.891,
            "manual_mpg": 28.5,
            "displayed_mpg": 31.5,
            "manual_cost_usd": 29.86,
            "obd_miles": 251.4,
            "obd_raw_maf_gallons": 8.65,
            "obd_cal_maf_gallons": 8.75,
            "obd_fuel_level_drop_gallons": 8.81,
            "obd_mpg": 28.7,
            "obd_est_cost_usd": 29.39,
            "miles_delta": -1.6,
            "gallons_delta": -0.141,
            "gallons_error_pct": -1.59,
            "mpg_delta": 0.2,
            "cost_delta_usd": -0.47,
            "implied_calibration_factor": 1.0279,
            "coverage_status": "Full OBD2",
        },
        {
            "refuel_timestamp": "2026-12-10T20:33:00+00:00",
            "station": "Costco Gas",
            "is_full_tank": True,
            "manual_trip_miles": 223.9,
            "manual_gallons": 6.900,
            "manual_mpg": 32.4,
            "displayed_mpg": 33.7,
            "manual_cost_usd": 20.69,
            "obd_miles": 0.0,
            "obd_raw_maf_gallons": 0.0,
            "obd_cal_maf_gallons": 0.0,
            "obd_fuel_level_drop_gallons": None,
            "obd_mpg": None,
            "obd_est_cost_usd": None,
            "miles_delta": None,
            "gallons_delta": None,
            "gallons_error_pct": None,
            "mpg_delta": None,
            "cost_delta_usd": None,
            "implied_calibration_factor": None,
            "coverage_status": "No OBD2",
        },
    ]

    dash = build_obd_dashboard_rows(
        overview={"rolling_tank_mpg": 31.1, "calibration": {"calibration_factor": 1.01, "is_calibrated": False}},
        efficiency={"totals": {"trips": 1, "miles": 50.0, "gallons": 1.5, "mpg": 33.3}, "by_speed_band": {}, "by_category": {}},
        health={"active_anomalies": [], "ltft_series": [], "voltage_series": [], "warmup_series": []},
        tz_name="America/New_York",
        refuel_comparisons=comparisons,
    )
    assert dash[0][0].startswith("obd2 spyware")
    header_idx = next(
        i for i, r in enumerate(dash) if r and r[0] == "Manual vs. OBD2 Refuel Comparison"
    )
    assert "Manual Miles" in dash[header_idx]
    assert "OBD2 Miles" in dash[header_idx]
    assert "Gal Err (%)" in dash[header_idx]
    assert "Coverage" in dash[header_idx]
    assert dash[header_idx + 1][0] == "2026-12-12"
    assert dash[header_idx + 1][-1] == "Full OBD2"
    assert dash[header_idx + 2][0] == "2026-12-10"
    assert dash[header_idx + 2][-1] == "No OBD2"
    assert any(r and r[0] == "Overall OBD2 vs. Manual Avg" for r in dash[header_idx + 3 :])


def test_open_tank_prefers_ecu_odometer_across_capture_gaps() -> None:
    cfg = load_app_config("config.example.yaml")
    t0 = datetime(2026, 12, 24, 2, 30, 31, tzinfo=timezone.utc)
    r0 = RefuelEvent(
        timestamp=t0,
        gallons=6.686,
        price_per_gal=3.169,
        station="Costco Gas",
        odometer=40090.0,
        card_used="costco_visa",
        is_costco=True,
        is_full_tank=True,
    )
    # 10 miles of GPS before a 17-minute capture gap, then 10 miles after;
    # ECU odometer_km advances from 64518.7 km to 64778.6 km (161.49 mi total).
    leg1 = _make_window_telemetry(
        t0 + timedelta(minutes=5),
        minutes=20,
        step_sec=30,
        start_fuel_pct=99.0,
        end_fuel_pct=92.0,
        speed_mph=30.0,
    )
    leg1 = [
        p.model_copy(update={"odometer_km": 64518.7 + (i / max(1, len(leg1) - 1)) * 16.0})
        for i, p in enumerate(leg1)
    ]
    leg2_start = leg1[-1].timestamp + timedelta(minutes=17)
    leg2 = _make_window_telemetry(
        leg2_start,
        minutes=20,
        step_sec=30,
        start_fuel_pct=70.0,
        end_fuel_pct=62.0,
        speed_mph=30.0,
    )
    leg2 = [
        p.model_copy(update={"odometer_km": 64762.6 + (i / max(1, len(leg2) - 1)) * 16.0})
        for i, p in enumerate(leg2)
    ]

    summary = compute_open_tank_obd_summary(
        refuels=[r0],
        telemetry=[*leg1, *leg2],
        config=cfg,
        calibration_factor=1.0,
        now=leg2[-1].timestamp + timedelta(minutes=1),
    )
    assert summary.distance_source == "obd_odometer"
    assert summary.obd_miles == pytest.approx(161.49, abs=0.1)
    assert summary.anchor_odometer_miles == pytest.approx(64518.7 * 0.621371, abs=0.1)
    assert summary.latest_odometer_miles == pytest.approx(64778.6 * 0.621371, abs=0.1)


def test_open_tank_anchors_to_pre_refuel_ecu_odometer_when_capture_starts_late() -> None:
    cfg = load_app_config("config.example.yaml")
    t0 = datetime(2026, 12, 18, 23, 38, 39, tzinfo=timezone.utc)
    r0 = RefuelEvent(
        timestamp=t0,
        gallons=7.687,
        price_per_gal=3.229,
        station="Costco Gas",
        odometer=39608.0,
        card_used="costco_visa",
        is_costco=True,
        is_full_tank=True,
    )
    # Sample at pump just before r0 has 63743.1 km, then capture is off for 105 miles
    # and resumes next day at 63912.6 km -> 64163.1 km (total 260.98 mi from pump).
    pre_pump = [
        _make_reading(t0 - timedelta(minutes=2), fuel_pct=42.0, speed_mph=0.0).model_copy(
            update={"odometer_km": 63743.1}
        ),
    ]
    late_start = t0 + timedelta(hours=23)
    late_leg = _make_window_telemetry(
        late_start,
        minutes=30,
        step_sec=30,
        start_fuel_pct=70.0,
        end_fuel_pct=26.0,
        speed_mph=40.0,
    )
    late_leg = [
        p.model_copy(update={"odometer_km": 63912.6 + (i / max(1, len(late_leg) - 1)) * (64163.1 - 63912.6)})
        for i, p in enumerate(late_leg)
    ]

    summary = compute_open_tank_obd_summary(
        refuels=[r0],
        telemetry=[*pre_pump, *late_leg],
        config=cfg,
        calibration_factor=1.0,
        now=late_leg[-1].timestamp + timedelta(minutes=1),
    )
    assert summary.distance_source == "obd_odometer"
    assert summary.obd_miles == pytest.approx(260.98, abs=0.1)
    assert summary.anchor_odometer_miles == pytest.approx(63743.1 * 0.621371, abs=0.1)


def test_open_tank_auto_anchors_on_unlogged_refuel_jump_with_glitch_and_grace_filters() -> None:
    cfg = load_app_config("config.example.yaml")
    t0 = datetime(2026, 12, 18, 23, 38, 39, tzinfo=timezone.utc)
    r0 = RefuelEvent(
        timestamp=t0,
        gallons=7.687,
        price_per_gal=3.229,
        station="Costco Gas",
        odometer=39608.0,
        card_used="costco_visa",
        is_costco=True,
        is_full_tank=True,
    )

    # 1. Post-log grace period (<= 15 min after t0): 44% -> 100% sender catch-up must be ignored.
    early_grace = [
        _make_reading(t0 + timedelta(minutes=1), fuel_pct=44.0, speed_mph=0.0).model_copy(
            update={"odometer_km": 63743.1}
        ),
        _make_reading(t0 + timedelta(minutes=2), fuel_pct=100.0, speed_mph=10.0).model_copy(
            update={"odometer_km": 63743.2}
        ),
        _make_reading(t0 + timedelta(minutes=3), fuel_pct=100.0, speed_mph=30.0).model_copy(
            update={"odometer_km": 63744.0}
        ),
    ]

    # 2. Tank 1 driving + 0.0% key-on glitch (must be ignored, not treated as a fill-up).
    tank1 = [
        _make_reading(t0 + timedelta(hours=23, minutes=0), fuel_pct=28.0, speed_mph=35.0).model_copy(
            update={"odometer_km": 64160.0}
        ),
        _make_reading(t0 + timedelta(hours=23, minutes=1), fuel_pct=0.0, speed_mph=0.0).model_copy(
            update={"odometer_km": 64160.5}
        ),
        _make_reading(t0 + timedelta(hours=23, minutes=2), fuel_pct=26.0, speed_mph=30.0).model_copy(
            update={"odometer_km": 64161.0}
        ),
        _make_reading(t0 + timedelta(hours=23, minutes=3), fuel_pct=26.0, speed_mph=0.0).model_copy(
            update={"odometer_km": 64163.1}
        ),
    ]

    # 3. Genuine unlogged fill-up (> 15 min after t0): 26% -> 100% sustained >= 2 readings at 64163.1 km.
    jump_ts = t0 + timedelta(hours=24)
    tank2 = _make_window_telemetry(
        jump_ts,
        minutes=40,
        step_sec=60,
        start_fuel_pct=100.0,
        end_fuel_pct=44.0,
        speed_mph=35.0,
    )
    tank2 = [
        p.model_copy(
            update={"odometer_km": 64163.1 + (i / max(1, len(tank2) - 1)) * (64518.7 - 64163.1)}
        )
        for i, p in enumerate(tank2)
    ]

    summary = compute_open_tank_obd_summary(
        refuels=[r0],
        telemetry=[*early_grace, *tank1, *tank2],
        config=cfg,
        calibration_factor=1.0,
        now=tank2[-1].timestamp + timedelta(minutes=1),
    )
    assert summary.unlogged_refuel_detected is True
    assert summary.unlogged_refuel_utc == jump_ts
    assert summary.warning is not None and "Unlogged fill-up" in summary.warning
    assert summary.obd_miles == pytest.approx(220.96, abs=0.1)


def test_open_tank_ignores_early_grace_jump_and_zero_glitch_without_real_jump() -> None:
    cfg = load_app_config("config.example.yaml")
    t0 = datetime(2026, 12, 24, 2, 30, 31, tzinfo=timezone.utc)
    r0 = RefuelEvent(
        timestamp=t0,
        gallons=6.686,
        price_per_gal=3.169,
        station="Costco Gas",
        odometer=40090.0,
        card_used="costco_visa",
        is_costco=True,
        is_full_tank=True,
    )
    pts = [
        # Sender catch-up within 15 min of r0: 44% -> 100%
        _make_reading(t0 + timedelta(minutes=1), fuel_pct=44.0, speed_mph=0.0).model_copy(
            update={"odometer_km": 64518.7}
        ),
        _make_reading(t0 + timedelta(minutes=2), fuel_pct=100.0, speed_mph=10.0).model_copy(
            update={"odometer_km": 64519.0}
        ),
        # Key-on 0.0% glitch hours later -> 62%
        _make_reading(t0 + timedelta(hours=5), fuel_pct=0.0, speed_mph=0.0).model_copy(
            update={"odometer_km": 64600.0}
        ),
        _make_reading(t0 + timedelta(hours=5, minutes=1), fuel_pct=62.0, speed_mph=30.0).model_copy(
            update={"odometer_km": 64610.0}
        ),
        _make_reading(t0 + timedelta(hours=5, minutes=2), fuel_pct=61.0, speed_mph=30.0).model_copy(
            update={"odometer_km": 64620.0}
        ),
    ]

    summary = compute_open_tank_obd_summary(
        refuels=[r0],
        telemetry=pts,
        config=cfg,
        calibration_factor=1.0,
        now=pts[-1].timestamp + timedelta(minutes=1),
    )
    assert summary.unlogged_refuel_detected is False
    assert summary.unlogged_refuel_utc is None
    assert summary.warning is None
    assert summary.obd_miles == pytest.approx((64620.0 - 64518.7) * 0.621371, abs=0.1)


def test_partial_capture_window_skipped_in_calibration_and_marked_partial_in_comparison() -> None:
    from mazda_fuel_advisor.trip_analytics import compute_calibration_factor

    cfg = load_app_config("config.example.yaml")
    t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(days=2)
    t2 = t1 + timedelta(days=2)
    t3 = t2 + timedelta(days=2)

    r0 = RefuelEvent(timestamp=t0, gallons=8.0, price_per_gal=3.0, station="Costco Gas", odometer=39000.0, is_full_tank=True)
    r1 = RefuelEvent(timestamp=t1, gallons=8.0, price_per_gal=3.0, station="Costco Gas", odometer=39240.0, is_full_tank=True)
    r2 = RefuelEvent(timestamp=t2, gallons=8.0, price_per_gal=3.0, station="Costco Gas", odometer=39480.0, is_full_tank=True)
    # Window 3 (t2 -> t3): 240 manual miles, ECU odometer spans 240 mi, but only 100 mi (~42%) captured continuously!
    r3 = RefuelEvent(timestamp=t3, gallons=8.0, price_per_gal=3.0, station="Costco Gas", odometer=39720.0, is_full_tank=True, metadata={"trip_miles": 240.0})

    # Full windows 1 & 2: 240 mi, 8.0 gal raw MAF -> true cal = 1.00
    w1 = _make_window_telemetry(t0 + timedelta(minutes=5), minutes=360, step_sec=60, speed_mph=40.0, fuel_rate_lph=3.785411784 * (8.0 / 6.0))
    w2 = _make_window_telemetry(t1 + timedelta(minutes=5), minutes=360, step_sec=60, speed_mph=40.0, fuel_rate_lph=3.785411784 * (8.0 / 6.0))

    # Partial window 3: 150 min @ 40 mph = 100 captured mi (only 3.33 gal raw MAF), but ECU 0xA6 spans full 240 mi (386.24 km)!
    w3 = _make_window_telemetry(t2 + timedelta(minutes=5), minutes=150, step_sec=60, speed_mph=40.0, fuel_rate_lph=3.785411784 * (8.0 / 6.0))
    w3 = [
        p.model_copy(update={"odometer_km": 63536.9 + (i / max(1, len(w3) - 1)) * (240.0 / 0.621371)})
        for i, p in enumerate(w3)
    ]

    cal = compute_calibration_factor([r0, r1, r2, r3], [*w1, *w2, *w3], cfg)
    assert cal.full_tank_windows_used == 2
    assert cal.calibration_factor == pytest.approx(1.0, abs=0.02)

    comps = compute_refuel_obd_comparisons([r0, r1, r2, r3], [*w1, *w2, *w3], cfg, calibration_factor=cal.calibration_factor)
    assert comps[-1].obd_miles == pytest.approx(240.0, abs=0.2)
    assert comps[-1].distance_source == "obd_odometer"
    assert comps[-1].coverage_status == "Partial OBD2"





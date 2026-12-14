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


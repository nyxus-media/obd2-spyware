"""Tests for pump-calibrated MAF physics, trip/cycle segmentation, and health anomalies."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.models import (
    CompanionSample,
    IgnitionCycleSummary,
    RefuelEvent,
    TelemetryReading,
    TimelineVisit,
    TripCategory,
    TripSummary,
)
from mazda_fuel_advisor.trip_analytics import (
    compute_calibration_factor,
    evaluate_vehicle_health,
    instantaneous_fuel_lph,
    segment_trips_and_cycles,
)


def _reading(
    ts: datetime,
    lat: float = 39.2950,
    lon: float = -89.4950,
    speed_mph: float = 30.0,
    maf_gps: float | None = 5.0,
    coolant_temp_c: float | None = 88.0,
    run_time_sec: int | None = 120,
    rpm: float | None = 1800.0,
    ltft_pct: float | None = 1.5,
    engine_load_pct: float | None = 35.0,
    control_module_v: float | None = 14.2,
    ambient_temp_c: float | None = None,
) -> TelemetryReading:
    return TelemetryReading(
        timestamp=ts,
        fuel_pct=60.0,
        lat=lat,
        lon=lon,
        speed_mph=speed_mph,
        maf_gps=maf_gps,
        commanded_lambda=1.0,
        rpm=rpm,
        engine_load_pct=engine_load_pct,
        coolant_temp_c=coolant_temp_c,
        ambient_temp_c=ambient_temp_c,
        ltft_pct=ltft_pct,
        run_time_sec=run_time_sec,
        control_module_v=control_module_v,
    )


def test_calibration_factor_full_tank_windows_and_partial_carry_forward() -> None:
    """Slice 2.1: Needs >=2 full-tank windows and carries partial refuels into next full tank."""
    cfg = load_app_config("config.example.yaml")
    t0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)

    # Pick a MAF that produces ~1.0 gal/hr raw at E10 (AFR=14.13, rho=735 g/L, 3.78541 L/gal)
    # 1.0 gal/hr = 3.78541 L/hr -> MAF = (3.78541 * 14.13 * 735) / 3600 = 10.9209 g/s
    raw_1gph_maf = (3.785411784 * 14.13 * 735.0) / 3600.0
    assert instantaneous_fuel_lph(_reading(t0, maf_gps=raw_1gph_maf)) == pytest.approx(
        3.78541, abs=0.01
    )

    refuels = [
        RefuelEvent(timestamp=t0, gallons=10.0, price_per_gal=3.0, station="Costco", is_full_tank=True),
        RefuelEvent(
            timestamp=t0 + timedelta(hours=4),
            gallons=4.4,
            price_per_gal=3.0,
            station="Costco",
            is_full_tank=True,
        ),
        # Partial refuel mid-window 2 + closing full-tank refuel -> total 6.6 gal over 6 hrs raw
        RefuelEvent(
            timestamp=t0 + timedelta(hours=7),
            gallons=2.2,
            price_per_gal=3.0,
            station="Sheetz",
            is_full_tank=False,
        ),
        RefuelEvent(
            timestamp=t0 + timedelta(hours=10),
            gallons=4.4,
            price_per_gal=3.0,
            station="Costco",
            is_full_tank=True,
        ),
    ]

    # Telemetry at 30 s intervals across [0h, 10h] burning 1.0 gal/hr raw (10.0 gal total raw vs 11.0 pump)
    telemetry = [
        _reading(t0 + timedelta(seconds=30 * i), maf_gps=raw_1gph_maf, run_time_sec=30 * i)
        for i in range(1201)
    ]

    # Only 1 full-tank window available -> uncalibrated (1.0)
    res_one = compute_calibration_factor(refuels[:2], telemetry, cfg)
    assert res_one.is_calibrated is False
    assert res_one.full_tank_windows_used == 1
    assert res_one.calibration_factor == 1.0

    # 2 full-tank windows (carrying partial refuel into window 2) -> ~1.10
    res_two = compute_calibration_factor(refuels, telemetry, cfg)
    assert res_two.is_calibrated is True
    assert res_two.full_tank_windows_used == 2
    assert res_two.total_pump_gallons == pytest.approx(11.0)
    assert res_two.total_raw_maf_gallons == pytest.approx(10.0, abs=0.05)
    assert res_two.calibration_factor == pytest.approx(1.10, abs=0.02)


def test_personal_trip_3min_stitch_vs_shift_mode_and_retroactive_reconciliation() -> None:
    """Slice 2.2: <=3 min pause stitches Personal Trip; Shift Mode keeps waits unified; PDF reconciles."""
    cfg = load_app_config("config.example.yaml")
    base = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)

    # Personal Trip 1: Cycle A (0..120s), 2-min pause, Cycle B (240..360s) -> stitched!
    # Personal Trip 2: 6-min pause -> Cycle C (720..840s) -> separate Personal Trip!
    tel: list[TelemetryReading] = []
    # Cycle A (cold start ECT=40C, idle 60s then moving 60s)
    for s in range(0, 125, 15):
        spd = 0.0 if s < 60 else 32.0
        lat = 39.2905 if s < 60 else 39.2905 + (s - 60) * 0.0001
        tel.append(_reading(base + timedelta(seconds=s), lat=lat, speed_mph=spd, coolant_temp_c=40.0, run_time_sec=s))
    # Cycle B after 2-min pause (run_time_sec resets to 0)
    for s in range(0, 125, 15):
        tel.append(
            _reading(
                base + timedelta(seconds=240 + s),
                lat=39.2970 + s * 0.0001,
                speed_mph=35.0,
                coolant_temp_c=75.0,
                run_time_sec=s,
            )
        )
    # Cycle C after 6-min pause (720s = 12m00s, gap from 360s is 6 min > 3 min)
    for s in range(0, 125, 15):
        tel.append(
            _reading(
                base + timedelta(seconds=720 + s),
                lat=39.3100 + s * 0.0001,
                speed_mph=50.0,
                coolant_temp_c=88.0,
                run_time_sec=s,
            )
        )

    # Shift Mode session later at base + 2 hours with a 7-minute restaurant pause
    s_base = base + timedelta(hours=2)
    for s in range(0, 125, 15):
        tel.append(
            _reading(
                s_base + timedelta(seconds=s),
                lat=39.3000 + s * 0.0001,
                speed_mph=30.0,
                coolant_temp_c=88.0,
                run_time_sec=s,
            )
        )
    for s in range(0, 125, 15):
        tel.append(
            _reading(
                s_base + timedelta(seconds=540 + s),  # 7 min gap after 120s
                lat=39.3120 + s * 0.0001,
                speed_mph=30.0,
                coolant_temp_c=88.0,
                run_time_sec=s,
            )
        )

    samples = [
        CompanionSample(
            timestamp=s_base + timedelta(seconds=60),
            trip_category=TripCategory.UBER_EATS_SHIFT,
            shift_mode_active=True,
            activity_type="IN_VEHICLE",
            accel_harsh_brake_count=2,
            accel_harsh_accel_count=1,
        ),
        CompanionSample(
            timestamp=s_base + timedelta(seconds=300),
            trip_category=TripCategory.UBER_EATS_SHIFT,
            shift_mode_active=True,
            activity_type="WALKING",
        ),
        CompanionSample(
            timestamp=s_base + timedelta(seconds=600),
            trip_category=TripCategory.UBER_EATS_SHIFT,
            shift_mode_active=True,
            activity_type="IN_VEHICLE",
        ),
    ]

    visits = [
        TimelineVisit(
            start_utc=base + timedelta(seconds=350),
            end_utc=base + timedelta(seconds=730),
            place_name="Wegmans",
            lat=39.3095,
            lon=-89.4950,
        )
    ]

    # Retroactively reconcile Cycle C (Personal Trip 2) into an Uber Eats shift window
    retro_shifts = [(base + timedelta(seconds=700), base + timedelta(seconds=900))]

    trips = segment_trips_and_cycles(
        telemetry=tel,
        companion_samples=samples,
        shifts=retro_shifts,
        timeline_visits=visits,
        home_geofence=(39.2905, -89.4950, 0.15),
        config=cfg,
    )

    assert len(trips) == 3

    # Trip 1: Cycles A + B stitched (2-min pause <= 3 min)
    t1 = trips[0]
    assert t1.trip_category == TripCategory.PERSONAL_ERRAND
    assert t1.restart_count == 1
    assert t1.cold_start_count == 1
    assert t1.idle_gallons > 0.0
    assert t1.cold_start_gallons > 0.0
    assert t1.moving_gallons > 0.0
    assert t1.place_label == "Wegmans" or t1.place_label == "Home"

    # Trip 2: Cycle C retroactively reconciled to Uber Eats Shift
    t2 = trips[1]
    assert t2.reconciled_shift is True
    assert t2.trip_category == TripCategory.UBER_EATS_SHIFT
    assert any(sb.band == "highway_45_60" and sb.miles > 0 for sb in t2.speed_bands)

    # Trip 3: Shift Mode kept 7-min pause unified in ONE TripSummary
    t3 = trips[2]
    assert t3.shift_mode_active is True
    assert t3.trip_category == TripCategory.UBER_EATS_SHIFT
    assert t3.restart_count == 1
    assert t3.harsh_brake_count == 2
    assert t3.walk_seconds > 0.0


def test_vehicle_health_anomalies_persistence_and_daily_cooldown() -> None:
    """Slice 2.3: Persistent health alerts require multi-sample/cycle/trip confirmation and respect 24h cooldown."""
    now = datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc)

    # Sustained coolant overheat >= 105 C for 20s
    overheat_tel = [
        _reading(now - timedelta(seconds=20), coolant_temp_c=106.0),
        _reading(now - timedelta(seconds=5), coolant_temp_c=107.0),
        _reading(now, coolant_temp_c=106.5),
    ]

    # 2 consecutive cycles with bad charging (<11.8 V resting or sustained bad charging)
    bad_cycles = [
        IgnitionCycleSummary(
            start_utc=now - timedelta(hours=3),
            end_utc=now - timedelta(hours=2, minutes=30),
            duration_seconds=1800.0,
            is_cold_start=True,
            start_coolant_c=15.0,
            end_coolant_c=75.0,
            resting_voltage_v=11.6,
            sustained_bad_charging=True,
        ),
        IgnitionCycleSummary(
            start_utc=now - timedelta(hours=2),
            end_utc=now - timedelta(hours=1, minutes=30),
            duration_seconds=1800.0,
            is_cold_start=True,
            start_coolant_c=15.0,
            end_coolant_c=76.0,
            resting_voltage_v=11.5,
            sustained_bad_charging=True,
        ),
        IgnitionCycleSummary(
            start_utc=now - timedelta(hours=1),
            end_utc=now - timedelta(minutes=30),
            duration_seconds=1800.0,
            is_cold_start=True,
            start_coolant_c=15.0,
            end_coolant_c=77.0,
            resting_voltage_v=12.4,
            sustained_bad_charging=False,
        ),
    ]

    # 3 consecutive trips with |LTFT| > 10%
    bad_trips = [
        TripSummary(
            start_utc=now - timedelta(hours=3),
            end_utc=now - timedelta(hours=2, minutes=30),
            trip_category=TripCategory.PERSONAL_ERRAND,
            median_warm_ltft_pct=11.5,
        ),
        TripSummary(
            start_utc=now - timedelta(hours=2),
            end_utc=now - timedelta(hours=1, minutes=30),
            trip_category=TripCategory.PERSONAL_ERRAND,
            median_warm_ltft_pct=12.1,
        ),
        TripSummary(
            start_utc=now - timedelta(hours=1),
            end_utc=now - timedelta(minutes=30),
            trip_category=TripCategory.PERSONAL_ERRAND,
            median_warm_ltft_pct=11.8,
        ),
    ]

    anomalies = evaluate_vehicle_health(
        recent_telemetry=overheat_tel,
        recent_cycles=bad_cycles,
        recent_trips=bad_trips,
        alert_history={},
        now=now,
    )
    keys = {a.anomaly_key for a in anomalies}
    assert keys == {"coolant_overheat", "charging_voltage", "ltft_drift", "slow_warmup"}

    # Daily cooldown suppresses anomalies alerted within the past 24 hours
    suppressed = evaluate_vehicle_health(
        recent_telemetry=overheat_tel,
        recent_cycles=bad_cycles,
        recent_trips=bad_trips,
        alert_history={k: now - timedelta(hours=6) for k in keys},
        now=now,
    )
    assert suppressed == []


def test_timeline_semantic_type_fallback_and_place_aliases() -> None:
    """Resolves TimelineVisit labels via place_aliases -> place_name -> semantic_type HOME/WORK."""
    cfg = load_app_config("config.example.yaml")
    base = datetime(2026, 12, 9, 14, 0, tzinfo=timezone.utc)

    tel = [
        _reading(base + timedelta(seconds=0), lat=39.30, run_time_sec=0),
        _reading(base + timedelta(seconds=30), lat=39.31, run_time_sec=30),
        _reading(base + timedelta(minutes=10), lat=39.32, run_time_sec=0),
        _reading(base + timedelta(minutes=10, seconds=30), lat=38.33, run_time_sec=30),
        _reading(base + timedelta(minutes=20), lat=39.34, run_time_sec=0),
        _reading(base + timedelta(minutes=20, seconds=30), lat=38.35, run_time_sec=30),
    ]
    visits = [
        TimelineVisit(
            start_utc=base + timedelta(seconds=20),
            end_utc=base + timedelta(minutes=5),
            place_id="ChIJHome",
            semantic_type="INFERRED_HOME",
            place_name=None,
        ),
        TimelineVisit(
            start_utc=base + timedelta(minutes=10, seconds=20),
            end_utc=base + timedelta(minutes=15),
            place_id="ChIJWork",
            semantic_type="WORK",
            place_name=None,
        ),
        TimelineVisit(
            start_utc=base + timedelta(minutes=20, seconds=20),
            end_utc=base + timedelta(minutes=25),
            place_id="ChIJCostco",
            semantic_type="UNKNOWN",
            place_name=None,
        ),
    ]

    trips = segment_trips_and_cycles(
        telemetry=tel,
        timeline_visits=visits,
        place_aliases={"ChIJCostco": "Costco Gas"},
        config=cfg,
    )
    assert [t.place_label for t in trips] == ["Home", "Work", "Costco Gas"]


def test_shift_mode_splits_across_overnight_gap_above_shift_gap() -> None:
    """Two shift_mode_active=True drives > shift_gap_minutes apart split into 2 trips."""
    cfg = load_app_config("config.example.yaml")
    t0 = datetime(2026, 12, 12, 23, 0, tzinfo=timezone.utc)
    # Shift 1: t0 .. t0 + 120s, then 7-min pause, then t0 + 540s .. t0 + 660s (1 trip)
    # Shift 2: 2.5 hours later (gap > 90 min shift_gap_minutes) -> separate trip!
    t1 = t0 + timedelta(hours=2, minutes=30)
    tel = [
        _reading(t0 + timedelta(seconds=s), lat=39.30 + s * 0.0001, run_time_sec=s)
        for s in (0, 30, 60, 90, 120)
    ] + [
        _reading(t0 + timedelta(seconds=540 + s), lat=39.32 + s * 0.0001, run_time_sec=s)
        for s in (0, 30, 60, 90, 120)
    ] + [
        _reading(t1 + timedelta(seconds=s), lat=39.34 + s * 0.0001, run_time_sec=s)
        for s in (0, 30, 60, 90, 120)
    ]
    samples = [
        CompanionSample(
            timestamp=t0 + timedelta(seconds=60),
            trip_category=TripCategory.UBER_EATS_SHIFT,
            shift_mode_active=True,
        ),
        CompanionSample(
            timestamp=t0 + timedelta(seconds=600),
            trip_category=TripCategory.UBER_EATS_SHIFT,
            shift_mode_active=True,
        ),
        CompanionSample(
            timestamp=t1 + timedelta(seconds=60),
            trip_category=TripCategory.UBER_EATS_SHIFT,
            shift_mode_active=True,
        ),
    ]
    trips = segment_trips_and_cycles(telemetry=tel, companion_samples=samples, config=cfg)
    assert len(trips) == 2
    assert all(t.place_label == "Delivery Shift" for t in trips)


def test_non_shift_trip_guesses_destination_from_pinned_station_resolver_or_coords() -> None:
    """Non-shift trips fall back through pinned stations -> gps_destination_resolver -> Near lat, lon."""
    cfg = load_app_config("config.example.yaml")
    pinned = cfg.pinned_stations[0]
    t0 = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)

    # Trip 1: ends right at pinned station
    tel1 = [
        _reading(t0 + timedelta(seconds=s), lat=pinned.lat + 0.0002 * (2 - i), lon=pinned.lon, run_time_sec=s)
        for i, s in enumerate((0, 30, 60))
    ]
    # Trip 2 (10 min later): ends at Salem Church (resolved via gps_destination_resolver)
    t1 = t0 + timedelta(minutes=10)
    tel2 = [
        _reading(t1 + timedelta(seconds=s), lat=38.2924, lon=-77.5161, run_time_sec=s)
        for s in (0, 30, 60)
    ]
    # Trip 3 (20 min later): ends at uncached coordinates -> "Near 38.471, -78.009"
    t2 = t0 + timedelta(minutes=20)
    tel3 = [
        _reading(t2 + timedelta(seconds=s), lat=38.4713, lon=-78.0086, run_time_sec=s)
        for s in (0, 30, 60)
    ]

    def _resolver(lat: float, lon: float) -> str | None:
        if abs(lat - 38.2924) < 0.005 and abs(lon - (-77.5161)) < 0.005:
            return "Salem Church"
        return None

    trips = segment_trips_and_cycles(
        telemetry=[*tel1, *tel2, *tel3],
        config=cfg,
        gps_destination_resolver=_resolver,
    )
    assert [t.place_label for t in trips] == [pinned.name, "Salem Church", "Near 38.471, -78.009"]


def test_frozen_post_shutdown_rpm_and_gap_bridging_do_not_trigger_bad_charging() -> None:
    """Frozen Mazda3 post-shutdown RPM (maf=None) and rpm=None gaps must not flag charging."""
    cfg = load_app_config("config.example.yaml")
    base = datetime(2026, 12, 13, 9, 45, tzinfo=timezone.utc)
    tel: list[TelemetryReading] = []

    for offset_min in (0, 20):
        t_cyc = base + timedelta(minutes=offset_min)
        # Live running points
        for s, rpm, maf, v in [
            (0, 1400.0, 6.0, 13.80),
            (15, 1600.0, 7.5, 13.85),
            (30, 750.5, 2.8, 13.75),
        ]:
            tel.append(
                _reading(
                    t_cyc + timedelta(seconds=s),
                    speed_mph=0.0 if s == 30 else 25.0,
                    maf_gps=maf,
                    rpm=rpm,
                    run_time_sec=2600 + s,
                    control_module_v=v,
                )
            )
        # 100 s of post-shutdown parked rows: frozen RPM=750.5, maf=None, resting ~12.667 V
        for s in range(40, 145, 10):
            tel.append(
                _reading(
                    t_cyc + timedelta(seconds=s),
                    speed_mph=0.0,
                    maf_gps=None,
                    rpm=750.5,
                    run_time_sec=2650 + (s // 30) * 20,
                    control_module_v=12.667,
                )
            )
        # 35 s of PCM-asleep rows (rpm=None, maf=None, v=12.6)
        for s in range(155, 190, 10):
            tel.append(
                _reading(
                    t_cyc + timedelta(seconds=s),
                    speed_mph=0.0,
                    maf_gps=None,
                    rpm=None,
                    run_time_sec=2815,
                    control_module_v=12.6,
                )
            )
        # Brief cranking/restart tick at end before run_time_sec resets
        tel.append(
            _reading(
                t_cyc + timedelta(seconds=195),
                speed_mph=0.0,
                maf_gps=3.5,
                rpm=699.0,
                run_time_sec=2815,
                control_module_v=11.762,
            )
        )

    trips = segment_trips_and_cycles(telemetry=tel, config=cfg)
    assert len(trips) == 2
    cycles = [c for t in trips for c in t.cycles]
    assert len(cycles) == 2

    for trip, cyc in zip(trips, cycles):
        assert cyc.sustained_bad_charging is False
        assert cyc.sustained_undercharging is False
        assert cyc.sustained_overcharging is False
        assert cyc.avg_charging_voltage_v is not None and cyc.avg_charging_voltage_v > 13.2
        assert trip.idle_seconds < 40.0

    anomalies = evaluate_vehicle_health(
        recent_telemetry=tel,
        recent_cycles=cycles,
        recent_trips=trips,
        alert_history={},
        now=base + timedelta(minutes=30),
    )
    assert not any(a.anomaly_key == "charging_voltage" for a in anomalies)


def test_cranking_voltage_dip_excluded_from_resting_voltage_and_true_low_resting_still_flags() -> None:
    """Cranking dips & already-running starts must not flag; true faults must flag with breakdown."""
    cfg = load_app_config("config.example.yaml")
    base = datetime(2026, 12, 13, 23, 0, tzinfo=timezone.utc)

    # Part A: False-positive patterns (cyc 32, cyc 42, cyc 49, and already-running start)
    tel_ok: list[TelemetryReading] = []

    # cyc 32: single v=9.0 rpm=None maf=None followed by running v=13.867
    t0 = base
    tel_ok.append(_reading(t0, speed_mph=0.0, maf_gps=None, rpm=None, run_time_sec=0, control_module_v=9.0))
    tel_ok.append(_reading(t0 + timedelta(seconds=20), speed_mph=0.0, maf_gps=2.5, rpm=742.0, run_time_sec=15, control_module_v=13.867))

    # cyc 42: single v=10.469 rpm=None run_time_sec=1 followed by running v=13.812
    t1 = base + timedelta(minutes=10)
    tel_ok.append(_reading(t1, speed_mph=0.0, maf_gps=None, rpm=None, run_time_sec=1, control_module_v=10.469))
    tel_ok.append(_reading(t1 + timedelta(seconds=15), speed_mph=0.0, maf_gps=4.0, rpm=747.0, run_time_sec=1, control_module_v=13.812))

    # cyc 49: [12.7, 12.7, 12.7, 11.239] pre-start followed by running v=13.8
    t2 = base + timedelta(minutes=20)
    for s, v in [(0, 12.7), (10, 12.7), (20, 12.7), (30, 11.239)]:
        tel_ok.append(_reading(t2 + timedelta(seconds=s), speed_mph=0.0, maf_gps=None, rpm=None, run_time_sec=0, control_module_v=v))
    tel_ok.append(_reading(t2 + timedelta(seconds=40), speed_mph=0.0, maf_gps=3.0, rpm=734.0, run_time_sec=17, control_module_v=13.8))

    # Already-running cycle starting at rpm=880, maf=3.7, v=13.82
    t3 = base + timedelta(minutes=30)
    tel_ok.append(_reading(t3, speed_mph=15.0, maf_gps=3.7, rpm=880.0, run_time_sec=93, control_module_v=13.82))
    tel_ok.append(_reading(t3 + timedelta(seconds=15), speed_mph=30.0, maf_gps=6.0, rpm=1500.0, run_time_sec=108, control_module_v=13.85))

    trips_ok = segment_trips_and_cycles(telemetry=tel_ok, config=cfg)
    cycles_ok = [c for t in trips_ok for c in t.cycles]
    assert len(cycles_ok) == 4
    assert cycles_ok[0].resting_voltage_v is None
    assert cycles_ok[1].resting_voltage_v is None
    assert cycles_ok[2].resting_voltage_v == pytest.approx(12.7)
    assert cycles_ok[3].resting_voltage_v is None
    anomalies_ok = evaluate_vehicle_health(
        recent_telemetry=tel_ok,
        recent_cycles=cycles_ok,
        recent_trips=trips_ok,
        alert_history={},
        now=base + timedelta(minutes=40),
    )
    assert not any(a.anomaly_key == "charging_voltage" for a in anomalies_ok)

    # Part B1: True low resting voltage (2 cycles with stable pre-start 11.5 V)
    tel_low_rest: list[TelemetryReading] = []
    for offset_min in (0, 10):
        tc = base + timedelta(hours=1, minutes=offset_min)
        tel_low_rest.append(_reading(tc, speed_mph=0.0, maf_gps=0.0, rpm=0.0, run_time_sec=0, control_module_v=11.5))
        tel_low_rest.append(_reading(tc + timedelta(seconds=10), speed_mph=0.0, maf_gps=0.0, rpm=0.0, run_time_sec=0, control_module_v=11.5))
        tel_low_rest.append(_reading(tc + timedelta(seconds=20), speed_mph=10.0, maf_gps=4.5, rpm=1200.0, run_time_sec=5, control_module_v=13.9))
    trips_lr = segment_trips_and_cycles(telemetry=tel_low_rest, config=cfg)
    cycles_lr = [c for t in trips_lr for c in t.cycles]
    assert all(c.resting_voltage_v == pytest.approx(11.5) for c in cycles_lr)
    anom_lr = evaluate_vehicle_health(
        recent_telemetry=tel_low_rest,
        recent_cycles=cycles_lr,
        recent_trips=trips_lr,
        alert_history={},
        now=base + timedelta(hours=1, minutes=30),
    )
    chg_lr = [a for a in anom_lr if a.anomaly_key == "charging_voltage"]
    assert len(chg_lr) == 1
    assert chg_lr[0].details["low_resting_cycles"] == 2
    assert "low resting (<11.8 V): 2" in chg_lr[0].message

    # Part B2: True sustained undercharging (2 cycles, live engine at 12.1 V for 75 s)
    tel_under: list[TelemetryReading] = []
    for offset_min in (0, 15):
        tc = base + timedelta(hours=2, minutes=offset_min)
        for s in range(0, 80, 15):
            tel_under.append(_reading(tc + timedelta(seconds=s), speed_mph=35.0, maf_gps=6.0, rpm=1500.0, run_time_sec=60 + s, control_module_v=12.1))
    trips_u = segment_trips_and_cycles(telemetry=tel_under, config=cfg)
    cycles_u = [c for t in trips_u for c in t.cycles]
    assert all(c.sustained_undercharging and c.sustained_bad_charging for c in cycles_u)
    anom_u = evaluate_vehicle_health(
        recent_telemetry=tel_under,
        recent_cycles=cycles_u,
        recent_trips=trips_u,
        alert_history={},
        now=base + timedelta(hours=2, minutes=30),
    )
    chg_u = [a for a in anom_u if a.anomaly_key == "charging_voltage"]
    assert len(chg_u) == 1
    assert chg_u[0].details["undercharging_cycles"] == 2
    assert "undercharging (<12.4 V): 2" in chg_u[0].message

    # Part B3: True sustained overcharging (2 cycles, live engine at 15.5 V for 75 s)
    tel_over: list[TelemetryReading] = []
    for offset_min in (0, 15):
        tc = base + timedelta(hours=3, minutes=offset_min)
        for s in range(0, 80, 15):
            tel_over.append(_reading(tc + timedelta(seconds=s), speed_mph=35.0, maf_gps=6.0, rpm=1500.0, run_time_sec=60 + s, control_module_v=15.5))
    trips_o = segment_trips_and_cycles(telemetry=tel_over, config=cfg)
    cycles_o = [c for t in trips_o for c in t.cycles]
    assert all(c.sustained_overcharging and c.sustained_bad_charging for c in cycles_o)
    anom_o = evaluate_vehicle_health(
        recent_telemetry=tel_over,
        recent_cycles=cycles_o,
        recent_trips=trips_o,
        alert_history={},
        now=base + timedelta(hours=3, minutes=30),
    )
    chg_o = [a for a in anom_o if a.anomaly_key == "charging_voltage"]
    assert len(chg_o) == 1
    assert chg_o[0].details["overcharging_cycles"] == 2
    assert "overcharging (>15.2 V): 2" in chg_o[0].message

    # Part B4: Mazda smart-charging float voltage (12.65 V for 90 s while live driving) must NOT flag
    tel_float: list[TelemetryReading] = []
    for offset_min in (0, 15):
        tc = base + timedelta(hours=4, minutes=offset_min)
        for s in range(0, 95, 15):
            tel_float.append(_reading(tc + timedelta(seconds=s), speed_mph=45.0, maf_gps=7.0, rpm=1600.0, run_time_sec=120 + s, control_module_v=12.65))
    trips_f = segment_trips_and_cycles(telemetry=tel_float, config=cfg)
    cycles_f = [c for t in trips_f for c in t.cycles]
    assert all(not c.sustained_bad_charging for c in cycles_f)
    anom_f = evaluate_vehicle_health(
        recent_telemetry=tel_float,
        recent_cycles=cycles_f,
        recent_trips=trips_f,
        alert_history={},
        now=base + timedelta(hours=4, minutes=30),
    )
    assert not any(a.anomaly_key == "charging_voltage" for a in anom_f)


def test_warm_ltft_excludes_idle_and_includes_cruise_at_75c_plus() -> None:
    """Slice 1: median_warm_ltft_pct excludes idle readings and includes >=25 mph cruise at >=75 C."""
    cfg = load_app_config("config.example.yaml")
    base = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)

    # 3 trips separated by >3 min; each has idle at 82 C (LTFT 11.7%) and cruise at 77 C (LTFT 4.5%)
    tel_healthy: list[TelemetryReading] = []
    for trip_idx in range(3):
        t_start = base + timedelta(minutes=20 * trip_idx)
        for s in (0, 15, 30):
            tel_healthy.append(
                _reading(
                    t_start + timedelta(seconds=s),
                    speed_mph=0.0,
                    engine_load_pct=22.0,
                    coolant_temp_c=82.0,
                    ltft_pct=11.7,
                    run_time_sec=60 + s,
                )
            )
        for s in (45, 60, 75):
            tel_healthy.append(
                _reading(
                    t_start + timedelta(seconds=s),
                    speed_mph=40.0,
                    engine_load_pct=35.0,
                    coolant_temp_c=77.0,
                    ltft_pct=4.5,
                    run_time_sec=60 + s,
                )
            )

    trips_healthy = segment_trips_and_cycles(telemetry=tel_healthy, config=cfg)
    assert len(trips_healthy) == 3
    for tr in trips_healthy:
        assert tr.median_warm_ltft_pct == pytest.approx(4.5)

    anomalies_healthy = evaluate_vehicle_health(
        recent_telemetry=tel_healthy,
        recent_cycles=[c for tr in trips_healthy for c in tr.cycles],
        recent_trips=trips_healthy,
        alert_history={},
        now=base + timedelta(hours=1),
    )
    assert not any(a.anomaly_key == "ltft_drift" for a in anomalies_healthy)

    # 3 trips with genuine steady-cruise LTFT drift at 77 C (LTFT 11.5%)
    tel_drift: list[TelemetryReading] = []
    for trip_idx in range(3):
        t_start = base + timedelta(hours=2, minutes=20 * trip_idx)
        for s in (0, 15, 30):
            tel_drift.append(
                _reading(
                    t_start + timedelta(seconds=s),
                    speed_mph=40.0,
                    engine_load_pct=35.0,
                    coolant_temp_c=77.0,
                    ltft_pct=11.5,
                    run_time_sec=120 + s,
                )
            )

    trips_drift = segment_trips_and_cycles(telemetry=tel_drift, config=cfg)
    assert len(trips_drift) == 3
    anomalies_drift = evaluate_vehicle_health(
        recent_telemetry=tel_drift,
        recent_cycles=[c for tr in trips_drift for c in tr.cycles],
        recent_trips=trips_drift,
        alert_history={},
        now=base + timedelta(hours=3),
    )
    assert any(a.anomaly_key == "ltft_drift" for a in anomalies_drift)


def test_slow_warmup_includes_15m_plateau_and_ambient_context() -> None:
    """Slice 2: slow_warmup reports 15-min peak coolant and ambient/weather temp context."""
    cfg = load_app_config("config.example.yaml")
    base = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)

    tel: list[TelemetryReading] = []
    for cyc_idx in range(3):
        t0 = base + timedelta(hours=cyc_idx)
        # 0..16 min at 60s cadence (<= _CYCLE_GAP_SECONDS): starts at 30 C, hits 77 C at 8 min, stays 77 C through 15 min
        # Include heat-soaked idle (0 mph, 28 C ambient) and moving (35 mph, 15 C ambient)
        end_min = 18 if cyc_idx == 1 else 16
        for m in range(0, end_min + 1):
            sec = m * 60
            if m == 0 or m == 16:
                spd, amb = 0.0, 28.0
            elif m > 16:
                spd, amb = 0.0, 28.0
            else:
                spd, amb = 35.0, 15.0
            if m == 0:
                ect = 30.0
            elif m < 8:
                ect = 30.0 + (47.0 * m / 8.0)
            elif m <= 16:
                ect = 77.0
            else:
                # Cycle 2 climbs to 83 C at minute 18 (after the 15-min cutoff)
                ect = 83.0 if m == 18 else 79.0
            tel.append(
                _reading(
                    t0 + timedelta(seconds=sec),
                    speed_mph=spd,
                    coolant_temp_c=round(ect, 1),
                    ambient_temp_c=amb,
                    run_time_sec=sec,
                )
            )

    trips = segment_trips_and_cycles(telemetry=tel, config=cfg)
    cycles = [c for t in trips for c in t.cycles]
    assert len(cycles) == 3
    for cyc in cycles:
        assert cyc.max_coolant_15m_c == pytest.approx(77.0)
        assert cyc.ambient_temp_c == pytest.approx(15.0)
    assert cycles[1].max_coolant_c == pytest.approx(83.0)

    anomalies = evaluate_vehicle_health(
        recent_telemetry=tel,
        recent_cycles=cycles,
        recent_trips=trips,
        alert_history={},
        now=base + timedelta(hours=3),
    )
    sw = [a for a in anomalies if a.anomaly_key == "slow_warmup"]
    assert len(sw) == 1
    assert sw[0].details["cycles_checked"] == 3
    assert sw[0].details["peak_15m_coolant_c"] == [77.0, 77.0, 77.0]
    assert sw[0].details["median_peak_15m_coolant_c"] == pytest.approx(77.0)
    assert sw[0].details["ambient_temp_c"] == [15.0, 15.0, 15.0]
    assert sw[0].details["median_ambient_temp_c"] == pytest.approx(15.0)
    assert "77 °C" in sw[0].message
    assert "15.0 °C" in sw[0].message

    # weather_temp_c takes precedence over OBD ambient_temp_c when populated
    cycles_wx = [c.model_copy(update={"weather_temp_c": 14.0}) for c in cycles]
    anomalies_wx = evaluate_vehicle_health(
        recent_telemetry=tel,
        recent_cycles=cycles_wx,
        recent_trips=trips,
        alert_history={},
        now=base + timedelta(hours=3),
    )
    sw_wx = [a for a in anomalies_wx if a.anomaly_key == "slow_warmup"]
    assert len(sw_wx) == 1
    assert sw_wx[0].details["ambient_temp_c"] == [14.0, 14.0, 14.0]
    assert sw_wx[0].details["median_ambient_temp_c"] == pytest.approx(14.0)
    assert "14.0 °C" in sw_wx[0].message

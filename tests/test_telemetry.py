"""Tests for telemetry smoothing, hysteresis, and range estimation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from mazda_fuel_advisor.config import AppConfig
from mazda_fuel_advisor.models import AlertLevel, AlertState, TelemetryReading
from mazda_fuel_advisor.telemetry import evaluate_telemetry


def _reading(
    ts: datetime,
    fuel_pct: float,
    lat: float = 39.3032,
    lon: float = -89.4605,
    bearing: float | None = 270.0,
    speed_mph: float = 35.0,
) -> TelemetryReading:
    return TelemetryReading(
        timestamp=ts,
        fuel_pct=fuel_pct,
        lat=lat,
        lon=lon,
        bearing=bearing,
        speed_mph=speed_mph,
    )


def test_time_windowed_moving_average_filters_slosh_and_computes_range() -> None:
    """Slice 1.1: 4-min window averages recent readings and computes range."""
    cfg = AppConfig()
    t0 = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc)
    # 6 minutes old: outside 4-minute window, must be excluded from smoothing.
    too_old = _reading(t0 - timedelta(minutes=6), 60.0)
    # Inside 4-minute window: 50.0, 52.0 (slosh spike), 50.0 -> with current 48.0: avg = 50.0
    r1 = _reading(t0 - timedelta(minutes=3), 50.0)
    r2 = _reading(t0 - timedelta(minutes=2), 52.0)
    r3 = _reading(t0 - timedelta(minutes=1), 50.0)
    current = _reading(t0, 48.0)

    state = AlertState(level=AlertLevel.OK, readings_since_gap=3, last_reading_at=r3.timestamp)
    result = evaluate_telemetry(
        reading=current,
        history=[too_old, r1, r2, r3],
        alert_state=state,
        config=cfg,
        mpg=26.0,
        now=t0,
    )

    assert result.smoothed_fuel_pct == pytest.approx(50.0)
    # 50% of 13.2 gal * 26.0 mpg = 171.6 miles
    assert result.estimated_range_miles == pytest.approx(171.6)
    assert result.staleness_ignored is False
    assert result.should_notify is False


def test_stale_packet_older_than_five_minutes_is_ignored() -> None:
    """Slice 1.2: Stale queued packets (>5 min) do not alter alert state or notify."""
    cfg = AppConfig()
    now = datetime(2026, 12, 6, 18, 10, tzinfo=timezone.utc)
    stale = _reading(now - timedelta(minutes=6), 12.0)
    state = AlertState(level=AlertLevel.OK, readings_since_gap=4, last_reading_at=now - timedelta(minutes=1))

    result = evaluate_telemetry(
        reading=stale,
        history=[],
        alert_state=state,
        config=cfg,
        mpg=26.0,
        now=now,
    )

    assert result.staleness_ignored is True
    assert result.should_notify is False
    assert result.new_state == state


def test_ok_to_low_transition_and_hysteresis() -> None:
    """Slice 1.3: Enters LOW at <=20% or <=45 mi; stays LOW at 22% without re-alerting."""
    cfg = AppConfig()
    t0 = datetime(2026, 12, 6, 18, 20, tzinfo=timezone.utc)
    r1 = _reading(t0 - timedelta(minutes=2), 20.0)
    r2 = _reading(t0 - timedelta(minutes=1), 19.5)
    current = _reading(t0, 19.0)

    state = AlertState(level=AlertLevel.OK, readings_since_gap=2, last_reading_at=r2.timestamp)
    res1 = evaluate_telemetry(current, [r1, r2], state, cfg, mpg=26.0, now=t0)

    assert res1.new_state.level == AlertLevel.LOW
    assert res1.should_notify is True
    assert res1.new_state.last_alert_at == t0

    # 30 seconds later, slosh brings smoothed fuel to 22.0% -> stays LOW, no alert
    t1 = t0 + timedelta(seconds=30)
    slosh_up = _reading(t1, 29.5)  # avg(20.0, 19.5, 19.0, 29.5) = 22.0
    res2 = evaluate_telemetry(slosh_up, [r1, r2, current], res1.new_state, cfg, mpg=26.0, now=t1)

    assert res2.smoothed_fuel_pct == pytest.approx(22.0)
    assert res2.new_state.level == AlertLevel.LOW
    assert res2.should_notify is False


def test_low_cooldown_distance_retrigger_and_critical_escalation() -> None:
    """Slice 1.4: LOW suppresses 30m, retriggers on 30m or >10mi, escalates immediately to CRITICAL."""
    cfg = AppConfig()
    t0 = datetime(2026, 12, 6, 19, 0, tzinfo=timezone.utc)
    state = AlertState(
        level=AlertLevel.LOW,
        last_alert_at=t0,
        last_alert_lat=39.3032,
        last_alert_lon=-89.4605,
        readings_since_gap=5,
        last_reading_at=t0,
    )

    # 10 min later, nearby (0 miles): suppressed (continuous driving: last_reading_at 30s prior)
    t1 = t0 + timedelta(minutes=10)
    res_suppressed = evaluate_telemetry(
        _reading(t1, 18.0, lat=39.3032, lon=-89.4605),
        [],
        state.model_copy(update={"last_reading_at": t1 - timedelta(seconds=30)}),
        cfg,
        mpg=26.0,
        now=t1,
    )
    assert res_suppressed.should_notify is False

    # 15 min later, moved >10 miles south (lat 39.12 -> ~12.6 miles): re-alerts in LOW
    t2 = t0 + timedelta(minutes=15)
    res_moved = evaluate_telemetry(
        _reading(t2, 17.5, lat=39.1200, lon=-89.4605),
        [],
        res_suppressed.new_state.model_copy(update={"last_reading_at": t2 - timedelta(seconds=30)}),
        cfg,
        mpg=26.0,
        now=t2,
    )
    assert res_moved.new_state.level == AlertLevel.LOW
    assert res_moved.should_notify is True

    # 31 min after t2 without moving: re-alerts in LOW
    t3 = t2 + timedelta(minutes=31)
    res_time = evaluate_telemetry(
        _reading(t3, 16.0, lat=39.1200, lon=-89.4605),
        [],
        res_moved.new_state.model_copy(update={"last_reading_at": t3 - timedelta(seconds=30)}),
        cfg,
        mpg=26.0,
        now=t3,
    )
    assert res_time.should_notify is True

    # 2 min later, fuel drops to 9.5% -> immediate escalation to CRITICAL
    t4 = t3 + timedelta(minutes=2)
    res_crit = evaluate_telemetry(
        _reading(t4, 9.5, lat=39.1200, lon=-89.4605), [], res_time.new_state, cfg, mpg=26.0, now=t4
    )
    assert res_crit.new_state.level == AlertLevel.CRITICAL
    assert res_crit.should_notify is True

    # 5 min later in CRITICAL: suppressed (10 min cooldown)
    t5 = t4 + timedelta(minutes=5)
    res_crit_wait = evaluate_telemetry(
        _reading(t5, 9.0, lat=39.1200, lon=-89.4605),
        [],
        res_crit.new_state.model_copy(update={"last_reading_at": t5 - timedelta(seconds=30)}),
        cfg,
        mpg=26.0,
        now=t5,
    )
    assert res_crit_wait.should_notify is False

    # 11 min after t4 in CRITICAL: re-alerts
    t6 = t4 + timedelta(minutes=11)
    res_crit_re = evaluate_telemetry(
        _reading(t6, 8.5, lat=39.1200, lon=-89.4605),
        [],
        res_crit_wait.new_state.model_copy(update={"last_reading_at": t6 - timedelta(seconds=30)}),
        cfg,
        mpg=26.0,
        now=t6,
    )
    assert res_crit_re.should_notify is True


def test_short_stop_carries_over_state_and_requires_three_fresh_readings() -> None:
    """Slice 1.5: 10-min Uber Eats stop preserves LOW state and suppresses alert until 3rd reading."""
    cfg = AppConfig()
    t0 = datetime(2026, 12, 6, 19, 30, tzinfo=timezone.utc)
    state = AlertState(
        level=AlertLevel.LOW,
        last_alert_at=t0 - timedelta(minutes=45),  # cooldown already elapsed
        last_alert_lat=39.3032,
        last_alert_lon=-89.4605,
        readings_since_gap=10,
        last_reading_at=t0,
        last_smoothed_fuel_pct=18.0,
    )

    # 10-minute restaurant pickup stop (> 4-min window, <= 30-min short stop)
    t1 = t0 + timedelta(minutes=10)
    r1 = _reading(t1, 17.5)
    res1 = evaluate_telemetry(r1, [], state, cfg, mpg=26.0, now=t1)
    assert res1.new_state.level == AlertLevel.LOW
    assert res1.new_state.readings_since_gap == 1
    assert res1.should_notify is False

    # 2nd fresh reading: still warming up (< 3)
    t2 = t1 + timedelta(seconds=20)
    r2 = _reading(t2, 17.4)
    res2 = evaluate_telemetry(r2, [r1], res1.new_state, cfg, mpg=26.0, now=t2)
    assert res2.new_state.readings_since_gap == 2
    assert res2.should_notify is False

    # 3rd fresh reading: warmup complete, cooldown elapsed -> now allowed to notify
    t3 = t2 + timedelta(seconds=20)
    r3 = _reading(t3, 17.3)
    res3 = evaluate_telemetry(r3, [r1, r2], res2.new_state, cfg, mpg=26.0, now=t3)
    assert res3.new_state.readings_since_gap == 3
    assert res3.should_notify is True


def test_refuel_detection_resets_state_and_ignores_pre_refuel_history() -> None:
    """Slice 1.6: Fuel jump >=15% sets refuel_detected=True, resets to OK, and uses post-refuel level."""
    cfg = AppConfig()
    t0 = datetime(2026, 12, 6, 20, 0, tzinfo=timezone.utc)
    pre1 = _reading(t0 - timedelta(minutes=2), 14.0)
    pre2 = _reading(t0 - timedelta(minutes=1), 13.5)
    state = AlertState(
        level=AlertLevel.CRITICAL,
        last_alert_at=t0 - timedelta(minutes=3),
        last_alert_lat=39.2905,
        last_alert_lon=-89.5155,
        readings_since_gap=10,
        last_reading_at=pre2.timestamp,
        last_smoothed_fuel_pct=13.75,
    )

    refuel_reading = _reading(t0, 96.0)
    res = evaluate_telemetry(refuel_reading, [pre1, pre2], state, cfg, mpg=26.0, now=t0)

    assert res.refuel_detected is True
    assert res.smoothed_fuel_pct == pytest.approx(96.0)
    assert res.new_state.level == AlertLevel.OK
    assert res.new_state.last_alert_at is None
    assert res.new_state.last_alert_lat is None
    assert res.new_state.last_alert_lon is None
    assert res.should_notify is False


def test_opportunistic_costco_closing_alert_and_daily_dedup() -> None:
    """Slice 1.7: Fires once per day when <=50% fuel, near Sample Costco, 10-45m before close."""
    from mazda_fuel_advisor.config import load_app_config

    cfg = load_app_config("config.example.yaml")
    # Tuesday 2026-12-08 21:30 America/New_York (EST = UTC-5 -> 2026-12-09 02:30 UTC).
    # Sample Costco closes Tue at 22:00 -> 30 minutes before close.
    t_tue_2130 = datetime(2026, 12, 9, 2, 30, tzinfo=timezone.utc)
    # ~1.5 miles east of Sample Costco (39.2905, -89.5155) -> (39.2905, -89.4880)
    near_lat, near_lon = 39.2905, -89.4880
    base_state = AlertState(
        level=AlertLevel.OK,
        readings_since_gap=3,
        last_reading_at=t_tue_2130 - timedelta(seconds=30),
        last_smoothed_fuel_pct=42.0,
    )

    # (a) 42% fuel, 1.5 mi away, 30 min before close -> fires
    res_hit = evaluate_telemetry(
        _reading(t_tue_2130, 42.0, lat=near_lat, lon=near_lon),
        [],
        base_state,
        cfg,
        mpg=26.0,
        now=t_tue_2130,
    )
    assert res_hit.should_notify is True
    assert res_hit.reason == "costco_closing_soon"
    assert res_hit.opportunity_station_id == "pinned_costco_sample"
    assert res_hit.opportunity_minutes_to_close == 30
    assert res_hit.new_state.level == AlertLevel.OK
    assert res_hit.new_state.last_costco_closing_alert_date == "2026-12-08"

    # (b) 2 minutes later same evening -> suppressed by same-day dedup
    t_tue_2132 = t_tue_2130 + timedelta(minutes=2)
    res_dup = evaluate_telemetry(
        _reading(t_tue_2132, 41.5, lat=near_lat, lon=near_lon),
        [],
        res_hit.new_state,
        cfg,
        mpg=26.0,
        now=t_tue_2132,
    )
    assert res_dup.should_notify is False

    # (c1) Fuel > 50% (65%) -> suppressed
    res_high_fuel = evaluate_telemetry(
        _reading(t_tue_2130, 65.0, lat=near_lat, lon=near_lon),
        [],
        base_state.model_copy(update={"last_smoothed_fuel_pct": 65.0}),
        cfg,
        mpg=26.0,
        now=t_tue_2130,
    )
    assert res_high_fuel.should_notify is False

    # (c2) Too far (> 4 miles) -> suppressed
    res_far = evaluate_telemetry(
        _reading(t_tue_2130, 42.0, lat=39.4000, lon=-89.4880),
        [],
        base_state,
        cfg,
        mpg=26.0,
        now=t_tue_2130,
    )
    assert res_far.should_notify is False

    # (c3) Too close to closing (5 min left < 10 min) -> suppressed
    t_tue_2155 = datetime(2026, 12, 9, 2, 55, tzinfo=timezone.utc)
    res_too_late = evaluate_telemetry(
        _reading(t_tue_2155, 42.0, lat=near_lat, lon=near_lon),
        [],
        base_state.model_copy(update={"last_reading_at": t_tue_2155 - timedelta(seconds=30)}),
        cfg,
        mpg=26.0,
        now=t_tue_2155,
    )
    assert res_too_late.should_notify is False

    # (c4) Already closed (Tue 10:05 PM ET) -> suppressed
    t_tue_2205 = datetime(2026, 12, 9, 3, 5, tzinfo=timezone.utc)
    res_closed = evaluate_telemetry(
        _reading(t_tue_2205, 42.0, lat=near_lat, lon=near_lon),
        [],
        base_state.model_copy(update={"last_reading_at": t_tue_2205 - timedelta(seconds=30)}),
        cfg,
        mpg=26.0,
        now=t_tue_2205,
    )
    assert res_closed.should_notify is False







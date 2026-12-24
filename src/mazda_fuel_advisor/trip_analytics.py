"""Pure MAF fuel integration, pump calibration, trip/cycle segmentation, and vehicle health."""

from __future__ import annotations

import statistics
from datetime import datetime, timedelta
from typing import Any, Mapping, Sequence

from mazda_fuel_advisor.config import AppConfig
from mazda_fuel_advisor.models import (
    CalibrationResult,
    CompanionSample,
    HealthAnomaly,
    IgnitionCycleSummary,
    OpenTankObdSummary,
    RefuelEvent,
    RefuelObdComparison,
    SpeedBandMetrics,
    TelemetryReading,
    TimelineVisit,
    TripCategory,
    TripSummary,
    ensure_utc,
)
from mazda_fuel_advisor.telemetry import haversine_miles

_E10_STOICH_AFR = 14.13
_E10_DENSITY_G_PER_L = 735.0
_LITERS_PER_GALLON = 3.785411784
_PERSONAL_STITCH_GAP_SECONDS = 180.0
_CYCLE_GAP_SECONDS = 60.0
_COLD_START_ECT_C = 60.0
_WARM_ECT_C = 80.0
_LTFT_MIN_ECT_C = 75.0
_LTFT_MIN_SPEED_MPH = 25.0
_RESTING_LOW_V = 11.8
_CRANK_SAG_MAX_V = 11.5
_CRANK_DROP_DELTA_V = 0.8
_CHARGING_LOW_V = 12.4
_CHARGING_HIGH_V = 15.2


def instantaneous_fuel_lph(reading: TelemetryReading) -> float | None:
    """Return instantaneous fuel flow in L/h from MAF + Lambda, or Mode 01 0x5E fallback."""
    if reading.maf_gps is not None and reading.maf_gps >= 0.0:
        lam = reading.commanded_lambda if reading.commanded_lambda and reading.commanded_lambda > 0.2 else 1.0
        return (reading.maf_gps * 3600.0) / (_E10_STOICH_AFR * lam * _E10_DENSITY_G_PER_L)
    if reading.fuel_rate_lph is not None and reading.fuel_rate_lph >= 0.0:
        return reading.fuel_rate_lph
    return None


def integrate_segment_fuel_gallons(
    p0: TelemetryReading,
    p1: TelemetryReading,
    calibration_factor: float = 1.0,
    max_dt_seconds: float = 60.0,
) -> float | None:
    """Trapezoidally integrate fuel burn (gallons) between two readings if dt <= max_dt_seconds."""
    dt = (p1.timestamp - p0.timestamp).total_seconds()
    if dt <= 0.0 or dt > max_dt_seconds:
        return None
    f0 = instantaneous_fuel_lph(p0)
    f1 = instantaneous_fuel_lph(p1)
    if f0 is None and f1 is None:
        return None
    avg_lph = ((f0 if f0 is not None else f1) + (f1 if f1 is not None else f0)) / 2.0  # type: ignore[operator]
    liters = avg_lph * (dt / 3600.0)
    return (liters / _LITERS_PER_GALLON) * calibration_factor


def compute_calibration_factor(
    refuels: Sequence[RefuelEvent],
    telemetry: Sequence[TelemetryReading],
    config: AppConfig,
    max_windows: int = 5,
) -> CalibrationResult:
    """Fit a rolling calibration multiplier across recent Full-Tank Refuel Calibration Windows."""
    sorted_refuels = sorted(refuels, key=lambda r: r.timestamp)
    full_indices = [i for i, r in enumerate(sorted_refuels) if r.is_full_tank]
    if len(full_indices) < 2:
        return CalibrationResult()

    sorted_tel = sorted(telemetry, key=lambda r: r.timestamp)
    windows: list[tuple[float, float]] = []

    for pos in range(1, len(full_indices)):
        i0 = full_indices[pos - 1]
        i1 = full_indices[pos]
        t_start = sorted_refuels[i0].timestamp
        t_end = sorted_refuels[i1].timestamp
        pump_gallons = sum(r.gallons for r in sorted_refuels[i0 + 1 : i1 + 1])
        if pump_gallons <= 0.0:
            continue

        win_tel = [r for r in sorted_tel if t_start <= r.timestamp <= t_end]
        if len(win_tel) < 2:
            continue

        raw_gal = 0.0
        covered_sec = 0.0
        for j in range(1, len(win_tel)):
            seg_gal = integrate_segment_fuel_gallons(
                win_tel[j - 1], win_tel[j], calibration_factor=1.0, max_dt_seconds=60.0
            )
            if seg_gal is not None:
                raw_gal += seg_gal
                covered_sec += (win_tel[j].timestamp - win_tel[j - 1].timestamp).total_seconds()

        if raw_gal > 0.1 and covered_sec >= 60.0:
            windows.append((pump_gallons, raw_gal))

    recent_windows = windows[-max_windows:]
    if len(recent_windows) < 2:
        return CalibrationResult(full_tank_windows_used=len(recent_windows))

    tot_pump = sum(w[0] for w in recent_windows)
    tot_raw = sum(w[1] for w in recent_windows)
    if tot_raw <= 0.0:
        return CalibrationResult(full_tank_windows_used=len(recent_windows))

    k_cal = max(0.75, min(1.25, tot_pump / tot_raw))
    return CalibrationResult(
        calibration_factor=round(k_cal, 4),
        full_tank_windows_used=len(recent_windows),
        total_pump_gallons=round(tot_pump, 3),
        total_raw_maf_gallons=round(tot_raw, 3),
        is_calibrated=True,
    )


def _split_ignition_cycles(sorted_tel: Sequence[TelemetryReading]) -> list[list[TelemetryReading]]:
    if not sorted_tel:
        return []
    cycles: list[list[TelemetryReading]] = [[sorted_tel[0]]]
    for r in sorted_tel[1:]:
        prev = cycles[-1][-1]
        gap = (r.timestamp - prev.timestamp).total_seconds()
        run_time_reset = (
            r.run_time_sec is not None
            and prev.run_time_sec is not None
            and r.run_time_sec < prev.run_time_sec
        )
        if gap > _CYCLE_GAP_SECONDS or run_time_reset:
            cycles.append([r])
        else:
            cycles[-1].append(r)
    return cycles


def _speed_band(speed_mph: float) -> str:
    if speed_mph < 25.0:
        return "urban_0_25"
    if speed_mph < 45.0:
        return "arterial_25_45"
    if speed_mph < 60.0:
        return "highway_45_60"
    return "interstate_60_plus"


def _segment_distance_miles(p0: TelemetryReading, p1: TelemetryReading, dt: float) -> float:
    if (p0.lat == 0.0 and p0.lon == 0.0) or (p1.lat == 0.0 and p1.lon == 0.0):
        return max(0.0, ((p0.speed_mph + p1.speed_mph) / 2.0) * (dt / 3600.0))
    return haversine_miles(p0.lat, p0.lon, p1.lat, p1.lon)


def _is_live_engine_point(p: TelemetryReading, cycle_has_maf: bool) -> bool:
    """Return True when the engine is genuinely running (not frozen post-shutdown PCM RPM)."""
    return (p.rpm or 0.0) > 400.0 and (not cycle_has_maf or (p.maf_gps is not None and p.maf_gps > 0.0))


def _extract_resting_voltage(points: Sequence[TelemetryReading]) -> float | None:
    """Extract pre-start resting battery voltage, excluding active cranking dips."""
    pre_pts: list[TelemetryReading] = []
    has_running = False
    for p in points:
        if (p.rpm or 0.0) > 0.0 or (p.maf_gps or 0.0) > 0.0:
            has_running = True
            break
        if p.control_module_v is not None:
            pre_pts.append(p)

    candidates = [
        p.control_module_v
        for p in pre_pts
        if p.control_module_v is not None
        and (p.run_time_sec is None or p.run_time_sec == 0 or p.run_time_sec > 15)
    ]
    if not candidates:
        return None
    if len(candidates) == 1:
        if has_running and candidates[0] < _CRANK_SAG_MAX_V:
            return None
        return round(candidates[0], 3)
    if has_running and (candidates[-2] - candidates[-1]) >= _CRANK_DROP_DELTA_V:
        candidates = candidates[:-1]
    return round(statistics.median(candidates[:5]), 3)


def _summarize_cycle(
    points: Sequence[TelemetryReading],
    calibration_factor: float,
) -> IgnitionCycleSummary:
    start = points[0].timestamp
    end = points[-1].timestamp
    dur = max(0.0, (end - start).total_seconds())
    ect_vals = [p.coolant_temp_c for p in points if p.coolant_temp_c is not None]
    start_ect = ect_vals[0] if ect_vals else None
    end_ect = ect_vals[-1] if ect_vals else None
    max_ect = max(ect_vals) if ect_vals else None
    ect_15m_vals = [
        p.coolant_temp_c
        for p in points
        if p.coolant_temp_c is not None and (p.timestamp - start).total_seconds() <= 900.0
    ]
    max_ect_15m = max(ect_15m_vals) if ect_15m_vals else None
    moving_amb = [
        p.ambient_temp_c
        for p in points
        if p.ambient_temp_c is not None and p.speed_mph >= 15.0
    ]
    amb_src = moving_amb or [p.ambient_temp_c for p in points if p.ambient_temp_c is not None]
    ambient_temp_c = round(statistics.median(amb_src), 1) if amb_src else None
    is_cold = start_ect is not None and start_ect < _COLD_START_ECT_C

    warmup_sec: int | None = None
    if is_cold:
        for p in points:
            if p.coolant_temp_c is not None and p.coolant_temp_c >= _WARM_ECT_C:
                warmup_sec = int(round((p.timestamp - start).total_seconds()))
                break

    cycle_has_maf = any(p.maf_gps is not None for p in points)
    resting_v = _extract_resting_voltage(points)

    charging_pts: list[TelemetryReading] = []
    undercharge_streak_sec = 0.0
    overcharge_streak_sec = 0.0
    sustained_undercharging = False
    sustained_overcharging = False
    prev_charging_pt: TelemetryReading | None = None

    for p in points:
        if p.control_module_v is None or not _is_live_engine_point(p, cycle_has_maf):
            undercharge_streak_sec = 0.0
            overcharge_streak_sec = 0.0
            prev_charging_pt = None
            continue

        charging_pts.append(p)
        if prev_charging_pt is not None:
            dt = (p.timestamp - prev_charging_pt.timestamp).total_seconds()
            if dt > 60.0:
                undercharge_streak_sec = 0.0
                overcharge_streak_sec = 0.0
            elif p.control_module_v < _CHARGING_LOW_V:
                undercharge_streak_sec += dt
                overcharge_streak_sec = 0.0
                if undercharge_streak_sec >= 60.0:
                    sustained_undercharging = True
            elif p.control_module_v > _CHARGING_HIGH_V:
                overcharge_streak_sec += dt
                undercharge_streak_sec = 0.0
                if overcharge_streak_sec >= 60.0:
                    sustained_overcharging = True
            else:
                undercharge_streak_sec = 0.0
                overcharge_streak_sec = 0.0
        prev_charging_pt = p

    avg_charge_v = (
        round(sum(p.control_module_v or 0.0 for p in charging_pts) / len(charging_pts), 2)
        if charging_pts
        else None
    )
    sustained_bad = sustained_undercharging or sustained_overcharging

    dist_mi = 0.0
    fuel_gal = 0.0
    for i in range(1, len(points)):
        p0, p1 = points[i - 1], points[i]
        dt = (p1.timestamp - p0.timestamp).total_seconds()
        if dt <= 60.0:
            dist_mi += _segment_distance_miles(p0, p1, dt)
            seg_gal = integrate_segment_fuel_gallons(p0, p1, calibration_factor=calibration_factor)
            if seg_gal is not None:
                fuel_gal += seg_gal

    return IgnitionCycleSummary(
        start_utc=start,
        end_utc=end,
        duration_seconds=round(dur, 1),
        is_cold_start=is_cold,
        start_coolant_c=start_ect,
        end_coolant_c=end_ect,
        max_coolant_c=max_ect,
        max_coolant_15m_c=max_ect_15m,
        ambient_temp_c=ambient_temp_c,
        warmup_seconds=warmup_sec,
        resting_voltage_v=resting_v,
        avg_charging_voltage_v=avg_charge_v,
        sustained_bad_charging=sustained_bad,
        sustained_undercharging=sustained_undercharging,
        sustained_overcharging=sustained_overcharging,
        distance_miles=round(dist_mi, 3),
        fuel_gallons=round(fuel_gal, 4),
    )


def _match_companion_context(
    start_utc: datetime,
    end_utc: datetime,
    samples: Sequence[CompanionSample],
) -> tuple[bool, TripCategory, int, int, float]:
    matched = [s for s in samples if start_utc <= s.timestamp <= end_utc]
    if not matched:
        return (False, TripCategory.PERSONAL_ERRAND, 0, 0, 0.0)
    shift_active = any(s.shift_mode_active for s in matched)
    if shift_active:
        category = TripCategory.UBER_EATS_SHIFT
    else:
        cats = [s.trip_category for s in matched]
        category = max(set(cats), key=cats.count)
    brakes = sum(s.accel_harsh_brake_count for s in matched)
    accels = sum(s.accel_harsh_accel_count for s in matched)
    walk_sec = 0.0
    for i in range(1, len(matched)):
        if matched[i].activity_type == "WALKING":
            dt = (matched[i].timestamp - matched[i - 1].timestamp).total_seconds()
            if 0.0 < dt <= 600.0:
                walk_sec += dt
    return (shift_active, category, brakes, accels, round(walk_sec, 1))


def _resolve_visit_label(
    visit: TimelineVisit,
    place_aliases: Mapping[str, str] | None,
) -> str | None:
    if visit.place_id and place_aliases and visit.place_id in place_aliases:
        return place_aliases[visit.place_id]
    if visit.place_name:
        return visit.place_name
    sem = (visit.semantic_type or "").upper()
    if sem in {"HOME", "INFERRED_HOME"}:
        return "Home"
    if sem in {"WORK", "INFERRED_WORK"}:
        return "Work"
    return None


def segment_trips_and_cycles(
    telemetry: Sequence[TelemetryReading],
    companion_samples: Sequence[CompanionSample] = (),
    shifts: Sequence[tuple[datetime, datetime]] = (),
    timeline_visits: Sequence[TimelineVisit] = (),
    home_geofence: tuple[float, float, float] | None = None,
    elevations_by_ts: Mapping[datetime, float] | None = None,
    calibration_factor: float = 1.0,
    config: AppConfig | None = None,
    place_aliases: Mapping[str, str] | None = None,
) -> list[TripSummary]:
    """Group telemetry into Ignition Cycles and stitch into Personal Trips or unified Shifts."""
    sorted_tel = sorted(telemetry, key=lambda r: r.timestamp)
    raw_cycles = _split_ignition_cycles(sorted_tel)
    if not raw_cycles:
        return []

    sorted_samples = sorted(companion_samples, key=lambda s: s.timestamp)
    sorted_visits = sorted(timeline_visits, key=lambda v: v.start_utc)

    # Group consecutive Ignition Cycles into logical Trips.
    shift_gap_sec = (config.earnings.shift_gap_minutes * 60.0) if config is not None else 5400.0
    groups: list[list[list[TelemetryReading]]] = [[raw_cycles[0]]]
    for cyc in raw_cycles[1:]:
        prev_cyc = groups[-1][-1]
        gap_sec = (cyc[0].timestamp - prev_cyc[-1].timestamp).total_seconds()
        prev_shift, _, _, _, _ = _match_companion_context(
            prev_cyc[0].timestamp - timedelta(seconds=30),
            prev_cyc[-1].timestamp + timedelta(seconds=30),
            sorted_samples,
        )
        curr_shift, _, _, _, _ = _match_companion_context(
            cyc[0].timestamp - timedelta(seconds=30),
            cyc[-1].timestamp + timedelta(seconds=30),
            sorted_samples,
        )
        if (prev_shift and curr_shift and gap_sec <= shift_gap_sec) or gap_sec <= _PERSONAL_STITCH_GAP_SECONDS:
            groups[-1].append(cyc)
        else:
            groups.append([cyc])

    trips: list[TripSummary] = []
    for grp in groups:
        t_start = grp[0][0].timestamp
        t_end = grp[-1][-1].timestamp
        cycles = [_summarize_cycle(c, calibration_factor) for c in grp]

        shift_active, category, brakes, accels, walk_sec = _match_companion_context(
            t_start - timedelta(seconds=30),
            t_end + timedelta(seconds=30),
            sorted_samples,
        )
        reconciled = False
        if any(s_start <= t_end and s_end >= t_start for s_start, s_end in shifts):
            if not shift_active:
                reconciled = True
            category = TripCategory.UBER_EATS_SHIFT

        dist_mi = 0.0
        total_gal = 0.0
        idle_gal = 0.0
        idle_sec = 0.0
        cold_gal = 0.0
        moving_gal = 0.0
        climb_m = 0.0
        descent_m = 0.0
        warm_ltfts: list[float] = []
        band_acc: dict[str, dict[str, float]] = {}

        for cyc_pts in grp:
            cyc_has_maf = any(p.maf_gps is not None for p in cyc_pts)
            for p in cyc_pts:
                if (
                    p.ltft_pct is not None
                    and p.coolant_temp_c is not None
                    and p.coolant_temp_c >= _LTFT_MIN_ECT_C
                    and p.speed_mph >= _LTFT_MIN_SPEED_MPH
                    and 20.0 <= (p.engine_load_pct or 0.0) <= 50.0
                ):
                    warm_ltfts.append(p.ltft_pct)

            for i in range(1, len(cyc_pts)):
                p0, p1 = cyc_pts[i - 1], cyc_pts[i]
                dt = (p1.timestamp - p0.timestamp).total_seconds()
                if dt <= 0.0 or dt > 60.0:
                    continue
                seg_mi = _segment_distance_miles(p0, p1, dt)
                dist_mi += seg_mi
                seg_gal = integrate_segment_fuel_gallons(p0, p1, calibration_factor) or 0.0
                total_gal += seg_gal

                avg_spd = (p0.speed_mph + p1.speed_mph) / 2.0
                avg_rpm = ((p0.rpm or 0.0) + (p1.rpm or 0.0)) / 2.0
                avg_ect = p0.coolant_temp_c if p0.coolant_temp_c is not None else p1.coolant_temp_c

                if cyc_has_maf:
                    engine_running = (avg_rpm > 0.0) and (
                        (p0.maf_gps or 0.0) > 0.0 or (p1.maf_gps or 0.0) > 0.0
                    )
                else:
                    engine_running = (avg_rpm > 0.0) or (
                        p0.rpm is None and p1.rpm is None and seg_gal > 0.0
                    )
                if avg_spd < 1.0 and engine_running:
                    idle_gal += seg_gal
                    idle_sec += dt
                else:
                    moving_gal += seg_gal
                if avg_ect is not None and avg_ect < _WARM_ECT_C:
                    cold_gal += seg_gal

                if avg_spd >= 1.0:
                    bname = _speed_band(avg_spd)
                    slot = band_acc.setdefault(bname, {"miles": 0.0, "gallons": 0.0, "seconds": 0.0})
                    slot["miles"] += seg_mi
                    slot["gallons"] += seg_gal
                    slot["seconds"] += dt

                if elevations_by_ts is not None:
                    e0 = elevations_by_ts.get(p0.timestamp)
                    e1 = elevations_by_ts.get(p1.timestamp)
                    if e0 is not None and e1 is not None:
                        dh = e1 - e0
                        if dh > 0.5:
                            climb_m += dh
                        elif dh < -0.5:
                            descent_m += abs(dh)

        place_label: str | None = None
        end_pt = grp[-1][-1]
        for v in sorted_visits:
            if v.start_utc <= t_end + timedelta(minutes=5) and v.end_utc >= t_end - timedelta(minutes=2):
                resolved = _resolve_visit_label(v, place_aliases)
                if resolved:
                    place_label = resolved
                    break
        if place_label is None and home_geofence is not None:
            h_lat, h_lon, h_rad = home_geofence
            if haversine_miles(end_pt.lat, end_pt.lon, h_lat, h_lon) <= h_rad:
                place_label = "Home"

        speed_bands = [
            SpeedBandMetrics(
                band=name,
                miles=round(vals["miles"], 3),
                gallons=round(vals["gallons"], 4),
                mpg=round(vals["miles"] / vals["gallons"], 2) if vals["gallons"] > 0 else None,
                seconds=round(vals["seconds"], 1),
            )
            for name, vals in sorted(band_acc.items())
        ]

        trips.append(
            TripSummary(
                start_utc=t_start,
                end_utc=t_end,
                trip_category=category,
                shift_mode_active=shift_active,
                reconciled_shift=reconciled,
                fuel_source="obd_maf" if total_gal > 0.0 else "none",
                distance_miles=round(dist_mi, 3),
                fuel_gallons=round(total_gal, 4),
                mpg=round(dist_mi / total_gal, 2) if total_gal > 0.0 else None,
                idle_gallons=round(idle_gal, 4),
                idle_seconds=round(idle_sec, 1),
                cold_start_gallons=round(cold_gal, 4),
                moving_gallons=round(moving_gal, 4),
                climb_meters=round(climb_m, 2),
                descent_meters=round(descent_m, 2),
                restart_count=max(0, len(cycles) - 1),
                cold_start_count=sum(1 for c in cycles if c.is_cold_start),
                median_warm_ltft_pct=round(statistics.median(warm_ltfts), 2) if warm_ltfts else None,
                harsh_brake_count=brakes,
                harsh_accel_count=accels,
                walk_seconds=walk_sec,
                place_label=place_label,
                speed_bands=speed_bands,
                cycles=cycles,
            )
        )

    return trips


def evaluate_vehicle_health(
    recent_telemetry: Sequence[TelemetryReading],
    recent_cycles: Sequence[IgnitionCycleSummary],
    recent_trips: Sequence[TripSummary],
    alert_history: Mapping[str, datetime],
    now: datetime,
) -> list[HealthAnomaly]:
    """Evaluate persistent vehicle-health anomalies with 24-hour per-key cooldowns."""
    now_utc = ensure_utc(now)
    cooldown = timedelta(hours=24)

    def _on_cooldown(key: str) -> bool:
        prev = alert_history.get(key)
        return prev is not None and (now_utc - ensure_utc(prev)) < cooldown

    anomalies: list[HealthAnomaly] = []

    # 1. Coolant overheat: ECT >= 105 C sustained >= 15 s
    if not _on_cooldown("coolant_overheat"):
        sorted_tel = sorted(recent_telemetry, key=lambda r: r.timestamp)
        hot_start: datetime | None = None
        max_ect = 0.0
        for r in sorted_tel:
            if r.coolant_temp_c is not None and r.coolant_temp_c >= 105.0:
                if hot_start is None:
                    hot_start = r.timestamp
                max_ect = max(max_ect, r.coolant_temp_c)
                if (r.timestamp - hot_start).total_seconds() >= 15.0:
                    anomalies.append(
                        HealthAnomaly(
                            anomaly_key="coolant_overheat",
                            severity="critical",
                            title="Engine Coolant Overheat Warning",
                            message=f"Coolant temperature reached {max_ect:.1f} °C for >= 15 s.",
                            details={"max_coolant_c": max_ect},
                        )
                    )
                    break
            else:
                hot_start = None
                max_ect = 0.0

    # 2. 12V battery / charging: <11.8 V resting or sustained bad charging across >= 2 cycles
    if not _on_cooldown("charging_voltage") and len(recent_cycles) >= 2:
        low_resting_cycles = [
            c for c in recent_cycles if c.resting_voltage_v is not None and c.resting_voltage_v < _RESTING_LOW_V
        ]
        undercharging_cycles = [
            c
            for c in recent_cycles
            if c.sustained_undercharging or (c.sustained_bad_charging and not c.sustained_overcharging)
        ]
        overcharging_cycles = [c for c in recent_cycles if c.sustained_overcharging]
        bad_cycles = [
            c
            for c in recent_cycles
            if (c.resting_voltage_v is not None and c.resting_voltage_v < _RESTING_LOW_V)
            or c.sustained_undercharging
            or c.sustained_overcharging
            or c.sustained_bad_charging
        ]
        if len(bad_cycles) >= 2:
            parts: list[str] = []
            if low_resting_cycles:
                parts.append(f"low resting (<{_RESTING_LOW_V:.1f} V): {len(low_resting_cycles)}")
            if undercharging_cycles:
                parts.append(f"undercharging (<{_CHARGING_LOW_V:.1f} V): {len(undercharging_cycles)}")
            if overcharging_cycles:
                parts.append(f"overcharging (>{_CHARGING_HIGH_V:.1f} V): {len(overcharging_cycles)}")
            anomalies.append(
                HealthAnomaly(
                    anomaly_key="charging_voltage",
                    severity="warning",
                    title="12V Battery / Charging Anomaly",
                    message=f"12V anomaly across {len(bad_cycles)} recent ignition cycles ({'; '.join(parts)}).",
                    details={
                        "affected_cycles": len(bad_cycles),
                        "low_resting_cycles": len(low_resting_cycles),
                        "undercharging_cycles": len(undercharging_cycles),
                        "overcharging_cycles": len(overcharging_cycles),
                    },
                )
            )

    # 3. LTFT drift: warm steady-cruise |LTFT| > 10% across >= 3 consecutive trips
    if not _on_cooldown("ltft_drift"):
        ltft_trips = [t for t in recent_trips if t.median_warm_ltft_pct is not None][-3:]
        if len(ltft_trips) == 3 and all(abs(t.median_warm_ltft_pct or 0.0) > 10.0 for t in ltft_trips):
            vals = [t.median_warm_ltft_pct for t in ltft_trips]
            anomalies.append(
                HealthAnomaly(
                    anomaly_key="ltft_drift",
                    severity="warning",
                    title="Long-Term Fuel Trim Drift",
                    message=f"Warm steady-cruise LTFT exceeded ±10% across 3 consecutive trips ({vals}).",
                    details={"ltft_values": vals},
                )
            )

    # 4. Slow thermostat warmup: >= 3 consecutive cold-start cycles >= 15 min without reaching 80 C
    if not _on_cooldown("slow_warmup"):
        cold_long = [
            c
            for c in recent_cycles
            if c.is_cold_start and c.duration_seconds >= 900.0
        ][-3:]
        if len(cold_long) == 3 and all(
            c.warmup_seconds is None or c.warmup_seconds > 900 for c in cold_long
        ):
            peaks: list[float] = []
            ambients: list[float] = []
            for c in cold_long:
                peak = (
                    c.max_coolant_15m_c
                    if c.max_coolant_15m_c is not None
                    else (c.max_coolant_c if c.max_coolant_c is not None else c.end_coolant_c)
                )
                if peak is not None:
                    peaks.append(peak)
                amb = c.weather_temp_c if c.weather_temp_c is not None else c.ambient_temp_c
                if amb is not None:
                    ambients.append(amb)

            details: dict[str, Any] = {"cycles_checked": 3}
            med_peak: float | None = None
            med_amb: float | None = None
            if peaks:
                med_peak = round(statistics.median(peaks), 1)
                details["peak_15m_coolant_c"] = peaks
                details["median_peak_15m_coolant_c"] = med_peak
            if ambients:
                med_amb = round(statistics.median(ambients), 1)
                details["ambient_temp_c"] = ambients
                details["median_ambient_temp_c"] = med_amb

            msg = "Engine failed to reach 80 °C within 15 min across 3 consecutive cold-start cycles"
            if med_peak is not None and med_amb is not None:
                msg += f" (median 15-min peak {med_peak:.0f} °C at {med_amb:.1f} °C / {med_amb * 9.0 / 5.0 + 32.0:.0f} °F ambient)."
            elif med_peak is not None:
                msg += f" (median 15-min peak {med_peak:.0f} °C)."
            elif med_amb is not None:
                msg += f" (at {med_amb:.1f} °C / {med_amb * 9.0 / 5.0 + 32.0:.0f} °F ambient)."
            else:
                msg += "."

            anomalies.append(
                HealthAnomaly(
                    anomaly_key="slow_warmup",
                    severity="warning",
                    title="Slow Thermostat Warmup Detected",
                    message=msg,
                    details=details,
                )
            )

    return anomalies


def _integrate_window_obd(
    points: Sequence[TelemetryReading],
    calibration_factor: float,
    tank_gallons: float,
    refuel_jump_pct: float,
) -> tuple[float, float, float, float | None]:
    """Integrate GPS miles, raw/calibrated MAF gallons, and fuel-% drop across a window."""
    if not points:
        return (0.0, 0.0, 0.0, None)

    obd_miles = 0.0
    raw_maf_gal = 0.0
    for i in range(1, len(points)):
        p0, p1 = points[i - 1], points[i]
        dt = (p1.timestamp - p0.timestamp).total_seconds()
        if dt <= 0.0 or dt > 60.0:
            continue
        obd_miles += _segment_distance_miles(p0, p1, dt)
        seg_raw = integrate_segment_fuel_gallons(p0, p1, calibration_factor=1.0, max_dt_seconds=60.0)
        if seg_raw is not None:
            raw_maf_gal += seg_raw

    cal_maf_gal = raw_maf_gal * calibration_factor

    # Exclude any end-of-window pump refuel jump from the fuel-level drop calculation.
    pre_refuel_points = list(points)
    if len(pre_refuel_points) >= 2:
        for i in range(len(pre_refuel_points) - 1, 0, -1):
            if (pre_refuel_points[i].fuel_pct - pre_refuel_points[i - 1].fuel_pct) >= refuel_jump_pct:
                pre_refuel_points = pre_refuel_points[:i]
                break

    fuel_drop_gal: float | None = None
    if len(pre_refuel_points) >= 2:
        head_pct = statistics.median(p.fuel_pct for p in pre_refuel_points[:3])
        tail_pct = statistics.median(p.fuel_pct for p in pre_refuel_points[-3:])
        drop_pct = head_pct - tail_pct
        if drop_pct > 0.0:
            fuel_drop_gal = round((drop_pct / 100.0) * tank_gallons, 3)

    return (round(obd_miles, 2), round(raw_maf_gal, 3), round(cal_maf_gal, 3), fuel_drop_gal)


def compute_refuel_obd_comparisons(
    refuels: Sequence[RefuelEvent],
    telemetry: Sequence[TelemetryReading],
    config: AppConfig,
    calibration_factor: float = 1.0,
) -> list[RefuelObdComparison]:
    """Compare each refuel (after the first) against OBD2 telemetry over that tank window."""
    sorted_refuels = sorted(refuels, key=lambda r: r.timestamp)
    if len(sorted_refuels) < 2:
        return []

    sorted_tel = sorted(telemetry, key=lambda r: r.timestamp)
    comparisons: list[RefuelObdComparison] = []

    for idx in range(1, len(sorted_refuels)):
        prev_refuel = sorted_refuels[idx - 1]
        curr = sorted_refuels[idx]
        t_start = prev_refuel.timestamp
        t_end = curr.timestamp

        win_tel = [r for r in sorted_tel if t_start <= r.timestamp <= t_end]
        trip_miles_meta = curr.metadata.get("trip_miles") if curr.metadata else None
        manual_trip_miles: float | None = (
            float(trip_miles_meta)
            if isinstance(trip_miles_meta, (int, float)) and float(trip_miles_meta) > 0.0
            else None
        )
        if (
            manual_trip_miles is None
            and curr.odometer is not None
            and prev_refuel.odometer is not None
            and curr.odometer > prev_refuel.odometer
        ):
            manual_trip_miles = round(curr.odometer - prev_refuel.odometer, 1)

        displayed_mpg_meta = curr.metadata.get("displayed_mpg") if curr.metadata else None
        displayed_mpg = (
            round(float(displayed_mpg_meta), 1)
            if isinstance(displayed_mpg_meta, (int, float)) and float(displayed_mpg_meta) > 0.0
            else None
        )

        manual_mpg = (
            round(manual_trip_miles / curr.gallons, 1)
            if manual_trip_miles is not None and curr.gallons > 0.0
            else None
        )
        manual_cost = (
            round(curr.total_cost_usd, 2)
            if curr.total_cost_usd is not None
            else round(curr.gallons * curr.price_per_gal, 2)
        )

        sample_count = len(win_tel)
        if sample_count < 2:
            comparisons.append(
                RefuelObdComparison(
                    refuel_timestamp=curr.timestamp,
                    window_start_utc=t_start,
                    station=curr.station,
                    card_used=curr.card_used,
                    is_full_tank=curr.is_full_tank,
                    manual_trip_miles=manual_trip_miles,
                    manual_odometer=curr.odometer,
                    manual_gallons=round(curr.gallons, 3),
                    manual_mpg=manual_mpg,
                    displayed_mpg=displayed_mpg,
                    manual_price_per_gal=round(curr.price_per_gal, 3),
                    manual_cost_usd=manual_cost,
                    obd_sample_count=sample_count,
                    coverage_status="No OBD2",
                )
            )
            continue

        obd_miles, raw_gal, cal_gal, fuel_drop_gal = _integrate_window_obd(
            win_tel,
            calibration_factor=calibration_factor,
            tank_gallons=config.vehicle.tank_gallons,
            refuel_jump_pct=config.alerts.refuel_jump_pct,
        )
        obd_mpg = round(obd_miles / cal_gal, 1) if cal_gal > 0.0 else None
        obd_cost = round(cal_gal * curr.price_per_gal, 2) if cal_gal > 0.0 else None

        miles_delta = (
            round(obd_miles - manual_trip_miles, 2)
            if manual_trip_miles is not None
            else None
        )
        gallons_delta = round(cal_gal - curr.gallons, 3) if cal_gal > 0.0 else None
        gallons_err_pct = (
            round(((cal_gal - curr.gallons) / curr.gallons) * 100.0, 2)
            if cal_gal > 0.0 and curr.gallons > 0.0
            else None
        )
        mpg_delta = (
            round(obd_mpg - manual_mpg, 1)
            if obd_mpg is not None and manual_mpg is not None
            else None
        )
        cost_delta = round(obd_cost - manual_cost, 2) if obd_cost is not None else None
        implied_cal = round(curr.gallons / raw_gal, 4) if raw_gal > 0.1 else None

        if manual_trip_miles is not None and manual_trip_miles > 0.0 and obd_miles < 0.80 * manual_trip_miles:
            coverage = "Partial OBD2"
        else:
            coverage = "Full OBD2"

        comparisons.append(
            RefuelObdComparison(
                refuel_timestamp=curr.timestamp,
                window_start_utc=t_start,
                station=curr.station,
                card_used=curr.card_used,
                is_full_tank=curr.is_full_tank,
                manual_trip_miles=manual_trip_miles,
                manual_odometer=curr.odometer,
                manual_gallons=round(curr.gallons, 3),
                manual_mpg=manual_mpg,
                displayed_mpg=displayed_mpg,
                manual_price_per_gal=round(curr.price_per_gal, 3),
                manual_cost_usd=manual_cost,
                obd_sample_count=sample_count,
                obd_miles=obd_miles,
                obd_raw_maf_gallons=raw_gal,
                obd_cal_maf_gallons=cal_gal,
                obd_fuel_level_drop_gallons=fuel_drop_gal,
                obd_mpg=obd_mpg,
                obd_est_cost_usd=obd_cost,
                miles_delta=miles_delta,
                gallons_delta=gallons_delta,
                gallons_error_pct=gallons_err_pct,
                mpg_delta=mpg_delta,
                cost_delta_usd=cost_delta,
                implied_calibration_factor=implied_cal,
                coverage_status=coverage,
            )
        )

    return comparisons


def compute_open_tank_obd_summary(
    refuels: Sequence[RefuelEvent],
    telemetry: Sequence[TelemetryReading],
    config: AppConfig,
    calibration_factor: float = 1.0,
    now: datetime | None = None,
) -> OpenTankObdSummary:
    """Summarize OBD2 miles and MAF fuel burned since the most recent refuel."""
    sorted_refuels = sorted(refuels, key=lambda r: r.timestamp)
    since = sorted_refuels[-1].timestamp if sorted_refuels else None
    until = ensure_utc(now) if now is not None else None
    pts = [
        r
        for r in sorted(telemetry, key=lambda r: r.timestamp)
        if (since is None or r.timestamp >= since)
        and (until is None or r.timestamp <= until)
    ]
    if len(pts) < 2:
        return OpenTankObdSummary(
            since_refuel_utc=since,
            obd_sample_count=len(pts),
        )
    obd_miles, raw_gal, cal_gal, _ = _integrate_window_obd(
        pts,
        calibration_factor=calibration_factor,
        tank_gallons=config.vehicle.tank_gallons,
        refuel_jump_pct=config.alerts.refuel_jump_pct,
    )
    obd_mpg = round(obd_miles / cal_gal, 1) if cal_gal > 0.0 else None
    return OpenTankObdSummary(
        since_refuel_utc=since,
        obd_sample_count=len(pts),
        obd_miles=obd_miles,
        obd_raw_maf_gallons=raw_gal,
        obd_cal_maf_gallons=cal_gal,
        obd_mpg=obd_mpg,
    )

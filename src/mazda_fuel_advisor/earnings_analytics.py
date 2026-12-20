"""Pure shift clustering, GPS mileage attribution, fuel/tax math, and dynamic $/hr."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Sequence
from zoneinfo import ZoneInfo

from mazda_fuel_advisor.config import AppConfig
from mazda_fuel_advisor.models import (
    CompanionSample,
    EarningsTransaction,
    ManualShiftMileage,
    ParsedWeeklyStatement,
    RefuelEvent,
    ShiftSummary,
    TelemetryReading,
    WeeklyEarningsReport,
    ensure_utc,
)
from mazda_fuel_advisor.telemetry import haversine_miles
from mazda_fuel_advisor.trip_analytics import (
    compute_calibration_factor,
    integrate_segment_fuel_gallons,
)

MIN_GPS_MILES_PER_DELIVERY = 1.0


def _gps_miles_plausible(miles: float, deliveries: int) -> bool:
    """Reject clearly incomplete GPS logs (e.g. 15 deliveries with only 1.15 GPS mi)."""
    return deliveries <= 0 or miles >= MIN_GPS_MILES_PER_DELIVERY * deliveries


def _refuel_net_cost(event: RefuelEvent, config: AppConfig) -> float:
    gross = (
        event.total_cost_usd
        if event.total_cost_usd is not None
        else event.gallons * event.price_per_gal
    )
    card = (event.card_used or "").lower()
    is_costco = (
        event.is_costco
        if event.is_costco is not None
        else ("costco" in event.station.lower())
    )
    rate = 0.0
    if card == "costco_visa":
        rate = (
            config.cards.costco_visa.costco_rate
            if is_costco
            else config.cards.costco_visa.other_gas_rate
        )
    elif card == "usaa_amex":
        rate = config.cards.usaa_amex.other_gas_rate
    elif card == "discover_it" and config.cards.discover_it.active_gas_quarter:
        rate = config.cards.discover_it.gas_rate
    return gross * (1.0 - rate)


def _raw_rolling_mpg(refuels: Sequence[RefuelEvent], config: AppConfig) -> float:
    odo_refuels = sorted(
        (r for r in refuels if r.odometer is not None),
        key=lambda r: r.timestamp,
    )
    if len(odo_refuels) < 2:
        return config.vehicle.baseline_mpg
    recent = odo_refuels[-(config.vehicle.mpg_window_fillups + 1) :]
    total_miles = 0.0
    total_gallons = 0.0
    for i in range(1, len(recent)):
        prev_odo = recent[i - 1].odometer or 0.0
        curr_odo = recent[i].odometer or 0.0
        gal = recent[i].gallons
        if curr_odo > prev_odo and gal > 0:
            seg_mpg = (curr_odo - prev_odo) / gal
            if 5.0 <= seg_mpg <= 60.0:
                total_miles += curr_odo - prev_odo
                total_gallons += gal
    if total_gallons <= 0.0:
        return config.vehicle.baseline_mpg
    return total_miles / total_gallons


def _resolve_irs_rate(week_start_local: str, config: AppConfig) -> float:
    rates = sorted(config.earnings.irs_mileage_rates, key=lambda r: r.effective_from)
    if not rates:
        return 0.725
    chosen = rates[0].rate_per_mile_usd
    for entry in rates:
        if entry.effective_from <= week_start_local:
            chosen = entry.rate_per_mile_usd
        else:
            break
    return chosen


def _cluster_shifts(
    transactions: Sequence[EarningsTransaction],
    shift_gap_minutes: float,
) -> list[dict]:
    order_txs = [
        t
        for t in transactions
        if t.event_type in {"delivery", "tip", "oip_insurance"}
    ]
    if not order_txs:
        return []

    by_event: dict[datetime, list[EarningsTransaction]] = {}
    for tx in order_txs:
        by_event.setdefault(tx.event_at, []).append(tx)

    orders = []
    max_order_lag = timedelta(hours=6)
    clamped_order_dur = timedelta(minutes=35)
    for event_at in sorted(by_event.keys()):
        group = by_event[event_at]
        raw_proc = max(t.processed_at for t in group)
        if (raw_proc - event_at) > max_order_lag or raw_proc < event_at:
            max_proc = event_at + clamped_order_dur
        else:
            max_proc = raw_proc
        oip_rows = sum(1 for t in group if t.event_type == "oip_insurance")
        deliv_rows = sum(1 for t in group if t.event_type == "delivery")
        base_usd = sum(t.earnings_usd for t in group if t.event_type == "delivery")
        tip_usd = sum(t.earnings_usd for t in group if t.event_type == "tip")
        gross = sum(t.earnings_usd for t in group)
        oip_usd = sum(abs(t.refund_expense_usd) for t in group if t.event_type == "oip_insurance")
        orders.append(
            {
                "event_at": event_at,
                "processed_at": max_proc,
                "delivery_count": max(oip_rows, 1),
                "dispatch_count": deliv_rows,
                "base_usd": base_usd,
                "tip_usd": tip_usd,
                "gross_usd": gross,
                "oip_usd": oip_usd,
            }
        )

    gap_limit = timedelta(minutes=shift_gap_minutes)
    shifts: list[dict] = []
    current = {
        "start_utc": orders[0]["event_at"],
        "end_utc": orders[0]["processed_at"],
        "orders": [orders[0]],
    }
    for order in orders[1:]:
        if (order["event_at"] - current["end_utc"]) <= gap_limit:
            current["end_utc"] = max(current["end_utc"], order["processed_at"])
            current["orders"].append(order)
        else:
            shifts.append(current)
            current = {
                "start_utc": order["event_at"],
                "end_utc": order["processed_at"],
                "orders": [order],
            }
    shifts.append(current)
    return shifts


def _compute_bookend_windows(
    shifts: Sequence[dict],
    segments: Sequence[dict],
    park_gap_minutes: float,
    bookend_max_minutes: float,
) -> list[tuple[datetime, datetime, datetime, datetime]]:
    """Return (pre_start, shift_start, shift_end, post_end) per shift."""
    park_gap = timedelta(minutes=park_gap_minutes)
    max_bookend = timedelta(minutes=bookend_max_minutes)
    windows: list[tuple[datetime, datetime, datetime, datetime]] = []

    for idx, shift in enumerate(shifts):
        s_start: datetime = shift["start_utc"]
        s_end: datetime = shift["end_utc"]
        prev_shift_end = shifts[idx - 1]["end_utc"] if idx > 0 else None
        next_shift_start = shifts[idx + 1]["start_utc"] if idx + 1 < len(shifts) else None

        pre_floor = s_start - max_bookend
        if prev_shift_end is not None:
            pre_floor = max(pre_floor, prev_shift_end)
        pre_start = s_start
        cursor = s_start
        for seg in reversed(segments):
            if seg["end"] > cursor:
                continue
            if seg["end"] < pre_floor:
                break
            if (cursor - seg["end"]) <= park_gap:
                pre_start = max(pre_floor, seg["start"])
                cursor = seg["start"]
            else:
                break

        post_ceil = s_end + max_bookend
        if next_shift_start is not None:
            post_ceil = min(post_ceil, next_shift_start)
        post_end = s_end
        cursor = s_end
        for seg in segments:
            if seg["start"] < cursor:
                continue
            if seg["start"] > post_ceil:
                break
            if (seg["start"] - cursor) <= park_gap:
                post_end = min(post_ceil, seg["end"])
                cursor = seg["end"]
            else:
                break

        windows.append((pre_start, s_start, s_end, post_end))
    return windows


def _telemetry_segment_miles(
    p0: TelemetryReading,
    p1: TelemetryReading,
    max_speed_gap_s: float = 60.0,
) -> float | None:
    """Return distance in miles between two telemetry points, integrating OBD2 speed when GPS is (0, 0)."""
    dt = (p1.timestamp - p0.timestamp).total_seconds()
    if dt <= 0.0:
        return None
    if (p0.lat == 0.0 and p0.lon == 0.0) or (p1.lat == 0.0 and p1.lon == 0.0):
        if dt <= max_speed_gap_s:
            return max(0.0, ((p0.speed_mph + p1.speed_mph) / 2.0) * (dt / 3600.0))
        return None
    dist = haversine_miles(p0.lat, p0.lon, p1.lat, p1.lon)
    if (dist / (dt / 3600.0)) > 120.0:
        return None
    return dist


def _build_telemetry_segments(
    sorted_tel: Sequence[TelemetryReading],
    park_gap: timedelta,
    calibration_factor: float = 1.0,
) -> list[dict]:
    segments: list[dict] = []
    for i in range(1, len(sorted_tel)):
        p0, p1 = sorted_tel[i - 1], sorted_tel[i]
        if (p1.timestamp - p0.timestamp) > park_gap:
            continue
        dist = _telemetry_segment_miles(p0, p1)
        if dist is None:
            continue
        mid = p0.timestamp + (p1.timestamp - p0.timestamp) / 2
        maf_gal = integrate_segment_fuel_gallons(
            p0,
            p1,
            calibration_factor=calibration_factor,
            max_dt_seconds=60.0,
        )
        segments.append(
            {
                "start": p0.timestamp,
                "end": p1.timestamp,
                "mid": mid,
                "miles": dist,
                "maf_gal": maf_gal,
            }
        )
    return segments


def _build_companion_segments(
    companion_samples: Sequence[CompanionSample],
    park_gap: timedelta,
) -> list[dict]:
    valid = [
        p
        for p in companion_samples
        if p.lat is not None
        and p.lon is not None
        and not (p.lat == 0.0 and p.lon == 0.0)
    ]
    valid.sort(key=lambda p: p.timestamp)
    segments: list[dict] = []
    for i in range(1, len(valid)):
        p0, p1 = valid[i - 1], valid[i]
        dt_td = p1.timestamp - p0.timestamp
        dt = dt_td.total_seconds()
        if dt <= 0.0 or dt_td > park_gap:
            continue
        dist = haversine_miles(float(p0.lat), float(p0.lon), float(p1.lat), float(p1.lon))  # type: ignore[arg-type]
        if (dist / (dt / 3600.0)) > 120.0:
            continue
        mid = p0.timestamp + dt_td / 2
        segments.append(
            {
                "start": p0.timestamp,
                "end": p1.timestamp,
                "mid": mid,
                "miles": dist,
                "maf_gal": None,
            }
        )
    return segments


def _build_tank_intervals(
    refuels: Sequence[RefuelEvent],
    segments: Sequence[dict],
    config: AppConfig,
) -> list[dict]:
    odo_refuels = sorted(
        (r for r in refuels if r.odometer is not None),
        key=lambda r: r.timestamp,
    )
    tanks: list[dict] = []
    for i in range(1, len(odo_refuels)):
        r0, r1 = odo_refuels[i - 1], odo_refuels[i]
        odo_miles = (r1.odometer or 0.0) - (r0.odometer or 0.0)
        if odo_miles <= 0 or r1.gallons <= 0:
            continue
        tank_mpg = odo_miles / r1.gallons
        if not (5.0 <= tank_mpg <= 60.0):
            continue
        tank_gps = sum(
            s["miles"]
            for s in segments
            if r0.timestamp <= s["mid"] <= r1.timestamp
        )
        coverage = (tank_gps / odo_miles) if odo_miles > 0 else 0.0
        scale = (odo_miles / tank_gps) if (0.80 <= coverage <= 1.25 and tank_gps > 0) else 1.0
        net_cost = _refuel_net_cost(r1, config)
        net_ppg = (net_cost / r1.gallons) if r1.gallons > 0 else config.ranking.fallback_price_per_gal
        tanks.append(
            {
                "start": r0.timestamp,
                "end": r1.timestamp,
                "scale": scale,
                "cost_per_mile": net_cost / odo_miles,
                "net_ppg": net_ppg,
            }
        )
    return tanks


def _classify_segments_into_shifts(
    shifts_raw: Sequence[dict],
    segments: Sequence[dict],
    tanks: Sequence[dict],
    open_tank_cost_per_mile: float,
    latest_net_ppg: float,
    period_start_utc: datetime,
    period_end_utc: datetime,
    park_gap_minutes: float,
    bookend_max_minutes: float,
    include_bookends_in_tax: bool,
    apply_tank_scale: bool = True,
) -> tuple[list[dict], float, bool]:
    bookends = _compute_bookend_windows(
        shifts_raw,
        segments,
        park_gap_minutes=park_gap_minutes,
        bookend_max_minutes=bookend_max_minutes,
    )
    shift_buckets = [
        {
            "active": 0.0,
            "deadhead": 0.0,
            "bookend": 0.0,
            "fuel": 0.0,
            "maf_fuel_usd": 0.0,
            "maf_segs": 0,
            "tax_segs": 0,
            "has_tel": False,
        }
        for _ in shifts_raw
    ]
    personal_miles = 0.0
    used_open_tank = False

    for seg in segments:
        mid: datetime = seg["mid"]
        bucket = "personal"
        owner_idx: int | None = None

        for s_idx, sh in enumerate(shifts_raw):
            if any(o["event_at"] <= mid <= o["processed_at"] for o in sh["orders"]):
                bucket = "active"
                owner_idx = s_idx
                break
            if sh["start_utc"] <= mid <= sh["end_utc"]:
                bucket = "deadhead"
                owner_idx = s_idx
                break

        if bucket == "personal":
            for s_idx, (pre_s, s_start, s_end, post_e) in enumerate(bookends):
                if (pre_s <= mid < s_start) or (s_end < mid <= post_e):
                    bucket = "bookend"
                    owner_idx = s_idx
                    break

        matched_tank = next(
            (t for t in tanks if t["start"] <= mid <= t["end"]), None
        )
        if matched_tank is not None:
            scaled_miles = seg["miles"] * (matched_tank["scale"] if apply_tank_scale else 1.0)
            fuel_usd = scaled_miles * matched_tank["cost_per_mile"]
        else:
            scaled_miles = seg["miles"]
            fuel_usd = scaled_miles * open_tank_cost_per_mile
            if owner_idx is not None:
                used_open_tank = True

        if owner_idx is not None:
            shift_buckets[owner_idx]["has_tel"] = True
            shift_buckets[owner_idx][bucket] += scaled_miles
            include_fuel = bucket in {"active", "deadhead"} or (
                bucket == "bookend" and include_bookends_in_tax
            )
            if include_fuel:
                shift_buckets[owner_idx]["fuel"] += fuel_usd
                shift_buckets[owner_idx]["tax_segs"] += 1
                if seg["maf_gal"] is not None:
                    ppg = matched_tank["net_ppg"] if matched_tank is not None else latest_net_ppg
                    shift_buckets[owner_idx]["maf_fuel_usd"] += seg["maf_gal"] * ppg
                    shift_buckets[owner_idx]["maf_segs"] += 1
        elif period_start_utc <= mid <= period_end_utc:
            personal_miles += scaled_miles

    return (shift_buckets, personal_miles, used_open_tank)


def compute_weekly_earnings_report(
    statement: ParsedWeeklyStatement,
    telemetry: Sequence[TelemetryReading],
    refuels: Sequence[RefuelEvent],
    config: AppConfig,
    manual_mileage: Sequence[ManualShiftMileage] = (),
    companion_samples: Sequence[CompanionSample] = (),
) -> WeeklyEarningsReport:
    """Compute shift clustering, 4-bucket GPS or manual mileage, fuel cost, and tax metrics."""
    shifts_raw = _cluster_shifts(
        statement.transactions,
        shift_gap_minutes=config.earnings.shift_gap_minutes,
    )
    irs_rate = _resolve_irs_rate(statement.week_start_local, config)

    # Distribute any non-order promo/adjustments proportionally or onto gross totals.
    shift_gross_sum = sum(
        sum(o["gross_usd"] for o in sh["orders"]) for sh in shifts_raw
    )
    extra_gross = round(statement.gross_earnings_usd - shift_gross_sum, 2)

    sorted_tel = sorted(telemetry, key=lambda r: r.timestamp)
    calibration = compute_calibration_factor(refuels, sorted_tel, config)
    park_gap = timedelta(minutes=config.earnings.park_gap_minutes)
    segments = _build_telemetry_segments(
        sorted_tel,
        park_gap=park_gap,
        calibration_factor=calibration.calibration_factor,
    )
    comp_segments = (
        _build_companion_segments(companion_samples, park_gap=park_gap)
        if companion_samples
        else []
    )

    tanks = _build_tank_intervals(refuels, segments, config)

    rolling_mpg = _raw_rolling_mpg(refuels, config)
    latest_refuel = max(refuels, key=lambda r: r.timestamp) if refuels else None
    if latest_refuel is not None:
        latest_net_ppg = _refuel_net_cost(latest_refuel, config) / latest_refuel.gallons
    else:
        latest_net_ppg = config.ranking.fallback_price_per_gal
    open_tank_cost_per_mile = latest_net_ppg / max(rolling_mpg, 1.0)

    shift_buckets, personal_miles, used_open_tank = _classify_segments_into_shifts(
        shifts_raw=shifts_raw,
        segments=segments,
        tanks=tanks,
        open_tank_cost_per_mile=open_tank_cost_per_mile,
        latest_net_ppg=latest_net_ppg,
        period_start_utc=statement.period_start_utc,
        period_end_utc=statement.period_end_utc,
        park_gap_minutes=config.earnings.park_gap_minutes,
        bookend_max_minutes=config.earnings.bookend_max_minutes,
        include_bookends_in_tax=config.earnings.include_bookends_in_tax,
        apply_tank_scale=True,
    )
    comp_buckets: list[dict] = []
    comp_personal_miles = 0.0
    comp_used_open = False
    if comp_segments:
        comp_buckets, comp_personal_miles, comp_used_open = _classify_segments_into_shifts(
            shifts_raw=shifts_raw,
            segments=comp_segments,
            tanks=tanks,
            open_tank_cost_per_mile=open_tank_cost_per_mile,
            latest_net_ppg=latest_net_ppg,
            period_start_utc=statement.period_start_utc,
            period_end_utc=statement.period_end_utc,
            park_gap_minutes=config.earnings.park_gap_minutes,
            bookend_max_minutes=config.earnings.bookend_max_minutes,
            include_bookends_in_tax=config.earnings.include_bookends_in_tax,
            apply_tank_scale=False,
        )

    has_shift_telemetry = False

    tz = ZoneInfo(config.vehicle.timezone)
    manual_by_key: dict[tuple[str, int], ManualShiftMileage] = {
        (m.shift_date_local, m.shift_index): m for m in manual_mileage
    }
    day_counts: dict[str, int] = {}

    shift_summaries: list[ShiftSummary] = []
    for idx, sh in enumerate(shifts_raw):
        active_hrs = max(
            0.0, (sh["end_utc"] - sh["start_utc"]).total_seconds() / 3600.0
        )
        shift_date_local = sh["start_utc"].astimezone(tz).date().isoformat()
        day_counts[shift_date_local] = day_counts.get(shift_date_local, 0) + 1
        day_idx = day_counts[shift_date_local]

        deliv_cnt = sum(o["delivery_count"] for o in sh["orders"])
        disp_cnt = sum(o["dispatch_count"] for o in sh["orders"])
        sh_base = round(sum(o["base_usd"] for o in sh["orders"]), 2)
        sh_tip = round(sum(o["tip_usd"] for o in sh["orders"]), 2)
        order_earn = round(sum(o["gross_usd"] for o in sh["orders"]), 2)
        sh_incentives = round(extra_gross, 2) if (idx == 0 and extra_gross != 0.0) else 0.0
        sh_gross = round(order_earn + sh_incentives, 2)
        sh_oip = sum(o["oip_usd"] for o in sh["orders"])

        sb = shift_buckets[idx]
        cb = comp_buckets[idx] if idx < len(comp_buckets) else None
        manual_entry = manual_by_key.get((shift_date_local, day_idx))
        if manual_entry is not None:
            mileage_source = "manual"
            act_m = dead_m = book_m = None
            core_m = round(manual_entry.miles, 2)
            tax_m = core_m
            mid_shift = sh["start_utc"] + (sh["end_utc"] - sh["start_utc"]) / 2
            matched_tank = next(
                (t for t in tanks if t["start"] <= mid_shift <= t["end"]), None
            )
            if matched_tank is not None:
                fuel_m = round(tax_m * matched_tank["cost_per_mile"], 2)
            else:
                fuel_m = round(tax_m * open_tank_cost_per_mile, 2)
            oip_est = None
        elif sb["has_tel"] and (sb["active"] + sb["deadhead"]) > 0.0 and _gps_miles_plausible(sb["active"] + sb["deadhead"], deliv_cnt):
            mileage_source = "gps"
            has_shift_telemetry = True
            act_m = round(sb["active"], 2)
            dead_m = round(sb["deadhead"], 2)
            book_m = round(sb["bookend"], 2)
            core_m = round(act_m + dead_m, 2)
            tax_m = round(
                core_m + (book_m if config.earnings.include_bookends_in_tax else 0.0), 2
            )
            tax_segs = int(sb["tax_segs"])
            maf_segs = int(sb["maf_segs"])
            if tax_segs > 0 and (maf_segs / tax_segs) >= 0.80:
                fuel_source = "obd_maf"
                fuel_m = round(sb["maf_fuel_usd"] * (tax_segs / maf_segs), 2)
            else:
                fuel_source = "tank_avg"
                fuel_m = round(sb["fuel"], 2)
            oip_est = None
        elif cb is not None and cb["has_tel"] and (cb["active"] + cb["deadhead"]) > 0.1 and _gps_miles_plausible(cb["active"] + cb["deadhead"], deliv_cnt):
            mileage_source = "companion_gps"
            has_shift_telemetry = True
            if comp_used_open:
                used_open_tank = True
            act_m = round(cb["active"], 2)
            dead_m = round(cb["deadhead"], 2)
            book_m = round(cb["bookend"], 2)
            core_m = round(act_m + dead_m, 2)
            tax_m = round(
                core_m + (book_m if config.earnings.include_bookends_in_tax else 0.0), 2
            )
            fuel_source = "tank_avg"
            fuel_m = round(cb["fuel"], 2)
            oip_est = None
        else:
            mileage_source = "none"
            fuel_source = "none"
            act_m = dead_m = book_m = core_m = tax_m = fuel_m = None
            oip_est = (
                round(sh_oip / config.earnings.oip_rate_per_mile_usd, 1)
                if sh_oip > 0
                else None
            )

        if manual_entry is not None:
            fuel_source = "tank_avg"

        cf_net = round(sh_gross - sh_oip - (fuel_m or 0.0), 2)
        cf_hr = round(cf_net / active_hrs, 2) if active_hrs > 0 else 0.0
        sh_dpm = round(order_earn / tax_m, 2) if (tax_m is not None and tax_m > 0.0) else None
        shift_summaries.append(
            ShiftSummary(
                shift_index=idx + 1,
                shift_date_local=shift_date_local,
                day_shift_index=day_idx,
                mileage_source=mileage_source,
                fuel_source=fuel_source,
                start_utc=sh["start_utc"],
                end_utc=sh["end_utc"],
                active_hours=round(active_hrs, 2),
                delivery_count=deliv_cnt,
                dispatch_count=disp_cnt,
                gross_earnings_usd=sh_gross,
                base_fare_usd=sh_base,
                tip_usd=sh_tip,
                order_earnings_usd=order_earn,
                incentives_usd=sh_incentives,
                oip_insurance_usd=round(sh_oip, 2),
                active_delivery_miles=act_m,
                in_shift_deadhead_miles=dead_m,
                shift_bookend_miles=book_m,
                delivery_miles_core=core_m,
                tax_deductible_miles=tax_m,
                oip_estimated_miles=oip_est,
                earnings_per_mile_usd=sh_dpm,
                net_fuel_cost_usd=fuel_m,
                cash_flow_net_usd=cf_net,
                cash_flow_net_per_hr=cf_hr,
            )
        )

    total_hours = round(sum(s.active_hours for s in shift_summaries), 2)
    total_deliveries = sum(s.delivery_count for s in shift_summaries)
    total_dispatches = sum(s.dispatch_count for s in shift_summaries)

    gps_sources = {"gps", "companion_gps"}
    has_any_mileage = any(s.mileage_source != "none" for s in shift_summaries)
    has_gps_mileage = any(s.mileage_source in gps_sources for s in shift_summaries)
    has_manual_mileage = any(s.mileage_source == "manual" for s in shift_summaries)
    missing_any_shift = any(s.mileage_source == "none" for s in shift_summaries)

    if has_any_mileage:
        if has_gps_mileage:
            act_tot: float | None = round(
                sum(s.active_delivery_miles or 0.0 for s in shift_summaries if s.mileage_source in gps_sources),
                2,
            )
            dead_tot: float | None = round(
                sum(s.in_shift_deadhead_miles or 0.0 for s in shift_summaries if s.mileage_source in gps_sources),
                2,
            )
            book_tot: float | None = round(
                sum(s.shift_bookend_miles or 0.0 for s in shift_summaries if s.mileage_source in gps_sources),
                2,
            )
            eff_personal = personal_miles if personal_miles > 0.0 else comp_personal_miles
            pers_tot: float | None = round(eff_personal, 2)
        else:
            act_tot = dead_tot = book_tot = pers_tot = None

        tax_miles = round(sum(s.tax_deductible_miles or 0.0 for s in shift_summaries), 2)
        net_fuel = round(sum(s.net_fuel_cost_usd or 0.0 for s in shift_summaries), 2)
        if missing_any_shift:
            oip_est_sum = sum(
                s.oip_estimated_miles or 0.0
                for s in shift_summaries
                if s.mileage_source == "none"
            )
            oip_est_tot = round(oip_est_sum, 1) if oip_est_sum > 0 else None
        else:
            oip_est_tot = None

        cf_net = round(
            statement.gross_earnings_usd - statement.oip_insurance_usd - net_fuel, 2
        )
        wear_cost = round(tax_miles * config.earnings.wear_cost_per_mile_usd, 2)
        econ_net = round(cf_net - wear_cost, 2)
        irs_ded = round(tax_miles * irs_rate, 2)
        if pers_tot is not None and (tax_miles + pers_tot) > 0:
            biz_pct: float | None = round((tax_miles / (tax_miles + pers_tot)) * 100.0, 1)
        else:
            biz_pct = None
        sched_c = round(
            statement.gross_earnings_usd - statement.oip_insurance_usd - irs_ded, 2
        )
        tax_res = round(max(0.0, sched_c) * config.earnings.tax_reserve_rate, 2)

        if has_manual_mileage and missing_any_shift:
            data_status = "partial_manual_mileage"
        elif has_manual_mileage and not has_gps_mileage:
            data_status = "manual_mileage"
        elif has_manual_mileage and has_gps_mileage:
            data_status = "mixed_gps_and_manual"
        elif used_open_tank:
            data_status = "open_tank_estimated_fuel"
        else:
            data_status = "complete"
    else:
        act_tot = dead_tot = book_tot = pers_tot = tax_miles = None
        net_fuel = wear_cost = econ_net = irs_ded = biz_pct = sched_c = tax_res = None
        oip_est_tot = (
            round(
                statement.oip_insurance_usd / config.earnings.oip_rate_per_mile_usd, 1
            )
            if statement.oip_insurance_usd > 0
            else None
        )
        cf_net = round(statement.gross_earnings_usd - statement.oip_insurance_usd, 2)
        data_status = "no_telemetry"

    cf_hr = round(cf_net / total_hours, 2) if total_hours > 0 else 0.0

    shift_fuel_sources = {s.fuel_source for s in shift_summaries if s.fuel_source != "none"}
    if not shift_fuel_sources:
        report_fuel_source = "none"
    elif shift_fuel_sources == {"obd_maf"}:
        report_fuel_source = "obd_maf"
    elif shift_fuel_sources == {"tank_avg"}:
        report_fuel_source = "tank_avg"
    else:
        report_fuel_source = "mixed"

    covered_shifts = [
        s for s in shift_summaries if s.tax_deductible_miles is not None and s.tax_deductible_miles > 0.0
    ]
    covered_miles = sum(s.tax_deductible_miles or 0.0 for s in covered_shifts)
    covered_order_earn = sum(s.order_earnings_usd for s in covered_shifts)
    report_dpm = round(covered_order_earn / covered_miles, 2) if covered_miles > 0.0 else None

    return WeeklyEarningsReport(
        week_start_utc=statement.week_start_utc,
        week_start_local=statement.week_start_local,
        period_start_utc=statement.period_start_utc,
        period_end_utc=statement.period_end_utc,
        source_filename=statement.source_filename,
        delivery_count=total_deliveries,
        dispatch_count=total_dispatches,
        shift_count=len(shift_summaries),
        active_hours=total_hours,
        gross_earnings_usd=statement.gross_earnings_usd,
        base_fare_usd=statement.base_fare_usd,
        tip_usd=statement.tip_usd,
        promo_other_earnings_usd=round(statement.promo_other_earnings_usd, 2),
        order_earnings_usd=round(statement.base_fare_usd + statement.tip_usd, 2),
        oip_insurance_usd=statement.oip_insurance_usd,
        ending_balance_usd=statement.ending_balance_usd,
        has_telemetry=has_shift_telemetry,
        fuel_source=report_fuel_source,
        active_delivery_miles=act_tot,
        in_shift_deadhead_miles=dead_tot,
        shift_bookend_miles=book_tot,
        personal_miles=pers_tot,
        tax_deductible_miles=tax_miles,
        oip_estimated_miles=oip_est_tot,
        earnings_per_mile_usd=report_dpm,
        net_fuel_cost_usd=net_fuel,
        cash_flow_net_usd=cf_net,
        cash_flow_net_per_hr=cf_hr,
        wear_cost_usd=wear_cost,
        economic_net_usd=econ_net,
        irs_rate_per_mile_usd=irs_rate,
        irs_mileage_deduction_usd=irs_ded,
        business_use_pct=biz_pct,
        actual_business_fuel_usd=net_fuel,
        schedule_c_net_profit_usd=sched_c,
        estimated_tax_reserve_usd=tax_res,
        data_status=data_status,
        shifts=shift_summaries,
    )


def compute_dynamic_hourly_time_value(
    reports: Sequence[WeeklyEarningsReport],
    as_of: datetime,
    config: AppConfig,
) -> float:
    """Compute clamped rolling N-day cash-flow net $/hr for gas-stop time valuation."""
    dyn = config.earnings.dynamic_time_value
    fallback = config.ranking.hourly_time_value_usd
    if not dyn.enabled:
        return fallback

    as_of_utc = ensure_utc(as_of)
    cutoff = as_of_utc - timedelta(days=dyn.rolling_days)

    total_net = 0.0
    total_hours = 0.0
    for report in reports:
        for shift in report.shifts:
            if shift.end_utc >= cutoff and shift.start_utc <= as_of_utc:
                total_net += shift.cash_flow_net_usd
                total_hours += shift.active_hours

    if total_hours < dyn.min_shift_hours or total_hours <= 0.0:
        return fallback

    raw_rate = total_net / total_hours
    clamped = max(dyn.min_usd_per_hr, min(dyn.max_usd_per_hr, raw_rate))
    return round(clamped, 2)


def compute_order_mileage_map(
    statements: Sequence[ParsedWeeklyStatement],
    telemetry: Sequence[TelemetryReading],
    companion_samples: Sequence[CompanionSample],
    refuels: Sequence[RefuelEvent],
    config: AppConfig,
    valid_order_events: set[datetime] | None = None,
) -> dict[datetime, float]:
    """Attribute non-overlapping GPS shift miles (active + deadhead) to individual orders."""
    park_gap = timedelta(minutes=config.earnings.park_gap_minutes)
    sorted_tel = sorted(telemetry, key=lambda r: r.timestamp)
    tel_segments = _build_telemetry_segments(sorted_tel, park_gap=park_gap)
    comp_segments = (
        _build_companion_segments(companion_samples, park_gap=park_gap)
        if companion_samples
        else []
    )
    tanks = _build_tank_intervals(refuels, tel_segments, config)

    def _scaled_seg_miles(seg: dict, apply_scale: bool) -> float:
        if not apply_scale:
            return float(seg["miles"])
        mid = seg["mid"]
        matched_tank = next((t for t in tanks if t["start"] <= mid <= t["end"]), None)
        if matched_tank is not None:
            return float(seg["miles"]) * float(matched_tank["scale"])
        return float(seg["miles"])

    order_miles: dict[datetime, float] = {}
    for stmt in statements:
        shifts_raw = _cluster_shifts(
            stmt.transactions,
            shift_gap_minutes=config.earnings.shift_gap_minutes,
        )
        for sh in shifts_raw:
            s_start, s_end = sh["start_utc"], sh["end_utc"]
            t_sh = [
                (s["mid"], _scaled_seg_miles(s, apply_scale=True))
                for s in tel_segments
                if s_start <= s["mid"] <= s_end
            ]
            c_sh = [
                (s["mid"], _scaled_seg_miles(s, apply_scale=False))
                for s in comp_segments
                if s_start <= s["mid"] <= s_end
            ]
            if sum(m for _, m in t_sh) > 0.5:
                segs_use = t_sh
            elif sum(m for _, m in c_sh) > 0.5:
                segs_use = c_sh
            else:
                continue

            ords = [
                o
                for o in sh["orders"]
                if (
                    o["event_at"] in valid_order_events
                    if valid_order_events is not None
                    else o["gross_usd"] > 0.0
                )
            ]
            if not ords:
                continue

            ord_mi = [0.0] * len(ords)
            for mid, seg_mi in segs_use:
                active = [
                    i
                    for i, o in enumerate(ords)
                    if o["event_at"] <= mid <= o["processed_at"]
                ]
                if active:
                    share = seg_mi / len(active)
                    for i in active:
                        ord_mi[i] += share
                else:
                    nxt = next(
                        (i for i, o in enumerate(ords) if o["event_at"] > mid),
                        len(ords) - 1,
                    )
                    ord_mi[nxt] += seg_mi

            for i, o in enumerate(ords):
                if ord_mi[i] > 0.0:
                    order_miles[o["event_at"]] = round(ord_mi[i], 2)

    return order_miles

"""Pure Uber Driver offer text parsing and return-deadhead $/mi evaluation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import re
from typing import Any, Sequence
import unicodedata
from zoneinfo import ZoneInfo

from mazda_fuel_advisor.config import DeliveryHubConfig, OfferAdvisorConfig
from mazda_fuel_advisor.models import OfferEvaluation
from mazda_fuel_advisor.telemetry import haversine_miles

_PAYOUT_RE = re.compile(r"\$\s*(\d+(?:\.\d{1,2})?)")
_MILES_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:mi|miles?)\b", re.IGNORECASE)
_HOURS_MINUTES_RE = re.compile(
    r"(\d+)\s*(?:hr|hrs|hour|hours)\s*(?:(\d+)\s*(?:min|mins|minutes?))?\b",
    re.IGNORECASE,
)
_MINUTES_RE = re.compile(r"(\d+)\s*(?:min|mins|minutes?)\b", re.IGNORECASE)
_CITY_CONTINUATION_RE = re.compile(r"^[A-Za-z][A-Za-z.\s,'-]{1,40}(?:\d{5})?$")
_NON_ADDRESS_CONTINUATION_HINTS = (
    "accept",
    "decline",
    "exclusive",
    "customer verification",
    "guaranteed",
    "dropoffs",
    "dropoff",
    "total",
)
_ADDRESS_HINT_RE = re.compile(
    r"(?:&|,\s*[A-Z]{2}\b|\b(?:Rd|Road|St|Street|Ave|Avenue|Blvd|Boulevard|Dr|Drive|Ln|Lane|Ct|Court|Way|Pkwy|Parkway|Hwy|Highway|Pike|Cir|Circle|Pl|Place)\b)",
    re.IGNORECASE,
)


def _clean_offer_node(raw: str) -> str:
    stripped = "".join(ch for ch in str(raw) if unicodedata.category(ch) != "Cf")
    return " ".join(stripped.split())


def parse_offer_text_nodes(nodes: Sequence[str]) -> dict[str, Any]:
    """Extract payout, offered miles, estimated minutes, and dropoff hint from raw UI text nodes."""
    payout_usd: float | None = None
    offer_miles: float | None = None
    est_minutes: int | None = None
    dropoff_hint: str | None = None

    cleaned = [txt for raw in nodes if (txt := _clean_offer_node(raw))]
    i = 0
    while i < len(cleaned):
        text = cleaned[i]
        if payout_usd is None:
            m_pay = _PAYOUT_RE.search(text)
            if m_pay:
                val = float(m_pay.group(1))
                if val > 0.0:
                    payout_usd = round(val, 2)
        if offer_miles is None:
            m_mi = _MILES_RE.search(text)
            if m_mi:
                val = float(m_mi.group(1))
                if val > 0.0:
                    offer_miles = round(val, 2)
        if est_minutes is None:
            m_hm = _HOURS_MINUTES_RE.search(text)
            if m_hm:
                hrs = int(m_hm.group(1))
                mins = int(m_hm.group(2) or 0)
                total = hrs * 60 + mins
                if total > 0:
                    est_minutes = total
            else:
                m_min = _MINUTES_RE.search(text)
                if m_min:
                    val = int(m_min.group(1))
                    if val > 0:
                        est_minutes = val
        if _ADDRESS_HINT_RE.search(text) and not _PAYOUT_RE.search(text):
            stitched = text
            if stitched.endswith(",") and i + 1 < len(cleaned):
                nxt = cleaned[i + 1]
                nxt_lower = nxt.lower()
                is_continuation = (
                    not _PAYOUT_RE.search(nxt)
                    and _CITY_CONTINUATION_RE.match(nxt) is not None
                    and not any(hint in nxt_lower for hint in _NON_ADDRESS_CONTINUATION_HINTS)
                )
                if is_continuation:
                    stitched = f"{stitched} {nxt}"
                    i += 1
            dropoff_hint = stitched
        i += 1

    return {
        "payout_usd": payout_usd,
        "offer_miles": offer_miles,
        "est_minutes": est_minutes,
        "dropoff_hint": dropoff_hint,
    }


def evaluate_offer(
    *,
    payout_usd: float,
    offer_miles: float,
    dropoff_lat: float | None,
    dropoff_lon: float | None,
    config: OfferAdvisorConfig,
    current_ar_pct: float | None = None,
) -> OfferEvaluation:
    """Compute effective round-trip $/mi including deadhead return to the configured staging hub."""
    if dropoff_lat is not None and dropoff_lon is not None:
        raw_ret = (
            haversine_miles(
                dropoff_lat,
                dropoff_lon,
                config.staging_lat,
                config.staging_lon,
            )
            * config.return_road_factor
        )
        return_deadhead = round(max(0.0, raw_ret - config.staging_free_radius_miles), 2)
    else:
        return_deadhead = 0.0

    total_miles = round(offer_miles + return_deadhead, 2)
    card_dpm = round(payout_usd / offer_miles, 2) if offer_miles > 0.0 else 0.0
    eff_dpm = round(payout_usd / total_miles, 2) if total_miles > 0.0 else 0.0

    if eff_dpm < config.floor_usd_per_mile:
        verdict = "SKIP"
    elif eff_dpm >= config.target_usd_per_mile:
        verdict = "TAKE"
    else:
        verdict = "BORDERLINE"

    ret_part = f"+{return_deadhead:.1f} mi ret" if return_deadhead > 0.0 else "in-zone"
    banner = f"{verdict} ${eff_dpm:.2f}/mi (${payout_usd:.2f} | {offer_miles:.1f} {ret_part})"
    if verdict == "BORDERLINE" and current_ar_pct is not None:
        cushion = current_ar_pct - config.min_acceptance_rate_pct
        banner = f"{banner} | AR {cushion:+.0f}%"

    return OfferEvaluation(
        payout_usd=round(payout_usd, 2),
        offer_miles=round(offer_miles, 2),
        return_deadhead_miles=return_deadhead,
        total_miles=total_miles,
        card_usd_per_mile=card_dpm,
        effective_usd_per_mile=eff_dpm,
        verdict=verdict,
        banner_text=banner,
    )


@dataclass(frozen=True)
class AreaStats:
    """Historical performance near a dropoff area and time-of-day block."""

    order_count: int
    avg_usd_per_mile: float | None = None
    tip_rate_pct: float | None = None


def query_nearby_area_stats(
    store: Any,
    dropoff_lat: float | None,
    dropoff_lon: float | None,
    now_utc: datetime,
    *,
    radius_miles: float = 4.0,
    config: Any | None = None,
) -> AreaStats | None:
    """Summarize historical order_tags near (dropoff_lat, dropoff_lon) for context."""
    if dropoff_lat is None or dropoff_lon is None:
        return None
    tags = store.list_order_tags()
    nearby = [
        t
        for t in tags
        if t.dropoff_lat is not None
        and t.dropoff_lon is not None
        and haversine_miles(dropoff_lat, dropoff_lon, t.dropoff_lat, t.dropoff_lon) <= radius_miles
    ]
    if not nearby:
        return None
    tipped = sum(1 for t in nearby if t.tip_usd > 0.0)

    avg_dpm: float | None = None
    if config is not None:
        from mazda_fuel_advisor.order_tagging import build_order_mileage_lookup

        mileage_lookup = build_order_mileage_lookup(store, config)
        covered_orders = 0
        covered_payout = 0.0
        covered_miles = 0.0
        for t in nearby:
            miles = mileage_lookup.get(t.order_event_at)
            if miles is not None and miles > 0.0:
                covered_orders += 1
                covered_payout += float(t.base_fare_usd) + float(t.tip_usd)
                covered_miles += float(miles)
        if covered_orders >= 3 and covered_miles > 0.0:
            avg_dpm = round(covered_payout / covered_miles, 2)

    return AreaStats(
        order_count=len(nearby),
        avg_usd_per_mile=avg_dpm,
        tip_rate_pct=round((tipped / len(nearby)) * 100.0, 1),
    )


def _deadhead_to_point(
    lat1: float,
    lon1: float,
    lat2: float,
    lon2: float,
    road_factor: float,
    free_radius_miles: float,
) -> float:
    raw_ret = haversine_miles(lat1, lon1, lat2, lon2) * road_factor
    return round(max(0.0, raw_ret - free_radius_miles), 2)


def _hub_is_active(hub: DeliveryHubConfig, arrival_local: datetime, buffer_hours: float = 0.5) -> bool:
    if hub.active_all_hours:
        return True
    hr = arrival_local.hour + arrival_local.minute / 60.0
    if hr < 6.0:
        service_day = (arrival_local - timedelta(days=1)).weekday()
        service_hr = hr + 24.0
    else:
        service_day = arrival_local.weekday()
        service_hr = hr
    is_weekend_night = service_day in (4, 5)
    close_hr = hub.weekend_close_hour if is_weekend_night else hub.weekday_close_hour
    return (service_hr + buffer_hours) <= close_hr


def evaluate_contextual_offer(
    *,
    payout_usd: float,
    offer_miles: float,
    dropoff_lat: float | None,
    dropoff_lon: float | None,
    config: OfferAdvisorConfig,
    now_utc: datetime,
    est_minutes: int | None = None,
    shift_end_utc: datetime | None = None,
    home_lat: float | None = None,
    home_lon: float | None = None,
    area_stats: AreaStats | None = None,
    current_ar_pct: float | None = None,
    timezone_name: str = "America/New_York",
) -> OfferEvaluation:
    """Context-aware offer evaluation factoring active secondary hubs, shift end, home, and area history."""
    if dropoff_lat is None or dropoff_lon is None:
        ev = evaluate_offer(
            payout_usd=payout_usd,
            offer_miles=offer_miles,
            dropoff_lat=None,
            dropoff_lon=None,
            config=config,
            current_ar_pct=current_ar_pct,
        )
        return ev.model_copy(update={"strategy": "card_only"})

    tz = ZoneInfo(timezone_name)
    arrival_utc = now_utc + timedelta(minutes=est_minutes or 20)
    arrival_local = arrival_utc.astimezone(tz)
    mins_left: float | None = None
    if shift_end_utc is not None:
        mins_left = (shift_end_utc - arrival_utc).total_seconds() / 60.0

    strategy = "return_primary"
    recommended_hub: str | None = None
    note_parts: list[str] = []

    if (
        mins_left is not None
        and mins_left <= config.end_of_shift_home_minutes
        and home_lat is not None
        and home_lon is not None
    ):
        strategy = "head_home"
        return_deadhead = _deadhead_to_point(
            dropoff_lat,
            dropoff_lon,
            home_lat,
            home_lon,
            config.return_road_factor,
            config.staging_free_radius_miles,
        )
        if return_deadhead == 0.0:
            note_parts.append("toward home")
        else:
            note_parts.append(f"+{return_deadhead:.1f} mi home")
    else:
        matched_hub: tuple[DeliveryHubConfig, float] | None = None
        for hub in config.delivery_hubs:
            dist = haversine_miles(dropoff_lat, dropoff_lon, hub.lat, hub.lon)
            if dist <= hub.radius_miles:
                if matched_hub is None or dist < matched_hub[1]:
                    matched_hub = (hub, dist)

        primary_return = _deadhead_to_point(
            dropoff_lat,
            dropoff_lon,
            config.staging_lat,
            config.staging_lon,
            config.return_road_factor,
            config.staging_free_radius_miles,
        )

        if matched_hub is not None:
            hub, dist_to_hub = matched_hub
            can_stay = (
                not hub.is_primary
                and _hub_is_active(hub, arrival_local)
                and (mins_left is None or mins_left >= config.min_stay_minutes_left)
            )
            if can_stay:
                strategy = "stay_hub"
                recommended_hub = hub.name
                poor_zone = (
                    area_stats is not None
                    and area_stats.order_count >= 5
                    and area_stats.avg_usd_per_mile is not None
                    and area_stats.avg_usd_per_mile < config.floor_usd_per_mile
                )
                if poor_zone:
                    return_deadhead = round(primary_return * 0.5, 2)
                    note_parts.append(f"weak {hub.name}")
                else:
                    rem_orders = max(
                        2.0,
                        ((mins_left if mins_left is not None else 120.0) / 60.0)
                        * config.expected_orders_per_hour,
                    )
                    hub_to_primary = _deadhead_to_point(
                        hub.lat,
                        hub.lon,
                        config.staging_lat,
                        config.staging_lon,
                        config.return_road_factor,
                        config.staging_free_radius_miles,
                    )
                    local_reposition = max(0.0, dist_to_hub * config.return_road_factor - 1.0)
                    return_deadhead = round(local_reposition + (hub_to_primary / rem_orders), 2)
                    if (
                        area_stats is not None
                        and area_stats.order_count >= 5
                        and area_stats.avg_usd_per_mile is not None
                        and area_stats.avg_usd_per_mile >= config.target_usd_per_mile
                    ):
                        note_parts.append(f"stay {hub.name} (strong)")
                    else:
                        note_parts.append(f"stay {hub.name}")
            else:
                return_deadhead = primary_return
        else:
            return_deadhead = primary_return

    total_miles = round(offer_miles + return_deadhead, 2)
    card_dpm = round(payout_usd / offer_miles, 2) if offer_miles > 0.0 else 0.0
    eff_dpm = round(payout_usd / total_miles, 2) if total_miles > 0.0 else 0.0

    if eff_dpm < config.floor_usd_per_mile:
        verdict = "SKIP"
    elif eff_dpm >= config.target_usd_per_mile:
        verdict = "TAKE"
    else:
        verdict = "BORDERLINE"

    if strategy == "head_home":
        core_part = f"{offer_miles:.1f} mi, {note_parts[0]}"
    elif strategy == "stay_hub":
        core_part = f"{offer_miles:.1f} mi, {note_parts[0]}"
    elif return_deadhead > 0.0:
        core_part = f"{offer_miles:.1f} +{return_deadhead:.1f} mi ret"
    else:
        core_part = f"{offer_miles:.1f} in-zone"

    if mins_left is not None and mins_left > 0:
        if mins_left >= 60:
            core_part = f"{core_part} • {mins_left / 60.0:.1f}h left"
        else:
            core_part = f"{core_part} • {int(round(mins_left))}m left"

    banner = f"{verdict} ${eff_dpm:.2f}/mi (${payout_usd:.2f} | {core_part})"
    if verdict == "BORDERLINE" and current_ar_pct is not None:
        cushion = current_ar_pct - config.min_acceptance_rate_pct
        banner = f"{banner} | AR {cushion:+.0f}%"

    return OfferEvaluation(
        payout_usd=round(payout_usd, 2),
        offer_miles=round(offer_miles, 2),
        return_deadhead_miles=return_deadhead,
        total_miles=total_miles,
        card_usd_per_mile=card_dpm,
        effective_usd_per_mile=eff_dpm,
        verdict=verdict,
        banner_text=banner,
        strategy=strategy,
        recommended_hub=recommended_hub,
        minutes_left_in_shift=int(round(mins_left)) if mins_left is not None else None,
    )

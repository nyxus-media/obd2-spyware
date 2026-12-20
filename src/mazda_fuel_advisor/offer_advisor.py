"""Pure Uber Driver offer text parsing and return-deadhead $/mi evaluation."""

from __future__ import annotations

import re
from typing import Any, Sequence

from mazda_fuel_advisor.config import OfferAdvisorConfig
from mazda_fuel_advisor.models import OfferEvaluation
from mazda_fuel_advisor.telemetry import haversine_miles

_PAYOUT_RE = re.compile(r"\$\s*(\d+(?:\.\d{1,2})?)")
_MILES_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:mi|miles?)\b", re.IGNORECASE)
_MINUTES_RE = re.compile(r"(\d+)\s*(?:min|mins|minutes?)\b", re.IGNORECASE)
_ADDRESS_HINT_RE = re.compile(
    r"(?:&|,\s*[A-Z]{2}\b|\b(?:Rd|Road|St|Street|Ave|Avenue|Blvd|Boulevard|Dr|Drive|Ln|Lane|Ct|Court|Way|Pkwy|Parkway|Hwy|Highway|Pike|Cir|Circle|Pl|Place)\b)",
    re.IGNORECASE,
)


def parse_offer_text_nodes(nodes: Sequence[str]) -> dict[str, Any]:
    """Extract payout, offered miles, estimated minutes, and dropoff hint from raw UI text nodes."""
    payout_usd: float | None = None
    offer_miles: float | None = None
    est_minutes: int | None = None
    dropoff_hint: str | None = None

    for raw in nodes:
        text = " ".join(str(raw).split())
        if not text:
            continue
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
            m_min = _MINUTES_RE.search(text)
            if m_min:
                val = int(m_min.group(1))
                if val > 0:
                    est_minutes = val
        if _ADDRESS_HINT_RE.search(text) and not _PAYOUT_RE.search(text):
            dropoff_hint = text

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

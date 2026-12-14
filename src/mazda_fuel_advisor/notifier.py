"""ntfy push notification payload builder and HTTP delivery adapter."""

from __future__ import annotations

from typing import Protocol, Sequence

import httpx

from mazda_fuel_advisor.config import AppConfig
from mazda_fuel_advisor.models import (
    AlertLevel,
    HealthAnomaly,
    NtfyPayload,
    RankedStation,
    TelemetryEvaluation,
    WeeklyEarningsReport,
)

_CARD_LABELS = {
    "costco_visa": "Costco Anywhere Visa",
    "usaa_amex": "USAA Cashback Amex",
    "discover_it": "Discover it",
}


class Notifier(Protocol):
    """Seam for dispatching push notifications."""

    async def send(self, payload: NtfyPayload) -> None: ...


def _card_display(card_id: str, rate: float) -> str:
    label = _CARD_LABELS.get(card_id, card_id)
    return f"{label} ({int(round(rate * 100))}%)"


def build_notification(
    evaluation: TelemetryEvaluation,
    ranked_stations: Sequence[RankedStation],
    config: AppConfig,
) -> NtfyPayload:
    """Build an actionable ntfy notification for LOW, CRITICAL, or Costco closing alerts."""
    fuel_str = f"{evaluation.smoothed_fuel_pct:.0f}%"
    range_str = f"{evaluation.estimated_range_miles:.0f} mi"

    is_critical = evaluation.new_state.level == AlertLevel.CRITICAL
    priority = 5 if is_critical else 4
    prefix = "CRITICAL FUEL" if is_critical else "Low Fuel"
    tags = ["rotating_light", "fuelpump"] if is_critical else ["fuelpump"]

    if evaluation.opportunity_station_id is not None and ranked_stations:
        top = ranked_stations[0]
        mins = evaluation.opportunity_minutes_to_close or 0
        title = f"Costco Closes in {mins}m - {fuel_str} Fuel ({range_str})"
        est_tag = " (est.)" if top.price_is_estimated else ""
        body = (
            f"{top.name} ({top.address})\n"
            f"Detour: {top.detour_miles:.1f} mi (~{top.detour_minutes:.0f} min) | "
            f"Est. fill: {top.estimated_fill_gallons:.1f} gal\n"
            f"Net: ${top.net_price_per_gal:.2f}/gal{est_tag} | "
            f"Tap {_card_display(top.recommended_card, top.cash_back_rate)}"
        )
        priority = 3
        tags = ["fuelpump", "clock"]
        click_url = top.navigation_url
        actions = f"view, Navigate in Maps, {top.navigation_url}, clear=true"
    elif ranked_stations:
        top = ranked_stations[0]
        title = f"{prefix}: {fuel_str} ({range_str}) -> {top.name}"
        est_tag = " (est.)" if top.price_is_estimated else ""
        body = (
            f"{top.name} - {top.address}\n"
            f"Pump: ${top.pump_price_per_gal:.2f}/gal{est_tag} | "
            f"Net: ${top.net_price_per_gal:.2f}/gal\n"
            f"Card: {_card_display(top.recommended_card, top.cash_back_rate)}\n"
            f"Detour: +{top.detour_miles:.1f} mi ({top.detour_minutes:.0f} min drive"
            + (f" + {top.wait_minutes:.0f} min line" if top.wait_minutes > 0 else "")
            + f") | Est. total: ${top.total_effective_cost_usd:.2f}"
        )
        click_url = top.navigation_url
        actions = f"view, Navigate in Maps, {top.navigation_url}, clear=true"
    else:
        title = f"{prefix}: {fuel_str} ({range_str})"
        body = (
            "No open gas stations matched your route corridor. "
            "Check Google Maps nearby when parked."
        )
        click_url = None
        actions = None

    headers: dict[str, str] = {
        "Title": title,
        "Priority": str(priority),
        "Tags": ",".join(tags),
    }
    if click_url:
        headers["Click"] = click_url
    if actions:
        headers["Actions"] = actions

    return NtfyPayload(
        title=title,
        body=body,
        priority=priority,
        tags=tags,
        click_url=click_url,
        actions=actions,
        headers=headers,
    )


class NtfyNotifier:
    """HTTP adapter for pushing notifications to an ntfy topic."""

    def __init__(
        self,
        base_url: str,
        topic: str,
        token: str = "",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._topic = topic.lstrip("/")
        self._token = token
        self._http_client = http_client

    async def send(self, payload: NtfyPayload) -> None:
        if not self._topic:
            return
        url = f"{self._base_url}/{self._topic}"
        headers = dict(payload.headers)
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"

        if self._http_client is not None:
            resp = await self._http_client.post(
                url, content=payload.body.encode("utf-8"), headers=headers
            )
        else:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    url, content=payload.body.encode("utf-8"), headers=headers
                )
        resp.raise_for_status()


def build_weekly_earnings_notification(
    report: WeeklyEarningsReport,
    config: AppConfig,
) -> NtfyPayload:
    """Build a concise ntfy weekly Uber Eats earnings & tax digest."""
    title = (
        f"Uber Eats Week {report.week_start_local}: "
        f"${report.cash_flow_net_usd:.2f} net (${report.cash_flow_net_per_hr:.2f}/hr)"
    )
    lines = [
        f"Gross: ${report.gross_earnings_usd:.2f} "
        f"(Base ${report.base_fare_usd:.2f} + Tip ${report.tip_usd:.2f}) | OIP -${report.oip_insurance_usd:.2f}",
        f"{report.delivery_count} deliveries across {report.shift_count} shift(s) ({report.active_hours:.2f} hrs)",
    ]
    if report.tax_deductible_miles is not None:
        lines.append(
            f"Delivery mi: {report.tax_deductible_miles:.1f} | "
            f"Fuel: -${report.net_fuel_cost_usd:.2f} | "
            f"Econ net: ${report.economic_net_usd:.2f}"
        )
        lines.append(
            f"IRS ded: ${report.irs_mileage_deduction_usd:.2f} | "
            f"Est. tax reserve: ${report.estimated_tax_reserve_usd:.2f}"
        )
    else:
        oip_ref = (
            f" (~{report.oip_estimated_miles:.1f} mi OIP ref)"
            if report.oip_estimated_miles is not None
            else ""
        )
        lines.append(f"GPS telemetry: none yet{oip_ref}")

    body = "\n".join(lines)
    tags = ["moneybag", "car"]
    headers = {
        "Title": title,
        "Priority": "3",
        "Tags": ",".join(tags),
    }
    return NtfyPayload(
        title=title,
        body=body,
        priority=3,
        tags=tags,
        headers=headers,
    )


def build_health_notification(anomaly: HealthAnomaly) -> NtfyPayload:
    """Build an ntfy push payload for a persistent vehicle-health anomaly."""
    is_critical = anomaly.severity.lower() == "critical"
    priority = 5 if is_critical else 4
    tags = ["rotating_light", "car"] if is_critical else ["warning", "car"]
    headers = {
        "Title": anomaly.title,
        "Priority": str(priority),
        "Tags": ",".join(tags),
    }
    return NtfyPayload(
        title=anomaly.title,
        body=anomaly.message,
        priority=priority,
        tags=tags,
        headers=headers,
    )

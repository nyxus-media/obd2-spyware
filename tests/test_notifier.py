"""Tests for ntfy notification builder and HTTP adapter."""

from __future__ import annotations

from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.models import (
    AlertLevel,
    AlertState,
    RankedStation,
    TelemetryEvaluation,
)
from mazda_fuel_advisor.notifier import build_notification


def _sample_station(
    name: str = "Costco Gas - Sample",
    is_costco: bool = True,
    price_is_estimated: bool = True,
    card: str = "costco_visa",
    rate: float = 0.05,
) -> RankedStation:
    return RankedStation(
        place_id="pinned_costco_sample",
        name=name,
        address="100 Main St, Springfield, IL 62701",
        lat=39.2905,
        lon=-89.5155,
        is_costco=is_costco,
        pump_price_per_gal=2.84,
        price_is_estimated=price_is_estimated,
        cash_back_rate=rate,
        recommended_card=card,
        net_price_per_gal=2.698,
        detour_miles=1.2,
        detour_minutes=2.9,
        wait_minutes=5.0 if is_costco else 0.0,
        detour_fuel_cost_usd=0.13,
        detour_time_cost_usd=2.63,
        estimated_fill_gallons=10.8,
        total_effective_cost_usd=31.90,
        navigation_url=(
            "https://www.google.com/maps/dir/?api=1"
            "&destination=39.290500%2C-89.515500"
            "&travelmode=driving&dir_action=navigate"
        ),
    )


def test_low_alert_builds_priority_4_with_navigation_action_and_card() -> None:
    """Slice 4.1: LOW alert builds priority 4 payload with station, net price, card, and nav action."""
    cfg = load_app_config("config.example.yaml")
    eval_low = TelemetryEvaluation(
        smoothed_fuel_pct=18.0,
        estimated_range_miles=61.8,
        mpg_used=26.0,
        new_state=AlertState(level=AlertLevel.LOW),
        should_notify=True,
        reason="entered_low",
    )
    payload = build_notification(eval_low, [_sample_station()], cfg)

    assert payload.priority == 4
    assert "18%" in payload.title or "18.0%" in payload.title
    assert "Costco Gas - Sample" in payload.body
    assert "100 Main St" in payload.body
    assert "Costco Anywhere Visa" in payload.body
    assert "(est.)" in payload.body
    expected_nav_url = (
        "https://www.google.com/maps/dir/?api=1"
        "&destination=39.290500%2C-89.515500"
        "&travelmode=driving&dir_action=navigate"
    )
    assert expected_nav_url in (payload.actions or "")
    assert "," not in expected_nav_url
    assert expected_nav_url == payload.click_url


def test_critical_alert_priority_5_and_empty_stations_fallback() -> None:
    """Slice 4.2: CRITICAL escalates to priority 5 and handles empty station list safely."""
    cfg = load_app_config("config.example.yaml")
    eval_crit = TelemetryEvaluation(
        smoothed_fuel_pct=9.0,
        estimated_range_miles=30.9,
        mpg_used=26.0,
        new_state=AlertState(level=AlertLevel.CRITICAL),
        should_notify=True,
        reason="entered_critical",
    )
    payload = build_notification(eval_crit, [], cfg)
    assert payload.priority == 5
    assert "CRITICAL" in payload.title
    assert payload.actions is None


def test_opportunistic_costco_closing_alert_builds_priority_3() -> None:
    """Slice 4.3: Opportunistic Costco closing alert uses priority 3 and shows closing countdown."""
    cfg = load_app_config("config.example.yaml")
    eval_opp = TelemetryEvaluation(
        smoothed_fuel_pct=42.0,
        estimated_range_miles=144.1,
        mpg_used=26.0,
        new_state=AlertState(level=AlertLevel.OK),
        should_notify=True,
        reason="costco_closing_soon",
        opportunity_station_id="pinned_costco_sample",
        opportunity_minutes_to_close=30,
    )
    payload = build_notification(eval_opp, [_sample_station()], cfg)
    assert payload.priority == 3
    assert "30m" in payload.title
    assert "42%" in payload.title
    assert "Costco Anywhere Visa (5%)" in payload.body
    assert "destination=39.290500%2C-89.515500" in (payload.actions or "")


async def test_ntfy_notifier_sends_expected_http_headers() -> None:
    """Slice 4.4: NtfyNotifier posts body and ntfy headers with optional bearer auth."""
    import httpx
    from mazda_fuel_advisor.notifier import NtfyNotifier

    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"id": "ok"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        cfg = load_app_config("config.example.yaml")
        eval_low = TelemetryEvaluation(
            smoothed_fuel_pct=18.0,
            estimated_range_miles=61.8,
            mpg_used=26.0,
            new_state=AlertState(level=AlertLevel.LOW),
            should_notify=True,
            reason="entered_low",
        )
        payload = build_notification(eval_low, [_sample_station()], cfg)
        notifier = NtfyNotifier(
            base_url="https://ntfy.sh",
            topic="mazda-test-topic",
            token="tk_secret",
            http_client=client,
        )
        await notifier.send(payload)

        assert len(captured) == 1
        req = captured[0]
        assert str(req.url) == "https://ntfy.sh/mazda-test-topic"
        assert req.headers["Priority"] == "4"
        assert req.headers["Authorization"] == "Bearer tk_secret"
        assert "destination=39.290500%2C-89.515500" in req.headers["Actions"]
    finally:
        await client.aclose()


"""Tests for station corridor filtering, card routing, cost ranking, and Places adapter."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.models import StationCandidate, YtdGasSpend
from mazda_fuel_advisor.stations import rank_gas_stops


def _station(
    place_id: str,
    name: str,
    lat: float,
    lon: float,
    price: float | None = 3.10,
    is_costco: bool = False,
    is_open: bool | None = True,
    hours: dict[str, str] | None = None,
) -> StationCandidate:
    return StationCandidate(
        place_id=place_id,
        name=name,
        address="Springfield, IL",
        lat=lat,
        lon=lon,
        is_costco=is_costco,
        price_per_gal=price,
        is_open=is_open,
        hours=hours,
    )


def test_heading_corridor_and_stationary_radius_filter() -> None:
    """Slice 2.1: Moving (>=10 mph) filters 10 mi ahead / 2.5 mi off-route; parked uses 5 mi radius."""
    cfg = load_app_config("config.example.yaml")
    now = datetime(2026, 12, 8, 17, 0, tzinfo=timezone.utc)
    # Origin: (39.3000, -89.4600), heading due west (bearing=270.0)
    origin_lat, origin_lon = 39.3000, -89.4600

    # 3 miles west (ahead on 270 deg): ~ -0.055 deg lon
    ahead_on_route = _station("ahead", "Sheetz Ahead", 39.3000, -89.5150, price=3.05)
    # 2 miles east (behind on 270 deg): ~ +0.037 deg lon
    behind = _station("behind", "Wawa Behind", 39.3000, -89.4230, price=2.99)
    # 3 miles west, 4.5 miles north (off-route > 2.5 mi and > 5 mi straight-line): ~ +0.066 deg lat
    too_far_off_route = _station("off_route", "Exxon OffRoute", 38.3660, -89.5150, price=2.95)
    # 12 miles west (> 10 mi lookahead)
    too_far_ahead = _station("far_ahead", "Shell Far", 39.3000, -77.6800, price=2.90)

    candidates = [ahead_on_route, behind, too_far_off_route, too_far_ahead]

    moving_ranked = rank_gas_stops(
        lat=origin_lat,
        lon=origin_lon,
        bearing=270.0,
        speed_mph=35.0,
        fuel_pct=18.0,
        mpg=26.0,
        ytd_spend=YtdGasSpend(),
        candidates=candidates,
        config=cfg,
        now=now,
    )
    assert [s.place_id for s in moving_ranked] == ["ahead"]

    # Stationary (speed 0 mph): uses 5-mile radius regardless of bearing, so ahead (3 mi) & behind (2 mi) included
    parked_ranked = rank_gas_stops(
        lat=origin_lat,
        lon=origin_lon,
        bearing=270.0,
        speed_mph=0.0,
        fuel_pct=18.0,
        mpg=26.0,
        ytd_spend=YtdGasSpend(),
        candidates=candidates,
        config=cfg,
        now=now,
    )
    assert {s.place_id for s in parked_ranked} == {"ahead", "behind"}


def test_closed_costco_is_excluded_during_late_night_shift() -> None:
    """Slice 2.2: Sample Costco is included when open and excluded when closed."""
    cfg = load_app_config("config.example.yaml")
    pinned = cfg.pinned_stations[0]
    costco = _station(
        pinned.place_id,
        pinned.name,
        pinned.lat,
        pinned.lon,
        price=2.85,
        is_costco=True,
        is_open=None,
        hours=pinned.hours,
    )
    sheetz = _station("sheetz", "Sheetz 24h", 39.2920, -89.5100, price=3.10, is_open=True)

    # Tuesday 5:00 PM ET (22:00 UTC) -> Costco is open (06:00-22:00)
    tue_open = datetime(2026, 12, 8, 22, 0, tzinfo=timezone.utc)
    open_ranked = rank_gas_stops(
        lat=39.2950,
        lon=-89.4900,
        bearing=270.0,
        speed_mph=30.0,
        fuel_pct=18.0,
        mpg=26.0,
        ytd_spend=YtdGasSpend(),
        candidates=[costco, sheetz],
        config=cfg,
        now=tue_open,
    )
    assert any(s.place_id == pinned.place_id for s in open_ranked)

    # Sunday 8:30 PM ET (Mon 01:30 UTC) -> Costco closed (Sun 06:00-19:30)
    sun_closed = datetime(2026, 12, 7, 1, 30, tzinfo=timezone.utc)
    closed_ranked = rank_gas_stops(
        lat=39.2950,
        lon=-89.4900,
        bearing=270.0,
        speed_mph=30.0,
        fuel_pct=18.0,
        mpg=26.0,
        ytd_spend=YtdGasSpend(),
        candidates=[costco, sheetz],
        config=cfg,
        now=sun_closed,
    )
    assert [s.place_id for s in closed_ranked] == ["sheetz"]


def test_costco_missing_price_assumes_cheapest_under_competitors() -> None:
    """Slice 2.3: Open Costco with price=None uses min(live competitor prices) - $0.15."""
    cfg = load_app_config("config.example.yaml")
    pinned = cfg.pinned_stations[0]
    costco = _station(
        pinned.place_id,
        pinned.name,
        pinned.lat,
        pinned.lon,
        price=None,
        is_costco=True,
        is_open=None,
        hours=pinned.hours,
    )
    sheetz = _station("sheetz", "Sheetz", 39.2905, -89.5150, price=3.05, is_open=True)
    wawa = _station("wawa", "Wawa", 39.2905, -89.5100, price=2.99, is_open=True)

    tue_open = datetime(2026, 12, 8, 22, 0, tzinfo=timezone.utc)
    ranked = rank_gas_stops(
        lat=39.2950,
        lon=-89.4900,
        bearing=270.0,
        speed_mph=30.0,
        fuel_pct=18.0,
        mpg=26.0,
        ytd_spend=YtdGasSpend(),
        candidates=[costco, sheetz, wawa],
        config=cfg,
        now=tue_open,
    )
    costco_res = next(s for s in ranked if s.place_id == pinned.place_id)
    # min(3.05, 2.99) - 0.15 = 2.84
    assert costco_res.pump_price_per_gal == pytest.approx(2.84)
    assert costco_res.price_is_estimated is True


def test_card_routing_and_annual_cap_rollover() -> None:
    """Slice 2.4: Routes Costco->Costco Visa 5%, other->USAA Amex 5% up to $3k then Costco Visa 4%."""
    from mazda_fuel_advisor.stations import select_best_card

    cfg = load_app_config("config.example.yaml")

    # Under caps: Costco -> Costco Visa 5%; non-Costco -> USAA Amex 5%
    assert select_best_card(True, YtdGasSpend(), cfg) == ("costco_visa", pytest.approx(0.05))
    assert select_best_card(False, YtdGasSpend(), cfg) == ("usaa_amex", pytest.approx(0.05))

    # USAA Amex capped at $3,000 -> non-Costco rolls over to Costco Visa 4%
    assert select_best_card(
        False, YtdGasSpend(usaa_amex_usd=3000.0, costco_visa_usd=1000.0), cfg
    ) == ("costco_visa", pytest.approx(0.04))

    # Both capped -> 1%
    assert select_best_card(
        False, YtdGasSpend(usaa_amex_usd=3000.0, costco_visa_usd=7000.0), cfg
    )[1] == pytest.approx(0.01)

    # Discover it 5% active gas quarter wins for non-Costco if under $1,500 quarterly cap
    cfg_disc = cfg.model_copy(
        update={
            "cards": cfg.cards.model_copy(
                update={
                    "discover_it": cfg.cards.discover_it.model_copy(
                        update={"active_gas_quarter": True}
                    )
                }
            )
        }
    )
    assert select_best_card(
        False, YtdGasSpend(usaa_amex_usd=3000.0, discover_it_quarter_usd=400.0), cfg_disc
    ) == ("discover_it", pytest.approx(0.05))


def test_total_effective_cost_orders_closer_station_over_far_costco() -> None:
    """Slice 2.5: Worked cost math prefers zero-detour Sheetz over 2-mi off-route Costco + 5m wait."""
    cfg = load_app_config("config.example.yaml")
    # Vehicle at (39.3000, -89.4600), heading due west, 20% fuel -> fill = 13.2 * 0.8 = 10.56 gal
    # Sheetz right on route (0 mi off-route) at $3.00/gal, USAA Amex 5% -> net $2.85/gal
    #   fuel = 10.56 * 2.85 = $30.096, detour_miles=0, time_cost=0 -> total = $30.10
    # Costco 2 miles ahead and 2 miles north off-route at $2.85/gal, Costco Visa 5% -> net $2.7075/gal
    #   detour_miles = 2 * 2.0 * 1.3 = 5.2 mi -> detour_fuel = (5.2/26)*2.85 = $0.57
    #   detour_min = (5.2/25)*60 = 12.48 min + 5 min wait = 17.48 min -> time_cost = (17.48/60)*20 = $5.827
    #   total = 10.56*2.7075 + 0.57 + 5.827 = 28.5912 + 0.57 + 5.827 = $34.99
    on_route = _station("sheetz_on_route", "Sheetz OnRoute", 39.3000, -89.4800, price=3.00, is_open=True)
    off_route_costco = _station(
        "costco_off", "Costco Off", 39.3290, -89.4900, price=2.85, is_costco=True, is_open=True
    )

    tue_open = datetime(2026, 12, 8, 22, 0, tzinfo=timezone.utc)
    ranked = rank_gas_stops(
        lat=39.3000,
        lon=-89.4600,
        bearing=270.0,
        speed_mph=35.0,
        fuel_pct=20.0,
        mpg=26.0,
        ytd_spend=YtdGasSpend(),
        candidates=[off_route_costco, on_route],
        config=cfg,
        now=tue_open,
    )
    assert [s.place_id for s in ranked] == ["sheetz_on_route", "costco_off"]
    assert ranked[0].total_effective_cost_usd == pytest.approx(30.10, abs=0.02)
    assert ranked[1].total_effective_cost_usd > 34.50


async def test_google_places_adapter_parses_merges_pinned_and_caches(tmp_path) -> None:
    """Slice 2.6: Parses Places API New response, merges pinned Costco, and serves warm cache."""
    import json
    import httpx
    from mazda_fuel_advisor.db import FuelAdvisorStore
    from mazda_fuel_advisor.stations import GooglePlacesStationAdapter

    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "places.db")
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        assert request.headers["X-Goog-Api-Key"] == "test-maps-key"
        assert "places.fuelOptions" in request.headers["X-Goog-FieldMask"]
        payload = {
            "places": [
                {
                    "id": "ChIJ_sheetz_1",
                    "displayName": {"text": "Sheetz"},
                    "formattedAddress": "2001 Main St, Springfield, IL",
                    "location": {"latitude": 39.2950, "longitude": -89.4950},
                    "currentOpeningHours": {"openNow": True},
                    "fuelOptions": {
                        "fuelPrices": [
                            {
                                "type": "REGULAR_UNLEADED",
                                "price": {"currencyCode": "USD", "units": "3", "nanos": 90000000},
                            }
                        ]
                    },
                }
            ]
        }
        return httpx.Response(200, json=payload)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        adapter = GooglePlacesStationAdapter(
            api_key="test-maps-key", store=store, config=cfg, http_client=client
        )
        t0 = datetime(2026, 12, 8, 22, 0, tzinfo=timezone.utc)
        res1 = await adapter.get_candidates(39.2950, -89.4900, now=t0)
        assert call_count == 1
        ids1 = {s.place_id for s in res1}
        assert "ChIJ_sheetz_1" in ids1
        assert "pinned_costco_sample" in ids1
        sheetz = next(s for s in res1 if s.place_id == "ChIJ_sheetz_1")
        assert sheetz.price_per_gal == pytest.approx(3.09)
        assert sheetz.is_open is True

        # Second call 10 minutes later -> served from SQLite cache, 0 extra HTTP calls
        res2 = await adapter.get_candidates(39.2950, -89.4900, now=datetime(2026, 12, 8, 22, 10, tzinfo=timezone.utc))
        assert call_count == 1
        assert any(s.place_id == "ChIJ_sheetz_1" for s in res2)
    finally:
        await client.aclose()
        store.close()


def test_non_costco_missing_price_does_not_undercut_live_prices() -> None:
    """Unpriced non-Costco stations use max(live prices) so they never undercut priced stations."""
    cfg = load_app_config("config.example.yaml")
    now = datetime(2026, 12, 8, 22, 0, tzinfo=timezone.utc)
    live_a = _station("live_a", "Valero", 39.3000, -89.4800, price=3.40, is_open=True)
    live_b = _station("live_b", "Wawa", 39.3000, -89.4850, price=3.45, is_open=True)
    unpriced = _station("unpriced", "Fas Mart", 39.3000, -89.4790, price=None, is_open=True)

    ranked = rank_gas_stops(
        lat=39.3000,
        lon=-89.4600,
        bearing=270.0,
        speed_mph=30.0,
        fuel_pct=18.0,
        mpg=26.0,
        ytd_spend=YtdGasSpend(),
        candidates=[unpriced, live_b, live_a],
        config=cfg,
        now=now,
    )
    unpriced_res = next(s for s in ranked if s.place_id == "unpriced")
    assert unpriced_res.pump_price_per_gal == pytest.approx(3.45)
    assert unpriced_res.price_is_estimated is True
    assert ranked[0].place_id == "live_a"


def test_rank_gas_stops_honors_hourly_time_value_override() -> None:
    """Slice 4.1: Higher hourly_time_value_override flips ranking from Costco with wait to on-route."""
    cfg = load_app_config("config.example.yaml")
    # On-route station at $3.00/gal (0 detour, 0 wait); Costco on-route at $2.85/gal (0 detour, 5m wait)
    # Fill = 10.56 gal -> Costco saves ~$1.58 in net fuel, but costs 5 min wait:
    #   at $12/hr: 5m wait = $1.00 -> Costco wins
    #   at $40/hr: 5m wait = $3.33 -> Sheetz wins
    sheetz = _station("sheetz_on", "Sheetz", 39.3000, -89.4800, price=3.00, is_open=True)
    costco = _station("costco_on", "Costco", 39.3000, -89.4850, price=2.85, is_costco=True, is_open=True)
    tue_open = datetime(2026, 12, 8, 22, 0, tzinfo=timezone.utc)

    low_rate = rank_gas_stops(
        lat=39.3000,
        lon=-89.4600,
        bearing=270.0,
        speed_mph=35.0,
        fuel_pct=20.0,
        mpg=26.0,
        ytd_spend=YtdGasSpend(),
        candidates=[sheetz, costco],
        config=cfg,
        now=tue_open,
        hourly_time_value_override=12.0,
    )
    assert low_rate[0].place_id == "costco_on"

    high_rate = rank_gas_stops(
        lat=39.3000,
        lon=-89.4600,
        bearing=270.0,
        speed_mph=35.0,
        fuel_pct=20.0,
        mpg=26.0,
        ytd_spend=YtdGasSpend(),
        candidates=[sheetz, costco],
        config=cfg,
        now=tue_open,
        hourly_time_value_override=40.0,
    )
    assert high_rate[0].place_id == "sheetz_on"






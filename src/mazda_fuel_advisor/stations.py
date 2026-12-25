"""Gas station corridor filtering, card routing, cost ranking, and Places API adapter."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Protocol, Sequence

import httpx

from mazda_fuel_advisor.config import AppConfig
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.hours import is_station_open
from mazda_fuel_advisor.models import RankedStation, StationCandidate, YtdGasSpend, ensure_utc
from mazda_fuel_advisor.telemetry import haversine_miles

_MILES_PER_DEG_LAT = 69.0


class StationProvider(Protocol):
    """Seam for fetching gas station candidates around a vehicle position."""

    async def get_candidates(
        self,
        lat: float,
        lon: float,
        now: datetime,
        force_refresh: bool = False,
    ) -> list[StationCandidate]: ...


def _project_onto_heading(
    origin_lat: float,
    origin_lon: float,
    target_lat: float,
    target_lon: float,
    bearing_deg: float,
) -> tuple[float, float]:
    """Return (along_track_miles, cross_track_miles) relative to bearing_deg."""
    miles_per_deg_lon = _MILES_PER_DEG_LAT * math.cos(math.radians(origin_lat))
    north_miles = (target_lat - origin_lat) * _MILES_PER_DEG_LAT
    east_miles = (target_lon - origin_lon) * miles_per_deg_lon

    rad = math.radians(bearing_deg)
    ux = math.sin(rad)  # east unit component
    uy = math.cos(rad)  # north unit component

    along = east_miles * ux + north_miles * uy
    cross = abs(east_miles * uy - north_miles * ux)
    return along, cross


def select_best_card(
    is_costco: bool,
    ytd_spend: YtdGasSpend,
    config: AppConfig,
) -> tuple[str, float]:
    """Return (card_id, cashback_rate) maximizing rewards under annual/quarterly caps."""
    if is_costco:
        if ytd_spend.costco_visa_usd < config.cards.costco_visa.annual_cap_usd:
            return "costco_visa", config.cards.costco_visa.costco_rate
        return "costco_visa", config.cards.costco_visa.post_cap_rate

    options: list[tuple[str, float]] = []
    if (
        config.cards.discover_it.active_gas_quarter
        and ytd_spend.discover_it_quarter_usd < config.cards.discover_it.quarterly_cap_usd
    ):
        options.append(("discover_it", config.cards.discover_it.gas_rate))

    if ytd_spend.usaa_amex_usd < config.cards.usaa_amex.annual_cap_usd:
        options.append(("usaa_amex", config.cards.usaa_amex.other_gas_rate))
    else:
        options.append(("usaa_amex", config.cards.usaa_amex.post_cap_rate))

    if ytd_spend.costco_visa_usd < config.cards.costco_visa.annual_cap_usd:
        options.append(("costco_visa", config.cards.costco_visa.other_gas_rate))
    else:
        options.append(("costco_visa", config.cards.costco_visa.post_cap_rate))

    return max(options, key=lambda item: item[1])


def rank_gas_stops(
    lat: float,
    lon: float,
    bearing: float | None,
    speed_mph: float,
    fuel_pct: float,
    mpg: float,
    ytd_spend: YtdGasSpend,
    candidates: Sequence[StationCandidate],
    config: AppConfig,
    now: datetime,
    max_detour_miles_override: float | None = None,
    hourly_time_value_override: float | None = None,
) -> list[RankedStation]:
    """Filter candidates to route corridor/radius and rank by total effective fill-up cost."""
    hourly_time_value = (
        hourly_time_value_override
        if hourly_time_value_override is not None
        else config.ranking.hourly_time_value_usd
    )
    is_moving = (
        speed_mph >= config.corridor.min_moving_speed_mph and bearing is not None
    )
    max_off_route = (
        max_detour_miles_override
        if max_detour_miles_override is not None
        else config.corridor.max_off_route_miles
    )
    fill_gallons = max(0.5, config.vehicle.tank_gallons * (1.0 - fuel_pct / 100.0))

    competitor_prices = [
        st.price_per_gal
        for st in candidates
        if not st.is_costco and st.price_per_gal is not None
    ]
    min_competitor_price = min(competitor_prices) if competitor_prices else None
    max_competitor_price = max(competitor_prices) if competitor_prices else None

    ranked: list[RankedStation] = []
    for st in candidates:
        if st.is_open is False:
            continue
        if st.hours is not None and is_station_open(st.hours, now, config.vehicle.timezone) is False:
            continue

        straight_miles = haversine_miles(lat, lon, st.lat, st.lon)
        if is_moving and bearing is not None:
            along_miles, cross_miles = _project_onto_heading(
                lat, lon, st.lat, st.lon, bearing
            )
            if along_miles < 0.0 or along_miles > config.corridor.lookahead_miles:
                continue
            if cross_miles > max_off_route:
                continue
            detour_miles = round(2.0 * cross_miles * config.corridor.detour_road_factor, 2)
        else:
            if straight_miles > config.corridor.stationary_radius_miles:
                continue
            detour_miles = round(2.0 * straight_miles * config.corridor.detour_road_factor, 2)

        if st.price_per_gal is not None:
            pump_price = st.price_per_gal
            price_is_est = st.price_is_estimated
        elif st.is_costco:
            base_price = (
                min_competitor_price
                if min_competitor_price is not None
                else config.ranking.fallback_price_per_gal
            )
            pump_price = max(
                0.01, base_price - config.ranking.costco_assumed_discount_per_gal
            )
            price_is_est = True
        else:
            pump_price = (
                max_competitor_price
                if max_competitor_price is not None
                else config.ranking.fallback_price_per_gal
            )
            price_is_est = True
        card_id, rate = select_best_card(st.is_costco, ytd_spend, config)
        net_price = pump_price * (1.0 - rate)
        detour_minutes = (detour_miles / config.corridor.default_detour_speed_mph) * 60.0
        wait_minutes = config.ranking.costco_wait_minutes if st.is_costco else 0.0
        detour_fuel_cost = (detour_miles / max(mpg, 1.0)) * pump_price
        detour_time_cost = (
            (detour_minutes + wait_minutes) / 60.0
        ) * hourly_time_value
        total_cost = (fill_gallons * net_price) + detour_fuel_cost + detour_time_cost

        ranked.append(
            RankedStation(
                place_id=st.place_id,
                name=st.name,
                address=st.address,
                lat=st.lat,
                lon=st.lon,
                is_costco=st.is_costco,
                pump_price_per_gal=round(pump_price, 3),
                price_is_estimated=price_is_est,
                cash_back_rate=rate,
                recommended_card=card_id,
                net_price_per_gal=round(net_price, 3),
                detour_miles=detour_miles,
                detour_minutes=round(detour_minutes, 1),
                wait_minutes=wait_minutes,
                detour_fuel_cost_usd=round(detour_fuel_cost, 2),
                detour_time_cost_usd=round(detour_time_cost, 2),
                estimated_fill_gallons=round(fill_gallons, 2),
                total_effective_cost_usd=round(total_cost, 2),
                navigation_url=(
                    f"https://www.google.com/maps/dir/?api=1"
                    f"&destination={st.lat:.6f}%2C{st.lon:.6f}"
                    f"&travelmode=driving&dir_action=navigate"
                ),
            )
        )

    ranked.sort(key=lambda item: item.total_effective_cost_usd)
    return ranked[: config.ranking.max_results]


def pinned_candidates(config: AppConfig) -> list[StationCandidate]:
    """Convert configured pinned stations into StationCandidate objects."""
    return [
        StationCandidate(
            place_id=p.place_id,
            name=p.name,
            address=p.address,
            lat=p.lat,
            lon=p.lon,
            is_costco=p.is_costco,
            hours=p.hours,
        )
        for p in config.pinned_stations
    ]


class GooglePlacesStationAdapter:
    """Google Places API (New) adapter backed by SQLite cache and pinned stations."""

    _SEARCH_TEXT_URL = "https://places.googleapis.com/v1/places:searchText"
    _FIELD_MASK = (
        "places.id,places.displayName,places.formattedAddress,"
        "places.location,places.currentOpeningHours,places.fuelOptions"
    )

    def __init__(
        self,
        api_key: str,
        store: FuelAdvisorStore,
        config: AppConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._store = store
        self._config = config
        self._http_client = http_client

    async def get_candidates(
        self,
        lat: float,
        lon: float,
        now: datetime,
        force_refresh: bool = False,
    ) -> list[StationCandidate]:
        now_utc = ensure_utc(now)
        cached = self._store.get_cached_stations(
            now=now_utc,
            price_ttl_minutes=self._config.cache.price_ttl_minutes,
            station_ttl_days=self._config.cache.station_ttl_days,
        )
        if lat == 0.0 and lon == 0.0:
            return self._merge_with_pinned(cached)

        local_radius_miles = max(
            self._config.corridor.lookahead_miles,
            self._config.corridor.stationary_radius_miles,
        )
        nearby_cached = [
            c
            for c in cached
            if haversine_miles(lat, lon, c.lat, c.lon) <= local_radius_miles
        ]
        has_fresh_local_prices = any(c.price_per_gal is not None for c in nearby_cached)
        if nearby_cached and has_fresh_local_prices and not force_refresh:
            return self._merge_with_pinned(cached)

        if not self._api_key:
            return self._merge_with_pinned(cached)

        fetched = await self._fetch_from_places(lat, lon, now_utc)
        if fetched:
            self._store.upsert_cached_stations(fetched, now=now_utc)
            by_id: dict[str, StationCandidate] = {c.place_id: c for c in cached}
            for st in fetched:
                by_id[st.place_id] = st
            return self._merge_with_pinned(list(by_id.values()))
        return self._merge_with_pinned(cached)

    def _merge_with_pinned(
        self, stations: Sequence[StationCandidate]
    ) -> list[StationCandidate]:
        by_id: dict[str, StationCandidate] = {s.place_id: s for s in stations}
        for pinned in pinned_candidates(self._config):
            existing = by_id.get(pinned.place_id)
            if existing is not None:
                by_id[pinned.place_id] = existing.model_copy(
                    update={"is_costco": pinned.is_costco, "hours": pinned.hours}
                )
                continue

            # If Google Places returned the same Costco under its Place ID, attach pinned hours.
            matched_id: str | None = None
            if pinned.is_costco:
                for sid, cand in by_id.items():
                    if cand.is_costco and haversine_miles(
                        cand.lat, cand.lon, pinned.lat, pinned.lon
                    ) <= 0.25:
                        matched_id = sid
                        break
            if matched_id is not None:
                by_id[matched_id] = by_id[matched_id].model_copy(
                    update={"hours": pinned.hours}
                )
            else:
                by_id[pinned.place_id] = pinned
        return list(by_id.values())

    async def _fetch_from_places(
        self, lat: float, lon: float, now_utc: datetime
    ) -> list[StationCandidate]:
        radius_meters = min(
            50000.0, self._config.corridor.lookahead_miles * 1609.34
        )
        body: dict[str, Any] = {
            "textQuery": "gas station",
            "includedType": "gas_station",
            "maxResultCount": 15,
            "locationBias": {
                "circle": {
                    "center": {"latitude": lat, "longitude": lon},
                    "radius": radius_meters,
                }
            },
        }
        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self._api_key,
            "X-Goog-FieldMask": self._FIELD_MASK,
        }
        if self._http_client is not None:
            resp = await self._http_client.post(
                self._SEARCH_TEXT_URL, json=body, headers=headers
            )
        else:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    self._SEARCH_TEXT_URL, json=body, headers=headers
                )
        resp.raise_for_status()
        data = resp.json()
        return self._parse_places(data.get("places", []), now_utc)

    def _parse_places(
        self, places: Sequence[dict[str, Any]], now_utc: datetime
    ) -> list[StationCandidate]:
        fuel_type = self._config.vehicle.fuel_type
        out: list[StationCandidate] = []
        for p in places:
            loc = p.get("location") or {}
            if "latitude" not in loc or "longitude" not in loc:
                continue
            name = (p.get("displayName") or {}).get("text") or "Gas Station"
            price_val: float | None = None
            for fp in (p.get("fuelOptions") or {}).get("fuelPrices", []):
                if fp.get("type") == fuel_type:
                    price_obj = fp.get("price") or {}
                    units = float(price_obj.get("units", 0))
                    nanos = float(price_obj.get("nanos", 0)) / 1e9
                    price_val = round(units + nanos, 3)
                    break

            open_now = (p.get("currentOpeningHours") or {}).get("openNow")
            out.append(
                StationCandidate(
                    place_id=p["id"],
                    name=name,
                    address=p.get("formattedAddress", ""),
                    lat=float(loc["latitude"]),
                    lon=float(loc["longitude"]),
                    is_costco="costco" in name.lower(),
                    price_per_gal=price_val,
                    price_is_estimated=False,
                    is_open=open_now if isinstance(open_now, bool) else None,
                    price_updated_at=now_utc if price_val is not None else None,
                    station_updated_at=now_utc,
                )
            )
        return out

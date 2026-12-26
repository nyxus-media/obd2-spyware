"""Async post-trip USGS 3DEP elevation and Open-Meteo/NWS weather enrichment."""

from __future__ import annotations

import asyncio
import math
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Protocol, Sequence

import httpx

from mazda_fuel_advisor.config import AppConfig
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.models import (
    TelemetryReading,
    TripEnrichmentResult,
    WeatherObservation,
    ensure_utc,
)
from mazda_fuel_advisor.trip_analytics import segment_trips_and_cycles


class ElevationProvider(Protocol):
    """Seam for fetching ground elevation (meters) at a WGS84 coordinate."""

    async def get_elevation_m(self, lat: float, lon: float) -> float | None: ...


class WeatherProvider(Protocol):
    """Seam for fetching hourly weather observations for historical trip enrichment."""

    async def get_hourly_weather(
        self, hour_utc: datetime, lat: float, lon: float, station_or_grid: str
    ) -> WeatherObservation | None: ...


class PlaceProvider(Protocol):
    """Seam for resolving a trip endpoint coordinate to an actual POI or street address."""

    async def lookup_place(self, lat: float, lon: float) -> tuple[str, str | None] | None: ...


_GENERIC_PLACE_NAMES = {
    "",
    "yes",
    "parking",
    "building",
    "house",
    "apartments",
    "residential",
    "retail",
    "commercial",
}
_VENUE_ADDRESS_KEYS = (
    "amenity",
    "shop",
    "tourism",
    "leisure",
    "office",
    "healthcare",
    "club",
    "craft",
    "historic",
    "retail",
    "commercial",
)


def parse_nominatim_place_label(payload: Mapping[str, Any]) -> tuple[str, str | None] | None:
    """Extract a human-readable POI, venue, or street address from Nominatim reverse JSON."""
    addr = payload.get("address")
    if not isinstance(addr, Mapping):
        addr = {}
    category_raw = payload.get("category") or payload.get("type")
    category = str(category_raw).strip() if category_raw else None
    if category == "":
        category = None

    road = str(addr.get("road") or "").strip()
    house_number = str(addr.get("house_number") or "").strip()
    city = str(addr.get("city") or addr.get("town") or addr.get("village") or "").strip()
    neighborhood = str(addr.get("neighbourhood") or addr.get("suburb") or "").strip()

    top_name = str(payload.get("name") or "").strip()
    if (
        top_name
        and top_name.lower() not in _GENERIC_PLACE_NAMES
        and top_name != road
        and top_name != house_number
    ):
        return (top_name, category)

    for key in _VENUE_ADDRESS_KEYS:
        val = str(addr.get(key) or "").strip()
        if val and val.lower() not in _GENERIC_PLACE_NAMES:
            return (val, category)

    if house_number and road:
        street = f"{house_number} {road}"
        return (f"{street}, {city}" if city else street, category)
    if road and city:
        return (f"{road}, {city}", category)
    if neighborhood and city and neighborhood != city:
        return (f"{neighborhood}, {city}", category)
    if neighborhood:
        return (neighborhood, category)
    if city:
        return (city, category)
    return None


class NominatimPlaceAdapter:
    """OpenStreetMap Nominatim zoom=18 POI/address lookup (1 req/sec throttle)."""

    def __init__(
        self,
        user_agent: str = "obd2-spyware/0.4 (local trip destination lookup)",
        min_interval_seconds: float = 1.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._user_agent = user_agent
        self._min_interval = max(0.0, min_interval_seconds)
        self._http_client = http_client
        self._last_request_at: float | None = None
        self._lock = asyncio.Lock()

    async def lookup_place(self, lat: float, lon: float) -> tuple[str, str | None] | None:
        async with self._lock:
            if self._last_request_at is not None and self._min_interval > 0.0:
                elapsed = time.monotonic() - self._last_request_at
                if elapsed < self._min_interval:
                    await asyncio.sleep(self._min_interval - elapsed)
            url = "https://nominatim.openstreetmap.org/reverse"
            params = {
                "format": "jsonv2",
                "lat": f"{lat:.6f}",
                "lon": f"{lon:.6f}",
                "zoom": "18",
                "addressdetails": "1",
            }
            headers = {"User-Agent": self._user_agent}
            if self._http_client is not None:
                resp = await self._http_client.get(url, params=params, headers=headers, timeout=8.0)
            else:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    resp = await client.get(url, params=params, headers=headers)
            self._last_request_at = time.monotonic()
            resp.raise_for_status()
            return parse_nominatim_place_label(resp.json())


class UsgsEpqsElevationAdapter:
    """Public-domain USGS 3DEP Elevation Point Query Service (EPQS) adapter."""

    def __init__(self, http_client: httpx.AsyncClient | None = None) -> None:
        self._http_client = http_client

    async def get_elevation_m(self, lat: float, lon: float) -> float | None:
        url = "https://epqs.nationalmap.gov/v1/json"
        params = {
            "x": f"{lon:.6f}",
            "y": f"{lat:.6f}",
            "wkid": "4326",
            "units": "Meters",
            "includeDate": "false",
        }
        if self._http_client is not None:
            resp = await self._http_client.get(url, params=params, timeout=5.0)
        else:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(url, params=params)
        resp.raise_for_status()
        data = resp.json()
        raw_val = data.get("value")
        if raw_val is None:
            return None
        val = float(raw_val)
        return val if math.isfinite(val) and val > -1000.0 else None


class OpenMeteoNwsWeatherAdapter:
    """CC BY 4.0 Open-Meteo ERA5 + optional public-domain NOAA NWS station adapter."""

    def __init__(
        self,
        nws_station: str = "",
        user_agent: str = "obd2-spyware/0.3 (local telemetry enrichment)",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._nws_station = nws_station
        self._user_agent = user_agent
        self._http_client = http_client

    async def _fetch_nws_latest(
        self, hour_utc: datetime, station_or_grid: str
    ) -> WeatherObservation | None:
        url = f"https://api.weather.gov/stations/{self._nws_station}/observations/latest"
        headers = {"User-Agent": self._user_agent, "Accept": "application/geo+json"}
        if self._http_client is not None:
            resp = await self._http_client.get(url, headers=headers, timeout=5.0)
        else:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(url, headers=headers)
        resp.raise_for_status()
        props = resp.json().get("properties") or {}
        temp_c = (props.get("temperature") or {}).get("value")
        wind_mps = (props.get("windSpeed") or {}).get("value")
        wind_dir = (props.get("windDirection") or {}).get("value")
        precip_m = (props.get("precipitationLastHour") or {}).get("value")
        return WeatherObservation(
            hour_utc=hour_utc,
            station_or_grid=station_or_grid,
            temp_c=float(temp_c) if temp_c is not None else None,
            precip_mm=float(precip_m) * 1000.0 if precip_m is not None else 0.0,
            wind_kph=float(wind_mps) * 3.6 if wind_mps is not None else None,
            wind_dir_deg=float(wind_dir) if wind_dir is not None else None,
            source=f"nws_{self._nws_station.lower()}",
        )

    async def _fetch_open_meteo_hour(
        self,
        base_url: str,
        hour: datetime,
        lat: float,
        lon: float,
        station_or_grid: str,
        source: str,
    ) -> WeatherObservation | None:
        day_str = hour.date().isoformat()
        params = {
            "latitude": f"{lat:.4f}",
            "longitude": f"{lon:.4f}",
            "start_date": day_str,
            "end_date": day_str,
            "hourly": "temperature_2m,precipitation,windspeed_10m,winddirection_10m",
            "timezone": "UTC",
        }
        if self._http_client is not None:
            resp = await self._http_client.get(base_url, params=params, timeout=8.0)
        else:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(base_url, params=params)
        resp.raise_for_status()
        hourly = resp.json().get("hourly") or {}
        times: list[str] = hourly.get("time") or []
        target_key = hour.strftime("%Y-%m-%dT%H:00")
        if target_key not in times:
            return None
        idx = times.index(target_key)

        def _at(key: str) -> float | None:
            arr = hourly.get(key) or []
            if idx >= len(arr) or arr[idx] is None:
                return None
            return float(arr[idx])

        return WeatherObservation(
            hour_utc=hour,
            station_or_grid=station_or_grid,
            temp_c=_at("temperature_2m"),
            precip_mm=_at("precipitation"),
            wind_kph=_at("windspeed_10m"),
            wind_dir_deg=_at("winddirection_10m"),
            source=source,
        )

    async def get_hourly_weather(
        self, hour_utc: datetime, lat: float, lon: float, station_or_grid: str
    ) -> WeatherObservation | None:
        hour = ensure_utc(hour_utc).replace(minute=0, second=0, microsecond=0)
        now_utc = datetime.now(timezone.utc)
        if self._nws_station and (now_utc - hour) <= timedelta(hours=2):
            try:
                obs = await self._fetch_nws_latest(hour, station_or_grid)
                if obs is not None and obs.temp_c is not None:
                    return obs
            except Exception:
                pass

        is_recent = (now_utc - hour) <= timedelta(days=7)
        archive_obs: WeatherObservation | None = None
        try:
            archive_obs = await self._fetch_open_meteo_hour(
                "https://archive-api.open-meteo.com/v1/archive",
                hour,
                lat,
                lon,
                station_or_grid,
                source="open_meteo",
            )
        except Exception:
            if not is_recent:
                raise
            archive_obs = None

        if archive_obs is not None and archive_obs.temp_c is not None:
            return archive_obs

        if is_recent:
            try:
                forecast_obs = await self._fetch_open_meteo_hour(
                    "https://api.open-meteo.com/v1/forecast",
                    hour,
                    lat,
                    lon,
                    station_or_grid,
                    source="open_meteo_forecast",
                )
                if forecast_obs is not None and forecast_obs.temp_c is not None:
                    return forecast_obs
                return forecast_obs or archive_obs
            except Exception:
                return archive_obs

        return archive_obs


async def enrich_trip(
    trip_start_utc: datetime,
    telemetry: Sequence[TelemetryReading],
    store: FuelAdvisorStore,
    elevation_provider: ElevationProvider,
    weather_provider: WeatherProvider,
    station_or_grid: str = "default_grid",
    reverse_geocoder: Any | None = None,
    place_provider: PlaceProvider | None = None,
) -> TripEnrichmentResult:
    """Enrich a completed trip with cached USGS 3DEP elevation climb and hourly weather."""
    sorted_tel = sorted(telemetry, key=lambda r: r.timestamp)
    cache_hits = 0
    fetched = 0
    failed = 0

    point_cells: list[tuple[int, int] | None] = []
    cached_by_cell: dict[tuple[int, int], float | None] = {}
    missing_cells: dict[tuple[int, int], tuple[float, float]] = {}

    for pt in sorted_tel:
        if pt.lat == 0.0 and pt.lon == 0.0:
            point_cells.append(None)
            continue
        cell_key = (round(pt.lat * 10000), round(pt.lon * 10000))
        point_cells.append(cell_key)
        if cell_key in cached_by_cell:
            cache_hits += 1
            continue
        cached_m = store.get_cached_elevation(pt.lat, pt.lon)
        if cached_m is not None:
            cached_by_cell[cell_key] = cached_m
            cache_hits += 1
        elif cell_key in missing_cells:
            cache_hits += 1
        else:
            missing_cells[cell_key] = (pt.lat, pt.lon)

    if missing_cells:
        sem = asyncio.Semaphore(10)

        async def _fetch_cell(
            ck: tuple[int, int], lat: float, lon: float
        ) -> tuple[tuple[int, int], float, float, float | None]:
            async with sem:
                try:
                    elev_m = await elevation_provider.get_elevation_m(lat, lon)
                except Exception:
                    elev_m = None
                return (ck, lat, lon, elev_m)

        results = await asyncio.gather(
            *(_fetch_cell(ck, lat, lon) for ck, (lat, lon) in missing_cells.items())
        )
        for ck, lat, lon, elev_m in results:
            if elev_m is not None:
                store.upsert_cached_elevation(lat, lon, elev_m)
                cached_by_cell[ck] = elev_m
                fetched += 1
            else:
                cached_by_cell[ck] = None
                failed += 1

    elevations: list[float | None] = [
        cached_by_cell.get(ck) if ck is not None else None for ck in point_cells
    ]

    climb_m = 0.0
    descent_m = 0.0
    prev_elev: float | None = None
    for elev in elevations:
        if elev is None:
            continue
        if prev_elev is not None:
            dh = elev - prev_elev
            if dh > 0.5:
                climb_m += dh
            elif dh < -0.5:
                descent_m += abs(dh)
        prev_elev = elev

    primary_hour = ensure_utc(trip_start_utc).replace(minute=0, second=0, microsecond=0)
    hour_anchors: dict[datetime, TelemetryReading] = {}
    first_gps_anchor: TelemetryReading | None = None
    for pt in sorted_tel:
        if pt.lat == 0.0 and pt.lon == 0.0:
            continue
        if first_gps_anchor is None:
            first_gps_anchor = pt
        hr = pt.timestamp.replace(minute=0, second=0, microsecond=0)
        hour_anchors.setdefault(hr, pt)

    if first_gps_anchor is not None and primary_hour not in hour_anchors:
        hour_anchors[primary_hour] = first_gps_anchor

    wx: WeatherObservation | None = None
    wx_cache_hit = False
    wx_fetched = 0
    wx_cache_hits = 0

    if not hour_anchors:
        wx = store.get_cached_weather(primary_hour, station_or_grid)
        wx_cache_hit = wx is not None
        if wx_cache_hit:
            wx_cache_hits = 1
    else:
        for hr, anchor in sorted(hour_anchors.items()):
            cached_wx = store.get_cached_weather(hr, station_or_grid)
            if cached_wx is not None:
                wx_cache_hits += 1
                if hr == primary_hour:
                    wx = cached_wx
                    wx_cache_hit = True
                continue
            try:
                fetched_wx = await weather_provider.get_hourly_weather(
                    hr, anchor.lat, anchor.lon, station_or_grid
                )
            except Exception:
                fetched_wx = None
            if fetched_wx is not None:
                store.upsert_cached_weather(fetched_wx)
                wx_fetched += 1
                if hr == primary_hour:
                    wx = fetched_wx

    if reverse_geocoder is not None and sorted_tel:
        end_pt = sorted_tel[-1]
        if (end_pt.lat != 0.0 or end_pt.lon != 0.0) and store.get_cached_geocode(end_pt.lat, end_pt.lon) is None:
            try:
                geo = await reverse_geocoder.reverse_geocode(end_pt.lat, end_pt.lon)
                if geo is not None:
                    store.upsert_cached_geocode(end_pt.lat, end_pt.lon, geo)
            except Exception:
                pass

    if place_provider is not None and sorted_tel:
        end_pt = sorted_tel[-1]
        if (end_pt.lat != 0.0 or end_pt.lon != 0.0) and store.get_cached_trip_place(end_pt.lat, end_pt.lon) is None:
            try:
                place = await place_provider.lookup_place(end_pt.lat, end_pt.lon)
                if place is not None:
                    place_name, place_cat = place
                    store.upsert_cached_trip_place(end_pt.lat, end_pt.lon, place_name, category=place_cat)
            except Exception:
                pass

    return TripEnrichmentResult(
        trip_start_utc=ensure_utc(trip_start_utc),
        points_total=len(sorted_tel),
        elevation_cache_hits=cache_hits,
        elevation_fetched=fetched,
        elevation_failed=failed,
        climb_meters=round(climb_m, 2),
        descent_meters=round(descent_m, 2),
        weather_cache_hit=wx_cache_hit,
        weather_hours_fetched=wx_fetched,
        weather_hours_cache_hits=wx_cache_hits,
        weather=wx,
    )


async def enrich_recent_trips(
    store: FuelAdvisorStore,
    config: AppConfig,
    days: int = 30,
    elevation_provider: ElevationProvider | None = None,
    weather_provider: WeatherProvider | None = None,
    home_geofence: tuple[float, float, float] | None = None,
    as_of: datetime | None = None,
    nws_station: str = "",
) -> list[TripEnrichmentResult]:
    """Enrich all recent GPS-tagged trips with cached USGS 3DEP elevation and weather."""
    now_utc = ensure_utc(as_of or datetime.now(timezone.utc))
    since = now_utc - timedelta(days=max(1, days))
    telemetry = store.get_telemetry_between(since, now_utc, include_stale=False)
    if not telemetry:
        return []

    samples = store.get_companion_samples_between(since, now_utc)
    trips = segment_trips_and_cycles(
        telemetry=telemetry,
        companion_samples=samples,
        home_geofence=home_geofence,
        config=config,
    )
    if not trips:
        return []

    results: list[TripEnrichmentResult] = []
    if elevation_provider is not None and weather_provider is not None:
        for t in trips:
            pts = [p for p in telemetry if t.start_utc <= p.timestamp <= t.end_utc]
            if any(not (p.lat == 0.0 and p.lon == 0.0) for p in pts):
                results.append(
                    await enrich_trip(
                        trip_start_utc=t.start_utc,
                        telemetry=pts,
                        store=store,
                        elevation_provider=elevation_provider,
                        weather_provider=weather_provider,
                    )
                )
        return results

    async with httpx.AsyncClient(timeout=8.0) as client:
        elev_adapter = elevation_provider or UsgsEpqsElevationAdapter(http_client=client)
        wx_adapter = weather_provider or OpenMeteoNwsWeatherAdapter(
            nws_station=nws_station,
            http_client=client,
        )
        for t in trips:
            pts = [p for p in telemetry if t.start_utc <= p.timestamp <= t.end_utc]
            if any(not (p.lat == 0.0 and p.lon == 0.0) for p in pts):
                results.append(
                    await enrich_trip(
                        trip_start_utc=t.start_utc,
                        telemetry=pts,
                        store=store,
                        elevation_provider=elev_adapter,
                        weather_provider=wx_adapter,
                    )
                )
    return results

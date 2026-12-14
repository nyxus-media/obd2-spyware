"""Tests for async post-trip USGS 3DEP elevation and Open-Meteo/NWS weather enrichment."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mazda_fuel_advisor.analytics_queries import build_trips_report
from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.enrichment import enrich_recent_trips, enrich_trip
from mazda_fuel_advisor.models import TelemetryReading, WeatherObservation


class FakeElevationProvider:
    def __init__(self, fail: bool = False) -> None:
        self.calls = 0
        self.fail = fail

    async def get_elevation_m(self, lat: float, lon: float) -> float | None:
        self.calls += 1
        if self.fail:
            raise RuntimeError("upstream timeout")
        # Linear ramp by latitude for predictable climb
        return 40.0 + (lat - 39.2900) * 1000.0


class FakeWeatherProvider:
    def __init__(self, fail: bool = False) -> None:
        self.calls = 0
        self.fail = fail

    async def get_hourly_weather(
        self, hour_utc: datetime, lat: float, lon: float, station_or_grid: str
    ) -> WeatherObservation | None:
        self.calls += 1
        if self.fail:
            raise RuntimeError("weather unavailable")
        return WeatherObservation(
            hour_utc=hour_utc,
            station_or_grid=station_or_grid,
            temp_c=11.0,
            precip_mm=0.2,
            wind_kph=9.5,
            wind_dir_deg=210.0,
            source="open_meteo",
        )


async def test_enrich_trip_caches_elevation_on_10m_grid_and_weather_hourly(
    tmp_path: Path,
) -> None:
    """Slice 2.4: Repeated roads hit 10 m elevation cache (0 network calls); weather cached hourly."""
    store = FuelAdvisorStore(tmp_path / "enrich.db")
    elev_provider = FakeElevationProvider()
    wx_provider = FakeWeatherProvider()
    try:
        t0 = datetime(2026, 12, 8, 17, 15, tzinfo=timezone.utc)
        # 5 points: first 3 share the same ~10 m cell (39.29000..39.29004 -> round(lat*10000)==392900)
        # Remaining 2 climb to 39.2960 (+6 m) and 39.3020 (+12 m total)
        pts = [
            TelemetryReading(timestamp=t0, fuel_pct=60.0, lat=39.29001, lon=-89.49501),
            TelemetryReading(timestamp=t0 + timedelta(seconds=5), fuel_pct=60.0, lat=39.29002, lon=-89.49502),
            TelemetryReading(timestamp=t0 + timedelta(seconds=10), fuel_pct=60.0, lat=39.29003, lon=-89.49503),
            TelemetryReading(timestamp=t0 + timedelta(seconds=30), fuel_pct=59.9, lat=39.29600, lon=-89.49500),
            TelemetryReading(timestamp=t0 + timedelta(seconds=60), fuel_pct=59.8, lat=39.30200, lon=-89.49500),
        ]

        res1 = await enrich_trip(
            trip_start_utc=t0,
            telemetry=pts,
            store=store,
            elevation_provider=elev_provider,
            weather_provider=wx_provider,
        )
        assert res1.points_total == 5
        assert res1.elevation_fetched == 3
        assert res1.elevation_cache_hits == 2
        assert res1.elevation_failed == 0
        assert res1.climb_meters == pytest.approx(12.0, abs=0.2)
        assert res1.weather_cache_hit is False
        assert res1.weather is not None
        assert res1.weather.temp_c == pytest.approx(11.0)
        assert wx_provider.calls == 1

        # Second trip on the exact same corridor & hour -> 0 elevation network calls, weather cache hit
        res2 = await enrich_trip(
            trip_start_utc=t0 + timedelta(minutes=20),
            telemetry=pts,
            store=store,
            elevation_provider=elev_provider,
            weather_provider=wx_provider,
        )
        assert res2.elevation_fetched == 0
        assert res2.elevation_cache_hits == 5
        assert elev_provider.calls == 3
        assert res2.weather_cache_hit is True
        assert wx_provider.calls == 1
    finally:
        store.close()


async def test_enrich_trip_handles_provider_errors_gracefully(tmp_path: Path) -> None:
    """Slice 2.5: Upstream timeouts/failures never crash enrich_trip."""
    store = FuelAdvisorStore(tmp_path / "enrich_err.db")
    try:
        t0 = datetime(2026, 12, 8, 17, 15, tzinfo=timezone.utc)
        pts = [
            TelemetryReading(timestamp=t0, fuel_pct=60.0, lat=39.2900, lon=-89.4950),
            TelemetryReading(timestamp=t0 + timedelta(seconds=15), fuel_pct=59.9, lat=39.2950, lon=-89.4950),
        ]
        res = await enrich_trip(
            trip_start_utc=t0,
            telemetry=pts,
            store=store,
            elevation_provider=FakeElevationProvider(fail=True),
            weather_provider=FakeWeatherProvider(fail=True),
        )
        assert res.elevation_failed == 2
        assert res.elevation_fetched == 0
        assert res.climb_meters == 0.0
        assert res.weather is None
    finally:
        store.close()


async def test_enrich_recent_trips_populates_climb_and_weather_in_trips_report(
    tmp_path: Path,
) -> None:
    """enrich_recent_trips populates caches so build_trips_report shows non-zero climb & weather."""
    store = FuelAdvisorStore(tmp_path / "recent_enrich.db")
    cfg = load_app_config("config.example.yaml")
    try:
        t0 = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)
        for idx, lat in enumerate((39.2900, 39.2950, 39.3000)):
            store.record_telemetry(
                TelemetryReading(
                    timestamp=t0 + timedelta(seconds=15 * idx),
                    fuel_pct=70.0,
                    lat=lat,
                    lon=-89.4950,
                    speed_mph=35.0,
                    fuel_rate_lph=3.5,
                )
            )

        res_list = await enrich_recent_trips(
            store=store,
            config=cfg,
            days=7,
            elevation_provider=FakeElevationProvider(),
            weather_provider=FakeWeatherProvider(),
            as_of=t0 + timedelta(minutes=5),
        )
        assert len(res_list) == 1
        assert res_list[0].climb_meters == pytest.approx(10.0, abs=0.2)

        rep = build_trips_report(store, cfg, days=7, as_of=t0 + timedelta(minutes=5))
        assert rep["total_trips"] == 1
        assert rep["trips"][0]["climb_meters"] == pytest.approx(10.0, abs=0.2)
        assert rep["trips"][0]["weather_temp_c"] == pytest.approx(11.0)
    finally:
        store.close()

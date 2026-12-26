"""Tests for async post-trip USGS 3DEP elevation and Open-Meteo/NWS weather enrichment."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mazda_fuel_advisor.analytics_queries import (
    build_trips_report,
    build_vehicle_health_report,
)
from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.enrichment import enrich_recent_trips, enrich_trip
from mazda_fuel_advisor.models import (
    CompanionSample,
    TelemetryReading,
    TripCategory,
    WeatherObservation,
)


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


class HourVaryingWeatherProvider:
    def __init__(self, temps_by_hour: dict[int, float]) -> None:
        self.calls = 0
        self._temps = temps_by_hour

    async def get_hourly_weather(
        self, hour_utc: datetime, lat: float, lon: float, station_or_grid: str
    ) -> WeatherObservation | None:
        self.calls += 1
        return WeatherObservation(
            hour_utc=hour_utc,
            station_or_grid=station_or_grid,
            temp_c=self._temps.get(hour_utc.hour, 10.0),
            precip_mm=0.0,
            wind_kph=8.0,
            wind_dir_deg=180.0,
            source="open_meteo",
        )


async def test_enrich_trip_caches_every_distinct_gps_hour_in_multi_hour_trip(
    tmp_path: Path,
) -> None:
    """Slice 3: Multi-hour trips fetch and cache weather for every distinct GPS-tagged hour."""
    store = FuelAdvisorStore(tmp_path / "multi_hr.db")
    elev_provider = FakeElevationProvider()
    wx_provider = HourVaryingWeatherProvider({17: 3.0, 18: 1.0, 19: -1.5, 20: -4.0})
    try:
        t0 = datetime(2026, 12, 19, 17, 10, tzinfo=timezone.utc)
        pts = [
            TelemetryReading(timestamp=t0, fuel_pct=70.0, lat=38.3200, lon=-77.4500),
            TelemetryReading(timestamp=datetime(2026, 12, 19, 18, 20, tzinfo=timezone.utc), fuel_pct=65.0, lat=38.3210, lon=-77.4510),
            TelemetryReading(timestamp=datetime(2026, 12, 19, 19, 40, tzinfo=timezone.utc), fuel_pct=60.0, lat=38.3220, lon=-77.4520),
            # Zero GPS coordinates in hour 20 must be skipped
            TelemetryReading(timestamp=datetime(2026, 12, 19, 20, 5, tzinfo=timezone.utc), fuel_pct=59.5, lat=0.0, lon=0.0),
        ]

        res1 = await enrich_trip(
            trip_start_utc=t0,
            telemetry=pts,
            store=store,
            elevation_provider=elev_provider,
            weather_provider=wx_provider,
        )
        assert wx_provider.calls == 3
        assert res1.weather_hours_fetched == 3
        assert res1.weather_hours_cache_hits == 0
        assert res1.weather_cache_hit is False
        assert res1.weather is not None
        assert res1.weather.temp_c == pytest.approx(3.0)

        res2 = await enrich_trip(
            trip_start_utc=t0,
            telemetry=pts,
            store=store,
            elevation_provider=elev_provider,
            weather_provider=wx_provider,
        )
        assert wx_provider.calls == 3
        assert res2.weather_hours_fetched == 0
        assert res2.weather_hours_cache_hits == 3
        assert res2.weather_cache_hit is True
    finally:
        store.close()


async def test_per_cycle_weather_attaches_to_cycles_and_flows_into_health_report(
    tmp_path: Path,
) -> None:
    """Slice 4: Per-cycle cached weather attaches to each cycle and flows into health report (with OBD fallback)."""
    cfg = load_app_config("config.example.yaml")

    def _seed_shift_store(db_path: Path) -> datetime:
        st = FuelAdvisorStore(db_path)
        t_base = datetime(2026, 12, 20, 17, 10, tzinfo=timezone.utc)
        for cyc_idx, (hr_offset, min_start) in enumerate(((0, 10), (1, 20), (2, 30))):
            c_start = t_base.replace(minute=min_start) + timedelta(hours=hr_offset)
            # 16-minute cold-start cycle at 60s cadence, plateauing at 77 C, OBD ambient=10 C
            for m in range(0, 17):
                ect = 30.0 if m == 0 else (30.0 + (47.0 * m / 8.0) if m < 8 else 77.0)
                st.record_telemetry(
                    TelemetryReading(
                        timestamp=c_start + timedelta(minutes=m),
                        fuel_pct=70.0 - cyc_idx * 5.0 - m * 0.1,
                        lat=38.3200 + m * 0.0005,
                        lon=-77.4500,
                        speed_mph=35.0,
                        maf_gps=6.0,
                        rpm=1500.0,
                        coolant_temp_c=round(ect, 1),
                        ambient_temp_c=10.0,
                        run_time_sec=m * 60,
                    )
                )
            st.upsert_companion_samples_batch(
                [
                    CompanionSample(
                        timestamp=c_start + timedelta(minutes=5),
                        trip_category=TripCategory.UBER_EATS_SHIFT,
                        shift_mode_active=True,
                    )
                ]
            )
        st.close()
        return t_base + timedelta(hours=3)

    # Case 1: With weather enrichment (15.5 C, 14.5 C, 2.0 C across hours 17, 18, 19)
    db_wx = tmp_path / "per_cycle_wx.db"
    as_of = _seed_shift_store(db_wx)
    store_wx = FuelAdvisorStore(db_wx)
    try:
        await enrich_recent_trips(
            store=store_wx,
            config=cfg,
            days=7,
            elevation_provider=FakeElevationProvider(),
            weather_provider=HourVaryingWeatherProvider({17: 15.5, 18: 14.5, 19: 2.0}),
            as_of=as_of,
        )

        rep = build_trips_report(store_wx, cfg, days=7, as_of=as_of)
        assert rep["total_trips"] == 1
        assert rep["trips"][0]["weather_temp_c"] == pytest.approx(15.5)
        cyc_temps = [c["weather_temp_c"] for c in rep["trips"][0]["cycles"]]
        assert cyc_temps == [pytest.approx(15.5), pytest.approx(14.5), pytest.approx(2.0)]

        health = build_vehicle_health_report(store_wx, cfg, days=7, as_of=as_of)
        sw = [a for a in health["active_anomalies"] if a["anomaly_key"] == "slow_warmup"]
        assert len(sw) == 1
        assert sw[0]["details"]["ambient_temp_c"] == [15.5, 14.5, 2.0]
        assert sw[0]["details"]["median_ambient_temp_c"] == pytest.approx(14.5)
        assert sw[0]["details"]["median_peak_15m_coolant_c"] == pytest.approx(77.0)
        assert "77 °C" in sw[0]["message"]
        assert "14.5 °C" in sw[0]["message"]

        assert len(health["warmup_series"]) == 3
        for item in health["warmup_series"]:
            assert item["max_coolant_15m_c"] == pytest.approx(77.0)
            assert item["max_coolant_c"] == pytest.approx(77.0)
            assert item["ambient_temp_c"] == pytest.approx(10.0)
            assert item["weather_temp_c"] is not None
    finally:
        store_wx.close()

    # Case 2: Without weather enrichment -> falls back to OBD ambient_temp_c (10.0 C)
    db_no_wx = tmp_path / "per_cycle_no_wx.db"
    as_of_2 = _seed_shift_store(db_no_wx)
    store_no_wx = FuelAdvisorStore(db_no_wx)
    try:
        health_fb = build_vehicle_health_report(store_no_wx, cfg, days=7, as_of=as_of_2)
        sw_fb = [a for a in health_fb["active_anomalies"] if a["anomaly_key"] == "slow_warmup"]
        assert len(sw_fb) == 1
        assert sw_fb[0]["details"]["ambient_temp_c"] == [10.0, 10.0, 10.0]
        assert sw_fb[0]["details"]["median_ambient_temp_c"] == pytest.approx(10.0)
        assert "10.0 °C" in sw_fb[0]["message"]
    finally:
        store_no_wx.close()


def test_parse_nominatim_place_label_extracts_poi_retail_and_street_address() -> None:
    from mazda_fuel_advisor.enrichment import parse_nominatim_place_label

    dennys = {
        "name": "Denny's",
        "category": "amenity",
        "type": "restaurant",
        "address": {"amenity": "Denny's", "house_number": "10360", "road": "Patriot Highway", "city": "Fredericksburg"},
    }
    assert parse_nominatim_place_label(dennys) == ("Denny's", "amenity")

    mazda = {
        "name": "Safford Mazda of Fredericksburg",
        "category": "shop",
        "type": "car",
        "address": {"shop": "Safford Mazda of Fredericksburg", "road": "Patriot Highway", "city": "Fredericksburg"},
    }
    assert parse_nominatim_place_label(mazda) == ("Safford Mazda of Fredericksburg", "shop")

    central_park = {
        "name": "",
        "category": "amenity",
        "type": "parking",
        "address": {"road": "Trade Street", "retail": "Central Park", "suburb": "Celebrate Virginia", "city": "Fredericksburg"},
    }
    assert parse_nominatim_place_label(central_park) == ("Central Park", "amenity")

    culpeper_home = {
        "name": "",
        "category": "building",
        "type": "yes",
        "address": {"house_number": "883", "road": "Woodcrest Loop", "neighbourhood": "Catalpa Hills", "city": "Culpeper"},
    }
    assert parse_nominatim_place_label(culpeper_home) == ("883 Woodcrest Loop, Culpeper", "building")

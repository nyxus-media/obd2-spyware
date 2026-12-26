"""Tests for FastAPI telemetry ingestion server and orchestration."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.models import NtfyPayload, StationCandidate
from mazda_fuel_advisor.server import create_app


class FakeStationProvider:
    def __init__(self, stations: list[StationCandidate]) -> None:
        self.stations = stations
        self.calls = 0

    async def get_candidates(
        self, lat: float, lon: float, now: datetime, force_refresh: bool = False
    ) -> list[StationCandidate]:
        self.calls += 1
        return list(self.stations)


class FakeNotifier:
    def __init__(self) -> None:
        self.sent: list[NtfyPayload] = []

    async def send(self, payload: NtfyPayload) -> None:
        self.sent.append(payload)


@pytest.fixture
def server_env(tmp_path: Path):
    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "server.db")
    provider = FakeStationProvider(
        [
            StationCandidate(
                place_id="sheetz_1",
                name="Sheetz",
                address="2001 Main St",
                lat=39.2950,
                lon=-89.4950,
                is_costco=False,
                price_per_gal=3.05,
                is_open=True,
            )
        ]
    )
    notifier = FakeNotifier()
    app = create_app(
        store=store,
        station_provider=provider,
        notifier=notifier,
        config=cfg,
        api_key="test-secret-key",
    )
    client = TestClient(app)
    try:
        yield client, store, provider, notifier, cfg
    finally:
        store.close()


def test_telemetry_requires_valid_api_key_and_health_works(server_env) -> None:
    """Slice 5.1: Missing/invalid X-API-Key returns 401; /health returns status."""
    client, *_ = server_env
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["alert_level"] == "OK"

    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "fuel_pct": 55.0,
        "lat": 39.30,
        "lon": -89.46,
    }
    assert client.post("/telemetry", json=payload).status_code == 401
    assert (
        client.post("/telemetry", json=payload, headers={"X-API-Key": "wrong"}).status_code
        == 401
    )


def test_low_telemetry_triggers_single_lookup_and_respects_cooldown(tmp_path: Path) -> None:
    """Slice 5.2: >20% readings never call provider; <=20% calls provider once and cooldown suppresses."""
    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "orch.db")
    provider = FakeStationProvider(
        [
            StationCandidate(
                place_id="sheetz_1",
                name="Sheetz",
                address="2001 Main St",
                lat=39.2950,
                lon=-89.4950,
                is_costco=False,
                price_per_gal=3.05,
                is_open=True,
            )
        ]
    )
    notifier = FakeNotifier()
    current_time = datetime(2026, 12, 8, 17, 0, tzinfo=timezone.utc)
    app = create_app(
        store=store,
        station_provider=provider,
        notifier=notifier,
        config=cfg,
        api_key="k",
        now_fn=lambda: current_time,
    )
    client = TestClient(app)
    headers = {"X-API-Key": "k"}

    try:
        # 3 normal readings above 20% -> 0 provider calls, 0 notifications
        for i in range(3):
            ts = current_time
            resp = client.post(
                "/telemetry",
                json={
                    "timestamp": ts.isoformat(),
                    "fuel_pct": 45.0,
                    "lat": 39.2950,
                    "lon": -89.4800,
                    "bearing": 270.0,
                    "speed_mph": 30.0,
                },
                headers=headers,
            )
            assert resp.status_code == 200
            current_time = current_time + timedelta(seconds=30)

        assert provider.calls == 0
        assert len(notifier.sent) == 0

        # Drop to 18% (after 4-min window clears so average <= 20%)
        current_time = current_time + timedelta(minutes=5)
        for pct in (19.0, 18.5, 18.0):
            resp = client.post(
                "/telemetry",
                json={
                    "timestamp": current_time.isoformat(),
                    "fuel_pct": pct,
                    "lat": 39.2950,
                    "lon": -89.4800,
                    "bearing": 270.0,
                    "speed_mph": 30.0,
                },
                headers=headers,
            )
            assert resp.status_code == 200
            current_time = current_time + timedelta(seconds=30)

        assert provider.calls == 1
        assert len(notifier.sent) == 1
        assert notifier.sent[0].priority == 4

        # Next reading 1 min later inside cooldown -> no provider call, no notification
        resp2 = client.post(
            "/telemetry",
            json={
                "timestamp": current_time.isoformat(),
                "fuel_pct": 17.5,
                "lat": 39.2950,
                "lon": -89.4820,
                "bearing": 270.0,
                "speed_mph": 30.0,
            },
            headers=headers,
        )
        assert resp2.status_code == 200
        assert resp2.json()["notified"] is False
        assert provider.calls == 1
        assert len(notifier.sent) == 1
    finally:
        store.close()


def test_opportunistic_costco_closing_alert_makes_zero_provider_calls(tmp_path: Path) -> None:
    """Slice 5.3: 42% near Sample Costco 30m before close notifies once with 0 Places calls."""
    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "opp.db")
    provider = FakeStationProvider([])
    notifier = FakeNotifier()
    # Tuesday 2026-12-08 21:30 ET = 2026-12-09 02:30 UTC
    current_time = datetime(2026, 12, 9, 2, 29, tzinfo=timezone.utc)
    app = create_app(
        store=store,
        station_provider=provider,
        notifier=notifier,
        config=cfg,
        api_key="k",
        now_fn=lambda: current_time,
    )
    client = TestClient(app)
    headers = {"X-API-Key": "k"}

    try:
        # 3 fresh readings at 42% near Sample Costco -> 3rd triggers opportunity alert
        for _ in range(3):
            resp = client.post(
                "/telemetry",
                json={
                    "timestamp": current_time.isoformat(),
                    "fuel_pct": 42.0,
                    "lat": 39.2905,
                    "lon": -89.4880,
                    "bearing": 270.0,
                    "speed_mph": 30.0,
                },
                headers=headers,
            )
            assert resp.status_code == 200
            current_time = current_time + timedelta(seconds=30)

        assert provider.calls == 0
        assert len(notifier.sent) == 1
        assert notifier.sent[0].priority == 3
        assert "Costco Closes in" in notifier.sent[0].title

        # 4th reading same evening -> suppressed
        resp4 = client.post(
            "/telemetry",
            json={
                "timestamp": current_time.isoformat(),
                "fuel_pct": 41.5,
                "lat": 39.2905,
                "lon": -89.4900,
                "bearing": 270.0,
                "speed_mph": 30.0,
            },
            headers=headers,
        )
        assert resp4.status_code == 200
        assert resp4.json()["notified"] is False
        assert len(notifier.sent) == 1
    finally:
        store.close()


def test_torque_get_requires_auth_and_returns_exact_ok_bang(server_env) -> None:
    """Slice T1: GET /torque enforces API key (header or query) and returns exact 'OK!'."""
    client, *_ = server_env
    assert client.get("/torque?v=8").status_code == 401
    assert client.get("/torque?v=8&key=wrong").status_code == 401

    resp_query = client.get("/torque?v=8&key=test-secret-key")
    assert resp_query.status_code == 200
    assert resp_query.text == "OK!"
    assert resp_query.headers["content-type"].startswith("text/plain")

    resp_hdr = client.get("/torque?v=8", headers={"X-API-Key": "test-secret-key"})
    assert resp_hdr.status_code == 200
    assert resp_hdr.text == "OK!"


def test_torque_get_parses_k_codes_and_triggers_pipeline(tmp_path: Path) -> None:
    """Slice T2: Maps k2f, k0d (km/h->mph), kff1005 (lon), kff1006 (lat), kff1007 (bearing) & alerts."""
    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "torque.db")
    provider = FakeStationProvider(
        [
            StationCandidate(
                place_id="sheetz_1",
                name="Sheetz",
                address="2001 Main St",
                lat=39.2950,
                lon=-89.4950,
                is_costco=False,
                price_per_gal=3.05,
                is_open=True,
            )
        ]
    )
    notifier = FakeNotifier()
    current_time = datetime(2026, 12, 8, 17, 0, tzinfo=timezone.utc)
    app = create_app(
        store=store,
        station_provider=provider,
        notifier=notifier,
        config=cfg,
        api_key="k",
        now_fn=lambda: current_time,
    )
    client = TestClient(app)

    try:
        for i in range(3):
            epoch_ms = int(current_time.timestamp() * 1000)
            resp = client.get(
                "/torque",
                params={
                    "key": "k",
                    "v": "8",
                    "session": "12345",
                    "time": str(epoch_ms),
                    "k2f": "18.5",
                    "k0d": "48.2803",  # ~30.0 mph
                    "kff1005": "-89.4800",  # Torque ff1005 = Longitude
                    "kff1006": "39.2950",   # Torque ff1006 = Latitude
                    "kff1007": "270.0",     # Bearing
                },
            )
            assert resp.status_code == 200
            assert resp.text == "OK!"
            current_time = current_time + timedelta(seconds=30)

        latest = store.get_latest_telemetry()
        assert latest is not None
        assert latest.lat == pytest.approx(39.2950)
        assert latest.lon == pytest.approx(-89.4800)
        assert latest.speed_mph == pytest.approx(30.0, abs=0.1)
        assert latest.bearing == pytest.approx(270.0)
        assert latest.fuel_pct == pytest.approx(18.5)
        assert latest.raw_pid == "0x2F"
        assert latest.source == "torque_web_upload"
        assert provider.calls == 1
        assert len(notifier.sent) == 1
        assert notifier.sent[0].priority == 4
    finally:
        store.close()


def test_torque_get_metadata_or_incomplete_packet_returns_ok_without_logging(server_env) -> None:
    """Slice T3: Incomplete Torque profile/pre-GPS packets return 'OK!' and are not logged."""
    client, store, *_ = server_env
    resp = client.get(
        "/torque",
        params={
            "key": "test-secret-key",
            "v": "8",
            "session": "123",
            "userShortName2f": "Fuel",
        },
    )
    assert resp.status_code == 200
    assert resp.text == "OK!"
    assert store.get_latest_telemetry() is None


def test_torque_get_parses_extended_k_codes_and_ignores_malformed_optionals(server_env) -> None:
    """Slice 1.2: Extended OBD/GPS k-codes are persisted; NaN/inf/'-' degrade to None."""
    client, store, *_ = server_env
    epoch_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    resp = client.get(
        "/torque",
        params={
            "key": "test-secret-key",
            "time": str(epoch_ms),
            "k2f": "62.0",
            "kff1005": "-89.4950",
            "kff1006": "39.2905",
            "kff1007": "180.0",
            "k0d": "64.3738",
            "k10": "3.42",
            "k44": "1.0",
            "k06": "-1.56",
            "k07": "2.34",
            "k5e": "1.1",
            "k0c": "1850",
            "k04": "32.5",
            "k05": "88",
            "k0f": "24",
            "k46": "15",
            "k11": "18.4",
            "k1f": "420",
            "k31": "1250",
            "ka6": "18420.5",
            "k42": "14.2",
            "kff1010": "52.3",
            "kff1239": "4.5",
        },
    )
    assert resp.status_code == 200
    assert resp.text == "OK!"

    latest = store.get_latest_telemetry()
    assert latest is not None
    assert latest.maf_gps == pytest.approx(3.42)
    assert latest.commanded_lambda == pytest.approx(1.0)
    assert latest.stft_pct == pytest.approx(-1.56)
    assert latest.ltft_pct == pytest.approx(2.34)
    assert latest.fuel_rate_lph == pytest.approx(1.1)
    assert latest.rpm == pytest.approx(1850.0)
    assert latest.engine_load_pct == pytest.approx(32.5)
    assert latest.coolant_temp_c == pytest.approx(88.0)
    assert latest.intake_air_temp_c == pytest.approx(24.0)
    assert latest.ambient_temp_c == pytest.approx(15.0)
    assert latest.throttle_pct == pytest.approx(18.4)
    assert latest.run_time_sec == 420
    assert latest.dist_since_clear_km == pytest.approx(1250.0)
    assert latest.odometer_km == pytest.approx(18420.5)
    assert latest.control_module_v == pytest.approx(14.2)
    assert latest.gps_altitude_m == pytest.approx(52.3)
    assert latest.gps_accuracy_m == pytest.approx(4.5)

    # Malformed optional k-codes must degrade to None while still returning OK!
    resp2 = client.get(
        "/torque",
        params={
            "key": "test-secret-key",
            "time": str(epoch_ms + 15000),
            "k2f": "61.5",
            "kff1005": "-89.4950",
            "kff1006": "39.2905",
            "k10": "NaN",
            "k05": "-",
            "k42": "inf",
            "k1f": "bad",
        },
    )
    assert resp2.status_code == 200
    assert resp2.text == "OK!"
    latest2 = store.get_latest_telemetry()
    assert latest2 is not None
    assert latest2.maf_gps is None
    assert latest2.coolant_temp_c is None
    assert latest2.control_module_v is None
    assert latest2.run_time_sec is None


def test_companion_batch_gzip_and_timeline_upload_and_dashboard_apis(tmp_path: Path) -> None:
    """Slice 3.1: Gzipped companion batch, Timeline.json upload, sync enrichment, and /api/v1/*."""
    import gzip
    import json

    from mazda_fuel_advisor.models import RefuelEvent, WeatherObservation

    class FakeElev:
        async def get_elevation_m(self, lat: float, lon: float) -> float | None:
            return 50.0 + (lat - 39.29) * 100.0

    class FakeWx:
        async def get_hourly_weather(
            self, hour_utc: datetime, lat: float, lon: float, station_or_grid: str
        ) -> WeatherObservation | None:
            return WeatherObservation(
                hour_utc=hour_utc,
                station_or_grid=station_or_grid,
                temp_c=12.5,
                precip_mm=0.0,
                wind_kph=8.0,
            )

    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "v1.db")
    base = datetime(2026, 12, 8, 17, 0, tzinfo=timezone.utc)
    now_ref = base
    app = create_app(
        store=store,
        station_provider=FakeStationProvider([]),
        notifier=FakeNotifier(),
        config=cfg,
        api_key="secret",
        now_fn=lambda: now_ref,
        elevation_provider=FakeElev(),
        weather_provider=FakeWx(),
        home_geofence=(39.2905, -89.4950, 0.15),
    )
    client = TestClient(app)
    headers = {"X-API-Key": "secret"}

    try:
        store.record_refuel(
            RefuelEvent(
                timestamp=base - timedelta(days=1),
                gallons=10.0,
                price_per_gal=3.0,
                station="Costco",
                odometer=10000.0,
            )
        )
        # Seed 3 OBD readings via /torque
        for i in range(3):
            ts = base + timedelta(seconds=30 * i)
            now_ref = ts
            resp = client.get(
                "/torque",
                params={
                    "key": "secret",
                    "time": str(int(ts.timestamp() * 1000)),
                    "k2f": "65.0",
                    "kff1005": "-89.4950",
                    "kff1006": f"{39.2905 + 0.002 * i:.6f}",
                    "k0d": "48.0",
                    "k10": "5.2",
                    "k44": "1.0",
                    "k05": "85.0",
                    "k07": "1.5",
                    "k0c": "1800",
                    "k04": "30.0",
                    "k42": "14.2",
                    "k1f": str(60 + 30 * i),
                },
            )
            assert resp.status_code == 200

        # Unauthorized check on /api/v1/overview
        assert client.get("/api/v1/overview").status_code == 401

        # Gzipped companion batch
        batch_body = json.dumps(
            {
                "samples": [
                    {
                        "timestamp": (base + timedelta(seconds=30)).isoformat(),
                        "baro_hpa": 1014.0,
                        "activity_type": "IN_VEHICLE",
                        "activity_confidence": 95,
                        "accel_harsh_brake_count": 1,
                        "trip_category": "uber_eats_shift",
                        "shift_mode_active": True,
                    }
                ],
                "notifications": [
                    {
                        "timestamp": (base + timedelta(seconds=45)).isoformat(),
                        "package_name": "com.ubercab.driver",
                        "event_kind": "offer",
                        "title": "Delivery Request",
                        "summary": "$8.50",
                    }
                ],
            }
        ).encode("utf-8")
        gz = gzip.compress(batch_body)
        r_batch = client.post(
            "/api/v1/companion/batch",
            content=gz,
            headers={
                **headers,
                "Content-Type": "application/json",
                "Content-Encoding": "gzip",
            },
        )
        assert r_batch.status_code == 200
        assert r_batch.json()["samples_inserted"] == 1
        assert r_batch.json()["notifications_inserted"] == 1

        # Replay is idempotent
        r_replay = client.post(
            "/api/v1/companion/batch",
            content=gz,
            headers={
                **headers,
                "Content-Type": "application/json",
                "Content-Encoding": "gzip",
            },
        )
        assert r_replay.json()["samples_skipped"] == 1

        # Timeline.json upload
        r_tl = client.post(
            "/api/v1/timeline/import",
            json={
                "semanticSegments": [
                    {
                        "startTime": (base + timedelta(minutes=1)).isoformat(),
                        "endTime": (base + timedelta(minutes=15)).isoformat(),
                        "visit": {
                            "topCandidate": {
                                "placeId": "p1",
                                "placeName": "Sheetz",
                                "placeLocation": {"latLng": "39.2945°, -89.4950°"},
                            }
                        },
                    }
                ]
            },
            headers=headers,
        )
        assert r_tl.status_code == 200
        assert r_tl.json()["inserted"] == 1

        # Enrich sync
        r_enr = client.post(
            "/api/v1/trips/enrich?sync=true",
            json={"trip_start_utc": base.isoformat()},
            headers=headers,
        )
        assert r_enr.status_code == 200
        assert r_enr.json()["points_total"] == 3
        assert r_enr.json()["weather"]["temp_c"] == pytest.approx(12.5)

        # Dashboard endpoints
        ov = client.get("/api/v1/overview", headers=headers).json()
        assert ov["shift_mode_active"] is True
        assert ov["trip_category"] == "uber_eats_shift"
        assert ov["summary_7d"]["trips"] == 1

        trips_res = client.get("/api/v1/trips", headers=headers).json()
        assert trips_res["total_trips"] == 1
        assert trips_res["trips"][0]["place_label"] == "Delivery Shift"

        detail = client.get(
            "/api/v1/trips/detail",
            params={"start_utc": base.isoformat()},
            headers=headers,
        ).json()
        assert len(detail["route_points"]) == 3
        assert detail["route_points"][0]["elevation_m"] is not None

        eff = client.get("/api/v1/efficiency", headers=headers).json()
        assert eff["totals"]["trips"] == 1

        health = client.get("/api/v1/health", headers=headers).json()
        assert health["active_anomalies"] == []
    finally:
        store.close()


def test_sustained_coolant_overheat_triggers_health_ntfy_once_with_cooldown(
    tmp_path: Path,
) -> None:
    """Slice 3.2: Sustained ECT >=105 C (>=15s) fires 1 priority-5 health alert with 24h cooldown."""
    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "health_ntfy.db")
    notifier = FakeNotifier()
    now_ref = datetime(2026, 12, 8, 18, 0, tzinfo=timezone.utc)
    app = create_app(
        store=store,
        station_provider=FakeStationProvider([]),
        notifier=notifier,
        config=cfg,
        api_key="secret",
        now_fn=lambda: now_ref,
    )
    client = TestClient(app)
    headers = {"X-API-Key": "secret"}

    try:
        for offset in (0, 20, 35):
            ts = now_ref + timedelta(seconds=offset)
            now_ref = ts
            resp = client.post(
                "/telemetry",
                json={
                    "timestamp": ts.isoformat(),
                    "fuel_pct": 65.0,
                    "lat": 39.2950,
                    "lon": -89.4950,
                    "speed_mph": 30.0,
                    "coolant_temp_c": 108.0,
                },
                headers=headers,
            )
            assert resp.status_code == 200

        health_alerts = [n for n in notifier.sent if "Overheat" in n.title]
        assert len(health_alerts) == 1
        assert health_alerts[0].priority == 5
    finally:
        store.close()


def test_timeline_import_accepts_gzip_and_is_idempotent(tmp_path: Path) -> None:
    """Gzipped POST /api/v1/timeline/import decompresses, batch-commits, and is idempotent."""
    import gzip
    import json

    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "tl_gzip.db")
    app = create_app(
        store=store,
        station_provider=FakeStationProvider([]),
        notifier=FakeNotifier(),
        config=cfg,
        api_key="secret",
    )
    client = TestClient(app)
    headers = {
        "X-API-Key": "secret",
        "Content-Type": "application/json",
        "Content-Encoding": "gzip",
    }

    try:
        base = datetime(2026, 12, 8, 17, 0, tzinfo=timezone.utc)
        gz = gzip.compress(
            json.dumps(
                {
                    "semanticSegments": [
                        {
                            "startTime": base.isoformat(),
                            "endTime": (base + timedelta(minutes=10)).isoformat(),
                            "visit": {
                                "topCandidate": {
                                    "placeId": "p1",
                                    "placeName": "Home",
                                    "placeLocation": {"latLng": "39.2905°, -89.4950°"},
                                }
                            },
                        },
                        {
                            "startTime": (base + timedelta(minutes=20)).isoformat(),
                            "endTime": (base + timedelta(minutes=35)).isoformat(),
                            "visit": {
                                "topCandidate": {
                                    "placeId": "p2",
                                    "placeName": "Costco",
                                    "placeLocation": {"latLng": "39.2905°, -89.5155°"},
                                }
                            },
                        },
                    ]
                }
            ).encode("utf-8")
        )
        r1 = client.post("/api/v1/timeline/import", content=gz, headers=headers)
        assert r1.status_code == 200
        assert r1.json()["inserted"] == 2

        r2 = client.post("/api/v1/timeline/import", content=gz, headers=headers)
        assert r2.status_code == 200
        assert r2.json()["inserted"] == 0
        assert r2.json()["skipped_unchanged"] == 2
    finally:
        store.close()


def test_telemetry_batch_gzip_ingests_and_deduplicates(tmp_path: Path) -> None:
    """Slice 4.2: Gzipped POST /api/v1/telemetry/batch ingests OBD+GPS readings and deduplicates."""
    import gzip
    import json

    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "tel_batch.db")
    app = create_app(
        store=store,
        station_provider=FakeStationProvider([]),
        notifier=FakeNotifier(),
        config=cfg,
        api_key="secret",
    )
    client = TestClient(app)
    headers = {
        "X-API-Key": "secret",
        "Content-Type": "application/json",
        "Content-Encoding": "gzip",
    }

    try:
        base = datetime(2026, 12, 11, 18, 0, tzinfo=timezone.utc)
        gz = gzip.compress(
            json.dumps(
                {
                    "readings": [
                        {
                            "timestamp": base.isoformat(),
                            "fuel_pct": 58.2,
                            "lat": 39.2905,
                            "lon": -89.4950,
                            "speed_mph": 35.0,
                            "maf_gps": 4.8,
                            "rpm": 1950.0,
                            "coolant_temp_c": 88.0,
                            "control_module_v": 14.2,
                            "run_time_sec": 300,
                            "source": "vlinker_fd_v2",
                        },
                        {
                            "timestamp": (base + timedelta(seconds=5)).isoformat(),
                            "fuel_pct": 58.1,
                            "lat": 39.2910,
                            "lon": -89.4952,
                            "speed_mph": 36.0,
                            "maf_gps": 5.0,
                            "rpm": 2000.0,
                            "coolant_temp_c": 88.0,
                            "control_module_v": 14.2,
                            "run_time_sec": 305,
                            "source": "vlinker_fd_v2",
                        },
                    ]
                }
            ).encode("utf-8")
        )
        r1 = client.post("/api/v1/telemetry/batch", content=gz, headers=headers)
        assert r1.status_code == 200
        assert r1.json()["inserted"] == 2
        assert r1.json()["skipped_duplicate"] == 0

        r2 = client.post("/api/v1/telemetry/batch", content=gz, headers=headers)
        assert r2.status_code == 200
        assert r2.json()["inserted"] == 0
        assert r2.json()["skipped_duplicate"] == 2
    finally:
        store.close()




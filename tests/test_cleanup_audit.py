"""Regression tests covering functional, reliability, and deepening fixes from the audit."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from mazda_fuel_advisor.calendar_autostart import (
    CachedCalendarShiftEndProvider,
    ServerEnsureResult,
    check_and_ensure_server,
)
from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.enrichment import OpenMeteoNwsWeatherAdapter, enrich_trip
from mazda_fuel_advisor.hours import minutes_until_close
from mazda_fuel_advisor.mcp_server import FuelAdvisorMCPService
from mazda_fuel_advisor.models import (
    EarningsTransaction,
    HealthAnomaly,
    NtfyPayload,
    OrderTagRecord,
    ParsedWeeklyStatement,
    StationCandidate,
    TelemetryReading,
    WeeklyEarningsReport,
)
from mazda_fuel_advisor.offer_advisor import (
    parse_offer_text_nodes,
    query_nearby_area_stats,
)
from mazda_fuel_advisor.server import create_app
from mazda_fuel_advisor.sheets_sync import (
    GoogleSheetsWeeklyEarningsSync,
    build_vehicle_health_rows,
)
from mazda_fuel_advisor.stations import GooglePlacesStationAdapter


class _NullStationProvider:
    async def get_candidates(
        self, lat: float, lon: float, now: datetime, force_refresh: bool = False
    ) -> list[StationCandidate]:
        return []


class _RecordingNotifier:
    def __init__(self) -> None:
        self.sent: list[NtfyPayload] = []

    async def send(self, payload: NtfyPayload) -> None:
        self.sent.append(payload)


class _ConstElevationProvider:
    async def get_elevation_m(self, lat: float, lon: float) -> float | None:
        return 42.0


def test_minutes_until_close_supports_midnight_and_overnight() -> None:
    hours = {
        "mon": "06:00-00:00",
        "tue": "06:00-02:00",
        "wed": "00:00-24:00",
    }
    # Monday 23:30 EST -> 2026-12-08 04:30 UTC -> 30 minutes until 00:00
    mon_late = datetime(2026, 12, 8, 4, 30, tzinfo=timezone.utc)
    assert minutes_until_close(hours, mon_late, "America/New_York") == 30

    # Wednesday 01:15 EST (spillover from Tuesday 06:00-02:00) -> 45 minutes left
    wed_early = datetime(2026, 12, 9, 6, 15, tzinfo=timezone.utc)
    assert minutes_until_close(hours, wed_early, "America/New_York") == 45

    # Wednesday 23:45 EST ("00:00-24:00") -> 15 minutes until 24:00
    wed_late = datetime(2026, 12, 10, 4, 45, tzinfo=timezone.utc)
    assert minutes_until_close(hours, wed_late, "America/New_York") == 15


def test_station_cache_does_not_suppress_new_corridor_and_guards_zero_gps(
    tmp_path: Path,
) -> None:
    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "stations.db")
    try:
        now = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)
        # Cache a priced station 30+ miles away (Springfield)
        far_station = StationCandidate(
            place_id="far_sheetz",
            name="Far Sheetz",
            address="1 Far Rd",
            lat=39.7817,
            lon=-89.6501,
            is_costco=False,
            price_per_gal=2.99,
            is_open=True,
            price_updated_at=now,
            station_updated_at=now,
        )
        store.upsert_cached_stations([far_station], now=now)

        places_calls: list[tuple[float, float]] = []

        async def _handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            center = body["locationBias"]["circle"]["center"]
            places_calls.append((center["latitude"], center["longitude"]))
            return httpx.Response(
                200,
                json={
                    "places": [
                        {
                            "id": "local_wawa",
                            "displayName": {"text": "Local Wawa"},
                            "formattedAddress": "100 Local Rd",
                            "location": {"latitude": 38.3016, "longitude": -77.5096},
                            "currentOpeningHours": {"openNow": True},
                            "fuelOptions": {
                                "fuelPrices": [
                                    {
                                        "type": "REGULAR_UNLEADED",
                                        "price": {"units": "3", "nanos": 150000000},
                                    }
                                ]
                            },
                        }
                    ]
                },
            )

        async def _run() -> None:
            async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
                adapter = GooglePlacesStationAdapter(
                    api_key="test-places-key",
                    store=store,
                    config=cfg,
                    http_client=client,
                )
                # Pre-fix (0, 0) GPS must skip Google Places entirely
                zero_res = await adapter.get_candidates(0.0, 0.0, now=now)
                assert len(places_calls) == 0
                assert any(s.place_id == "far_sheetz" for s in zero_res)

                # New corridor (Fredericksburg, > 500 mi from far_sheetz) must fetch Places
                new_res = await adapter.get_candidates(38.3016, -77.5096, now=now)
                assert len(places_calls) == 1
                assert any(s.place_id == "local_wawa" for s in new_res)

                # Immediate second call in the same corridor hits local cache
                cached_res = await adapter.get_candidates(38.3020, -77.5100, now=now)
                assert len(places_calls) == 1
                assert any(s.place_id == "local_wawa" for s in cached_res)

        asyncio.run(_run())
    finally:
        store.close()


def test_server_batch_and_live_fire_persistent_vehicle_health_alerts(
    tmp_path: Path,
) -> None:
    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "health_alerts.db")
    try:
        t0 = datetime(2026, 12, 18, 14, 0, tzinfo=timezone.utc)
        now_val = t0 + timedelta(hours=1)
        notifier = _RecordingNotifier()
        app = create_app(
            store=store,
            station_provider=_NullStationProvider(),  # type: ignore[arg-type]
            notifier=notifier,  # type: ignore[arg-type]
            config=cfg,
            api_key="test-key",
            now_fn=lambda: now_val,
        )
        client = TestClient(app)

        # Two ignition cycles separated by 20 minutes, both with low charging voltage (12.8V) for >= 60s
        readings: list[dict[str, Any]] = []
        for cyc_offset in (0, 20):
            base = t0 + timedelta(minutes=cyc_offset)
            for i in range(4):
                readings.append(
                    {
                        "timestamp": (base + timedelta(seconds=i * 30)).isoformat(),
                        "fuel_pct": 80.0,
                        "lat": 38.3016,
                        "lon": -77.5096,
                        "speed_mph": 30.0,
                        "rpm": 2000.0,
                        "control_module_v": 12.0,
                        "coolant_temp_c": 88.0,
                        "maf_gps": 12.0,
                    }
                )

        resp = client.post(
            "/api/v1/telemetry/batch",
            json={"readings": readings},
            headers={"X-API-Key": "test-key"},
        )
        assert resp.status_code == 200
        assert resp.json()["inserted"] == 8
        assert any("12V Battery / Charging Anomaly" in p.title for p in notifier.sent)

        # Verify 24h cooldown suppresses duplicate alert on immediate live telemetry
        sent_before = len(notifier.sent)
        live_resp = client.post(
            "/telemetry",
            json={
                "timestamp": (t0 + timedelta(minutes=26)).isoformat(),
                "fuel_pct": 79.0,
                "lat": 38.3016,
                "lon": -77.5096,
                "speed_mph": 30.0,
                "rpm": 2000.0,
                "control_module_v": 12.7,
                "coolant_temp_c": 88.0,
            },
            headers={"X-API-Key": "test-key"},
        )
        assert live_resp.status_code == 200
        assert len(notifier.sent) == sent_before
    finally:
        store.close()


def test_nws_cache_key_and_open_meteo_forecast_fallback(tmp_path: Path) -> None:
    store = FuelAdvisorStore(tmp_path / "weather.db")
    try:
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        recent_hour = now - timedelta(hours=1)
        yesterday_hour = now - timedelta(hours=24)

        async def _handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "api.weather.gov" in url:
                return httpx.Response(
                    200,
                    json={
                        "properties": {
                            "temperature": {"value": 11.5},
                            "windSpeed": {"value": 4.0},
                            "windDirection": {"value": 180.0},
                            "precipitationLastHour": {"value": 0.0},
                        }
                    },
                )
            if "archive-api.open-meteo.com" in url:
                key = yesterday_hour.strftime("%Y-%m-%dT%H:00")
                return httpx.Response(
                    200,
                    json={
                        "hourly": {
                            "time": [key],
                            "temperature_2m": [None],
                            "precipitation": [None],
                            "windspeed_10m": [None],
                            "winddirection_10m": [None],
                        }
                    },
                )
            if "api.open-meteo.com/v1/forecast" in url:
                key = yesterday_hour.strftime("%Y-%m-%dT%H:00")
                return httpx.Response(
                    200,
                    json={
                        "hourly": {
                            "time": [key],
                            "temperature_2m": [7.2],
                            "precipitation": [0.4],
                            "windspeed_10m": [14.5],
                            "winddirection_10m": [210.0],
                        }
                    },
                )
            raise AssertionError(f"Unexpected URL: {url}")

        async def _run() -> None:
            async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
                wx = OpenMeteoNwsWeatherAdapter(nws_station="KEZF", http_client=client)
                pts = [
                    TelemetryReading(
                        timestamp=recent_hour + timedelta(minutes=5),
                        fuel_pct=75.0,
                        lat=38.3016,
                        lon=-77.5096,
                        speed_mph=30.0,
                    )
                ]
                res = await enrich_trip(
                    trip_start_utc=recent_hour + timedelta(minutes=5),
                    telemetry=pts,
                    store=store,
                    elevation_provider=_ConstElevationProvider(),
                    weather_provider=wx,
                )
                assert res.weather is not None
                assert res.weather.station_or_grid == "default_grid"
                assert res.weather.source == "nws_kezf"
                assert res.weather.temp_c == pytest.approx(11.5)
                cached = store.get_cached_weather(recent_hour, "default_grid")
                assert cached is not None
                assert cached.temp_c == pytest.approx(11.5)

                fallback_obs = await wx.get_hourly_weather(
                    yesterday_hour, 38.3016, -77.5096, "default_grid"
                )
                assert fallback_obs is not None
                assert fallback_obs.source == "open_meteo_forecast"
                assert fallback_obs.temp_c == pytest.approx(7.2)

        asyncio.run(_run())
    finally:
        store.close()


def test_offer_parser_parity_and_contextual_area_dpm(tmp_path: Path) -> None:
    nodes = [
        "\u2068Exclusive\u2069",
        "\u2068$29.04\u2069",
        "1 hr 22 min (35.0 mi)",
        "1200 Bragg Rd,",
        "Fredericksburg 22401",
        "Accept",
    ]
    parsed = parse_offer_text_nodes(nodes)
    assert parsed["payout_usd"] == pytest.approx(29.04)
    assert parsed["offer_miles"] == pytest.approx(35.0)
    assert parsed["est_minutes"] == 82
    assert parsed["dropoff_hint"] == "1200 Bragg Rd, Fredericksburg 22401"

    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "area_dpm.db")
    try:
        base_dt = datetime(2026, 12, 18, 22, 0, tzinfo=timezone.utc)
        txs: list[EarningsTransaction] = []
        readings: list[TelemetryReading] = []
        # 5 historical Stafford deliveries: $5 base + $1 tip = $6 over ~10 mi => ~$0.60/mi (< $0.75 floor)
        for idx in range(5):
            ev_dt = base_dt + timedelta(minutes=idx * 25)
            txs.append(
                EarningsTransaction(
                    line_index=idx * 2 + 1,
                    processed_at=ev_dt + timedelta(minutes=15),
                    event_at=ev_dt,
                    event_type="delivery",
                    raw_label="Trip",
                    earnings_usd=5.0,
                )
            )
            txs.append(
                EarningsTransaction(
                    line_index=idx * 2 + 2,
                    processed_at=ev_dt + timedelta(minutes=20),
                    event_at=ev_dt,
                    event_type="tip",
                    raw_label="Tip",
                    earnings_usd=1.0,
                )
            )
            store.upsert_order_tag_auto(
                OrderTagRecord(
                    order_event_at=ev_dt,
                    base_fare_usd=5.0,
                    tip_usd=1.0,
                    dropoff_lat=38.474,
                    dropoff_lon=-77.415,
                    dropoff_raw_area="Stafford",
                    dropoff_source="nominatim",
                    tagged_at=ev_dt,
                )
            )
            # 21 GPS points every 30s (~10 miles total) inside [ev_dt, ev_dt + 10m]
            for step in range(21):
                frac = step / 20.0
                readings.append(
                    TelemetryReading(
                        timestamp=ev_dt + timedelta(seconds=step * 30),
                        fuel_pct=80.0 - frac,
                        lat=38.330 + (38.474 - 38.330) * frac,
                        lon=-77.415,
                        speed_mph=60.0,
                    )
                )

        store.upsert_weekly_statement(
            ParsedWeeklyStatement(
                week_start_utc=datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc),
                week_start_local="2026-12-14",
                period_start_utc=base_dt - timedelta(hours=1),
                period_end_utc=base_dt + timedelta(hours=4),
                starting_balance_usd=0.0,
                gross_earnings_usd=30.0,
                base_fare_usd=25.0,
                tip_usd=5.0,
                promo_other_earnings_usd=0.0,
                refunds_expenses_usd=0.0,
                oip_insurance_usd=0.0,
                ending_balance_usd=30.0,
                source_filename="test.pdf",
                file_sha256="abc123",
                imported_at=base_dt,
                transactions=txs,
            )
        )
        store.upsert_telemetry_batch(readings)

        stats = query_nearby_area_stats(
            store, 38.474, -77.415, base_dt + timedelta(hours=4), config=cfg
        )
        assert stats is not None
        assert stats.order_count == 5
        assert stats.avg_usd_per_mile is not None
        assert stats.avg_usd_per_mile < cfg.offer_advisor.floor_usd_per_mile

        app = create_app(
            store=store,
            station_provider=_NullStationProvider(),  # type: ignore[arg-type]
            notifier=_RecordingNotifier(),  # type: ignore[arg-type]
            config=cfg,
            api_key="test-key",
            now_fn=lambda: datetime(2026, 12, 19, 0, 0, tzinfo=timezone.utc),
            shift_end_provider=lambda _now: datetime(2026, 12, 19, 3, 0, tzinfo=timezone.utc),
        )
        client = TestClient(app)
        eval_resp = client.post(
            "/api/v1/offers/evaluate",
            headers={"X-API-Key": "test-key"},
            json={
                "payout_usd": 11.0,
                "offer_miles": 11.0,
                "est_minutes": 25,
                "dropoff_lat": 38.474,
                "dropoff_lon": -77.415,
            },
        )
        assert eval_resp.status_code == 200
        assert "weak Stafford" in eval_resp.json()["banner_text"]
    finally:
        store.close()


def test_sheets_health_rows_and_weekly_end_timezone(monkeypatch: pytest.MonkeyPatch) -> None:
    anomaly = HealthAnomaly(
        anomaly_key="charging_voltage",
        severity="warning",
        title="Low Alternator Charging Voltage",
        message="Charging voltage averaged 12.8V across 3 recent cycles.",
        details={"affected_cycles": 3},
    )
    rows = build_vehicle_health_rows(
        {"active_anomalies": [anomaly.model_dump(mode="json")]},
        {"trips": []},
    )
    assert rows[1] == [
        "Low Alternator Charging Voltage",
        "warning",
        3,
        "Charging voltage averaged 12.8V across 3 recent cycles.",
    ]

    # 2026-12-14 03:30 UTC is 2026-12-13 22:30 EST in America/New_York
    report = WeeklyEarningsReport(
        week_start_utc=datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc),
        week_start_local="2026-12-07",
        period_start_utc=datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc),
        period_end_utc=datetime(2026, 12, 14, 3, 30, tzinfo=timezone.utc),
        source_filename="week.pdf",
        data_status="complete",
        delivery_count=10,
        dispatch_count=9,
        shift_count=2,
        active_hours=5.0,
        gross_earnings_usd=100.0,
        base_fare_usd=40.0,
        tip_usd=60.0,
        promo_other_usd=0.0,
        oip_insurance_usd=1.0,
        ending_balance_usd=99.0,
        has_telemetry=False,
        irs_rate_per_mile_usd=0.725,
        cash_flow_net_usd=99.0,
        cash_flow_net_per_hr=19.8,
    )
    ws = MagicMock()
    ws.row_values.return_value = ["Week Start"]
    ws.col_values.return_value = ["Week Start"]
    sh = MagicMock()
    sh.worksheet.return_value = ws
    fake_gspread = MagicMock()
    fake_gspread.service_account.return_value.open_by_key.return_value = sh
    monkeypatch.setitem(__import__("sys").modules, "gspread", fake_gspread)

    sync = GoogleSheetsWeeklyEarningsSync(
        spreadsheet_id="sheet123",
        credentials_path="creds.json",
        tz_name="America/New_York",
    )
    assert sync.sync_weekly_report(report) is True
    appended = ws.append_row.call_args[0][0]
    assert appended[1] == "2026-12-13"


def test_mcp_log_refuel_normalizes_human_card_name(tmp_path: Path) -> None:
    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "mcp_refuel.db")
    try:
        svc = FuelAdvisorMCPService(
            store=store,
            station_provider=_NullStationProvider(),  # type: ignore[arg-type]
            config=cfg,
            now_fn=lambda: datetime(2026, 12, 18, 16, 0, tzinfo=timezone.utc),
        )
        res = svc.log_refuel_event(
            gallons=10.0,
            price_per_gal=3.00,
            station="Costco Gas",
            odometer=15000.0,
            card_used="Citi Costco",
        )
        assert res["card_used"] == "costco_visa"
        assert res["ytd_card_spend"]["costco_visa_usd"] == pytest.approx(30.0)
        assert store.count_refuels() == 1
        assert res["odometer"] == pytest.approx(15000.0)
    finally:
        store.close()


def test_enrich_trip_endpoint_scopes_to_target_trip(tmp_path: Path) -> None:
    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "trip_scope.db")
    try:
        t1 = datetime(2026, 12, 18, 14, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 12, 18, 16, 0, tzinfo=timezone.utc)
        store.upsert_telemetry_batch(
            [
                TelemetryReading(
                    timestamp=t1,
                    fuel_pct=80.0,
                    lat=38.3016,
                    lon=-77.5096,
                    speed_mph=30.0,
                    maf_gps=10.0,
                ),
                TelemetryReading(
                    timestamp=t1 + timedelta(minutes=1),
                    fuel_pct=79.0,
                    lat=38.3100,
                    lon=-77.5096,
                    speed_mph=30.0,
                    maf_gps=10.0,
                ),
                # Second trip 2 hours later (> 3 min pause splits personal trips)
                TelemetryReading(
                    timestamp=t2,
                    fuel_pct=78.0,
                    lat=38.4500,
                    lon=-77.4100,
                    speed_mph=35.0,
                    maf_gps=10.0,
                ),
            ]
        )
        app = create_app(
            store=store,
            station_provider=_NullStationProvider(),  # type: ignore[arg-type]
            notifier=_RecordingNotifier(),  # type: ignore[arg-type]
            config=cfg,
            api_key="test-key",
            elevation_provider=_ConstElevationProvider(),
        )
        client = TestClient(app)
        resp = client.post(
            "/api/v1/trips/enrich?sync=true",
            json={"trip_start_utc": t1.isoformat()},
            headers={"X-API-Key": "test-key"},
        )
        assert resp.status_code == 200
        assert resp.json()["points_total"] == 2
    finally:
        store.close()


def test_calendar_autostart_naive_now_and_shift_end_cache_invalidation(
    tmp_path: Path,
) -> None:
    naive_now = datetime(2026, 12, 18, 18, 0)
    res = check_and_ensure_server(
        ["cal_a"],
        now=naive_now,
        list_events=lambda _cid, _s, _e: [
            {
                "status": "confirmed",
                "summary": "Shift",
                "start": {"dateTime": "2026-12-18T18:30:00Z"},
                "end": {"dateTime": "2026-12-18T22:00:00Z"},
            }
        ],
        ensure_server_running=lambda: ServerEnsureResult(
            status="already_running", detail="ALREADY_RUNNING"
        ),
    )
    assert res.action == "already_running"

    # CachedCalendarShiftEndProvider invalidates expired _cached_end and prefers active shift
    creds_file = tmp_path / "creds.json"
    creds_file.write_text("{}", encoding="utf-8")
    provider = CachedCalendarShiftEndProvider(
        ["cal_upcoming", "cal_active"], creds_file, cache_ttl_seconds=600.0
    )

    class _FakeCalClient:
        def __init__(self) -> None:
            self.calls = 0

        def list_events(
            self, cal_id: str, window_start: datetime, window_end: datetime
        ) -> list[dict[str, Any]]:
            self.calls += 1
            if window_start.minute == 0:
                return [
                    {
                        "status": "confirmed",
                        "start": {"dateTime": "2026-12-18T11:00:00Z"},
                        "end": {"dateTime": "2026-12-18T12:05:00Z"},
                    }
                ]
            if cal_id == "cal_upcoming":
                return [
                    {
                        "status": "confirmed",
                        "start": {"dateTime": "2026-12-18T12:25:00Z"},
                        "end": {"dateTime": "2026-12-18T13:00:00Z"},
                    }
                ]
            return [
                {
                    "status": "confirmed",
                    "start": {"dateTime": "2026-12-18T11:30:00Z"},
                    "end": {"dateTime": "2026-12-18T15:00:00Z"},
                }
            ]

    fake_client = _FakeCalClient()
    provider._client = fake_client  # type: ignore[assignment]

    first = provider(datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc))
    assert first == datetime(2026, 12, 18, 12, 5, tzinfo=timezone.utc)

    # 6 minutes later (within 10m TTL, but past 12:05 end): must re-query and prefer active cal_active
    second = provider(datetime(2026, 12, 18, 12, 6, tzinfo=timezone.utc))
    assert second == datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)


def test_db_schema_drops_unused_tables(tmp_path: Path) -> None:
    store = FuelAdvisorStore(tmp_path / "schema.db")
    try:
        tables = {
            row[0]
            for row in store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "ignition_cycles" not in tables
        assert "trips" not in tables
        assert store.count_refuels() == 0
    finally:
        store.close()

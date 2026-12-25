"""Tests for Offer Advisor parsing, Central Park return-deadhead math, SQLite, and FastAPI."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from mazda_fuel_advisor.config import OfferAdvisorConfig, load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.models import NtfyPayload, OfferCapture, StationCandidate
from mazda_fuel_advisor.offer_advisor import (
    AreaStats,
    evaluate_contextual_offer,
    evaluate_offer,
    parse_offer_text_nodes,
)
from mazda_fuel_advisor.server import create_app


class _FakeStationProvider:
    async def get_candidates(
        self, lat: float, lon: float, now: datetime, force_refresh: bool = False
    ) -> list[StationCandidate]:
        return []


class _FakeNotifier:
    async def send(self, payload: NtfyPayload) -> None:
        return None


def test_parse_offer_text_nodes_extracts_payout_miles_minutes_and_dropoff() -> None:
    nodes = [
        "Exclusive",
        "Delivery",
        "$11.43",
        "28 min (6.8 mi)",
        "McDonald's",
        "Plank Rd & Central Park Blvd, Fredericksburg, VA",
        "Accept",
    ]
    parsed = parse_offer_text_nodes(nodes)
    assert parsed["payout_usd"] == pytest.approx(11.43)
    assert parsed["offer_miles"] == pytest.approx(6.8)
    assert parsed["est_minutes"] == 28
    assert parsed["dropoff_hint"] == "Plank Rd & Central Park Blvd, Fredericksburg, VA"


def test_evaluate_offer_central_park_return_deadhead_verdicts() -> None:
    cfg = OfferAdvisorConfig()

    # 1. In-zone dropoff at Central Park (38.3016, -77.5096): 0 return deadhead -> $10 / 5.0 mi = $2.00/mi -> TAKE
    in_zone = evaluate_offer(
        payout_usd=10.00,
        offer_miles=5.0,
        dropoff_lat=38.3016,
        dropoff_lon=-77.5096,
        config=cfg,
    )
    assert in_zone.return_deadhead_miles == pytest.approx(0.0)
    assert in_zone.effective_usd_per_mile == pytest.approx(2.00)
    assert in_zone.verdict == "TAKE"
    assert "in-zone" in in_zone.banner_text

    # 2. Out-of-zone dropoff (Rappahannock Academy ~11 mi SE): $10 / (6.0 + ~12.8 return) < $0.75/mi -> SKIP
    out_zone = evaluate_offer(
        payout_usd=10.00,
        offer_miles=6.0,
        dropoff_lat=38.1745,
        dropoff_lon=-77.3865,
        config=cfg,
    )
    assert out_zone.card_usd_per_mile == pytest.approx(1.67)
    assert out_zone.return_deadhead_miles > 10.0
    assert out_zone.effective_usd_per_mile < 0.75
    assert out_zone.verdict == "SKIP"

    # 3. Borderline offer ($0.75 - $1.14/mi) includes AR cushion when provided
    border = evaluate_offer(
        payout_usd=5.00,
        offer_miles=5.0,
        dropoff_lat=38.3016,
        dropoff_lon=-77.5096,
        config=cfg,
        current_ar_pct=62.0,
    )
    assert border.verdict == "BORDERLINE"
    assert border.effective_usd_per_mile == pytest.approx(1.00)
    assert "AR +12%" in border.banner_text


def test_offer_captures_db_and_fastapi_roundtrip(tmp_path: Path) -> None:
    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "offers.db")
    try:
        app = create_app(
            store=store,
            station_provider=_FakeStationProvider(),  # type: ignore[arg-type]
            notifier=_FakeNotifier(),  # type: ignore[arg-type]
            config=cfg,
            api_key="test-key",
        )
        client = TestClient(app)

        payload = {
            "samples": [],
            "notifications": [],
            "offer_captures": [
                {
                    "timestamp": "2026-12-18T03:45:00Z",
                    "source": "accessibility_node",
                    "package_name": "com.ubercab.driver",
                    "display_id": 0,
                    "raw_text_nodes": ["$12.50", "18 min (4.2 mi)", "Accept"],
                    "raw_node_ids": ["com.ubercab.driver:id/offer_fare"],
                    "parsed_payout_usd": 12.50,
                    "parsed_offer_miles": 4.2,
                    "parsed_est_minutes": 18,
                    "parsed_dropoff_hint": "Plank Rd",
                }
            ],
        }
        r1 = client.post(
            "/api/v1/companion/batch",
            json=payload,
            headers={"X-API-Key": "test-key"},
        )
        assert r1.status_code == 200
        assert r1.json()["offers_inserted"] == 1
        assert r1.json()["offers_skipped"] == 0

        # Idempotent duplicate check
        r2 = client.post(
            "/api/v1/companion/batch",
            json=payload,
            headers={"X-API-Key": "test-key"},
        )
        assert r2.status_code == 200
        assert r2.json()["offers_inserted"] == 0
        assert r2.json()["offers_skipped"] == 1

        r_list = client.get(
            "/api/v1/companion/offers?limit=10",
            headers={"X-API-Key": "test-key"},
        )
        assert r_list.status_code == 200
        body = r_list.json()
        assert body["count"] == 1
        assert body["offers"][0]["parsed_payout_usd"] == pytest.approx(12.50)
        assert body["offers"][0]["raw_text_nodes"][0] == "$12.50"
    finally:
        store.close()


def _est(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)


def test_contextual_offer_slice1_stay_in_active_stafford_hub() -> None:
    cfg = OfferAdvisorConfig()
    # Friday 7:00 PM EST, shift ends 10:00 PM EST (180 min left; 155 min after 25m delivery)
    ev = evaluate_contextual_offer(
        payout_usd=11.00,
        offer_miles=11.0,
        dropoff_lat=38.474,
        dropoff_lon=-77.415,
        config=cfg,
        now_utc=_est(2026, 12, 18, 19, 0),
        est_minutes=25,
        shift_end_utc=_est(2026, 12, 18, 22, 0),
    )
    assert ev.strategy == "stay_hub"
    assert ev.recommended_hub == "Stafford"
    assert ev.return_deadhead_miles < 4.0
    assert ev.effective_usd_per_mile >= 0.75
    assert ev.verdict in {"BORDERLINE", "TAKE"}
    assert "stay Stafford" in ev.banner_text


def test_contextual_offer_slice2_suburban_hub_closed_late_night() -> None:
    cfg = OfferAdvisorConfig()
    # Tuesday 11:15 PM EST (past 11 PM weekday Stafford cutoff) -> closed -> return_primary SKIP
    tue_late = evaluate_contextual_offer(
        payout_usd=11.00,
        offer_miles=11.0,
        dropoff_lat=38.474,
        dropoff_lon=-77.415,
        config=cfg,
        now_utc=_est(2026, 12, 15, 23, 15),
        est_minutes=20,
        shift_end_utc=_est(2026, 12, 16, 2, 0),
    )
    assert tue_late.strategy == "return_primary"
    assert tue_late.return_deadhead_miles > 10.0
    assert tue_late.verdict == "SKIP"

    # Friday 10:30 PM EST (open until 12:30 AM weekend, arriving 10:50 PM with >30m left) -> active
    fri_late = evaluate_contextual_offer(
        payout_usd=11.00,
        offer_miles=11.0,
        dropoff_lat=38.474,
        dropoff_lon=-77.415,
        config=cfg,
        now_utc=_est(2026, 12, 18, 22, 30),
        est_minutes=20,
        shift_end_utc=_est(2026, 12, 19, 1, 0),
    )
    assert fri_late.strategy == "stay_hub"
    assert fri_late.recommended_hub == "Stafford"


def test_contextual_offer_slice3_end_of_shift_home_routing() -> None:
    cfg = OfferAdvisorConfig()
    home_lat, home_lon = 38.3016, -77.5096

    # 30 min left after delivery, dropoff near home -> head_home, 0 deadhead
    toward = evaluate_contextual_offer(
        payout_usd=9.50,
        offer_miles=8.0,
        dropoff_lat=38.305,
        dropoff_lon=-77.505,
        config=cfg,
        now_utc=_est(2026, 12, 18, 21, 10),
        est_minutes=20,
        shift_end_utc=_est(2026, 12, 18, 22, 0),
        home_lat=home_lat,
        home_lon=home_lon,
    )
    assert toward.strategy == "head_home"
    assert toward.return_deadhead_miles == pytest.approx(0.0)
    assert "toward home" in toward.banner_text
    assert toward.verdict == "TAKE"

    # 30 min left after delivery, dropoff in Stafford (~13 mi away from home) -> full home return
    away = evaluate_contextual_offer(
        payout_usd=11.00,
        offer_miles=11.0,
        dropoff_lat=38.474,
        dropoff_lon=-77.415,
        config=cfg,
        now_utc=_est(2026, 12, 18, 21, 10),
        est_minutes=20,
        shift_end_utc=_est(2026, 12, 18, 22, 0),
        home_lat=home_lat,
        home_lon=home_lon,
    )
    assert away.strategy == "head_home"
    assert away.return_deadhead_miles > 8.0
    assert "home" in away.banner_text
    assert away.verdict == "SKIP"


def test_contextual_offer_slice4_dead_zone_hartwood_skips() -> None:
    cfg = OfferAdvisorConfig()
    ev = evaluate_contextual_offer(
        payout_usd=29.04,
        offer_miles=35.0,
        dropoff_lat=38.395,
        dropoff_lon=-77.595,
        config=cfg,
        now_utc=_est(2026, 12, 18, 19, 0),
        est_minutes=82,
        shift_end_utc=_est(2026, 12, 18, 23, 0),
    )
    assert ev.strategy == "return_primary"
    assert ev.return_deadhead_miles > 5.0
    assert ev.verdict == "SKIP"


def test_contextual_offer_slice5_area_stats_adjusts_stay_credit() -> None:
    cfg = OfferAdvisorConfig()
    weak = evaluate_contextual_offer(
        payout_usd=11.00,
        offer_miles=11.0,
        dropoff_lat=38.474,
        dropoff_lon=-77.415,
        config=cfg,
        now_utc=_est(2026, 12, 18, 19, 0),
        est_minutes=25,
        shift_end_utc=_est(2026, 12, 18, 22, 0),
        area_stats=AreaStats(order_count=8, avg_usd_per_mile=0.58, tip_rate_pct=40.0),
    )
    assert weak.strategy == "stay_hub"
    assert "weak Stafford" in weak.banner_text
    assert weak.return_deadhead_miles > 6.0
    assert weak.verdict == "SKIP"

    strong = evaluate_contextual_offer(
        payout_usd=11.00,
        offer_miles=11.0,
        dropoff_lat=38.474,
        dropoff_lon=-77.415,
        config=cfg,
        now_utc=_est(2026, 12, 18, 19, 0),
        est_minutes=25,
        shift_end_utc=_est(2026, 12, 18, 22, 0),
        area_stats=AreaStats(order_count=8, avg_usd_per_mile=1.35, tip_rate_pct=85.0),
    )
    assert "strong" in strong.banner_text
    assert strong.return_deadhead_miles < 4.0


def test_offers_evaluate_endpoint_auth_and_contextual_routing(tmp_path: Path) -> None:
    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "eval_offers.db")
    try:
        # Fixed Friday 19:00 EST; shift ends 22:00 EST (180m left)
        now_val = _est(2026, 12, 18, 19, 0)
        shift_end_val = _est(2026, 12, 18, 22, 0)

        app = create_app(
            store=store,
            station_provider=_FakeStationProvider(),  # type: ignore[arg-type]
            notifier=_FakeNotifier(),  # type: ignore[arg-type]
            config=cfg,
            api_key="test-key",
            now_fn=lambda: now_val,
            home_geofence=(38.3016, -77.5096, 1.5),
            shift_end_provider=lambda _now: shift_end_val,
        )
        client = TestClient(app)

        unauth = client.post(
            "/api/v1/offers/evaluate",
            json={"payout_usd": 11.0, "offer_miles": 11.0},
        )
        assert unauth.status_code == 401

        mid_shift = client.post(
            "/api/v1/offers/evaluate",
            headers={"X-API-Key": "test-key"},
            json={
                "payout_usd": 11.0,
                "offer_miles": 11.0,
                "est_minutes": 25,
                "dropoff_lat": 38.474,
                "dropoff_lon": -77.415,
                "dropoff_hint": "Garrisonville Rd, Stafford",
            },
        )
        assert mid_shift.status_code == 200
        body = mid_shift.json()
        assert body["strategy"] == "stay_hub"
        assert body["recommended_hub"] == "Stafford"
        assert "stay Stafford" in body["banner_text"]

        # Shift almost over -> end-of-shift home routing
        shift_end_val = _est(2026, 12, 18, 19, 50)
        end_shift = client.post(
            "/api/v1/offers/evaluate",
            headers={"X-API-Key": "test-key"},
            json={
                "payout_usd": 9.5,
                "offer_miles": 8.0,
                "est_minutes": 20,
                "dropoff_lat": 38.305,
                "dropoff_lon": -77.505,
            },
        )
        assert end_shift.status_code == 200
        assert end_shift.json()["strategy"] == "head_home"
        assert "toward home" in end_shift.json()["banner_text"]
    finally:
        store.close()

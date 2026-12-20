"""Tests for Offer Advisor parsing, Central Park return-deadhead math, SQLite, and FastAPI."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mazda_fuel_advisor.config import OfferAdvisorConfig, load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.models import NtfyPayload, OfferCapture, StationCandidate
from mazda_fuel_advisor.offer_advisor import evaluate_offer, parse_offer_text_nodes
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

    # 2. Out-of-zone dropoff (Rappahannock Academy ~11 mi SE): $10 / (6.0 + ~12.8 return) < $1.00/mi -> SKIP
    out_zone = evaluate_offer(
        payout_usd=10.00,
        offer_miles=6.0,
        dropoff_lat=38.1745,
        dropoff_lon=-77.3865,
        config=cfg,
    )
    assert out_zone.card_usd_per_mile == pytest.approx(1.67)
    assert out_zone.return_deadhead_miles > 10.0
    assert out_zone.effective_usd_per_mile < 1.00
    assert out_zone.verdict == "SKIP"

    # 3. Borderline offer ($1.00 - $1.49/mi) includes AR cushion when provided
    border = evaluate_offer(
        payout_usd=6.25,
        offer_miles=5.0,
        dropoff_lat=38.3016,
        dropoff_lon=-77.5096,
        config=cfg,
        current_ar_pct=62.0,
    )
    assert border.verdict == "BORDERLINE"
    assert border.effective_usd_per_mile == pytest.approx(1.25)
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

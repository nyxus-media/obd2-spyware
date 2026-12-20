"""Tests for order-level delivery area tagging, time-of-day blocks, seasons, and tip analytics."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from mazda_fuel_advisor.config import AppConfig, TimeOfDayBlockConfig, load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.models import (
    CompanionSample,
    EarningsTransaction,
    GeocodeResult,
    NotificationEvent,
    OrderTagRecord,
    ParsedWeeklyStatement,
    TelemetryReading,
    TimelineVisit,
)
from mazda_fuel_advisor.mcp_server import FuelAdvisorMCPService
from mazda_fuel_advisor.order_tagging import (
    NominatimReverseGeocoderAdapter,
    classify_order_time,
    enrich_order_tags,
    extract_delivery_orders,
    query_order_tip_analytics,
)
from mazda_fuel_advisor.stations import StationProvider


def test_classify_order_time_blocks_and_seasons_with_midnight_wrap() -> None:
    """Seam 1a: Local time-of-day blocks (including 21:00-01:59 wrap) and meteorological seasons."""
    cfg = load_app_config("config.example.yaml")
    ny = ZoneInfo("America/New_York")

    cases = [
        # (local_dt, expected_block, expected_season)
        (datetime(2026, 12, 17, 6, 0, tzinfo=ny), "breakfast", "winter"),
        (datetime(2026, 1, 15, 10, 59, tzinfo=ny), "breakfast", "winter"),
        (datetime(2026, 2, 28, 11, 0, tzinfo=ny), "lunch", "winter"),
        (datetime(2026, 3, 1, 13, 59, tzinfo=ny), "lunch", "spring"),
        (datetime(2026, 4, 10, 14, 0, tzinfo=ny), "afternoon", "spring"),
        (datetime(2026, 5, 31, 16, 59, tzinfo=ny), "afternoon", "spring"),
        (datetime(2026, 6, 1, 17, 0, tzinfo=ny), "dinner", "summer"),
        (datetime(2026, 7, 4, 20, 59, tzinfo=ny), "dinner", "summer"),
        (datetime(2026, 8, 20, 21, 0, tzinfo=ny), "late_night", "summer"),
        (datetime(2026, 9, 1, 23, 59, tzinfo=ny), "late_night", "fall"),
        (datetime(2026, 10, 15, 1, 59, tzinfo=ny), "late_night", "fall"),
        (datetime(2026, 11, 30, 2, 0, tzinfo=ny), "overnight", "fall"),
        (datetime(2026, 12, 1, 5, 59, tzinfo=ny), "overnight", "winter"),
    ]
    for local_dt, exp_block, exp_season in cases:
        utc_dt = local_dt.astimezone(timezone.utc)
        block, season = classify_order_time(utc_dt, cfg)
        assert block == exp_block, f"Failed block for {local_dt.isoformat()}"
        assert season == exp_season, f"Failed season for {local_dt.isoformat()}"


def test_extract_delivery_orders_excludes_oip_only_and_anchors_delivery_processed_at() -> None:
    """Seam 1b: Excludes $0 OIP-only rows, anchors to delivery.processed_at, flags stacked/clamped."""
    t0 = datetime(2026, 12, 10, 22, 0, tzinfo=timezone.utc)
    txs = [
        # Normal order with delayed tip (+27 min)
        EarningsTransaction(
            processed_at=t0 + timedelta(minutes=20),
            event_at=t0,
            event_type="delivery",
            raw_label="Delivery",
            earnings_usd=4.50,
            line_index=0,
        ),
        EarningsTransaction(
            processed_at=t0 + timedelta(minutes=47),
            event_at=t0,
            event_type="tip",
            raw_label="Tip",
            earnings_usd=6.25,
            line_index=1,
        ),
        EarningsTransaction(
            processed_at=t0 + timedelta(minutes=20),
            event_at=t0,
            event_type="oip_insurance",
            raw_label="Optional Injury Protection insurance",
            earnings_usd=0.0,
            refund_expense_usd=-0.25,
            line_index=2,
        ),
        # Standalone $0.00 OIP-only row (second leg of a stack) -> must be excluded
        EarningsTransaction(
            processed_at=t0 + timedelta(minutes=12),
            event_at=t0 + timedelta(minutes=9),
            event_type="oip_insurance",
            raw_label="Optional Injury Protection insurance",
            earnings_usd=0.0,
            refund_expense_usd=-0.10,
            line_index=3,
        ),
        # Stacked order (2 OIP rows at same event_at) with >6h settlement lag
        EarningsTransaction(
            processed_at=t0 + timedelta(hours=18),
            event_at=t0 + timedelta(hours=1),
            event_type="delivery",
            raw_label="Delivery",
            earnings_usd=9.10,
            line_index=4,
        ),
        EarningsTransaction(
            processed_at=t0 + timedelta(hours=18),
            event_at=t0 + timedelta(hours=1),
            event_type="oip_insurance",
            raw_label="Optional Injury Protection insurance",
            earnings_usd=0.0,
            refund_expense_usd=-0.20,
            line_index=5,
        ),
        EarningsTransaction(
            processed_at=t0 + timedelta(hours=18),
            event_at=t0 + timedelta(hours=1),
            event_type="oip_insurance",
            raw_label="Optional Injury Protection insurance",
            earnings_usd=0.0,
            refund_expense_usd=-0.15,
            line_index=6,
        ),
        # Non-order promotion row -> ignored
        EarningsTransaction(
            processed_at=t0 + timedelta(hours=2),
            event_at=t0 + timedelta(hours=2),
            event_type="promotion",
            raw_label="Quest Bonus",
            earnings_usd=10.0,
            line_index=7,
        ),
    ]

    orders, skipped_oip_only = extract_delivery_orders(txs, max_settlement_lag_hours=6.0)
    assert skipped_oip_only == 1
    assert len(orders) == 2

    o1, o2 = orders
    assert o1.event_at == t0
    assert o1.delivery_processed_at == t0 + timedelta(minutes=20)
    assert o1.base_fare_usd == pytest.approx(4.50)
    assert o1.tip_usd == pytest.approx(6.25)
    assert o1.oip_insurance_usd == pytest.approx(0.25)
    assert o1.is_stacked is False
    assert o1.settlement_clamped is False

    assert o2.event_at == t0 + timedelta(hours=1)
    assert o2.delivery_processed_at == t0 + timedelta(hours=18)
    assert o2.base_fare_usd == pytest.approx(9.10)
    assert o2.tip_usd == pytest.approx(0.0)
    assert o2.is_stacked is True
    assert o2.settlement_clamped is True


class FakeReverseGeocoder:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[float, float]] = []
        self.fail = fail

    async def reverse_geocode(self, lat: float, lon: float) -> GeocodeResult | None:
        self.calls.append((lat, lon))
        if self.fail:
            raise RuntimeError("nominatim down")
        if abs(lat - 39.291) < 0.01:
            return GeocodeResult(
                raw_area="Oakridge",
                neighborhood="Oakridge",
                city="Springfield",
                county="Springfield",
                postcode="62701",
            )
        if abs(lat - 39.320) < 0.01:
            return GeocodeResult(
                raw_area="Riverton 62707",
                neighborhood=None,
                city="Riverton",
                county="Sangamon County",
                postcode="62707",
            )
        return GeocodeResult(
            raw_area="Downtown Springfield",
            neighborhood="Downtown Springfield",
            city="Springfield",
            county="Springfield",
            postcode="62701",
        )


def _seed_statement(store: FuelAdvisorStore, txs: list[EarningsTransaction], week_tag: str = "2026-12-07") -> None:
    stmt = ParsedWeeklyStatement(
        week_start_utc=datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc),
        week_start_local=week_tag,
        period_start_utc=datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc),
        period_end_utc=datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc),
        starting_balance_usd=0.0,
        gross_earnings_usd=sum(t.earnings_usd for t in txs),
        base_fare_usd=sum(t.earnings_usd for t in txs if t.event_type == "delivery"),
        tip_usd=sum(t.earnings_usd for t in txs if t.event_type == "tip"),
        promo_other_earnings_usd=0.0,
        refunds_expenses_usd=0.0,
        oip_insurance_usd=0.0,
        ending_balance_usd=0.0,
        source_filename=f"stmt_{week_tag}.pdf",
        file_sha256=f"sha_{week_tag}",
        transactions=txs,
    )
    store.upsert_weekly_statement(stmt)


async def test_enrich_order_tags_cascade_and_privacy(tmp_path: Path) -> None:
    """Seam 2a: Full pickup/dropoff cascade, street-address privacy strip, and stacked detection."""
    store = FuelAdvisorStore(tmp_path / "tags.db")
    cfg = load_app_config("config.example.yaml")
    geocoder = FakeReverseGeocoder()
    try:
        t0 = datetime(2026, 12, 10, 22, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 12, 11, 2, 0, tzinfo=timezone.utc)
        t3 = datetime(2026, 12, 11, 4, 0, tzinfo=timezone.utc)

        _seed_statement(
            store,
            [
                # Order 0: Pickup via "Arrived at" -> companion_samples; Dropoff via delivery.processed_at -> telemetry_log
                # Also has 2 distinct dropoff "Going to" notifications -> is_stacked=True
                EarningsTransaction(processed_at=t0 + timedelta(minutes=30), event_at=t0, event_type="delivery", raw_label="Delivery", earnings_usd=8.0, line_index=0),
                EarningsTransaction(processed_at=t0 + timedelta(minutes=45), event_at=t0, event_type="tip", raw_label="Tip", earnings_usd=5.0, line_index=1),
                # Order 1: No GPS, Dropoff falls back to notification City + ZIP (street must be stripped!)
                EarningsTransaction(processed_at=t1 + timedelta(minutes=25), event_at=t1, event_type="delivery", raw_label="Delivery", earnings_usd=6.0, line_index=2),
                EarningsTransaction(processed_at=t1 + timedelta(minutes=25), event_at=t1, event_type="tip", raw_label="Tip", earnings_usd=3.0, line_index=3),
                # Order 2: Pickup via timeline_visits, Dropoff via timeline_visits
                EarningsTransaction(processed_at=t2 + timedelta(minutes=20), event_at=t2, event_type="delivery", raw_label="Delivery", earnings_usd=5.0, line_index=4),
                # Order 3: Settlement clamped (>6h lag) -> dropoff must be unassigned even if GPS exists at processed_at
                EarningsTransaction(processed_at=t3 + timedelta(hours=10), event_at=t3, event_type="delivery", raw_label="Delivery", earnings_usd=4.0, line_index=5),
            ],
        )

        # Companion sample at "Arrived at" (t0 + 8m) -> Oakridge
        store.upsert_companion_samples_batch([
            CompanionSample(timestamp=t0 + timedelta(minutes=8), lat=39.2910, lon=-89.5100, speed_mph=0.0),
            # Zero coords should be ignored
            CompanionSample(timestamp=t0 + timedelta(minutes=30), lat=0.0, lon=0.0, speed_mph=0.0),
        ])
        # Telemetry at t0 + 30m -> Riverton 62707; and at t3 + 10h (must be ignored due to settlement clamp)
        store.record_telemetry(TelemetryReading(timestamp=t0 + timedelta(minutes=30), fuel_pct=70.0, lat=39.3200, lon=-89.4700))
        store.record_telemetry(TelemetryReading(timestamp=t3 + timedelta(hours=10), fuel_pct=65.0, lat=39.3200, lon=-89.4700))

        # Notifications
        store.upsert_notification_events_batch([
            NotificationEvent(timestamp=t0 + timedelta(minutes=8), package_name="com.ubercab.driver", event_kind="other", title="Arrived at Diner (100 Main St)"),
            NotificationEvent(timestamp=t0 + timedelta(minutes=15), package_name="com.ubercab.driver", event_kind="other", title="Going to 100 Oak Road, Riverton, IL 62707, US"),
            NotificationEvent(timestamp=t0 + timedelta(minutes=22), package_name="com.ubercab.driver", event_kind="other", title="Going to 200 Elm Ave, Springfield, IL 62701-1234, USA"),
            # Order 1 dropoff notification fallback (street must NOT be saved)
            NotificationEvent(timestamp=t1 + timedelta(minutes=12), package_name="com.ubercab.driver", event_kind="other", title="Going to 300 Pine St, Springfield, IL 62701-5678, USA"),
            # Restaurant "Going to" without ", ST ZIP" must NOT trigger address fallback
            NotificationEvent(timestamp=t1 + timedelta(minutes=2), package_name="com.ubercab.driver", event_kind="other", title="Going to Burger Spot (400 HIGHWAY 1)"),
        ])

        # Timeline visits for Order 2
        store.upsert_timeline_visits_batch([
            TimelineVisit(start_utc=t2 - timedelta(minutes=2), end_utc=t2 + timedelta(minutes=5), place_name="Chipotle", lat=39.2912, lon=-89.5102),
            TimelineVisit(start_utc=t2 + timedelta(minutes=18), end_utc=t2 + timedelta(minutes=24), place_name="Customer", lat=39.3202, lon=-89.4702),
        ])

        res = await enrich_order_tags(store=store, config=cfg, geocoder=geocoder)
        assert res.orders_scanned == 4
        assert res.orders_tagged == 3
        assert res.orders_unassigned == 1

        tag0 = store.get_order_tag(t0)
        assert tag0 is not None
        assert tag0.pickup_raw_area == "Oakridge"
        assert tag0.pickup_source == "companion_gps_arrival"
        assert tag0.dropoff_raw_area == "Riverton 62707"
        assert tag0.dropoff_source == "telemetry_gps"
        assert tag0.is_stacked is True

        tag1 = store.get_order_tag(t1)
        assert tag1 is not None
        assert tag1.pickup_raw_area is None
        assert tag1.pickup_source == "unassigned"
        assert tag1.dropoff_raw_area == "Springfield 62701"
        assert tag1.dropoff_source == "notification_city_zip"
        assert "300" not in (tag1.dropoff_raw_area or "")
        assert "Pine" not in (tag1.dropoff_raw_area or "")

        tag2 = store.get_order_tag(t2)
        assert tag2 is not None
        assert tag2.pickup_raw_area == "Oakridge"
        assert tag2.pickup_source == "timeline_visit"
        assert tag2.dropoff_raw_area == "Riverton 62707"
        assert tag2.dropoff_source == "timeline_visit"

        tag3 = store.get_order_tag(t3)
        assert tag3 is not None
        assert tag3.dropoff_raw_area is None
        assert tag3.dropoff_source == "unassigned"
    finally:
        store.close()


async def test_enrich_order_tags_caches_200m_grid_and_preserves_manual_overrides(tmp_path: Path) -> None:
    """Seam 2b: ~200m geocode_cache deduplication, failure resilience, and manual tag preservation."""
    store = FuelAdvisorStore(tmp_path / "cache_manual.db")
    cfg = load_app_config("config.example.yaml")
    geocoder = FakeReverseGeocoder()
    try:
        t0 = datetime(2026, 12, 12, 22, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 12, 12, 23, 0, tzinfo=timezone.utc)
        _seed_statement(
            store,
            [
                EarningsTransaction(processed_at=t0 + timedelta(minutes=20), event_at=t0, event_type="delivery", raw_label="Delivery", earnings_usd=5.0, line_index=0),
                EarningsTransaction(processed_at=t1 + timedelta(minutes=20), event_at=t1, event_type="delivery", raw_label="Delivery", earnings_usd=6.0, line_index=1),
            ],
        )
        # Two points inside the same ~200m cell (round(lat*500)=19151, round(lon*500)=-38745)
        store.upsert_companion_samples_batch([
            CompanionSample(timestamp=t0, lat=39.2911, lon=-89.5101),
            CompanionSample(timestamp=t0 + timedelta(minutes=20), lat=39.2912, lon=-89.5102),
            CompanionSample(timestamp=t1, lat=39.2913, lon=-89.5103),
            CompanionSample(timestamp=t1 + timedelta(minutes=20), lat=39.2914, lon=-89.5104),
        ])

        # Manual override set before enrichment
        store.set_order_manual_tag(t0, dropoff_area="My Custom Zone", notes="VIP regular")

        res1 = await enrich_order_tags(store=store, config=cfg, geocoder=geocoder)
        assert res1.geocode_fetched == 1
        assert res1.geocode_cache_hits == 3
        assert len(geocoder.calls) == 1

        tag0 = store.get_order_tag(t0)
        assert tag0 is not None
        assert tag0.dropoff_raw_area == "Oakridge"
        assert tag0.manual_dropoff_area == "My Custom Zone"
        assert tag0.manual_notes == "VIP regular"

        # Re-enrich with failing geocoder -> cache still serves, manual tag still preserved
        res2 = await enrich_order_tags(store=store, config=cfg, geocoder=FakeReverseGeocoder(fail=True))
        assert res2.geocode_cache_hits == 4
        assert res2.geocode_failed == 0
        assert store.get_order_tag(t0).manual_dropoff_area == "My Custom Zone"

        # force_regeocode=True with failing geocoder increments geocode_failed without crashing
        res3 = await enrich_order_tags(
            store=store, config=cfg, geocoder=FakeReverseGeocoder(fail=True), force_regeocode=True
        )
        assert res3.geocode_failed == 4
    finally:
        store.close()


async def test_nominatim_adapter_neighborhood_first_fallback_throttle_and_errors() -> None:
    """Seam 3: Neighborhood-first extraction, place+ZIP fallback, User-Agent, throttle, and error handling."""
    seen_headers: list[dict[str, str]] = []
    call_idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_idx
        call_idx += 1
        seen_headers.append(dict(request.headers))
        if call_idx == 1:
            return httpx.Response(
                200,
                json={
                    "address": {
                        "neighbourhood": "Oakridge",
                        "city": "Springfield",
                        "county": "Springfield",
                        "postcode": "62701",
                    }
                },
            )
        if call_idx == 2:
            return httpx.Response(
                200,
                json={
                    "address": {
                        "town": "Riverton",
                        "county": "Sangamon County",
                        "postcode": "62707",
                    }
                },
            )
        if call_idx == 3:
            return httpx.Response(
                200,
                json={"address": {"county": "Menard County", "postcode": "62675"}},
            )
        if call_idx == 4:
            return httpx.Response(200, json={"error": "Unable to geocode"})
        return httpx.Response(503, text="Service Unavailable")

    now_val = 100.0
    sleeps: list[float] = []

    def fake_mono() -> float:
        return now_val

    async def fake_sleep(seconds: float) -> None:
        nonlocal now_val
        sleeps.append(seconds)
        now_val += seconds

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = NominatimReverseGeocoderAdapter(
        user_agent="obd2-spyware/test",
        min_interval_seconds=1.0,
        http_client=client,
        monotonic_fn=fake_mono,
        sleep_fn=fake_sleep,
    )
    try:
        r1 = await adapter.reverse_geocode(39.291, -89.510)
        assert r1 is not None
        assert r1.raw_area == "Oakridge"
        assert r1.neighborhood == "Oakridge"
        assert r1.city == "Springfield"
        assert r1.postcode == "62701"
        assert seen_headers[0].get("user-agent") == "obd2-spyware/test"

        # Second call at same monotonic time -> must sleep 1.0s
        r2 = await adapter.reverse_geocode(39.320, -89.470)
        assert r2 is not None
        assert r2.raw_area == "Riverton 62707"
        assert r2.neighborhood is None
        assert r2.city == "Riverton"
        assert r2.county == "Sangamon County"
        assert r2.postcode == "62707"
        assert sleeps == [pytest.approx(1.0)]

        # County + postcode fallback
        r3 = await adapter.reverse_geocode(39.250, -89.200)
        assert r3 is not None
        assert r3.raw_area == "Menard County 62675"

        # Missing address -> None
        r4 = await adapter.reverse_geocode(0.0, 0.0)
        assert r4 is None

        # HTTP 503 -> None (does not raise)
        r5 = await adapter.reverse_geocode(39.0, -89.0)
        assert r5 is None
    finally:
        await client.aclose()


def test_query_order_tip_analytics_metrics_precedence_and_filters(tmp_path: Path) -> None:
    """Seam 4a: Hand-computed metrics, manual>alias>raw precedence, dynamic config blocks, and filters."""
    from mazda_fuel_advisor.models import OrderTagRecord

    store = FuelAdvisorStore(tmp_path / "analytics.db")
    cfg = load_app_config("config.example.yaml")
    ny = ZoneInfo("America/New_York")
    try:
        # 4 orders in Downtown (after alias) during Friday dinner (2026-12-11, weekday)
        # Tips: [0.00, 2.00, 4.00, 6.00]
        #   order_count=4, tipped=3, tip_rate=75.0%, avg_tip=3.00, median_tip=3.00, p75_tip=4.50, total_tip=12.00
        #   base_fares=[4.0, 4.0, 4.0, 4.0] -> avg_base=4.00, avg_total=7.00, total_payout=28.00 -> tip_share=42.86%
        for i, tip in enumerate((0.0, 2.0, 4.0, 6.0)):
            ev = datetime(2026, 12, 11, 18, i * 10, tzinfo=ny).astimezone(timezone.utc)
            store.upsert_order_tag_auto(
                OrderTagRecord(
                    order_event_at=ev,
                    base_fare_usd=4.0,
                    tip_usd=tip,
                    pickup_raw_area="Westside Plaza",
                    pickup_source="companion_gps",
                    dropoff_raw_area="Downtown Springfield",
                    dropoff_source="companion_gps",
                )
            )

        # 1 order on Saturday lunch (2026-12-12, weekend), unassigned dropoff, overridden manually
        ev_sat = datetime(2026, 12, 12, 12, 30, tzinfo=ny).astimezone(timezone.utc)
        store.upsert_order_tag_auto(
            OrderTagRecord(
                order_event_at=ev_sat,
                base_fare_usd=5.0,
                tip_usd=10.0,
                pickup_raw_area=None,
                pickup_source="unassigned",
                dropoff_raw_area=None,
                dropoff_source="unassigned",
                manual_dropoff_area="Lakeview",
            )
        )

        # 1 order with unassigned dropoff (no manual override)
        ev_un = datetime(2026, 12, 12, 13, 0, tzinfo=ny).astimezone(timezone.utc)
        store.upsert_order_tag_auto(
            OrderTagRecord(
                order_event_at=ev_un,
                base_fare_usd=3.0,
                tip_usd=1.0,
                dropoff_raw_area=None,
                dropoff_source="unassigned",
            )
        )

        store.upsert_area_alias("Downtown Springfield", "Downtown")

        res = query_order_tip_analytics(
            store=store,
            config=cfg,
            area_lens="dropoff",
            group_by=("area", "time_of_day_block", "season"),
            min_orders=2,
            include_unassigned=False,
        )
        assert len(res["buckets"]) == 1
        b = res["buckets"][0]
        assert b["area"] == "Downtown"
        assert b["time_of_day_block"] == "dinner"
        assert b["season"] == "winter"
        assert b["order_count"] == 4
        assert b["tipped_order_count"] == 3
        assert b["tip_rate_pct"] == pytest.approx(75.0)
        assert b["avg_tip_usd"] == pytest.approx(3.00)
        assert b["median_tip_usd"] == pytest.approx(3.00)
        assert b["p75_tip_usd"] == pytest.approx(4.50)
        assert b["total_tip_usd"] == pytest.approx(12.00)
        assert b["avg_base_fare_usd"] == pytest.approx(4.00)
        assert b["avg_total_payout_usd"] == pytest.approx(7.00)
        assert b["tip_share_pct"] == pytest.approx(42.86, abs=0.01)

        # Weekend filter + manual override
        wknd = query_order_tip_analytics(
            store=store,
            config=cfg,
            day_type="weekend",
            include_unassigned=True,
        )
        areas = {row["area"] for row in wknd["buckets"]}
        assert areas == {"Lakeview", "unassigned"}

        # Pickup lens
        pickup_res = query_order_tip_analytics(
            store=store,
            config=cfg,
            area_lens="pickup",
            area="Westside Plaza",
        )
        assert len(pickup_res["buckets"]) == 1
        assert pickup_res["buckets"][0]["order_count"] == 4

        # Dynamic config re-evaluation: shift dinner to 19..21 -> 18:xx becomes afternoon!
        cfg_shifted = cfg.model_copy(deep=True)
        cfg_shifted.order_tagging.time_of_day_blocks = [
            TimeOfDayBlockConfig(name="afternoon", start_hour=14, end_hour=19),
            TimeOfDayBlockConfig(name="dinner", start_hour=19, end_hour=21),
        ]
        dyn = query_order_tip_analytics(
            store=store,
            config=cfg_shifted,
            area="Downtown",
        )
        assert dyn["buckets"][0]["time_of_day_block"] == "afternoon"
    finally:
        store.close()


class _NullStationProvider:
    async def get_candidates(self, lat: float, lon: float, now: datetime | None = None) -> list:
        return []


async def test_mcp_service_order_tagging_workflow(tmp_path: Path) -> None:
    """Seam 4b: FuelAdvisorMCPService enrich, list, manual tag, alias, and analytics tools."""
    store = FuelAdvisorStore(tmp_path / "mcp_tags.db")
    cfg = load_app_config("config.example.yaml")
    geocoder = FakeReverseGeocoder()
    svc = FuelAdvisorMCPService(
        store=store,
        station_provider=_NullStationProvider(),  # type: ignore[arg-type]
        config=cfg,
        geocoder=geocoder,
    )
    try:
        t0 = datetime(2026, 12, 10, 22, 30, tzinfo=timezone.utc)
        _seed_statement(
            store,
            [
                EarningsTransaction(processed_at=t0 + timedelta(minutes=25), event_at=t0, event_type="delivery", raw_label="Delivery", earnings_usd=5.0, line_index=0),
                EarningsTransaction(processed_at=t0 + timedelta(minutes=25), event_at=t0, event_type="tip", raw_label="Tip", earnings_usd=4.50, line_index=1),
            ],
        )
        store.upsert_companion_samples_batch([
            CompanionSample(timestamp=t0, lat=39.291, lon=-89.510),
            CompanionSample(timestamp=t0 + timedelta(minutes=25), lat=39.320, lon=-89.470),
        ])

        enr = await svc.enrich_order_tags()
        assert enr["orders_tagged"] == 1

        alias_res = svc.set_area_alias("Riverton 62707", "Riverton Core")
        assert alias_res["status"] == "ok"

        listed = svc.list_delivery_orders(limit=10)
        assert listed["count"] == 1
        assert listed["orders"][0]["dropoff_area"] == "Riverton Core"
        assert listed["orders"][0]["time_of_day_block"] == "dinner"
        assert listed["orders"][0]["season"] == "winter"

        tag_res = svc.tag_delivery_order(
            order_event_at=t0.isoformat(),
            dropoff_area="Northside Custom",
            notes="Gate code 1234",
        )
        assert tag_res["manual_dropoff_area"] == "Northside Custom"

        analytics = svc.get_tip_area_analytics(area="Northside Custom")
        assert analytics["buckets"][0]["avg_tip_usd"] == pytest.approx(4.50)

        # Verify order_miles_by_event_at populates $/mi in list_delivery_orders and query_order_tip_analytics
        from mazda_fuel_advisor.order_tagging import list_delivery_orders, query_order_tip_analytics

        miles_map = {t0: 4.75}
        listed_mi = list_delivery_orders(store, cfg, order_miles_by_event_at=miles_map)
        assert listed_mi["orders"][0]["miles"] == pytest.approx(4.75)
        assert listed_mi["orders"][0]["earnings_per_mile_usd"] == pytest.approx(9.50 / 4.75, abs=0.01)

        bucket_mi = query_order_tip_analytics(store, cfg, area="Northside Custom", order_miles_by_event_at=miles_map)
        assert bucket_mi["buckets"][0]["gps_order_count"] == 1
        assert bucket_mi["buckets"][0]["total_miles"] == pytest.approx(4.75)
        assert bucket_mi["buckets"][0]["earnings_per_mile_usd"] == pytest.approx(9.50 / 4.75, abs=0.01)
    finally:
        store.close()


def test_query_order_tip_analytics_groups_and_filters_by_day_of_week_in_local_tz(tmp_path: Path) -> None:
    """Slice 2: Groups and filters by local-timezone day_of_week (including UTC midnight rollover)."""
    store = FuelAdvisorStore(tmp_path / "dow_tags.db")
    cfg = load_app_config("config.example.yaml")
    try:
        # 2026-12-11 is Friday in America/New_York (EST = UTC-5)
        # 2026-12-11T23:00:00Z -> Fri 18:00 EST (dinner)
        # 2026-12-12T00:00:00Z -> Fri 19:00 EST (dinner)
        # 2026-12-12T02:30:00Z -> Fri 21:30 EST (late_night, UTC Saturday!)
        # 2026-12-13T17:30:00Z -> Sun 12:30 EST (lunch)
        t_fri1 = datetime(2026, 12, 11, 23, 0, tzinfo=timezone.utc)
        t_fri2 = datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc)
        t_fri3 = datetime(2026, 12, 12, 2, 30, tzinfo=timezone.utc)
        t_sun1 = datetime(2026, 12, 13, 17, 30, tzinfo=timezone.utc)

        for ev, base, tip in [
            (t_fri1, 4.00, 6.00),
            (t_fri2, 5.00, 10.00),
            (t_fri3, 3.00, 0.00),
            (t_sun1, 6.00, 8.00),
        ]:
            store.upsert_order_tag_auto(
                OrderTagRecord(
                    order_event_at=ev,
                    base_fare_usd=base,
                    tip_usd=tip,
                    pickup_raw_area="Downtown",
                    pickup_source="companion_gps",
                    dropoff_raw_area="Oakridge",
                    dropoff_source="companion_gps",
                )
            )

        miles_map = {t_fri1: 5.0, t_fri2: 5.0, t_sun1: 7.0}
        res = query_order_tip_analytics(
            store,
            cfg,
            group_by=("day_of_week", "time_of_day_block"),
            order_miles_by_event_at=miles_map,
        )
        by_key = {(b["day_of_week"], b["time_of_day_block"]): b for b in res["buckets"]}
        assert set(by_key.keys()) == {
            ("Fri", "dinner"),
            ("Fri", "late_night"),
            ("Sun", "lunch"),
        }

        fri_din = by_key[("Fri", "dinner")]
        assert fri_din["order_count"] == 2
        assert fri_din["tipped_order_count"] == 2
        assert fri_din["total_base_fare_usd"] == pytest.approx(9.00)
        assert fri_din["total_tip_usd"] == pytest.approx(16.00)
        assert fri_din["total_payout_usd"] == pytest.approx(25.00)
        assert fri_din["avg_tip_usd"] == pytest.approx(8.00)
        assert fri_din["median_tip_usd"] == pytest.approx(8.00)
        assert fri_din["p75_tip_usd"] == pytest.approx(9.00)
        assert fri_din["tip_share_pct"] == pytest.approx(64.00)
        assert fri_din["earnings_per_mile_usd"] == pytest.approx(2.50)

        fri_only = query_order_tip_analytics(
            store,
            cfg,
            day_of_week="Fri",
            group_by=("day_of_week",),
        )
        assert len(fri_only["buckets"]) == 1
        assert fri_only["buckets"][0]["day_of_week"] == "Fri"
        assert fri_only["buckets"][0]["order_count"] == 3
    finally:
        store.close()

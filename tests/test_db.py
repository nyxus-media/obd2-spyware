"""Tests for SQLite FuelAdvisorStore."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.models import TelemetryReading


@pytest.fixture
def store(tmp_path: Path):
    s = FuelAdvisorStore(tmp_path / "test_fuel.db")
    try:
        yield s
    finally:
        s.close()


def test_telemetry_round_trip_window_and_wal_mode(store: FuelAdvisorStore) -> None:
    """Slice 3.1: Telemetry log stores, filters by window/stale, returns latest, and uses WAL."""
    row = store._conn.execute("PRAGMA journal_mode;").fetchone()
    assert row is not None and row[0].lower() == "wal"

    t0 = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc)
    r_old = TelemetryReading(timestamp=t0 - timedelta(minutes=10), fuel_pct=50.0, lat=39.30, lon=-89.46)
    r_stale = TelemetryReading(timestamp=t0 - timedelta(minutes=2), fuel_pct=49.0, lat=39.30, lon=-89.46)
    r_fresh = TelemetryReading(timestamp=t0, fuel_pct=48.5, lat=39.31, lon=-89.47, active_destination="Springfield")

    store.record_telemetry(r_old, staleness_ignored=False)
    store.record_telemetry(r_stale, staleness_ignored=True)
    store.record_telemetry(r_fresh, staleness_ignored=False)

    recent = store.get_recent_telemetry(since=t0 - timedelta(minutes=5), include_stale=False)
    assert [r.fuel_pct for r in recent] == [48.5]

    recent_all = store.get_recent_telemetry(since=t0 - timedelta(minutes=5), include_stale=True)
    assert [r.fuel_pct for r in recent_all] == [49.0, 48.5]

    latest = store.get_latest_telemetry()
    assert latest is not None
    assert latest.fuel_pct == pytest.approx(48.5)
    assert latest.active_destination == "Springfield"


def test_alert_state_persistence_round_trip(tmp_path: Path) -> None:
    """Slice 3.2: AlertState defaults to OK and persists across reopen."""
    from mazda_fuel_advisor.models import AlertLevel, AlertState

    db_file = tmp_path / "reopen.db"
    s1 = FuelAdvisorStore(db_file)
    try:
        initial = s1.get_alert_state()
        assert initial.level == AlertLevel.OK

        t_alert = datetime(2026, 12, 6, 20, 0, tzinfo=timezone.utc)
        updated = AlertState(
            level=AlertLevel.LOW,
            last_alert_at=t_alert,
            last_alert_lat=39.2905,
            last_alert_lon=-89.5155,
            readings_since_gap=5,
            last_reading_at=t_alert,
            last_smoothed_fuel_pct=18.2,
            last_costco_closing_alert_date="2026-12-06",
        )
        s1.save_alert_state(updated)
    finally:
        s1.close()

    s2 = FuelAdvisorStore(db_file)
    try:
        loaded = s2.get_alert_state()
        assert loaded == updated
    finally:
        s2.close()


def test_record_refuel_and_ytd_gas_spend(store: FuelAdvisorStore) -> None:
    """Slice 3.3: Sums YTD spend for costco_visa and usaa_amex, and QTD spend for discover_it."""
    from mazda_fuel_advisor.models import RefuelEvent

    # Q4 2026 events + 1 Q3 2026 Discover event (should be excluded from Q4) + 1 2025 event
    store.record_refuel(
        RefuelEvent(
            timestamp=datetime(2026, 11, 15, 14, 0, tzinfo=timezone.utc),
            gallons=10.0,
            price_per_gal=2.85,
            station="Costco Gas - Sample",
            card_used="costco_visa",
            is_costco=True,
        )
    )
    store.record_refuel(
        RefuelEvent(
            timestamp=datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc),
            gallons=10.0,
            price_per_gal=3.10,
            station="Sheetz",
            card_used="usaa_amex",
            is_costco=False,
        )
    )
    store.record_refuel(
        RefuelEvent(
            timestamp=datetime(2026, 10, 5, 14, 0, tzinfo=timezone.utc),
            gallons=8.0,
            price_per_gal=3.00,
            station="Wawa",
            card_used="discover_it",
            is_costco=False,
        )
    )
    store.record_refuel(
        RefuelEvent(
            timestamp=datetime(2026, 8, 5, 14, 0, tzinfo=timezone.utc),  # Q3
            gallons=10.0,
            price_per_gal=3.00,
            station="Wawa",
            card_used="discover_it",
            is_costco=False,
        )
    )
    store.record_refuel(
        RefuelEvent(
            timestamp=datetime(2025, 12, 5, 14, 0, tzinfo=timezone.utc),  # prior year
            gallons=10.0,
            price_per_gal=3.00,
            station="Costco",
            card_used="costco_visa",
            is_costco=True,
        )
    )

    spend = store.get_ytd_gas_spend(year=2026, quarter=4)
    assert spend.costco_visa_usd == pytest.approx(28.50)
    assert spend.usaa_amex_usd == pytest.approx(31.00)
    assert spend.discover_it_quarter_usd == pytest.approx(24.00)


def test_get_effective_mpg_rolling_and_outlier_filtering(store: FuelAdvisorStore) -> None:
    """Slice 3.4: Returns fallback with <2 odometer readings; computes realized MPG excluding outliers."""
    from mazda_fuel_advisor.models import RefuelEvent

    assert store.get_effective_mpg(26.0) == pytest.approx(26.0)

    store.record_refuel(
        RefuelEvent(
            timestamp=datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),
            gallons=10.0,
            price_per_gal=2.90,
            station="Costco",
            odometer=10000.0,
        )
    )
    assert store.get_effective_mpg(26.0) == pytest.approx(26.0)

    # 270 miles / 10.0 gal = 27.0 MPG
    store.record_refuel(
        RefuelEvent(
            timestamp=datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc),
            gallons=10.0,
            price_per_gal=2.90,
            station="Costco",
            odometer=10270.0,
        )
    )
    assert store.get_effective_mpg(26.0) == pytest.approx(27.0)

    # Outlier interval (e.g., typo odometer 10280 -> 10 miles / 10 gal = 1.0 MPG) must be ignored
    store.record_refuel(
        RefuelEvent(
            timestamp=datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc),
            gallons=10.0,
            price_per_gal=2.90,
            station="Costco",
            odometer=10280.0,
        )
    )
    assert store.get_effective_mpg(26.0) == pytest.approx(27.0)


def test_station_cache_ttl_expiry(store: FuelAdvisorStore) -> None:
    """Slice 3.5: Preserves metadata up to 7d, clears prices after 60m, drops stations >7d."""
    from mazda_fuel_advisor.models import StationCandidate

    t0 = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    fresh = StationCandidate(
        place_id="p_fresh",
        name="Sheetz",
        address="100 Main St",
        lat=39.30,
        lon=-89.49,
        price_per_gal=3.05,
        price_updated_at=t0,
        station_updated_at=t0,
    )
    stale_price = StationCandidate(
        place_id="p_stale_price",
        name="Wawa",
        address="200 Main St",
        lat=39.30,
        lon=-89.50,
        price_per_gal=3.09,
        price_updated_at=t0 - timedelta(minutes=90),
        station_updated_at=t0 - timedelta(minutes=90),
    )
    expired_station = StationCandidate(
        place_id="p_expired",
        name="Old Station",
        address="300 Main St",
        lat=39.30,
        lon=-89.51,
        price_per_gal=2.99,
        price_updated_at=t0 - timedelta(days=8),
        station_updated_at=t0 - timedelta(days=8),
    )

    store.upsert_cached_stations([fresh, stale_price, expired_station], now=t0)
    # Fix timestamps for stale_price and expired_station by upserting each at its own time
    store.upsert_cached_stations([stale_price], now=t0 - timedelta(minutes=90))
    store.upsert_cached_stations([expired_station], now=t0 - timedelta(days=8))

    cached = store.get_cached_stations(now=t0, price_ttl_minutes=60, station_ttl_days=7)
    by_id = {c.place_id: c for c in cached}

    assert "p_fresh" in by_id
    assert by_id["p_fresh"].price_per_gal == pytest.approx(3.05)

    assert "p_stale_price" in by_id
    assert by_id["p_stale_price"].price_per_gal is None

    assert "p_expired" not in by_id


def test_get_effective_mpg_uses_most_recent_twenty_fillups(store: FuelAdvisorStore) -> None:
    """Rolling MPG must average the latest 20 odometer fill-ups, not the oldest 20."""
    from mazda_fuel_advisor.models import RefuelEvent

    t0 = datetime(2025, 1, 1, 12, 0, tzinfo=timezone.utc)
    odo = 1000.0
    # First 5 fill-ups: 200 miles / 10 gal = 20.0 MPG
    for i in range(5):
        if i > 0:
            odo += 200.0
        store.record_refuel(
            RefuelEvent(
                timestamp=t0 + timedelta(days=i),
                gallons=10.0,
                price_per_gal=3.00,
                station="Old",
                odometer=odo,
            )
        )
    # Next 20 fill-ups: 320 miles / 10 gal = 32.0 MPG
    for i in range(5, 25):
        odo += 320.0
        store.record_refuel(
            RefuelEvent(
                timestamp=t0 + timedelta(days=i),
                gallons=10.0,
                price_per_gal=3.00,
                station="Recent",
                odometer=odo,
            )
        )

    assert store.get_effective_mpg(26.0, window_fillups=20) == pytest.approx(32.0)


def test_get_effective_mpg_respects_window_since_date_and_safety_factor(store: FuelAdvisorStore) -> None:
    """get_effective_mpg supports since_date cutoff, window_fillups, and safety_factor."""
    from mazda_fuel_advisor.models import RefuelEvent

    # Pre-October interstate fill-ups at 38.0 MPG
    store.record_refuel(
        RefuelEvent(
            timestamp=datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc),
            gallons=10.0,
            price_per_gal=3.00,
            station="Interstate",
            odometer=1000.0,
        )
    )
    store.record_refuel(
        RefuelEvent(
            timestamp=datetime(2026, 9, 20, 12, 0, tzinfo=timezone.utc),
            gallons=10.0,
            price_per_gal=3.00,
            station="Interstate",
            odometer=1380.0,
        )
    )
    # Post-October city/delivery fill-ups at 30.0 MPG
    store.record_refuel(
        RefuelEvent(
            timestamp=datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc),
            gallons=10.0,
            price_per_gal=3.00,
            station="City",
            odometer=1680.0,
        )
    )
    store.record_refuel(
        RefuelEvent(
            timestamp=datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc),
            gallons=10.0,
            price_per_gal=3.00,
            station="City",
            odometer=1980.0,
        )
    )
    store.record_refuel(
        RefuelEvent(
            timestamp=datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc),
            gallons=10.0,
            price_per_gal=3.00,
            station="City",
            odometer=2280.0,
        )
    )

    assert store.get_effective_mpg(26.0, window_fillups=5, since_date="2026-10-01", safety_factor=1.0) == pytest.approx(30.0)
    assert store.get_effective_mpg(26.0, window_fillups=5, since_date="2026-10-01", safety_factor=0.90) == pytest.approx(27.0)
    assert store.get_effective_mpg(26.0, window_fillups=2, since_date=None, safety_factor=1.0) == pytest.approx(30.0)


def test_upsert_refuel_by_timestamp_is_idempotent_and_updates_card(store: FuelAdvisorStore) -> None:
    """Upserting an existing timestamp+gallons refuel updates card/station without duplicating."""
    from mazda_fuel_advisor.models import RefuelEvent

    ts = datetime(2026, 10, 13, 13, 21, tzinfo=timezone.utc)
    e1 = RefuelEvent(
        timestamp=ts,
        gallons=7.508,
        price_per_gal=3.449,
        station="Mazda3 Sheet",
        odometer=37375.8,
        card_used=None,
        is_costco=False,
    )
    assert store.upsert_refuel_by_timestamp(e1) == "inserted"

    e2 = RefuelEvent(
        timestamp=ts,
        gallons=7.508,
        price_per_gal=3.449,
        station="Costco Gas",
        odometer=37375.8,
        card_used="costco_visa",
        is_costco=True,
    )
    assert store.upsert_refuel_by_timestamp(e2) == "updated"

    count = store._conn.execute("SELECT COUNT(*) FROM refuels").fetchone()[0]
    assert count == 1
    spend = store.get_ytd_gas_spend(year=2026, quarter=4)
    assert spend.costco_visa_usd == pytest.approx(25.90)


def test_weekly_statement_upsert_skips_unchanged_and_replaces_atomically(
    store: FuelAdvisorStore,
) -> None:
    """Slice 3.1 & 3.2: Weekly statement upsert skips matching SHA-256 and replaces on re-export."""
    from mazda_fuel_advisor.models import EarningsTransaction, ParsedWeeklyStatement

    ws = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)
    pe1 = datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)
    tx1 = EarningsTransaction(
        processed_at=datetime(2026, 12, 7, 3, 31, tzinfo=timezone.utc),
        event_at=datetime(2026, 12, 7, 3, 7, tzinfo=timezone.utc),
        event_type="delivery",
        raw_label="Delivery",
        earnings_usd=10.0,
        line_index=0,
    )
    stmt1 = ParsedWeeklyStatement(
        week_start_utc=ws,
        week_start_local="2026-11-30",
        period_start_utc=ws,
        period_end_utc=pe1,
        starting_balance_usd=0.0,
        gross_earnings_usd=10.0,
        base_fare_usd=10.0,
        tip_usd=0.0,
        ending_balance_usd=10.0,
        source_filename="stmt1.pdf",
        file_sha256="1" * 64,
        transactions=[tx1],
    )

    assert store.upsert_weekly_statement(stmt1) == "inserted"
    assert store.upsert_weekly_statement(stmt1) == "skipped_unchanged"

    loaded = store.get_weekly_statement(ws)
    assert loaded is not None
    assert loaded.gross_earnings_usd == pytest.approx(10.0)
    assert len(loaded.transactions) == 1

    # Partial-week re-export with late tip (new SHA-256)
    tx2 = EarningsTransaction(
        processed_at=datetime(2026, 12, 7, 4, 0, tzinfo=timezone.utc),
        event_at=datetime(2026, 12, 7, 3, 7, tzinfo=timezone.utc),
        event_type="tip",
        raw_label="Tip",
        earnings_usd=5.0,
        line_index=1,
    )
    stmt2 = stmt1.model_copy(
        update={
            "gross_earnings_usd": 15.0,
            "tip_usd": 5.0,
            "ending_balance_usd": 15.0,
            "source_filename": "stmt2.pdf",
            "file_sha256": "2" * 64,
            "transactions": [tx1, tx2],
        }
    )
    assert store.upsert_weekly_statement(stmt2) == "updated"

    all_stmts = store.list_weekly_statements()
    assert len(all_stmts) == 1
    assert all_stmts[0].gross_earnings_usd == pytest.approx(15.0)
    assert len(all_stmts[0].transactions) == 2
    tx_count = store._conn.execute("SELECT COUNT(*) FROM earnings_transactions").fetchone()[0]
    assert tx_count == 2


def test_get_telemetry_between_and_get_refuels_between(store: FuelAdvisorStore) -> None:
    """Slice 3.3: Date-range queries return chronologically ordered telemetry and refuels."""
    from mazda_fuel_advisor.models import RefuelEvent, TelemetryReading

    t0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    for offset_h in (0, 2, 5):
        store.record_telemetry(
            TelemetryReading(
                timestamp=t0 + timedelta(hours=offset_h),
                fuel_pct=50.0,
                lat=39.30,
                lon=-89.50,
                speed_mph=25.0,
            )
        )
    store.record_telemetry(
        TelemetryReading(
            timestamp=t0 + timedelta(hours=3),
            fuel_pct=50.0,
            lat=39.30,
            lon=-89.50,
            speed_mph=25.0,
        ),
        staleness_ignored=True,
    )

    tel_window = store.get_telemetry_between(
        t0 + timedelta(hours=1), t0 + timedelta(hours=5), include_stale=False
    )
    assert [r.timestamp for r in tel_window] == [
        t0 + timedelta(hours=2),
        t0 + timedelta(hours=5),
    ]

    for day in (1, 4, 8):
        store.record_refuel(
            RefuelEvent(
                timestamp=datetime(2026, 12, day, 12, 0, tzinfo=timezone.utc),
                gallons=9.0,
                price_per_gal=3.00,
                station="Costco Gas",
                odometer=38000.0 + day * 30,
            )
        )

    refs = store.get_refuels_between(
        datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc),
    )
    assert len(refs) == 1
    assert refs[0].timestamp == datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    assert len(store.get_refuels_between()) == 3


def test_upsert_weekly_statement_skips_superseded_older_export(
    store: FuelAdvisorStore,
) -> None:
    """An older partial-week export must never overwrite a newer export for the same week."""
    from mazda_fuel_advisor.models import EarningsTransaction, ParsedWeeklyStatement

    ws = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
    newer = ParsedWeeklyStatement(
        week_start_utc=ws,
        week_start_local="2026-12-07",
        period_start_utc=ws,
        period_end_utc=datetime(2026, 12, 8, 14, 0, tzinfo=timezone.utc),
        starting_balance_usd=0.0,
        gross_earnings_usd=142.46,
        base_fare_usd=61.28,
        tip_usd=81.18,
        ending_balance_usd=140.16,
        source_filename="newer.pdf",
        file_sha256="a" * 64,
        transactions=[
            EarningsTransaction(
                processed_at=datetime(2026, 12, 8, 4, 0, tzinfo=timezone.utc),
                event_at=datetime(2026, 12, 8, 3, 30, tzinfo=timezone.utc),
                event_type="delivery",
                raw_label="Delivery",
                earnings_usd=10.0,
                line_index=0,
            )
        ],
    )
    older = newer.model_copy(
        update={
            "period_end_utc": datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
            "gross_earnings_usd": 39.77,
            "source_filename": "older.pdf",
            "file_sha256": "b" * 64,
            "transactions": [],
        }
    )

    assert store.upsert_weekly_statement(newer) == "inserted"
    assert store.upsert_weekly_statement(older) == "skipped_superseded"
    loaded = store.get_weekly_statement(ws)
    assert loaded is not None
    assert loaded.gross_earnings_usd == pytest.approx(142.46)
    assert len(loaded.transactions) == 1


def test_manual_shift_mileage_upsert_and_range_query(store: FuelAdvisorStore) -> None:
    """Manual shift mileage upserts by (shift_date_local, shift_index) and queries by date."""
    from mazda_fuel_advisor.models import ManualShiftMileage

    m1 = ManualShiftMileage(
        shift_date_local="2026-12-07",
        shift_index=2,
        miles=145.0,
        notes="initial",
    )
    assert store.upsert_manual_shift_mileage(m1) == "inserted"

    m2 = ManualShiftMileage(
        shift_date_local="2026-12-07",
        shift_index=2,
        miles=149.8,
        notes="corrected Trip A",
    )
    assert store.upsert_manual_shift_mileage(m2) == "updated"

    rows = store.get_manual_shift_mileage_between("2026-12-07", "2026-12-08")
    assert len(rows) == 1
    assert rows[0].miles == pytest.approx(149.8)
    assert rows[0].notes == "corrected Trip A"


def test_legacy_db_migration_and_extended_models_round_trip(tmp_path: Path) -> None:
    """Slice 1.1: Legacy DBs migrate cleanly without data loss; new OBD/companion/cache models round-trip."""
    import sqlite3

    from mazda_fuel_advisor.models import (
        CompanionSample,
        NotificationEvent,
        RefuelEvent,
        TimelineVisit,
        TripCategory,
        WeatherObservation,
    )

    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE telemetry_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            fuel_pct REAL NOT NULL,
            lat REAL NOT NULL,
            lon REAL NOT NULL,
            bearing REAL,
            speed_mph REAL NOT NULL,
            active_destination TEXT,
            source TEXT,
            raw_pid TEXT,
            staleness_ignored INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE refuels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            gallons REAL NOT NULL,
            price_per_gal REAL NOT NULL,
            total_cost_usd REAL NOT NULL,
            station TEXT NOT NULL,
            odometer REAL,
            card_used TEXT,
            is_costco INTEGER NOT NULL DEFAULT 0,
            metadata_json TEXT NOT NULL DEFAULT '{}'
        );
        INSERT INTO telemetry_log (timestamp, fuel_pct, lat, lon, bearing, speed_mph, source)
        VALUES ('2026-12-01T12:00:00+00:00', 60.0, 39.30, -89.46, 90.0, 25.0, 'torque_web_upload');
        INSERT INTO refuels (timestamp, gallons, price_per_gal, total_cost_usd, station, odometer)
        VALUES ('2026-12-01T13:00:00+00:00', 10.5, 2.89, 30.35, 'Costco Gas', 12000.0);
        """
    )
    conn.commit()
    conn.close()

    store = FuelAdvisorStore(db_file)
    try:
        # Legacy rows preserved and default is_full_tank=True
        legacy_telem = store.get_telemetry_between(
            datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc),
        )
        assert len(legacy_telem) == 1
        assert legacy_telem[0].maf_gps is None

        legacy_refuels = store.get_refuels_between()
        assert len(legacy_refuels) == 1
        assert legacy_refuels[0].is_full_tank is True

        # Partial refuel round-trip
        partial = RefuelEvent(
            timestamp=datetime(2026, 12, 5, 14, 0, tzinfo=timezone.utc),
            gallons=4.0,
            price_per_gal=3.05,
            station="Sheetz",
            is_full_tank=False,
        )
        store.record_refuel(partial)
        all_refuels = store.get_refuels_between()
        assert len(all_refuels) == 2
        assert all_refuels[1].is_full_tank is False

        # Extended TelemetryReading + upsert_telemetry_dedup
        t_live = datetime(2026, 12, 8, 18, 0, 0, tzinfo=timezone.utc)
        live_pkt = TelemetryReading(
            timestamp=t_live,
            fuel_pct=50.0,
            lat=39.295,
            lon=-89.495,
            speed_mph=35.0,
            source="torque_web_upload",
        )
        assert store.upsert_telemetry_dedup(live_pkt) == "inserted"

        # Enrich existing row within tolerance without duplicating
        csv_pkt = TelemetryReading(
            timestamp=t_live + timedelta(milliseconds=500),
            fuel_pct=50.0,
            lat=39.295,
            lon=-89.495,
            speed_mph=35.0,
            maf_gps=4.25,
            commanded_lambda=1.0,
            stft_pct=-1.2,
            ltft_pct=2.4,
            fuel_rate_lph=1.5,
            rpm=1900.0,
            engine_load_pct=34.0,
            coolant_temp_c=88.0,
            intake_air_temp_c=22.0,
            ambient_temp_c=14.0,
            throttle_pct=19.5,
            run_time_sec=360,
            dist_since_clear_km=120.0,
            odometer_km=19500.2,
            control_module_v=14.1,
            gps_altitude_m=48.0,
            gps_accuracy_m=3.5,
            source="torque_csv_backfill",
        )
        assert store.upsert_telemetry_dedup(csv_pkt) == "updated"
        assert store.upsert_telemetry_dedup(csv_pkt) == "skipped_duplicate"

        latest = store.get_latest_telemetry()
        assert latest is not None
        assert latest.maf_gps == pytest.approx(4.25)
        assert latest.run_time_sec == 360
        assert latest.control_module_v == pytest.approx(14.1)

        # CompanionSample batch upsert
        sample = CompanionSample(
            timestamp=t_live,
            baro_hpa=1013.2,
            baro_rel_alt_m=1.4,
            activity_type="IN_VEHICLE",
            activity_confidence=95,
            accel_harsh_brake_count=1,
            accel_harsh_accel_count=0,
            accel_rms=0.82,
            trip_category=TripCategory.UBER_EATS_SHIFT,
            shift_mode_active=True,
            lat=39.295,
            lon=-89.495,
            speed_mph=35.0,
        )
        assert store.upsert_companion_samples_batch([sample, sample]) == (1, 1)
        got_samples = store.get_companion_samples_between(
            t_live - timedelta(minutes=1), t_live + timedelta(minutes=1)
        )
        assert len(got_samples) == 1
        assert got_samples[0].trip_category == TripCategory.UBER_EATS_SHIFT
        assert got_samples[0].shift_mode_active is True

        # NotificationEvent batch upsert
        notif = NotificationEvent(
            timestamp=t_live,
            package_name="com.ubercab.driver",
            event_kind="offer",
            title="Delivery Request",
            summary="$9.50 (3.2 mi)",
        )
        assert store.upsert_notification_events_batch([notif, notif]) == (1, 1)
        got_notifs = store.get_notification_events_between(
            t_live - timedelta(minutes=1), t_live + timedelta(minutes=1)
        )
        assert len(got_notifs) == 1
        assert got_notifs[0].event_kind == "offer"

        # TimelineVisit upsert
        visit = TimelineVisit(
            start_utc=t_live,
            end_utc=t_live + timedelta(minutes=12),
            place_id="ChIJ123",
            semantic_type="INFERRED_HOME",
            place_name="Home",
            lat=39.2905,
            lon=-89.495,
        )
        assert store.upsert_timeline_visit(visit) == "inserted"
        assert store.upsert_timeline_visit(visit) == "skipped_unchanged"
        assert (
            store.upsert_timeline_visit(visit.model_copy(update={"place_name": "Updated"}))
            == "updated"
        )
        got_visits = store.get_timeline_visits_between(
            t_live - timedelta(minutes=1), t_live + timedelta(minutes=20)
        )
        assert len(got_visits) == 1
        assert got_visits[0].place_name == "Updated"

        # Elevation & Weather caches
        store.upsert_cached_elevation(39.295, -89.495, 51.2, source="usgs_3dep")
        assert store.get_cached_elevation(39.295, -89.495) == pytest.approx(51.2)

        wx = WeatherObservation(
            hour_utc=datetime(2026, 12, 8, 18, 0, tzinfo=timezone.utc),
            station_or_grid="KSPI",
            temp_c=8.5,
            precip_mm=0.0,
            wind_kph=12.0,
            wind_dir_deg=240.0,
            source="nws_kspi",
        )
        store.upsert_cached_weather(wx)
        got_wx = store.get_cached_weather(wx.hour_utc, "KSPI")
        assert got_wx is not None
        assert got_wx.temp_c == pytest.approx(8.5)

        # Place aliases round-trip
        store.upsert_place_alias("ChIJCostco", "Costco Gas")
        store.upsert_place_alias("ChIJCostco", "Costco Gas - Main St")
        assert store.get_place_aliases() == {"ChIJCostco": "Costco Gas - Main St"}
    finally:
        store.close()








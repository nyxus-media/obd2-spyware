"""SQLite persistence store for mazda-fuel-advisor."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

from mazda_fuel_advisor.models import (
    AlertLevel,
    AlertState,
    CompanionSample,
    EarningsTransaction,
    GeocodeResult,
    ManualShiftMileage,
    NotificationEvent,
    OfferCapture,
    OrderTagRecord,
    ParsedWeeklyStatement,
    RankedStation,
    RefuelEvent,
    StationCandidate,
    TelemetryEvaluation,
    TelemetryReading,
    TimelineVisit,
    TripCategory,
    WeatherObservation,
    YtdGasSpend,
    ensure_utc,
)

_TELEMETRY_EXTRA_COLUMNS: dict[str, str] = {
    "maf_gps": "REAL",
    "commanded_lambda": "REAL",
    "stft_pct": "REAL",
    "ltft_pct": "REAL",
    "fuel_rate_lph": "REAL",
    "rpm": "REAL",
    "engine_load_pct": "REAL",
    "coolant_temp_c": "REAL",
    "intake_air_temp_c": "REAL",
    "ambient_temp_c": "REAL",
    "throttle_pct": "REAL",
    "run_time_sec": "INTEGER",
    "dist_since_clear_km": "REAL",
    "odometer_km": "REAL",
    "control_module_v": "REAL",
    "gps_altitude_m": "REAL",
    "gps_accuracy_m": "REAL",
}

_TELEMETRY_EXTRA_FIELDS = tuple(_TELEMETRY_EXTRA_COLUMNS.keys())


def _dt_to_iso(dt: datetime) -> str:
    return ensure_utc(dt).isoformat()


def _iso_to_dt(raw: str) -> datetime:
    return ensure_utc(datetime.fromisoformat(raw))


class FuelAdvisorStore:
    """Thread-safe SQLite store (WAL mode) for telemetry, alerts, refuels, and station cache."""

    def __init__(self, db_path: str | Path) -> None:
        self._path = Path(db_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self._path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS telemetry_log (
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
                CREATE INDEX IF NOT EXISTS idx_telemetry_ts ON telemetry_log(timestamp);

                CREATE TABLE IF NOT EXISTS alert_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    level TEXT NOT NULL,
                    last_alert_at TEXT,
                    last_alert_lat REAL,
                    last_alert_lon REAL,
                    readings_since_gap INTEGER NOT NULL DEFAULT 0,
                    last_reading_at TEXT,
                    last_smoothed_fuel_pct REAL,
                    last_costco_closing_alert_date TEXT
                );

                CREATE TABLE IF NOT EXISTS alerts_sent (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    level TEXT NOT NULL,
                    smoothed_fuel_pct REAL NOT NULL,
                    estimated_range_miles REAL NOT NULL,
                    reason TEXT NOT NULL,
                    top_station_name TEXT,
                    top_station_price REAL
                );

                CREATE TABLE IF NOT EXISTS refuels (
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

                CREATE TABLE IF NOT EXISTS station_cache (
                    place_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    address TEXT NOT NULL,
                    lat REAL NOT NULL,
                    lon REAL NOT NULL,
                    is_costco INTEGER NOT NULL DEFAULT 0,
                    price_per_gal REAL,
                    price_is_estimated INTEGER NOT NULL DEFAULT 0,
                    is_open INTEGER,
                    hours_json TEXT,
                    price_updated_at TEXT,
                    station_updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS weekly_statements (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    week_start_utc TEXT NOT NULL UNIQUE,
                    week_start_local TEXT NOT NULL,
                    period_start_utc TEXT NOT NULL,
                    period_end_utc TEXT NOT NULL,
                    starting_balance_usd REAL NOT NULL,
                    gross_earnings_usd REAL NOT NULL,
                    base_fare_usd REAL NOT NULL,
                    tip_usd REAL NOT NULL,
                    promo_other_earnings_usd REAL NOT NULL,
                    refunds_expenses_usd REAL NOT NULL,
                    oip_insurance_usd REAL NOT NULL,
                    ending_balance_usd REAL NOT NULL,
                    source_filename TEXT NOT NULL,
                    file_sha256 TEXT NOT NULL,
                    imported_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_weekly_statements_sha
                    ON weekly_statements(file_sha256);

                CREATE TABLE IF NOT EXISTS earnings_transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    statement_id INTEGER NOT NULL REFERENCES weekly_statements(id) ON DELETE CASCADE,
                    line_index INTEGER NOT NULL,
                    processed_at TEXT NOT NULL,
                    event_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    raw_label TEXT NOT NULL,
                    earnings_usd REAL NOT NULL,
                    refund_expense_usd REAL NOT NULL,
                    balance_usd REAL
                );
                CREATE INDEX IF NOT EXISTS idx_earnings_tx_stmt
                    ON earnings_transactions(statement_id, line_index);

                CREATE TABLE IF NOT EXISTS manual_shift_mileage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    shift_date_local TEXT NOT NULL,
                    shift_index INTEGER NOT NULL DEFAULT 1,
                    miles REAL NOT NULL,
                    source TEXT NOT NULL DEFAULT 'trip_odometer',
                    notes TEXT,
                    updated_at TEXT NOT NULL,
                    UNIQUE(shift_date_local, shift_index)
                );

                CREATE TABLE IF NOT EXISTS companion_samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL UNIQUE,
                    baro_hpa REAL,
                    baro_rel_alt_m REAL,
                    activity_type TEXT,
                    activity_confidence INTEGER,
                    accel_harsh_brake_count INTEGER NOT NULL DEFAULT 0,
                    accel_harsh_accel_count INTEGER NOT NULL DEFAULT 0,
                    accel_rms REAL,
                    trip_category TEXT NOT NULL DEFAULT 'personal_errand',
                    shift_mode_active INTEGER NOT NULL DEFAULT 0,
                    lat REAL,
                    lon REAL,
                    speed_mph REAL
                );
                CREATE INDEX IF NOT EXISTS idx_companion_samples_ts
                    ON companion_samples(timestamp);

                CREATE TABLE IF NOT EXISTS notification_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    package_name TEXT NOT NULL,
                    event_kind TEXT NOT NULL,
                    title TEXT,
                    summary TEXT,
                    UNIQUE(timestamp, package_name, event_kind)
                );
                CREATE INDEX IF NOT EXISTS idx_notification_events_ts
                    ON notification_events(timestamp);

                CREATE TABLE IF NOT EXISTS offer_captures (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    source TEXT NOT NULL,
                    package_name TEXT NOT NULL,
                    display_id INTEGER NOT NULL DEFAULT 0,
                    raw_text_nodes_json TEXT NOT NULL DEFAULT '[]',
                    raw_node_ids_json TEXT NOT NULL DEFAULT '[]',
                    extras_json TEXT,
                    parsed_payout_usd REAL,
                    parsed_offer_miles REAL,
                    parsed_est_minutes INTEGER,
                    parsed_dropoff_hint TEXT,
                    device_lat REAL,
                    device_lon REAL,
                    UNIQUE(timestamp, source, package_name, display_id)
                );
                CREATE INDEX IF NOT EXISTS idx_offer_captures_ts
                    ON offer_captures(timestamp);

                CREATE TABLE IF NOT EXISTS timeline_visits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    start_utc TEXT NOT NULL,
                    end_utc TEXT NOT NULL,
                    place_id TEXT,
                    semantic_type TEXT,
                    place_name TEXT,
                    lat REAL,
                    lon REAL,
                    UNIQUE(start_utc, end_utc)
                );

                CREATE TABLE IF NOT EXISTS elevation_cache (
                    lat_cell INTEGER NOT NULL,
                    lon_cell INTEGER NOT NULL,
                    elevation_m REAL NOT NULL,
                    source TEXT NOT NULL DEFAULT 'usgs_3dep',
                    fetched_at TEXT NOT NULL,
                    PRIMARY KEY (lat_cell, lon_cell)
                );

                CREATE TABLE IF NOT EXISTS weather_cache (
                    hour_utc TEXT NOT NULL,
                    station_or_grid TEXT NOT NULL,
                    temp_c REAL,
                    precip_mm REAL,
                    wind_kph REAL,
                    wind_dir_deg REAL,
                    source TEXT NOT NULL DEFAULT 'open_meteo',
                    fetched_at TEXT NOT NULL,
                    PRIMARY KEY (hour_utc, station_or_grid)
                );

                CREATE TABLE IF NOT EXISTS health_alerts_sent (
                    anomaly_key TEXT PRIMARY KEY,
                    last_alert_at TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS place_aliases (
                    place_id TEXT PRIMARY KEY,
                    alias_name TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS geocode_cache (
                    lat_cell INTEGER NOT NULL,
                    lon_cell INTEGER NOT NULL,
                    raw_area TEXT NOT NULL,
                    neighborhood TEXT,
                    city TEXT,
                    county TEXT,
                    postcode TEXT,
                    source TEXT NOT NULL DEFAULT 'nominatim',
                    fetched_at TEXT NOT NULL,
                    PRIMARY KEY (lat_cell, lon_cell)
                );

                CREATE TABLE IF NOT EXISTS trip_place_cache (
                    lat_cell INTEGER NOT NULL,
                    lon_cell INTEGER NOT NULL,
                    place_name TEXT NOT NULL,
                    category TEXT,
                    source TEXT NOT NULL DEFAULT 'nominatim_poi',
                    fetched_at TEXT NOT NULL,
                    PRIMARY KEY (lat_cell, lon_cell)
                );

                CREATE TABLE IF NOT EXISTS order_tags (
                    order_event_at TEXT PRIMARY KEY,
                    delivery_processed_at TEXT,
                    base_fare_usd REAL NOT NULL DEFAULT 0.0,
                    tip_usd REAL NOT NULL DEFAULT 0.0,
                    is_stacked INTEGER NOT NULL DEFAULT 0,
                    pickup_lat REAL,
                    pickup_lon REAL,
                    pickup_raw_area TEXT,
                    pickup_source TEXT NOT NULL DEFAULT 'unassigned',
                    dropoff_lat REAL,
                    dropoff_lon REAL,
                    dropoff_raw_area TEXT,
                    dropoff_source TEXT NOT NULL DEFAULT 'unassigned',
                    manual_pickup_area TEXT,
                    manual_dropoff_area TEXT,
                    manual_notes TEXT,
                    tagged_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS area_aliases (
                    raw_area TEXT PRIMARY KEY,
                    canonical_area TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            self._ensure_columns("telemetry_log", _TELEMETRY_EXTRA_COLUMNS)
            self._ensure_columns("refuels", {"is_full_tank": "INTEGER NOT NULL DEFAULT 1"})
            self._conn.commit()

    def _ensure_columns(self, table: str, columns: dict[str, str]) -> None:
        existing = {
            row["name"]
            for row in self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for col, sql_type in columns.items():
            if col not in existing:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {sql_type}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _telemetry_insert_params(
        self, reading: TelemetryReading, staleness_ignored: bool
    ) -> tuple[object, ...]:
        return (
            _dt_to_iso(reading.timestamp),
            reading.fuel_pct,
            reading.lat,
            reading.lon,
            reading.bearing,
            reading.speed_mph,
            reading.active_destination,
            reading.source,
            reading.raw_pid,
            1 if staleness_ignored else 0,
            *(getattr(reading, field) for field in _TELEMETRY_EXTRA_FIELDS),
        )

    def _insert_telemetry_row(
        self, reading: TelemetryReading, staleness_ignored: bool
    ) -> None:
        extra_cols = ", ".join(_TELEMETRY_EXTRA_FIELDS)
        extra_placeholders = ", ".join("?" for _ in _TELEMETRY_EXTRA_FIELDS)
        self._conn.execute(
            f"""
            INSERT INTO telemetry_log (
                timestamp, fuel_pct, lat, lon, bearing, speed_mph,
                active_destination, source, raw_pid, staleness_ignored,
                {extra_cols}
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, {extra_placeholders})
            """,
            self._telemetry_insert_params(reading, staleness_ignored),
        )

    def record_telemetry(
        self, reading: TelemetryReading, staleness_ignored: bool = False
    ) -> None:
        with self._lock:
            self._insert_telemetry_row(reading, staleness_ignored)
            self._conn.commit()

    def upsert_telemetry_dedup(
        self,
        reading: TelemetryReading,
        staleness_ignored: bool = False,
        tolerance_seconds: float = 1.5,
    ) -> str:
        """Insert reading or fill NULL extended OBD/GPS fields on a matching timestamp row."""
        low_iso = _dt_to_iso(reading.timestamp - timedelta(seconds=tolerance_seconds))
        high_iso = _dt_to_iso(reading.timestamp + timedelta(seconds=tolerance_seconds))
        with self._lock:
            existing = self._conn.execute(
                """
                SELECT * FROM telemetry_log
                WHERE timestamp >= ? AND timestamp <= ?
                ORDER BY ABS(julianday(timestamp) - julianday(?)) ASC, id ASC
                LIMIT 1
                """,
                (low_iso, high_iso, _dt_to_iso(reading.timestamp)),
            ).fetchone()
            if existing is None:
                self._insert_telemetry_row(reading, staleness_ignored)
                self._conn.commit()
                return "inserted"

            updates: list[str] = []
            params: list[object] = []
            for field in _TELEMETRY_EXTRA_FIELDS:
                incoming_val = getattr(reading, field)
                if existing[field] is None and incoming_val is not None:
                    updates.append(f"{field} = ?")
                    params.append(incoming_val)

            if not updates:
                return "skipped_duplicate"

            params.append(existing["id"])
            self._conn.execute(
                f"UPDATE telemetry_log SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            self._conn.commit()
            return "updated"

    def upsert_telemetry_batch(
        self,
        readings: Sequence[TelemetryReading],
        staleness_ignored: bool = False,
        tolerance_seconds: float = 1.5,
    ) -> tuple[int, int, int]:
        """Batch-upsert telemetry readings in one transaction, returning (inserted, updated, skipped)."""
        inserted = 0
        updated = 0
        skipped_duplicate = 0
        with self._lock:
            for reading in readings:
                low_iso = _dt_to_iso(reading.timestamp - timedelta(seconds=tolerance_seconds))
                high_iso = _dt_to_iso(reading.timestamp + timedelta(seconds=tolerance_seconds))
                existing = self._conn.execute(
                    """
                    SELECT * FROM telemetry_log
                    WHERE timestamp >= ? AND timestamp <= ?
                    ORDER BY ABS(julianday(timestamp) - julianday(?)) ASC, id ASC
                    LIMIT 1
                    """,
                    (low_iso, high_iso, _dt_to_iso(reading.timestamp)),
                ).fetchone()
                if existing is None:
                    self._insert_telemetry_row(reading, staleness_ignored)
                    inserted += 1
                    continue

                updates: list[str] = []
                params: list[object] = []
                for field in _TELEMETRY_EXTRA_FIELDS:
                    incoming_val = getattr(reading, field)
                    if existing[field] is None and incoming_val is not None:
                        updates.append(f"{field} = ?")
                        params.append(incoming_val)

                if not updates:
                    skipped_duplicate += 1
                    continue

                params.append(existing["id"])
                self._conn.execute(
                    f"UPDATE telemetry_log SET {', '.join(updates)} WHERE id = ?",
                    params,
                )
                updated += 1
            self._conn.commit()
        return (inserted, updated, skipped_duplicate)

    def get_recent_telemetry(
        self, since: datetime, include_stale: bool = False
    ) -> list[TelemetryReading]:
        since_iso = _dt_to_iso(since)
        query = "SELECT * FROM telemetry_log WHERE timestamp >= ?"
        if not include_stale:
            query += " AND staleness_ignored = 0"
        query += " ORDER BY timestamp ASC, id ASC"
        with self._lock:
            rows = self._conn.execute(query, (since_iso,)).fetchall()
        return [self._row_to_reading(row) for row in rows]

    def get_latest_telemetry(self) -> TelemetryReading | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM telemetry_log ORDER BY timestamp DESC, id DESC LIMIT 1"
            ).fetchone()
        return self._row_to_reading(row) if row is not None else None

    @staticmethod
    def _row_to_reading(row: sqlite3.Row) -> TelemetryReading:
        keys = set(row.keys())
        extra = {
            field: row[field] if field in keys else None
            for field in _TELEMETRY_EXTRA_FIELDS
        }
        return TelemetryReading(
            timestamp=_iso_to_dt(row["timestamp"]),
            fuel_pct=row["fuel_pct"],
            lat=row["lat"],
            lon=row["lon"],
            bearing=row["bearing"],
            speed_mph=row["speed_mph"],
            active_destination=row["active_destination"],
            source=row["source"],
            raw_pid=row["raw_pid"],
            **extra,
        )

    def get_alert_state(self) -> AlertState:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM alert_state WHERE id = 1"
            ).fetchone()
        if row is None:
            return AlertState()
        return AlertState(
            level=AlertLevel(row["level"]),
            last_alert_at=_iso_to_dt(row["last_alert_at"])
            if row["last_alert_at"]
            else None,
            last_alert_lat=row["last_alert_lat"],
            last_alert_lon=row["last_alert_lon"],
            readings_since_gap=row["readings_since_gap"],
            last_reading_at=_iso_to_dt(row["last_reading_at"])
            if row["last_reading_at"]
            else None,
            last_smoothed_fuel_pct=row["last_smoothed_fuel_pct"],
            last_costco_closing_alert_date=row["last_costco_closing_alert_date"],
        )

    def save_alert_state(self, state: AlertState) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO alert_state (
                    id, level, last_alert_at, last_alert_lat, last_alert_lon,
                    readings_since_gap, last_reading_at, last_smoothed_fuel_pct,
                    last_costco_closing_alert_date
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    level = excluded.level,
                    last_alert_at = excluded.last_alert_at,
                    last_alert_lat = excluded.last_alert_lat,
                    last_alert_lon = excluded.last_alert_lon,
                    readings_since_gap = excluded.readings_since_gap,
                    last_reading_at = excluded.last_reading_at,
                    last_smoothed_fuel_pct = excluded.last_smoothed_fuel_pct,
                    last_costco_closing_alert_date = excluded.last_costco_closing_alert_date
                """,
                (
                    state.level.value,
                    _dt_to_iso(state.last_alert_at) if state.last_alert_at else None,
                    state.last_alert_lat,
                    state.last_alert_lon,
                    state.readings_since_gap,
                    _dt_to_iso(state.last_reading_at) if state.last_reading_at else None,
                    state.last_smoothed_fuel_pct,
                    state.last_costco_closing_alert_date,
                ),
            )
            self._conn.commit()

    def record_alert(
        self,
        timestamp: datetime,
        level: AlertLevel,
        evaluation: TelemetryEvaluation,
        top_station: RankedStation | None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO alerts_sent (
                    timestamp, level, smoothed_fuel_pct, estimated_range_miles,
                    reason, top_station_name, top_station_price
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _dt_to_iso(timestamp),
                    level.value,
                    evaluation.smoothed_fuel_pct,
                    evaluation.estimated_range_miles,
                    evaluation.reason,
                    top_station.name if top_station else None,
                    top_station.pump_price_per_gal if top_station else None,
                ),
            )
            self._conn.commit()

    @staticmethod
    def _refuel_fields(event: RefuelEvent) -> tuple[str, float, float, float, str, float | None, str | None, int, int, str]:
        total_cost = (
            event.total_cost_usd
            if event.total_cost_usd is not None
            else round(event.gallons * event.price_per_gal, 2)
        )
        is_costco = (
            event.is_costco
            if event.is_costco is not None
            else ("costco" in event.station.lower())
        )
        return (
            _dt_to_iso(event.timestamp),
            event.gallons,
            event.price_per_gal,
            total_cost,
            event.station,
            event.odometer,
            event.card_used,
            1 if is_costco else 0,
            1 if event.is_full_tank else 0,
            json.dumps(event.metadata),
        )

    def record_refuel(self, event: RefuelEvent) -> None:
        fields = self._refuel_fields(event)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO refuels (
                    timestamp, gallons, price_per_gal, total_cost_usd,
                    station, odometer, card_used, is_costco, is_full_tank, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                fields,
            )
            self._conn.commit()

    def upsert_refuel_by_timestamp(self, event: RefuelEvent) -> str:
        """Insert refuel if new, or update existing row matching timestamp and gallons."""
        fields = self._refuel_fields(event)
        ts_iso, gallons = fields[0], fields[1]
        with self._lock:
            existing = self._conn.execute(
                """
                SELECT id FROM refuels
                WHERE timestamp = ? AND ABS(gallons - ?) < 0.001
                LIMIT 1
                """,
                (ts_iso, gallons),
            ).fetchone()
            if existing is None:
                self._conn.execute(
                    """
                    INSERT INTO refuels (
                        timestamp, gallons, price_per_gal, total_cost_usd,
                        station, odometer, card_used, is_costco, is_full_tank, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    fields,
                )
                self._conn.commit()
                return "inserted"

            self._conn.execute(
                """
                UPDATE refuels SET
                    price_per_gal = ?,
                    total_cost_usd = ?,
                    station = ?,
                    odometer = ?,
                    card_used = ?,
                    is_costco = ?,
                    is_full_tank = ?,
                    metadata_json = ?
                WHERE id = ?
                """,
                (*fields[2:], existing["id"]),
            )
            self._conn.commit()
            return "updated"

    def get_ytd_gas_spend(self, year: int, quarter: int) -> YtdGasSpend:
        year_start = f"{year:04d}-01-01T00:00:00"
        next_year = f"{year + 1:04d}-01-01T00:00:00"
        q_start_month = (quarter - 1) * 3 + 1
        q_start = f"{year:04d}-{q_start_month:02d}-01T00:00:00"
        if quarter == 4:
            q_end = next_year
        else:
            q_end = f"{year:04d}-{q_start_month + 3:02d}-01T00:00:00"

        with self._lock:
            rows = self._conn.execute(
                """
                SELECT timestamp, card_used, total_cost_usd
                FROM refuels
                WHERE timestamp >= ? AND timestamp < ?
                """,
                (year_start, next_year),
            ).fetchall()

        costco_visa = 0.0
        usaa_amex = 0.0
        discover_q = 0.0
        for row in rows:
            card = (row["card_used"] or "").lower()
            cost = float(row["total_cost_usd"])
            if card == "costco_visa":
                costco_visa += cost
            elif card == "usaa_amex":
                usaa_amex += cost
            elif card == "discover_it":
                ts = row["timestamp"]
                if q_start <= ts < q_end:
                    discover_q += cost

        return YtdGasSpend(
            costco_visa_usd=round(costco_visa, 2),
            usaa_amex_usd=round(usaa_amex, 2),
            discover_it_quarter_usd=round(discover_q, 2),
        )

    def get_effective_mpg(
        self,
        fallback_mpg: float,
        window_fillups: int = 5,
        since_date: str | None = None,
        safety_factor: float = 1.0,
    ) -> float:
        limit_rows = max(2, window_fillups + 1)
        where_clause = "WHERE odometer IS NOT NULL"
        params: list[object] = []
        if since_date:
            where_clause += " AND timestamp >= ?"
            params.append(f"{since_date}T00:00:00")
        params.append(limit_rows)

        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT odometer, gallons FROM (
                    SELECT id, timestamp, odometer, gallons
                    FROM refuels
                    {where_clause}
                    ORDER BY timestamp DESC, id DESC
                    LIMIT ?
                )
                ORDER BY timestamp ASC, id ASC
                """,
                params,
            ).fetchall()

        if len(rows) < 2:
            return fallback_mpg

        total_miles = 0.0
        total_gallons = 0.0
        for idx in range(1, len(rows)):
            prev_odo = float(rows[idx - 1]["odometer"])
            curr_odo = float(rows[idx]["odometer"])
            gal = float(rows[idx]["gallons"])
            if gal <= 0 or curr_odo <= prev_odo:
                continue
            segment_mpg = (curr_odo - prev_odo) / gal
            if 5.0 <= segment_mpg <= 60.0:
                total_miles += curr_odo - prev_odo
                total_gallons += gal

        if total_gallons <= 0.0:
            return fallback_mpg
        return round((total_miles / total_gallons) * safety_factor, 2)

    def upsert_cached_stations(
        self, stations: Sequence[StationCandidate], now: datetime
    ) -> None:
        now_utc = ensure_utc(now)
        with self._lock:
            for st in stations:
                station_ts = _dt_to_iso(st.station_updated_at or now_utc)
                price_ts = (
                    _dt_to_iso(st.price_updated_at or now_utc)
                    if st.price_per_gal is not None
                    else None
                )
                is_open_val = None if st.is_open is None else (1 if st.is_open else 0)
                hours_json = json.dumps(st.hours) if st.hours is not None else None
                self._conn.execute(
                    """
                    INSERT INTO station_cache (
                        place_id, name, address, lat, lon, is_costco,
                        price_per_gal, price_is_estimated, is_open, hours_json,
                        price_updated_at, station_updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(place_id) DO UPDATE SET
                        name = excluded.name,
                        address = excluded.address,
                        lat = excluded.lat,
                        lon = excluded.lon,
                        is_costco = excluded.is_costco,
                        price_per_gal = excluded.price_per_gal,
                        price_is_estimated = excluded.price_is_estimated,
                        is_open = excluded.is_open,
                        hours_json = excluded.hours_json,
                        price_updated_at = excluded.price_updated_at,
                        station_updated_at = excluded.station_updated_at
                    """,
                    (
                        st.place_id,
                        st.name,
                        st.address,
                        st.lat,
                        st.lon,
                        1 if st.is_costco else 0,
                        st.price_per_gal,
                        1 if st.price_is_estimated else 0,
                        is_open_val,
                        hours_json,
                        price_ts,
                        station_ts,
                    ),
                )
            self._conn.commit()

    def get_cached_stations(
        self, now: datetime, price_ttl_minutes: int, station_ttl_days: int
    ) -> list[StationCandidate]:
        now_utc = ensure_utc(now)
        station_cutoff = now_utc - timedelta(days=station_ttl_days)
        price_cutoff = now_utc - timedelta(minutes=price_ttl_minutes)

        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM station_cache WHERE station_updated_at >= ?",
                (_dt_to_iso(station_cutoff),),
            ).fetchall()

        results: list[StationCandidate] = []
        for row in rows:
            price = row["price_per_gal"]
            price_updated = (
                _iso_to_dt(row["price_updated_at"])
                if row["price_updated_at"]
                else None
            )
            if price_updated is None or price_updated < price_cutoff:
                price = None
            is_open_val = (
                None if row["is_open"] is None else bool(row["is_open"])
            )
            hours_val = (
                json.loads(row["hours_json"]) if row["hours_json"] else None
            )
            results.append(
                StationCandidate(
                    place_id=row["place_id"],
                    name=row["name"],
                    address=row["address"],
                    lat=row["lat"],
                    lon=row["lon"],
                    is_costco=bool(row["is_costco"]),
                    price_per_gal=price,
                    price_is_estimated=bool(row["price_is_estimated"])
                    if price is not None
                    else False,
                    is_open=is_open_val,
                    hours=hours_val,
                    price_updated_at=price_updated if price is not None else None,
                    station_updated_at=_iso_to_dt(row["station_updated_at"]),
                )
            )
        return results

    def get_telemetry_between(
        self, start: datetime, end: datetime, include_stale: bool = False
    ) -> list[TelemetryReading]:
        start_iso = _dt_to_iso(start)
        end_iso = _dt_to_iso(end)
        query = "SELECT * FROM telemetry_log WHERE timestamp >= ? AND timestamp <= ?"
        if not include_stale:
            query += " AND staleness_ignored = 0"
        query += " ORDER BY timestamp ASC, id ASC"
        with self._lock:
            rows = self._conn.execute(query, (start_iso, end_iso)).fetchall()
        return [self._row_to_reading(row) for row in rows]

    def count_refuels(self) -> int:
        """Return total count of stored refuel events."""
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM refuels").fetchone()
            return int(row[0]) if row is not None else 0

    def get_refuels_between(
        self, start: datetime | None = None, end: datetime | None = None
    ) -> list[RefuelEvent]:
        clauses: list[str] = []
        params: list[str] = []
        if start is not None:
            clauses.append("timestamp >= ?")
            params.append(_dt_to_iso(start))
        if end is not None:
            clauses.append("timestamp <= ?")
            params.append(_dt_to_iso(end))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM refuels {where} ORDER BY timestamp ASC, id ASC",
                params,
            ).fetchall()
        return [
            RefuelEvent(
                timestamp=_iso_to_dt(row["timestamp"]),
                gallons=row["gallons"],
                price_per_gal=row["price_per_gal"],
                station=row["station"],
                odometer=row["odometer"],
                card_used=row["card_used"],
                is_costco=bool(row["is_costco"]),
                is_full_tank=bool(row["is_full_tank"])
                if "is_full_tank" in row.keys()
                else True,
                total_cost_usd=row["total_cost_usd"],
                metadata=json.loads(row["metadata_json"] or "{}"),
            )
            for row in rows
        ]

    def upsert_weekly_statement(self, statement: ParsedWeeklyStatement) -> str:
        """Insert or atomically replace a weekly statement keyed by week_start_utc."""
        week_iso = _dt_to_iso(statement.week_start_utc)
        now_iso = _dt_to_iso(datetime.now(timezone.utc))
        with self._lock:
            by_sha = self._conn.execute(
                "SELECT id FROM weekly_statements WHERE file_sha256 = ? LIMIT 1",
                (statement.file_sha256,),
            ).fetchone()
            if by_sha is not None:
                return "skipped_unchanged"

            existing = self._conn.execute(
                "SELECT id, file_sha256, period_end_utc FROM weekly_statements WHERE week_start_utc = ? LIMIT 1",
                (week_iso,),
            ).fetchone()
            if existing is not None and existing["file_sha256"] == statement.file_sha256:
                return "skipped_unchanged"
            if existing is not None and _iso_to_dt(existing["period_end_utc"]) > statement.period_end_utc:
                return "skipped_superseded"

            if existing is None:
                cur = self._conn.execute(
                    """
                    INSERT INTO weekly_statements (
                        week_start_utc, week_start_local, period_start_utc, period_end_utc,
                        starting_balance_usd, gross_earnings_usd, base_fare_usd, tip_usd,
                        promo_other_earnings_usd, refunds_expenses_usd, oip_insurance_usd,
                        ending_balance_usd, source_filename, file_sha256, imported_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        week_iso,
                        statement.week_start_local,
                        _dt_to_iso(statement.period_start_utc),
                        _dt_to_iso(statement.period_end_utc),
                        statement.starting_balance_usd,
                        statement.gross_earnings_usd,
                        statement.base_fare_usd,
                        statement.tip_usd,
                        statement.promo_other_earnings_usd,
                        statement.refunds_expenses_usd,
                        statement.oip_insurance_usd,
                        statement.ending_balance_usd,
                        statement.source_filename,
                        statement.file_sha256,
                        now_iso,
                    ),
                )
                stmt_id = cur.lastrowid
                status = "inserted"
            else:
                stmt_id = existing["id"]
                self._conn.execute(
                    """
                    UPDATE weekly_statements SET
                        week_start_local = ?,
                        period_start_utc = ?,
                        period_end_utc = ?,
                        starting_balance_usd = ?,
                        gross_earnings_usd = ?,
                        base_fare_usd = ?,
                        tip_usd = ?,
                        promo_other_earnings_usd = ?,
                        refunds_expenses_usd = ?,
                        oip_insurance_usd = ?,
                        ending_balance_usd = ?,
                        source_filename = ?,
                        file_sha256 = ?,
                        imported_at = ?
                    WHERE id = ?
                    """,
                    (
                        statement.week_start_local,
                        _dt_to_iso(statement.period_start_utc),
                        _dt_to_iso(statement.period_end_utc),
                        statement.starting_balance_usd,
                        statement.gross_earnings_usd,
                        statement.base_fare_usd,
                        statement.tip_usd,
                        statement.promo_other_earnings_usd,
                        statement.refunds_expenses_usd,
                        statement.oip_insurance_usd,
                        statement.ending_balance_usd,
                        statement.source_filename,
                        statement.file_sha256,
                        now_iso,
                        stmt_id,
                    ),
                )
                self._conn.execute(
                    "DELETE FROM earnings_transactions WHERE statement_id = ?",
                    (stmt_id,),
                )
                status = "updated"

            self._conn.executemany(
                """
                INSERT INTO earnings_transactions (
                    statement_id, line_index, processed_at, event_at,
                    event_type, raw_label, earnings_usd, refund_expense_usd, balance_usd
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        stmt_id,
                        tx.line_index,
                        _dt_to_iso(tx.processed_at),
                        _dt_to_iso(tx.event_at),
                        tx.event_type,
                        tx.raw_label,
                        tx.earnings_usd,
                        tx.refund_expense_usd,
                        tx.balance_usd,
                    )
                    for tx in statement.transactions
                ],
            )
            self._conn.commit()
            return status

    def _hydrate_statement(self, row: sqlite3.Row) -> ParsedWeeklyStatement:
        tx_rows = self._conn.execute(
            "SELECT * FROM earnings_transactions WHERE statement_id = ? ORDER BY line_index ASC, id ASC",
            (row["id"],),
        ).fetchall()
        transactions = [
            EarningsTransaction(
                processed_at=_iso_to_dt(tx["processed_at"]),
                event_at=_iso_to_dt(tx["event_at"]),
                event_type=tx["event_type"],
                raw_label=tx["raw_label"],
                earnings_usd=tx["earnings_usd"],
                refund_expense_usd=tx["refund_expense_usd"],
                balance_usd=tx["balance_usd"],
                line_index=tx["line_index"],
            )
            for tx in tx_rows
        ]
        return ParsedWeeklyStatement(
            week_start_utc=_iso_to_dt(row["week_start_utc"]),
            week_start_local=row["week_start_local"],
            period_start_utc=_iso_to_dt(row["period_start_utc"]),
            period_end_utc=_iso_to_dt(row["period_end_utc"]),
            starting_balance_usd=row["starting_balance_usd"],
            gross_earnings_usd=row["gross_earnings_usd"],
            base_fare_usd=row["base_fare_usd"],
            tip_usd=row["tip_usd"],
            promo_other_earnings_usd=row["promo_other_earnings_usd"],
            refunds_expenses_usd=row["refunds_expenses_usd"],
            oip_insurance_usd=row["oip_insurance_usd"],
            ending_balance_usd=row["ending_balance_usd"],
            source_filename=row["source_filename"],
            file_sha256=row["file_sha256"],
            transactions=transactions,
        )

    def list_weekly_statements(
        self, limit: int | None = None
    ) -> list[ParsedWeeklyStatement]:
        query = "SELECT * FROM weekly_statements ORDER BY week_start_utc DESC"
        params: list[int] = []
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
            return [self._hydrate_statement(row) for row in rows]

    def get_weekly_statement(
        self, week_start_utc: datetime
    ) -> ParsedWeeklyStatement | None:
        week_iso = _dt_to_iso(week_start_utc)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM weekly_statements WHERE week_start_utc = ? LIMIT 1",
                (week_iso,),
            ).fetchone()
            return self._hydrate_statement(row) if row is not None else None

    def upsert_manual_shift_mileage(self, entry: ManualShiftMileage) -> str:
        """Insert or update manual shift mileage keyed by (shift_date_local, shift_index)."""
        now_iso = _dt_to_iso(datetime.now(timezone.utc))
        with self._lock:
            existing = self._conn.execute(
                """
                SELECT id FROM manual_shift_mileage
                WHERE shift_date_local = ? AND shift_index = ?
                LIMIT 1
                """,
                (entry.shift_date_local, entry.shift_index),
            ).fetchone()
            self._conn.execute(
                """
                INSERT INTO manual_shift_mileage (
                    shift_date_local, shift_index, miles, source, notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(shift_date_local, shift_index) DO UPDATE SET
                    miles = excluded.miles,
                    source = excluded.source,
                    notes = excluded.notes,
                    updated_at = excluded.updated_at
                """,
                (
                    entry.shift_date_local,
                    entry.shift_index,
                    round(entry.miles, 2),
                    entry.source,
                    entry.notes,
                    now_iso,
                ),
            )
            self._conn.commit()
            return "updated" if existing is not None else "inserted"

    def get_manual_shift_mileage_between(
        self, start_date_local: str, end_date_local: str
    ) -> list[ManualShiftMileage]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT shift_date_local, shift_index, miles, source, notes
                FROM manual_shift_mileage
                WHERE shift_date_local >= ? AND shift_date_local <= ?
                ORDER BY shift_date_local ASC, shift_index ASC
                """,
                (start_date_local, end_date_local),
            ).fetchall()
        return [
            ManualShiftMileage(
                shift_date_local=row["shift_date_local"],
                shift_index=row["shift_index"],
                miles=row["miles"],
                source=row["source"],
                notes=row["notes"],
            )
            for row in rows
        ]

    def upsert_companion_samples_batch(
        self, samples: Sequence[CompanionSample]
    ) -> tuple[int, int]:
        """Idempotently insert/update companion sensor samples; returns (inserted, skipped)."""
        if not samples:
            return (0, 0)
        inserted = 0
        skipped = 0
        with self._lock:
            for s in samples:
                ts_iso = _dt_to_iso(s.timestamp)
                existing = self._conn.execute(
                    "SELECT id FROM companion_samples WHERE timestamp = ? LIMIT 1",
                    (ts_iso,),
                ).fetchone()
                if existing is not None:
                    skipped += 1
                    continue
                self._conn.execute(
                    """
                    INSERT INTO companion_samples (
                        timestamp, baro_hpa, baro_rel_alt_m, activity_type,
                        activity_confidence, accel_harsh_brake_count,
                        accel_harsh_accel_count, accel_rms, trip_category,
                        shift_mode_active, lat, lon, speed_mph
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ts_iso,
                        s.baro_hpa,
                        s.baro_rel_alt_m,
                        s.activity_type,
                        s.activity_confidence,
                        s.accel_harsh_brake_count,
                        s.accel_harsh_accel_count,
                        s.accel_rms,
                        s.trip_category.value,
                        1 if s.shift_mode_active else 0,
                        s.lat,
                        s.lon,
                        s.speed_mph,
                    ),
                )
                inserted += 1
            self._conn.commit()
        return (inserted, skipped)

    def get_companion_samples_between(
        self, start: datetime, end: datetime
    ) -> list[CompanionSample]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM companion_samples
                WHERE timestamp >= ? AND timestamp <= ?
                ORDER BY timestamp ASC, id ASC
                """,
                (_dt_to_iso(start), _dt_to_iso(end)),
            ).fetchall()
        return [
            CompanionSample(
                timestamp=_iso_to_dt(row["timestamp"]),
                baro_hpa=row["baro_hpa"],
                baro_rel_alt_m=row["baro_rel_alt_m"],
                activity_type=row["activity_type"],
                activity_confidence=row["activity_confidence"],
                accel_harsh_brake_count=row["accel_harsh_brake_count"],
                accel_harsh_accel_count=row["accel_harsh_accel_count"],
                accel_rms=row["accel_rms"],
                trip_category=TripCategory(row["trip_category"]),
                shift_mode_active=bool(row["shift_mode_active"]),
                lat=row["lat"],
                lon=row["lon"],
                speed_mph=row["speed_mph"],
            )
            for row in rows
        ]

    def upsert_notification_events_batch(
        self, events: Sequence[NotificationEvent]
    ) -> tuple[int, int]:
        """Idempotently store captured notification events; returns (inserted, skipped)."""
        if not events:
            return (0, 0)
        inserted = 0
        skipped = 0
        with self._lock:
            for ev in events:
                ts_iso = _dt_to_iso(ev.timestamp)
                existing = self._conn.execute(
                    """
                    SELECT id FROM notification_events
                    WHERE timestamp = ? AND package_name = ? AND event_kind = ?
                    LIMIT 1
                    """,
                    (ts_iso, ev.package_name, ev.event_kind),
                ).fetchone()
                if existing is not None:
                    skipped += 1
                    continue
                self._conn.execute(
                    """
                    INSERT INTO notification_events (
                        timestamp, package_name, event_kind, title, summary
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (ts_iso, ev.package_name, ev.event_kind, ev.title, ev.summary),
                )
                inserted += 1
            self._conn.commit()
        return (inserted, skipped)

    def get_notification_events_between(
        self, start: datetime, end: datetime
    ) -> list[NotificationEvent]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM notification_events
                WHERE timestamp >= ? AND timestamp <= ?
                ORDER BY timestamp ASC, id ASC
                """,
                (_dt_to_iso(start), _dt_to_iso(end)),
            ).fetchall()
        return [
            NotificationEvent(
                timestamp=_iso_to_dt(row["timestamp"]),
                package_name=row["package_name"],
                event_kind=row["event_kind"],
                title=row["title"],
                summary=row["summary"],
            )
            for row in rows
        ]

    def upsert_offer_captures_batch(
        self, captures: Sequence[OfferCapture]
    ) -> tuple[int, int]:
        """Idempotently store passive offer captures; returns (inserted, skipped)."""
        if not captures:
            return (0, 0)
        inserted = 0
        skipped = 0
        with self._lock:
            for cap in captures:
                ts_iso = _dt_to_iso(cap.timestamp)
                existing = self._conn.execute(
                    """
                    SELECT id FROM offer_captures
                    WHERE timestamp = ? AND source = ? AND package_name = ? AND display_id = ?
                    LIMIT 1
                    """,
                    (ts_iso, cap.source, cap.package_name, cap.display_id),
                ).fetchone()
                if existing is not None:
                    skipped += 1
                    continue
                self._conn.execute(
                    """
                    INSERT INTO offer_captures (
                        timestamp, source, package_name, display_id,
                        raw_text_nodes_json, raw_node_ids_json, extras_json,
                        parsed_payout_usd, parsed_offer_miles, parsed_est_minutes,
                        parsed_dropoff_hint, device_lat, device_lon
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ts_iso,
                        cap.source,
                        cap.package_name,
                        cap.display_id,
                        json.dumps(cap.raw_text_nodes),
                        json.dumps(cap.raw_node_ids),
                        cap.extras_json,
                        cap.parsed_payout_usd,
                        cap.parsed_offer_miles,
                        cap.parsed_est_minutes,
                        cap.parsed_dropoff_hint,
                        cap.device_lat,
                        cap.device_lon,
                    ),
                )
                inserted += 1
            self._conn.commit()
        return (inserted, skipped)

    def list_offer_captures(self, limit: int = 100) -> list[OfferCapture]:
        """Return captured offer snapshots newest-first."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM offer_captures
                ORDER BY timestamp DESC, id DESC
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()
        return [
            OfferCapture(
                timestamp=_iso_to_dt(row["timestamp"]),
                source=row["source"],
                package_name=row["package_name"],
                display_id=int(row["display_id"]),
                raw_text_nodes=json.loads(row["raw_text_nodes_json"] or "[]"),
                raw_node_ids=json.loads(row["raw_node_ids_json"] or "[]"),
                extras_json=row["extras_json"],
                parsed_payout_usd=row["parsed_payout_usd"],
                parsed_offer_miles=row["parsed_offer_miles"],
                parsed_est_minutes=row["parsed_est_minutes"],
                parsed_dropoff_hint=row["parsed_dropoff_hint"],
                device_lat=row["device_lat"],
                device_lon=row["device_lon"],
            )
            for row in rows
        ]

    def _upsert_timeline_visit_locked(self, visit: TimelineVisit) -> str:
        start_iso = _dt_to_iso(visit.start_utc)
        end_iso = _dt_to_iso(visit.end_utc)
        existing = self._conn.execute(
            """
            SELECT * FROM timeline_visits
            WHERE start_utc = ? AND end_utc = ?
            LIMIT 1
            """,
            (start_iso, end_iso),
        ).fetchone()
        if existing is None:
            self._conn.execute(
                """
                INSERT INTO timeline_visits (
                    start_utc, end_utc, place_id, semantic_type, place_name, lat, lon
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    start_iso,
                    end_iso,
                    visit.place_id,
                    visit.semantic_type,
                    visit.place_name,
                    visit.lat,
                    visit.lon,
                ),
            )
            return "inserted"

        if (
            existing["place_id"] == visit.place_id
            and existing["semantic_type"] == visit.semantic_type
            and existing["place_name"] == visit.place_name
            and existing["lat"] == visit.lat
            and existing["lon"] == visit.lon
        ):
            return "skipped_unchanged"

        self._conn.execute(
            """
            UPDATE timeline_visits SET
                place_id = ?,
                semantic_type = ?,
                place_name = ?,
                lat = ?,
                lon = ?
            WHERE id = ?
            """,
            (
                visit.place_id,
                visit.semantic_type,
                visit.place_name,
                visit.lat,
                visit.lon,
                existing["id"],
            ),
        )
        return "updated"

    def upsert_timeline_visit(self, visit: TimelineVisit) -> str:
        """Insert or update a TimelineVisit keyed by (start_utc, end_utc)."""
        with self._lock:
            status = self._upsert_timeline_visit_locked(visit)
            if status != "skipped_unchanged":
                self._conn.commit()
            return status

    def upsert_timeline_visits_batch(
        self, visits: Sequence[TimelineVisit]
    ) -> tuple[int, int, int]:
        """Batch-upsert TimelineVisits in a single SQLite transaction; returns (inserted, updated, skipped)."""
        if not visits:
            return (0, 0, 0)
        inserted = 0
        updated = 0
        skipped = 0
        with self._lock:
            for visit in visits:
                status = self._upsert_timeline_visit_locked(visit)
                if status == "inserted":
                    inserted += 1
                elif status == "updated":
                    updated += 1
                else:
                    skipped += 1
            if inserted or updated:
                self._conn.commit()
        return (inserted, updated, skipped)

    def get_timeline_visits_between(
        self, start: datetime, end: datetime
    ) -> list[TimelineVisit]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM timeline_visits
                WHERE end_utc >= ? AND start_utc <= ?
                ORDER BY start_utc ASC, id ASC
                """,
                (_dt_to_iso(start), _dt_to_iso(end)),
            ).fetchall()
        return [
            TimelineVisit(
                start_utc=_iso_to_dt(row["start_utc"]),
                end_utc=_iso_to_dt(row["end_utc"]),
                place_id=row["place_id"],
                semantic_type=row["semantic_type"],
                place_name=row["place_name"],
                lat=row["lat"],
                lon=row["lon"],
            )
            for row in rows
        ]

    @staticmethod
    def _elevation_cell(lat: float, lon: float) -> tuple[int, int]:
        # ~10 m spatial grid (~0.0001 deg latitude)
        return (round(lat * 10000), round(lon * 10000))

    def get_cached_elevation(self, lat: float, lon: float) -> float | None:
        lat_cell, lon_cell = self._elevation_cell(lat, lon)
        with self._lock:
            row = self._conn.execute(
                "SELECT elevation_m FROM elevation_cache WHERE lat_cell = ? AND lon_cell = ?",
                (lat_cell, lon_cell),
            ).fetchone()
        return float(row["elevation_m"]) if row is not None else None

    def upsert_cached_elevation(
        self, lat: float, lon: float, elevation_m: float, source: str = "usgs_3dep"
    ) -> None:
        lat_cell, lon_cell = self._elevation_cell(lat, lon)
        now_iso = _dt_to_iso(datetime.now(timezone.utc))
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO elevation_cache (lat_cell, lon_cell, elevation_m, source, fetched_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(lat_cell, lon_cell) DO UPDATE SET
                    elevation_m = excluded.elevation_m,
                    source = excluded.source,
                    fetched_at = excluded.fetched_at
                """,
                (lat_cell, lon_cell, elevation_m, source, now_iso),
            )
            self._conn.commit()

    def get_cached_weather(
        self, hour_utc: datetime, station_or_grid: str
    ) -> WeatherObservation | None:
        hour_iso = _dt_to_iso(hour_utc.replace(minute=0, second=0, microsecond=0))
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM weather_cache
                WHERE hour_utc = ? AND station_or_grid = ?
                LIMIT 1
                """,
                (hour_iso, station_or_grid),
            ).fetchone()
        if row is None:
            return None
        return WeatherObservation(
            hour_utc=_iso_to_dt(row["hour_utc"]),
            station_or_grid=row["station_or_grid"],
            temp_c=row["temp_c"],
            precip_mm=row["precip_mm"],
            wind_kph=row["wind_kph"],
            wind_dir_deg=row["wind_dir_deg"],
            source=row["source"],
        )

    def upsert_cached_weather(self, obs: WeatherObservation) -> None:
        hour_iso = _dt_to_iso(obs.hour_utc.replace(minute=0, second=0, microsecond=0))
        now_iso = _dt_to_iso(datetime.now(timezone.utc))
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO weather_cache (
                    hour_utc, station_or_grid, temp_c, precip_mm,
                    wind_kph, wind_dir_deg, source, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(hour_utc, station_or_grid) DO UPDATE SET
                    temp_c = excluded.temp_c,
                    precip_mm = excluded.precip_mm,
                    wind_kph = excluded.wind_kph,
                    wind_dir_deg = excluded.wind_dir_deg,
                    source = excluded.source,
                    fetched_at = excluded.fetched_at
                """,
                (
                    hour_iso,
                    obs.station_or_grid,
                    obs.temp_c,
                    obs.precip_mm,
                    obs.wind_kph,
                    obs.wind_dir_deg,
                    obs.source,
                    now_iso,
                ),
            )
            self._conn.commit()

    def get_health_alert_history(self) -> dict[str, datetime]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT anomaly_key, last_alert_at FROM health_alerts_sent"
            ).fetchall()
        return {
            row["anomaly_key"]: _iso_to_dt(row["last_alert_at"])
            for row in rows
        }

    def record_health_alert(
        self,
        anomaly_key: str,
        timestamp: datetime,
        details: dict[str, Any] | None = None,
    ) -> None:
        ts_iso = _dt_to_iso(timestamp)
        details_json = json.dumps(details or {})
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO health_alerts_sent (anomaly_key, last_alert_at, details_json)
                VALUES (?, ?, ?)
                ON CONFLICT(anomaly_key) DO UPDATE SET
                    last_alert_at = excluded.last_alert_at,
                    details_json = excluded.details_json
                """,
                (anomaly_key, ts_iso, details_json),
            )
            self._conn.commit()

    def upsert_place_alias(self, place_id: str, alias_name: str) -> None:
        now_iso = _dt_to_iso(datetime.now(timezone.utc))
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO place_aliases (place_id, alias_name, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(place_id) DO UPDATE SET
                    alias_name = excluded.alias_name,
                    updated_at = excluded.updated_at
                """,
                (place_id.strip(), alias_name.strip(), now_iso),
            )
            self._conn.commit()

    def get_place_aliases(self) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT place_id, alias_name FROM place_aliases"
            ).fetchall()
        return {row["place_id"]: row["alias_name"] for row in rows}

    @staticmethod
    def _geocode_cell(lat: float, lon: float) -> tuple[int, int]:
        # ~200 m spatial grid (~0.002 deg latitude)
        return (round(lat * 500), round(lon * 500))

    def get_cached_geocode(self, lat: float, lon: float) -> GeocodeResult | None:
        lat_cell, lon_cell = self._geocode_cell(lat, lon)
        with self._lock:
            row = self._conn.execute(
                """
                SELECT raw_area, neighborhood, city, county, postcode, source
                FROM geocode_cache
                WHERE lat_cell = ? AND lon_cell = ?
                LIMIT 1
                """,
                (lat_cell, lon_cell),
            ).fetchone()
        if row is None:
            return None
        return GeocodeResult(
            raw_area=row["raw_area"],
            neighborhood=row["neighborhood"],
            city=row["city"],
            county=row["county"],
            postcode=row["postcode"],
            source=row["source"],
        )

    def upsert_cached_geocode(self, lat: float, lon: float, result: GeocodeResult) -> None:
        lat_cell, lon_cell = self._geocode_cell(lat, lon)
        now_iso = _dt_to_iso(datetime.now(timezone.utc))
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO geocode_cache (
                    lat_cell, lon_cell, raw_area, neighborhood, city, county, postcode, source, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(lat_cell, lon_cell) DO UPDATE SET
                    raw_area = excluded.raw_area,
                    neighborhood = excluded.neighborhood,
                    city = excluded.city,
                    county = excluded.county,
                    postcode = excluded.postcode,
                    source = excluded.source,
                    fetched_at = excluded.fetched_at
                """,
                (
                    lat_cell,
                    lon_cell,
                    result.raw_area,
                    result.neighborhood,
                    result.city,
                    result.county,
                    result.postcode,
                    result.source,
                    now_iso,
                ),
            )
            self._conn.commit()

    @staticmethod
    def _place_cell(lat: float, lon: float) -> tuple[int, int]:
        # ~22 m spatial grid (~0.0002 deg latitude) for POI / street-level trip destinations
        return (round(lat * 5000), round(lon * 5000))

    def get_cached_trip_place(self, lat: float, lon: float) -> str | None:
        lat_cell, lon_cell = self._place_cell(lat, lon)
        with self._lock:
            row = self._conn.execute(
                """
                SELECT place_name
                FROM trip_place_cache
                WHERE lat_cell = ? AND lon_cell = ?
                LIMIT 1
                """,
                (lat_cell, lon_cell),
            ).fetchone()
        return str(row["place_name"]) if row is not None and row["place_name"] else None

    def upsert_cached_trip_place(
        self,
        lat: float,
        lon: float,
        place_name: str,
        category: str | None = None,
        source: str = "nominatim_poi",
    ) -> None:
        lat_cell, lon_cell = self._place_cell(lat, lon)
        now_iso = _dt_to_iso(datetime.now(timezone.utc))
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO trip_place_cache (
                    lat_cell, lon_cell, place_name, category, source, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(lat_cell, lon_cell) DO UPDATE SET
                    place_name = excluded.place_name,
                    category = excluded.category,
                    source = excluded.source,
                    fetched_at = excluded.fetched_at
                """,
                (lat_cell, lon_cell, place_name, category, source, now_iso),
            )
            self._conn.commit()

    @staticmethod
    def _row_to_order_tag(row: sqlite3.Row) -> OrderTagRecord:
        return OrderTagRecord(
            order_event_at=_iso_to_dt(row["order_event_at"]),
            delivery_processed_at=(
                _iso_to_dt(row["delivery_processed_at"])
                if row["delivery_processed_at"] is not None
                else None
            ),
            base_fare_usd=float(row["base_fare_usd"]),
            tip_usd=float(row["tip_usd"]),
            is_stacked=bool(row["is_stacked"]),
            pickup_lat=row["pickup_lat"],
            pickup_lon=row["pickup_lon"],
            pickup_raw_area=row["pickup_raw_area"],
            pickup_source=row["pickup_source"],
            dropoff_lat=row["dropoff_lat"],
            dropoff_lon=row["dropoff_lon"],
            dropoff_raw_area=row["dropoff_raw_area"],
            dropoff_source=row["dropoff_source"],
            manual_pickup_area=row["manual_pickup_area"],
            manual_dropoff_area=row["manual_dropoff_area"],
            manual_notes=row["manual_notes"],
            tagged_at=_iso_to_dt(row["tagged_at"]),
        )

    def upsert_order_tag_auto(self, record: OrderTagRecord) -> None:
        """Upsert auto-resolved order tag fields while preserving any manual override columns."""
        order_iso = _dt_to_iso(record.order_event_at)
        deliv_iso = (
            _dt_to_iso(record.delivery_processed_at)
            if record.delivery_processed_at is not None
            else None
        )
        tagged_iso = _dt_to_iso(record.tagged_at or datetime.now(timezone.utc))
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO order_tags (
                    order_event_at, delivery_processed_at, base_fare_usd, tip_usd, is_stacked,
                    pickup_lat, pickup_lon, pickup_raw_area, pickup_source,
                    dropoff_lat, dropoff_lon, dropoff_raw_area, dropoff_source,
                    manual_pickup_area, manual_dropoff_area, manual_notes, tagged_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(order_event_at) DO UPDATE SET
                    delivery_processed_at = excluded.delivery_processed_at,
                    base_fare_usd = excluded.base_fare_usd,
                    tip_usd = excluded.tip_usd,
                    is_stacked = excluded.is_stacked,
                    pickup_lat = excluded.pickup_lat,
                    pickup_lon = excluded.pickup_lon,
                    pickup_raw_area = excluded.pickup_raw_area,
                    pickup_source = excluded.pickup_source,
                    dropoff_lat = excluded.dropoff_lat,
                    dropoff_lon = excluded.dropoff_lon,
                    dropoff_raw_area = excluded.dropoff_raw_area,
                    dropoff_source = excluded.dropoff_source,
                    tagged_at = excluded.tagged_at
                """,
                (
                    order_iso,
                    deliv_iso,
                    record.base_fare_usd,
                    record.tip_usd,
                    1 if record.is_stacked else 0,
                    record.pickup_lat,
                    record.pickup_lon,
                    record.pickup_raw_area,
                    record.pickup_source,
                    record.dropoff_lat,
                    record.dropoff_lon,
                    record.dropoff_raw_area,
                    record.dropoff_source,
                    record.manual_pickup_area,
                    record.manual_dropoff_area,
                    record.manual_notes,
                    tagged_iso,
                ),
            )
            self._conn.commit()

    def set_order_manual_tag(
        self,
        order_event_at: datetime,
        *,
        pickup_area: str | None = None,
        dropoff_area: str | None = None,
        notes: str | None = None,
    ) -> OrderTagRecord:
        """Set manual override fields on an order without overwriting auto-resolved fields."""
        order_iso = _dt_to_iso(order_event_at)
        now_iso = _dt_to_iso(datetime.now(timezone.utc))
        p_clean = pickup_area.strip() if pickup_area is not None else None
        d_clean = dropoff_area.strip() if dropoff_area is not None else None
        n_clean = notes.strip() if notes is not None else None

        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM order_tags WHERE order_event_at = ? LIMIT 1",
                (order_iso,),
            ).fetchone()
            if existing is None:
                self._conn.execute(
                    """
                    INSERT INTO order_tags (
                        order_event_at, pickup_source, dropoff_source,
                        manual_pickup_area, manual_dropoff_area, manual_notes, tagged_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        order_iso,
                        "manual" if p_clean is not None else "unassigned",
                        "manual" if d_clean is not None else "unassigned",
                        p_clean,
                        d_clean,
                        n_clean,
                        now_iso,
                    ),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE order_tags SET
                        manual_pickup_area = COALESCE(?, manual_pickup_area),
                        manual_dropoff_area = COALESCE(?, manual_dropoff_area),
                        manual_notes = COALESCE(?, manual_notes),
                        tagged_at = ?
                    WHERE order_event_at = ?
                    """,
                    (p_clean, d_clean, n_clean, now_iso, order_iso),
                )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM order_tags WHERE order_event_at = ? LIMIT 1",
                (order_iso,),
            ).fetchone()
        assert row is not None
        return self._row_to_order_tag(row)

    def get_order_tag(self, order_event_at: datetime) -> OrderTagRecord | None:
        order_iso = _dt_to_iso(order_event_at)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM order_tags WHERE order_event_at = ? LIMIT 1",
                (order_iso,),
            ).fetchone()
        return self._row_to_order_tag(row) if row is not None else None

    def list_order_tags(self) -> list[OrderTagRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM order_tags ORDER BY order_event_at ASC"
            ).fetchall()
        return [self._row_to_order_tag(row) for row in rows]

    def upsert_area_alias(self, raw_area: str, canonical_area: str) -> None:
        now_iso = _dt_to_iso(datetime.now(timezone.utc))
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO area_aliases (raw_area, canonical_area, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(raw_area) DO UPDATE SET
                    canonical_area = excluded.canonical_area,
                    updated_at = excluded.updated_at
                """,
                (raw_area.strip(), canonical_area.strip(), now_iso),
            )
            self._conn.commit()

    def get_area_aliases(self) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT raw_area, canonical_area FROM area_aliases"
            ).fetchall()
        return {row["raw_area"]: row["canonical_area"] for row in rows}

    def list_all_earnings_transactions(self) -> list[EarningsTransaction]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT processed_at, event_at, event_type, raw_label,
                       earnings_usd, refund_expense_usd, balance_usd, line_index
                FROM earnings_transactions
                ORDER BY event_at ASC, line_index ASC, id ASC
                """
            ).fetchall()
        return [
            EarningsTransaction(
                processed_at=_iso_to_dt(tx["processed_at"]),
                event_at=_iso_to_dt(tx["event_at"]),
                event_type=tx["event_type"],
                raw_label=tx["raw_label"],
                earnings_usd=tx["earnings_usd"],
                refund_expense_usd=tx["refund_expense_usd"],
                balance_usd=tx["balance_usd"],
                line_index=tx["line_index"],
            )
            for tx in rows
        ]

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from mazda_fuel_advisor.carscanner_csv import import_carscanner_csv
from mazda_fuel_advisor.config import AppConfig
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.trip_analytics import segment_trips_and_cycles


def test_import_carscanner_csv_buckets_rollover_and_idempotency(tmp_path: Path) -> None:
    store = FuelAdvisorStore(tmp_path / "test.db")
    try:
        cfg = AppConfig()
        csv_path = tmp_path / "2026-12-12 23-59-50.csv"
        # 23:59:50 local EST = 86390 s since midnight; crosses midnight into 86407 s.
        csv_path.write_text(
            '"SECONDS";"PID";"VALUE";"UNITS";\n'
            '"86395.1";"Vehicle speed";"30";"mph";\n'
            '"86395.2";"Calculated instant fuel rate";"1.0";"gal./h";\n'
            '"86396.0";"Engine fuel rate";"1.2";"gal./h";\n'
            '"86396.5";"Vehicle speed";"34";"mph";\n'
            '"86397.0";"OBD Module Voltage";"14.2";"V";\n'
            '"86407.0";"Vehicle speed";"0";"mph";\n'
            '"86407.1";"Engine fuel rate";"0.5";"gal./h";\n',
            encoding="utf-8",
        )

        res1 = import_carscanner_csv(csv_path, store=store, config=cfg, bucket_seconds=5)
        assert res1.files_scanned == 1
        assert res1.rows_parsed == 7
        assert res1.inserted == 2
        assert res1.skipped_invalid == 0

        rows = store.get_telemetry_between(
            datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 14, 0, 0, tzinfo=timezone.utc),
        )
        assert len(rows) == 2

        r0, r1 = rows
        assert r0.source == "carscanner_csv"
        assert r0.raw_pid == "carscanner_no_fuel_pct"
        assert r0.fuel_pct == 50.0
        assert r0.lat == 0.0 and r0.lon == 0.0
        assert r0.speed_mph == 32.0
        # Engine fuel rate (prio 2) overrides Calculated instant fuel rate (prio 1): 1.2 gal/h * 3.785411784
        assert abs((r0.fuel_rate_lph or 0.0) - (1.2 * 3.785411784)) < 1e-4
        assert abs((r0.control_module_v or 0.0) - 14.2) < 1e-6

        # Second bucket crossed midnight (00:00:07.5 EST = 05:00:07.5 UTC on Dec 13)
        assert (r1.timestamp - r0.timestamp).total_seconds() == 10.0
        assert r1.speed_mph == 0.0
        assert abs((r1.fuel_rate_lph or 0.0) - (0.5 * 3.785411784)) < 1e-4

        # Re-importing is idempotent
        res2 = import_carscanner_csv(csv_path, store=store, config=cfg, bucket_seconds=5)
        assert res2.inserted == 0
        assert res2.skipped_duplicate == 2
    finally:
        store.close()


def test_import_carscanner_csv_full_pids_and_unit_conversions(tmp_path: Path) -> None:
    store = FuelAdvisorStore(tmp_path / "full.db")
    try:
        cfg = AppConfig()
        csv_path = tmp_path / "2026-12-12 18-00-00.csv"
        csv_path.write_text(
            "SECONDS,PID,VALUE,UNITS\n"
            "0.5,Latitude,39.3032,deg\n"
            "0.5,Longitude,-89.4605,deg\n"
            "1.0,Fuel level,64.5,%\n"
            "1.2,Mass air flow,6.25,g/s\n"
            "1.3,Coolant temperature,194,°F\n"
            "1.4,Odometer,12000,miles\n"
            "1.5,Vehicle speed,80.4672,km/h\n",
            encoding="utf-8",
        )
        res = import_carscanner_csv(csv_path, store=store, config=cfg, bucket_seconds=5)
        assert res.inserted == 1

        rows = store.get_telemetry_between(
            datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 13, 0, 0, tzinfo=timezone.utc),
        )
        assert len(rows) == 1
        r = rows[0]
        assert r.raw_pid == "0x2F"
        assert abs(r.fuel_pct - 64.5) < 1e-3
        assert abs(r.lat - 39.3032) < 1e-4
        assert abs(r.lon - (-89.4605)) < 1e-4
        assert abs((r.maf_gps or 0.0) - 6.25) < 1e-3
        assert abs((r.coolant_temp_c or 0.0) - 90.0) < 0.05
        assert abs((r.odometer_km or 0.0) - (12000.0 * 1.60934)) < 0.1
        assert abs(r.speed_mph - 50.0) < 0.1
    finally:
        store.close()


def test_segment_trips_gps_less_carscanner_uses_speed_distance_and_idle_fuel(tmp_path: Path) -> None:
    store = FuelAdvisorStore(tmp_path / "trip.db")
    try:
        cfg = AppConfig()
        csv_path = tmp_path / "2026-12-12 18-00-00.csv"
        # 60s at 30 mph burning 3.785411784 L/h (1 gal/h), then 30s at 0 mph burning 0.5 gal/h
        lines = ['"SECONDS";"PID";"VALUE";"UNITS";']
        for sec in range(0, 65, 5):
            lines.append(f'"{sec}";"Vehicle speed";"30";"mph";')
            lines.append(f'"{sec}";"Engine fuel rate";"1.0";"gal./h";')
        for sec in range(65, 95, 5):
            lines.append(f'"{sec}";"Vehicle speed";"0";"mph";')
            lines.append(f'"{sec}";"Engine fuel rate";"0.5";"gal./h";')
        csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        import_carscanner_csv(csv_path, store=store, config=cfg, bucket_seconds=5)
        rows = store.get_telemetry_between(
            datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 13, 0, 0, tzinfo=timezone.utc),
        )
        trips = segment_trips_and_cycles(rows, config=cfg)
        assert len(trips) == 1
        trip = trips[0]
        # Moving distance > 0.45 mi (speed-integrated because lat/lon = 0.0)
        assert trip.distance_miles > 0.45
        assert trip.fuel_gallons > 0.015
        assert trip.idle_seconds >= 25.0
        assert trip.idle_gallons > 0.0
        assert trip.mpg is not None and trip.mpg > 20.0
    finally:
        store.close()

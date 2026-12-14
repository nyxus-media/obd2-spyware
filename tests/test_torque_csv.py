"""Tests for Torque Pro CSV backfill importer."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.models import TelemetryReading
from mazda_fuel_advisor.torque_csv import import_torque_csv


def test_import_torque_csv_parses_units_dedups_live_rows_and_skips_invalid(
    tmp_path: Path,
) -> None:
    """Slice 1.3: Parses Torque CSVs, converts °F/miles/kmh, enriches live rows, and deduplicates."""
    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "csv.db")
    try:
        # Existing live /torque packet at 2026-12-07 23:05:12 UTC (18:05:12 EST) missing extended PIDs
        live_ts = datetime(2026, 12, 7, 23, 5, 12, tzinfo=timezone.utc)
        store.record_telemetry(
            TelemetryReading(
                timestamp=live_ts,
                fuel_pct=55.0,
                lat=39.2950,
                lon=-89.4950,
                bearing=180.0,
                speed_mph=30.0,
                source="torque_web_upload",
            )
        )

        csv_dir = tmp_path / "torqueLogs"
        csv_dir.mkdir()
        csv_file = csv_dir / "trackLog-2026-Dec-07_18-05-10.csv"
        csv_file.write_text(
            "\n".join(
                [
                    "GPS Time,Device Time,Longitude,Latitude,GPS Bearing,GPS Altitude(m),GPS Accuracy(m),"
                    "Speed (OBD)(km/h),Fuel Level (From Engine ECU)(%),Mass Air Flow Rate(g/s),"
                    "Commanded Equivalence Ratio(lambda),Fuel Trim Bank 1 Short Term(%),"
                    "Fuel Trim Bank 1 Long Term(%),Engine RPM(rpm),Engine Load(%),"
                    "Engine Coolant Temperature(°F),Intake Air Temperature(°C),"
                    "Ambient air temp(°C),Throttle Position(Manifold)(%),"
                    "Run time since engine start(s),Distance travelled since codes cleared(miles),"
                    "Voltage (Control Module)(V)",
                    # Row 1: matches live_ts within 0.5s -> should enrich live row ('updated')
                    "Mon Dec 07 18:05:12 EST 2026,07-Dec-2026 18:05:12.200,-89.4950,39.2950,180.0,51.0,4.0,"
                    "48.2803,55.0,3.85,1.0,-0.78,1.56,1950,31.0,194.0,22.0,10.0,17.5,240,100.0,14.2",
                    # Row 2: 2 seconds later in dead zone -> inserted
                    "Mon Dec 07 18:05:14 EST 2026,07-Dec-2026 18:05:14.000,-89.4952,39.2953,182.0,52.0,3.8,"
                    "50.0,54.9,4.10,1.0,-,1.56,2050,33.0,194.0,22.0,10.0,18.0,242,100.0,14.2",
                    # Row 3: missing GPS / fuel -> skipped_invalid
                    "Mon Dec 07 18:05:16 EST 2026,07-Dec-2026 18:05:16.000,-,-,182.0,52.0,3.8,"
                    "50.0,-,4.10,1.0,0.0,1.56,2050,33.0,194.0,22.0,10.0,18.0,244,100.0,14.2",
                ]
            ),
            encoding="utf-8",
        )

        res1 = import_torque_csv(csv_dir, store=store, config=cfg)
        assert res1.files_scanned == 1
        assert res1.rows_parsed == 3
        assert res1.updated == 1
        assert res1.inserted == 1
        assert res1.skipped_duplicate == 0
        assert res1.skipped_invalid == 1

        rows = store.get_telemetry_between(
            datetime(2026, 12, 7, 23, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 7, 23, 10, tzinfo=timezone.utc),
        )
        assert len(rows) == 2
        # Row 1 enriched with °F->°C (194°F == 90°C) and miles->km (100 mi == 160.934 km)
        assert rows[0].maf_gps == pytest.approx(3.85)
        assert rows[0].coolant_temp_c == pytest.approx(90.0)
        assert rows[0].dist_since_clear_km == pytest.approx(160.934, abs=0.01)
        assert rows[0].source == "torque_web_upload"
        # Row 2 inserted from CSV with '-' STFT -> None
        assert rows[1].source == "torque_csv_backfill"
        assert rows[1].stft_pct is None
        assert rows[1].maf_gps == pytest.approx(4.10)

        # Re-importing same folder is idempotent
        res2 = import_torque_csv(csv_dir, store=store, config=cfg)
        assert res2.inserted == 0
        assert res2.updated == 0
        assert res2.skipped_duplicate == 2
        assert res2.skipped_invalid == 1
    finally:
        store.close()

"""Torque Pro local CSV backfill importer with unit normalization and deduplication."""

from __future__ import annotations

import csv
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping
from zoneinfo import ZoneInfo

from mazda_fuel_advisor.config import AppConfig
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.models import TelemetryReading, TorqueCsvImportResult, ensure_utc

_KMH_TO_MPH = 0.621371
_MPS_TO_MPH = 2.23694
_MILES_TO_KM = 1.60934

_TZ_STRIP_RE = re.compile(r"\s+(EST|EDT|CST|CDT|MST|MDT|PST|PDT|UTC|GMT)\s+")


def _parse_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned or cleaned in {"-", "N/A", "na", "null", "None"}:
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _parse_int(raw: str | None) -> int | None:
    val = _parse_float(raw)
    return int(round(val)) if val is not None else None


def _parse_torque_timestamp(raw: str | None, local_tz: ZoneInfo) -> datetime | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned or cleaned == "-":
        return None

    # ISO 8601
    try:
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=local_tz)
        return ensure_utc(dt)
    except ValueError:
        pass

    # Torque Device Time: "07-Dec-2026 18:05:12.200" or "07-Dec-2026 18:05:12"
    for fmt in ("%d-%b-%Y %H:%M:%S.%f", "%d-%b-%Y %H:%M:%S"):
        try:
            dt = datetime.strptime(cleaned, fmt).replace(tzinfo=local_tz)
            return ensure_utc(dt)
        except ValueError:
            continue

    # Torque GPS Time: "Mon Dec 07 18:05:12 EST 2026" or "... UTC 2026"
    tz_match = _TZ_STRIP_RE.search(cleaned)
    tz_abbr = tz_match.group(1) if tz_match else None
    stripped = _TZ_STRIP_RE.sub(" ", cleaned, count=1) if tz_match else cleaned
    for fmt in ("%a %b %d %H:%M:%S %Y", "%a %b %d %H:%M:%S.%f %Y"):
        try:
            dt = datetime.strptime(stripped, fmt)
            if tz_abbr in {"UTC", "GMT"}:
                dt = dt.replace(tzinfo=timezone.utc)
            else:
                dt = dt.replace(tzinfo=local_tz)
            return ensure_utc(dt)
        except ValueError:
            continue

    return None


def _find_col(headers: list[str], *needles: str) -> str | None:
    for header in headers:
        low = header.strip().lower()
        if all(n in low for n in needles):
            return header
    return None


def _convert_temp(val: float | None, header: str | None) -> float | None:
    if val is None or header is None:
        return val
    low = header.lower()
    if "°f" in low or "(f)" in low:
        return (val - 32.0) * 5.0 / 9.0
    return val


def _convert_distance_km(val: float | None, header: str | None) -> float | None:
    if val is None or header is None:
        return val
    if "mile" in header.lower():
        return val * _MILES_TO_KM
    return val


def _convert_speed_mph(val: float | None, header: str | None) -> float | None:
    if val is None or header is None:
        return val
    low = header.lower()
    if "km/h" in low or "kph" in low:
        return val * _KMH_TO_MPH
    if "m/s" in low:
        return val * _MPS_TO_MPH
    return val


def _collect_csv_paths(target: Path) -> list[Path]:
    if not target.exists():
        raise FileNotFoundError(f"Torque CSV path does not exist: {target}")
    if target.is_file():
        return [target]
    paths = [p for p in target.iterdir() if p.is_file() and p.suffix.lower() == ".csv"]
    paths.sort(key=lambda p: p.name.lower())
    return paths


def _parse_csv_row(
    row: Mapping[str, str],
    col_map: dict[str, str | None],
    local_tz: ZoneInfo,
) -> TelemetryReading | None:
    ts = _parse_torque_timestamp(
        row.get(col_map["device_time"] or "") or row.get(col_map["gps_time"] or ""),
        local_tz=local_tz,
    )
    if ts is None:
        ts = _parse_torque_timestamp(row.get(col_map["gps_time"] or ""), local_tz=local_tz)
    lat = _parse_float(row.get(col_map["lat"] or ""))
    lon = _parse_float(row.get(col_map["lon"] or ""))
    fuel_pct = _parse_float(row.get(col_map["fuel_pct"] or ""))

    if ts is None or lat is None or lon is None or fuel_pct is None:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0 and 0.0 <= fuel_pct <= 100.0):
        return None

    bearing_raw = _parse_float(row.get(col_map["bearing"] or ""))
    bearing = (bearing_raw % 360.0) if bearing_raw is not None else None

    obd_speed = _convert_speed_mph(
        _parse_float(row.get(col_map["speed_obd"] or "")), col_map["speed_obd"]
    )
    gps_speed = _convert_speed_mph(
        _parse_float(row.get(col_map["speed_gps"] or "")), col_map["speed_gps"]
    )
    speed_mph = max(0.0, obd_speed if obd_speed is not None else (gps_speed or 0.0))

    return TelemetryReading(
        timestamp=ts,
        fuel_pct=fuel_pct,
        lat=lat,
        lon=lon,
        bearing=bearing,
        speed_mph=speed_mph,
        source="torque_csv_backfill",
        maf_gps=_parse_float(row.get(col_map["maf"] or "")),
        commanded_lambda=_parse_float(row.get(col_map["lambda"] or "")),
        stft_pct=_parse_float(row.get(col_map["stft"] or "")),
        ltft_pct=_parse_float(row.get(col_map["ltft"] or "")),
        fuel_rate_lph=_parse_float(row.get(col_map["fuel_rate"] or "")),
        rpm=_parse_float(row.get(col_map["rpm"] or "")),
        engine_load_pct=_parse_float(row.get(col_map["load"] or "")),
        coolant_temp_c=_convert_temp(
            _parse_float(row.get(col_map["coolant"] or "")), col_map["coolant"]
        ),
        intake_air_temp_c=_convert_temp(
            _parse_float(row.get(col_map["iat"] or "")), col_map["iat"]
        ),
        ambient_temp_c=_convert_temp(
            _parse_float(row.get(col_map["ambient"] or "")), col_map["ambient"]
        ),
        throttle_pct=_parse_float(row.get(col_map["throttle"] or "")),
        run_time_sec=_parse_int(row.get(col_map["run_time"] or "")),
        dist_since_clear_km=_convert_distance_km(
            _parse_float(row.get(col_map["dist_clear"] or "")), col_map["dist_clear"]
        ),
        odometer_km=_convert_distance_km(
            _parse_float(row.get(col_map["odometer"] or "")), col_map["odometer"]
        ),
        control_module_v=_parse_float(row.get(col_map["voltage"] or "")),
        gps_altitude_m=_parse_float(row.get(col_map["altitude"] or "")),
        gps_accuracy_m=_parse_float(row.get(col_map["accuracy"] or "")),
    )


def import_torque_csv(
    target: str | Path,
    store: FuelAdvisorStore,
    config: AppConfig,
) -> TorqueCsvImportResult:
    """Import Torque Pro CSV log file(s), deduplicating against live telemetry rows."""
    paths = _collect_csv_paths(Path(target))
    local_tz = ZoneInfo(config.vehicle.timezone)

    rows_parsed = 0
    inserted = 0
    updated = 0
    skipped_duplicate = 0
    skipped_invalid = 0

    for csv_path in paths:
        with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            headers = list(reader.fieldnames or [])
            col_map: dict[str, str | None] = {
                "device_time": _find_col(headers, "device time"),
                "gps_time": _find_col(headers, "gps time"),
                "lat": _find_col(headers, "latitude"),
                "lon": _find_col(headers, "longitude"),
                "bearing": _find_col(headers, "bearing"),
                "altitude": _find_col(headers, "altitude"),
                "accuracy": _find_col(headers, "accuracy"),
                "speed_obd": _find_col(headers, "speed (obd)"),
                "speed_gps": _find_col(headers, "speed (gps)"),
                "fuel_pct": _find_col(headers, "fuel level"),
                "maf": _find_col(headers, "mass air flow"),
                "lambda": _find_col(headers, "equivalence ratio"),
                "stft": _find_col(headers, "fuel trim bank 1 short term"),
                "ltft": _find_col(headers, "fuel trim bank 1 long term"),
                "fuel_rate": _find_col(headers, "engine fuel rate"),
                "rpm": _find_col(headers, "engine rpm"),
                "load": _find_col(headers, "engine load"),
                "coolant": _find_col(headers, "coolant temp"),
                "iat": _find_col(headers, "intake air temp"),
                "ambient": _find_col(headers, "ambient air temp"),
                "throttle": _find_col(headers, "throttle position"),
                "run_time": _find_col(headers, "run time since engine start"),
                "dist_clear": _find_col(headers, "distance travelled since codes cleared"),
                "odometer": _find_col(headers, "odometer"),
                "voltage": _find_col(headers, "voltage"),
            }
            batch_readings: list[TelemetryReading] = []
            for row in reader:
                rows_parsed += 1
                reading = _parse_csv_row(row, col_map, local_tz=local_tz)
                if reading is None:
                    skipped_invalid += 1
                    continue
                batch_readings.append(reading)
            if batch_readings:
                ins, upd, skip = store.upsert_telemetry_batch(
                    batch_readings, staleness_ignored=False
                )
                inserted += ins
                updated += upd
                skipped_duplicate += skip

    return TorqueCsvImportResult(
        files_scanned=len(paths),
        rows_parsed=rows_parsed,
        inserted=inserted,
        updated=updated,
        skipped_duplicate=skipped_duplicate,
        skipped_invalid=skipped_invalid,
    )

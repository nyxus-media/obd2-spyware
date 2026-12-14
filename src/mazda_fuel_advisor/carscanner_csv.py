"""Car Scanner ELM OBD2 CSV log importer with 5-second bucketing and unit normalization."""

from __future__ import annotations

import argparse
import csv
import math
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from mazda_fuel_advisor.config import AppConfig, RuntimeSettings, load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.models import TelemetryReading, TorqueCsvImportResult, ensure_utc

_KMH_TO_MPH = 0.621371
_MPS_TO_MPH = 2.23694
_MILES_TO_KM = 1.60934
_GAL_TO_L = 3.785411784
_LBMIN_TO_GPS = 7.55987
_FT_TO_M = 0.3048

_FILENAME_TS_RE = re.compile(r"(\d{4}-\d{2}-\d{2})[ _](\d{2})-(\d{2})-(\d{2})")


def _parse_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    cleaned = raw.strip().replace(",", ".")
    if not cleaned or cleaned in {"-", "N/A", "na", "null", "None"}:
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _collect_csv_paths(target: Path) -> list[Path]:
    if not target.exists():
        raise FileNotFoundError(f"Car Scanner CSV path does not exist: {target}")
    if target.is_file():
        return [target]
    paths = [p for p in target.iterdir() if p.is_file() and p.suffix.lower() == ".csv"]
    paths.sort(key=lambda p: p.name.lower())
    return paths


def _resolve_file_anchor(path: Path, local_tz: ZoneInfo) -> tuple[datetime | None, datetime]:
    match = _FILENAME_TS_RE.search(path.name)
    if match:
        day_str, hh, mm, ss = match.groups()
        dt_local = datetime.fromisoformat(f"{day_str}T{hh}:{mm}:{ss}").replace(tzinfo=local_tz)
        midnight_local = dt_local.replace(hour=0, minute=0, second=0, microsecond=0)
        return (midnight_local, dt_local)
    mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).astimezone(local_tz)
    return (None, mtime)


def _normalize_pid_value(
    pid_raw: str, val: float, unit_raw: str
) -> tuple[str, float, int] | None:
    """Map Car Scanner PID + UNITS to (TelemetryReading field, normalized value, priority)."""
    pid = pid_raw.strip().lower()
    unit = unit_raw.strip().lower()

    if pid == "vehicle speed":
        if "km/h" in unit or "kph" in unit:
            val *= _KMH_TO_MPH
        elif "m/s" in unit:
            val *= _MPS_TO_MPH
        return ("speed_mph", max(0.0, val), 2)

    if pid == "engine fuel rate":
        if "gal" in unit:
            val *= _GAL_TO_L
        return ("fuel_rate_lph", max(0.0, val), 2)

    if pid == "calculated instant fuel rate":
        if "gal" in unit:
            val *= _GAL_TO_L
        return ("fuel_rate_lph", max(0.0, val), 1)

    if "mass air flow" in pid or "maf air flow" in pid:
        if "lb" in unit:
            val *= _LBMIN_TO_GPS
        return ("maf_gps", max(0.0, val), 2)

    if "equivalence ratio" in pid or "lambda" in pid:
        return ("commanded_lambda", val, 2)

    if pid in {"fuel level", "fuel tank level"} or "fuel level" in pid:
        return ("fuel_pct", val, 2)

    if pid == "engine rpm":
        return ("rpm", max(0.0, val), 2)

    if "engine load" in pid:
        return ("engine_load_pct", val, 2)

    if "coolant temp" in pid:
        if "f" in unit:
            val = (val - 32.0) * 5.0 / 9.0
        return ("coolant_temp_c", val, 2)

    if "intake air temp" in pid:
        if "f" in unit:
            val = (val - 32.0) * 5.0 / 9.0
        return ("intake_air_temp_c", val, 2)

    if "ambient air temp" in pid:
        if "f" in unit:
            val = (val - 32.0) * 5.0 / 9.0
        return ("ambient_temp_c", val, 2)

    if "throttle position" in pid:
        return ("throttle_pct", val, 2)

    if "short term fuel trim" in pid:
        return ("stft_pct", val, 2)

    if "long term fuel trim" in pid:
        return ("ltft_pct", val, 2)

    if "run time since engine start" in pid:
        return ("run_time_sec", val, 2)

    if "distance travelled since codes cleared" in pid:
        if "mile" in unit:
            val *= _MILES_TO_KM
        return ("dist_since_clear_km", max(0.0, val), 2)

    if pid == "odometer":
        if "mile" in unit:
            val *= _MILES_TO_KM
        return ("odometer_km", max(0.0, val), 2)

    if pid in {"obd module voltage", "control module voltage", "adapter voltage"}:
        return ("control_module_v", val, 2)

    if pid == "latitude":
        return ("lat", val, 2)

    if pid == "longitude":
        return ("lon", val, 2)

    if pid == "altitude":
        if "ft" in unit or "feet" in unit:
            val *= _FT_TO_M
        return ("gps_altitude_m", val, 2)

    if pid == "bearing":
        return ("bearing", val % 360.0, 2)

    return None


def _finalize_bucket(
    bucket_idx: int,
    bucket_seconds: int,
    base_local: datetime,
    acc: dict[str, tuple[int, list[float]]],
    default_fuel_pct: float,
) -> TelemetryReading:
    ts_utc = ensure_utc(
        base_local + timedelta(seconds=(bucket_idx * bucket_seconds) + (bucket_seconds / 2.0))
    )
    averaged: dict[str, float] = {
        field: sum(vals) / len(vals) for field, (_, vals) in acc.items() if vals
    }

    lat = averaged.get("lat", 0.0)
    lon = averaged.get("lon", 0.0)
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        lat, lon = 0.0, 0.0

    raw_fuel = averaged.get("fuel_pct")
    if raw_fuel is not None and 0.0 <= raw_fuel <= 100.0:
        fuel_pct = raw_fuel
        raw_pid = "0x2F"
    else:
        fuel_pct = default_fuel_pct
        raw_pid = "carscanner_no_fuel_pct"

    run_time = averaged.get("run_time_sec")
    return TelemetryReading(
        timestamp=ts_utc,
        fuel_pct=round(fuel_pct, 3),
        lat=lat,
        lon=lon,
        bearing=averaged.get("bearing"),
        speed_mph=round(max(0.0, averaged.get("speed_mph", 0.0)), 3),
        source="carscanner_csv",
        raw_pid=raw_pid,
        maf_gps=averaged.get("maf_gps"),
        commanded_lambda=averaged.get("commanded_lambda"),
        stft_pct=averaged.get("stft_pct"),
        ltft_pct=averaged.get("ltft_pct"),
        fuel_rate_lph=averaged.get("fuel_rate_lph"),
        rpm=averaged.get("rpm"),
        engine_load_pct=averaged.get("engine_load_pct"),
        coolant_temp_c=averaged.get("coolant_temp_c"),
        intake_air_temp_c=averaged.get("intake_air_temp_c"),
        ambient_temp_c=averaged.get("ambient_temp_c"),
        throttle_pct=averaged.get("throttle_pct"),
        run_time_sec=int(round(run_time)) if run_time is not None else None,
        dist_since_clear_km=averaged.get("dist_since_clear_km"),
        odometer_km=averaged.get("odometer_km"),
        control_module_v=averaged.get("control_module_v"),
        gps_altitude_m=averaged.get("gps_altitude_m"),
    )


def import_carscanner_csv(
    target: str | Path,
    store: FuelAdvisorStore,
    config: AppConfig,
    bucket_seconds: int = 5,
    default_fuel_pct: float = 50.0,
) -> TorqueCsvImportResult:
    """Stream-import Car Scanner CSV export(s) into telemetry_log using N-second buckets."""
    paths = _collect_csv_paths(Path(target))
    local_tz = ZoneInfo(config.vehicle.timezone)
    bucket_sec = max(1, int(bucket_seconds))

    rows_parsed = 0
    skipped_invalid = 0
    readings: list[TelemetryReading] = []

    for csv_path in paths:
        midnight_local, filename_local = _resolve_file_anchor(csv_path, local_tz)
        base_local: datetime | None = None
        current_bucket: int | None = None
        acc: dict[str, tuple[int, list[float]]] = defaultdict(lambda: (0, []))

        with csv_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
            first_line = handle.readline()
            delim = ";" if first_line.count(";") >= first_line.count(",") else ","
            handle.seek(0)
            reader = csv.reader(handle, delimiter=delim)
            header = [h.strip().upper() for h in next(reader, [])]
            if not header or "SECONDS" not in header or "PID" not in header or "VALUE" not in header:
                continue

            idx_sec = header.index("SECONDS")
            idx_pid = header.index("PID")
            idx_val = header.index("VALUE")
            idx_unit = header.index("UNITS") if "UNITS" in header else None

            for row in reader:
                if len(row) <= max(idx_sec, idx_pid, idx_val):
                    skipped_invalid += 1
                    continue
                rows_parsed += 1
                sec = _parse_float(row[idx_sec])
                val = _parse_float(row[idx_val])
                if sec is None or val is None:
                    skipped_invalid += 1
                    continue

                if base_local is None:
                    if midnight_local is not None:
                        file_sec_of_day = (filename_local - midnight_local).total_seconds()
                        base_local = (
                            midnight_local
                            if abs(sec - file_sec_of_day) <= 180.0
                            else filename_local
                        )
                    else:
                        base_local = filename_local

                b_idx = int(sec // bucket_sec)
                if current_bucket is not None and b_idx != current_bucket:
                    if acc:
                        readings.append(
                            _finalize_bucket(
                                current_bucket, bucket_sec, base_local, acc, default_fuel_pct
                            )
                        )
                        acc = defaultdict(lambda: (0, []))
                current_bucket = b_idx

                unit = row[idx_unit] if idx_unit is not None and len(row) > idx_unit else ""
                mapped = _normalize_pid_value(row[idx_pid], val, unit)
                if mapped is None:
                    continue
                field, norm_val, prio = mapped
                existing_prio, vals = acc[field]
                if prio > existing_prio:
                    acc[field] = (prio, [norm_val])
                elif prio == existing_prio:
                    vals.append(norm_val)

            if current_bucket is not None and base_local is not None and acc:
                readings.append(
                    _finalize_bucket(
                        current_bucket, bucket_sec, base_local, acc, default_fuel_pct
                    )
                )

    inserted, updated, skipped_duplicate = store.upsert_telemetry_batch(
        readings, staleness_ignored=False
    )
    return TorqueCsvImportResult(
        files_scanned=len(paths),
        rows_parsed=rows_parsed,
        inserted=inserted,
        updated=updated,
        skipped_duplicate=skipped_duplicate,
        skipped_invalid=skipped_invalid,
    )


def cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Import Car Scanner ELM OBD2 CSV exports into mazda-fuel-advisor SQLite."
    )
    parser.add_argument("path", help="Path to a Car Scanner .csv file or directory of .csv files.")
    parser.add_argument("--bucket-seconds", type=int, default=5, help="Aggregation bucket size (s).")
    args = parser.parse_args(argv)

    settings = RuntimeSettings()
    config = load_app_config(settings.config_path)
    store = FuelAdvisorStore(settings.db_path)
    try:
        res = import_carscanner_csv(
            args.path, store=store, config=config, bucket_seconds=args.bucket_seconds
        )
    finally:
        store.close()

    print(
        f"Imported Car Scanner CSV(s): files={res.files_scanned}, rows={res.rows_parsed:,}, "
        f"inserted={res.inserted}, updated={res.updated}, skipped_dup={res.skipped_duplicate}, "
        f"skipped_invalid={res.skipped_invalid}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_main())

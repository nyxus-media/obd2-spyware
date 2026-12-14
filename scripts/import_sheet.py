"""Idempotent importer for backfilling SQLite refuels from the Mazda3 Google Sheet."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from typing import Any

from mazda_fuel_advisor.config import RuntimeSettings, load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.sheet_import import parse_mazda3_sheet_rows


def _fetch_rows_via_gspread(settings: RuntimeSettings) -> list[list[Any]]:
    if not settings.google_sheets_spreadsheet_id or not settings.google_sheets_credentials_path:
        raise RuntimeError(
            "GOOGLE_SHEETS_SPREADSHEET_ID and GOOGLE_SHEETS_CREDENTIALS_PATH must be set in .env"
        )
    import gspread  # type: ignore[import-untyped]

    client = gspread.service_account(filename=settings.google_sheets_credentials_path)
    sheet = client.open_by_key(settings.google_sheets_spreadsheet_id).worksheet(
        settings.google_sheets_worksheet_name
    )
    return sheet.get("A1:N500", value_render_option="UNFORMATTED_VALUE")


def main() -> None:
    parser = argparse.ArgumentParser(description="Import Mazda3 Google Sheet fill-ups into SQLite.")
    parser.add_argument(
        "--stdin",
        action="store_true",
        help="Read JSON rows array from stdin instead of calling gspread.",
    )
    args = parser.parse_args()

    settings = RuntimeSettings()
    config = load_app_config(settings.config_path)

    if args.stdin:
        rows = json.load(sys.stdin)
    else:
        rows = _fetch_rows_via_gspread(settings)

    events = parse_mazda3_sheet_rows(rows, tz_name=config.vehicle.timezone)
    store = FuelAdvisorStore(settings.db_path)
    try:
        inserted = 0
        updated = 0
        for ev in events:
            status = store.upsert_refuel_by_timestamp(ev)
            if status == "inserted":
                inserted += 1
            else:
                updated += 1

        now_utc = datetime.now(timezone.utc)
        quarter = ((now_utc.month - 1) // 3) + 1
        ytd = store.get_ytd_gas_spend(year=now_utc.year, quarter=quarter)
        mpg = store.get_effective_mpg(
            config.vehicle.baseline_mpg,
            window_fillups=config.vehicle.mpg_window_fillups,
            since_date=config.vehicle.mpg_since_date,
            safety_factor=config.vehicle.mpg_safety_factor,
        )
        total_rows = store._conn.execute("SELECT COUNT(*) FROM refuels").fetchone()[0]

        first_dt = events[0].timestamp.date().isoformat() if events else "N/A"
        last_dt = events[-1].timestamp.date().isoformat() if events else "N/A"
        last_odo = events[-1].odometer if events else None

        print(f"Imported {len(events)} fill-up(s): inserted={inserted}, updated={updated}")
        print(f"Total refuels in DB: {total_rows} ({first_dt} -> {last_dt}, latest odometer={last_odo})")
        print(
            f"Effective delivery MPG (last {config.vehicle.mpg_window_fillups} fill-ups "
            f"since {config.vehicle.mpg_since_date}, x{config.vehicle.mpg_safety_factor:.2f}): {mpg}"
        )
        print(
            f"{now_utc.year} YTD card spend: "
            f"costco_visa=${ytd.costco_visa_usd:.2f}, "
            f"usaa_amex=${ytd.usaa_amex_usd:.2f}, "
            f"discover_it_q{quarter}=${ytd.discover_it_quarter_usd:.2f}"
        )
    finally:
        store.close()


if __name__ == "__main__":
    main()

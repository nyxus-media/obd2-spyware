# obd2 spyware

> [!WARNING]
> This project is entirely vibe coded with no QC done. Use at your own risk.

Real-time vehicle telemetry ingestion service, route gas-stop advisor, `ntfy` push-notification daemon, and `stdio` MCP server for a **2024 Mazda3 Preferred (FWD hatchback)** during Uber Eats delivery shifts.

## Features
- **Time-Windowed Fuel Smoothing & Hysteresis:** 4-minute moving average filters ECU quantization noise/slosh, ignores stale (>5 min) queued packets, preserves state across short (<30 min) restaurant pickup stops, and requires 3 fresh readings after restart.
- **3-State Alerting + Opportunistic Costco Closing Alert:**
  - `LOW` (<=20% or <=45 mi, 30-min / 10-mi cooldown, `ntfy` priority 4)
  - `CRITICAL` (<=10% or <=20 mi, 10-min cooldown, `ntfy` priority 5)
  - **Costco Closing Soon** (<=50% fuel, <=4 mi from pinned Costco, 10–45 min before close, once per day, `ntfy` priority 3, zero Google Places API calls)
- **Corridor Ranking & Card Routing:** Ranks stations along your GPS heading (10 mi ahead / 2.5 mi off-route, or 5 mi radius when parked) by total effective fill-up cost, factoring in detour gas, time value (`$20/hr` default), Costco line wait (`5 min` default), and your credit card caps (**Costco Anywhere Visa** 5% Costco / 4% other up to \$7,000/yr; **USAA Cashback Rewards Plus Amex** 5% non-Costco up to \$3,000/yr; optional **Discover it** 5% quarterly toggle).
- **MCP Server (`stdio`):** Exposes `get_live_vehicle_state`, `find_optimal_gas_stops`, `log_refuel_event`, `import_uber_earnings`, `get_earnings_summary`, `log_shift_mileage`, `get_trip_summary`, `get_efficiency_breakdown`, `get_vehicle_health`, `import_google_timeline`, `import_torque_csv`, `import_carscanner_csv`, `set_place_alias`, `sync_obd_sheets`, `enrich_order_tags`, `get_tip_area_analytics`, `tag_delivery_order`, `set_area_alias`, `list_delivery_orders`, and `sync_delivery_analytics_sheet` to Antigravity (`agy`).
- **Delivery Area & Tip Analytics:** Tags individual Delivery Orders with pickup/dropoff Delivery Areas (via ~200 m spatial-cached OpenStreetMap Nominatim reverse geocoding, `companion_samples`/`telemetry_log`/`timeline_visits`, and privacy-stripped `City + ZIP` notification fallbacks), time-of-day blocks (`breakfast` 06:00–10:59, `lunch` 11:00–13:59, `afternoon` 14:00–16:59, `dinner` 17:00–20:59, `late_night` 21:00–01:59, `overnight` 02:00–05:59), and meteorological seasons (`winter`, `spring`, `summer`, `fall`), with manual overrides and `area_aliases`.
- **Per-Order GPS Mileage, Live Formula Rollups, & Google Sheets Charts:** Attributes per-order GPS miles from OBD2/companion segments (with plausibility checks), adds live formula rollup sections by Time-of-Day Block, Season, Day of Week, and Day Type, and applies automated Google Sheets formatting and embedded charts.
- **Uber Eats Weekly Earnings & Shift-Mileage Analytics:** Parses weekly Uber Eats statement PDFs (`./earnings_pdfs` or `EARNINGS_FOLDER`), clusters orders into shifts, splits `telemetry_log` GPS miles into `active_delivery`, `in_shift_deadhead`, `shift_bookends`, and `personal`, attributes odometer-scaled mixed-tank fuel + card cashback, computes Schedule C mileage deductions (`2026`: `\$0.725/mi` Jan–Jun, `\$0.760/mi` Jul–Dec) and estimated tax reserves, and dynamically calibrates `hourly_time_value_usd` from your rolling 2-week net `$/hr`.
- **Offer Advisor & Live On-Device Screen OCR Watcher:** Evaluates Uber Driver delivery offers for effective round-trip `$/mi` via `POST /api/v1/offers/evaluate` (contextual multi-hub routing across primary and active secondary Delivery Hubs, historical area `$/mi` adjustment, and end-of-shift home routing via Google Calendar) with `TAKE`/`BORDERLINE`/`SKIP` verdicts and Acceptance Rate cushion. On Android, `OfferScreenWatcherService` (`MediaProjection` + on-device Google ML Kit Text Recognition v2 with pixel/notification gating and thermal throttling) and `UberOfferAccessibilityService` capture offer details into Room, drop blank Gearhead frames, batch captures to `POST /api/v1/companion/batch`, and expose stored captures via `GET /api/v1/companion/offers`.
- **Android Companion App (`android-v2`):**
  - **Fill-Up (`Refuel`) Draft Caching & Station Dropdown:** Persists all Fill-Up tab inputs in `SharedPreferences` (`RefuelDraftCache` / `RefuelSubmissionCoordinator`) across tab switches, app switches, and process death (`rememberSaveable` tab state). Resets the draft to defaults (`Citi Costco`, `Costco Gas`, Full-Tank) once submitted online or queued offline, while keeping the draft intact on validation errors. Replaces the free-text station field with a Material 3 dropdown (`Costco Gas`, `Sheetz`, `Wawa`, and `Other` with a cached `Custom Station Name` write-in), paired with a server-side `POST /api/v1/refuels` safeguard when a total odometer reading is accidentally typed into `Trip Miles`.
  - **Android Auto `ntfy` & Safety Banner Mirroring:** Bridges `io.heckel.ntfy` notifications and vehicle-safety alerts into Android Auto `MessagingStyle` banners (`NtfyBridgeMapper`), with a deduplication window, in-car connection detection, and settings toggles plus a test banner action in `OBD & Setup`.
- **Recommended Mobile Edge Setup:** **Vgate vLinker FD** (Bluetooth 3.0 Classic SPP for Android/Windows, HS-CAN + MS-CAN) + **obd2 spyware** Android app (`android-v2/`) or **Torque Pro** built-in HTTP web upload (`GET /torque`) directly over **Tailscale** (`POST /telemetry` JSON endpoint also supported). See [tasker_profile_spec.md](android/tasker_profile_spec.md).

## Quickstart

```powershell
# 1. Install dependencies
uv sync --all-groups

# 2. Run the test suite
uv run pytest -v

# 3. Run the Uber Eats shift simulator (no API keys needed)
uv run python scripts/simulate_drive.py --dry-run
```

## Guided Setup Wizard (Credentials, Tailscale, & Pixel)
Run the interactive setup wizard from WSL / Git Bash to populate `.env`:

```bash
bash scripts/setup_wizard.sh
```

## Running the Telemetry Server

```powershell
uv run mazda-fuel-server

# Windows background watchdog (checks http://127.0.0.1:8742/health and launches hidden if needed)
powershell -ExecutionPolicy Bypass -File scripts/ensure_server_running.ps1

# Silent Google Calendar autostart check & Windows Task Scheduler registration
uv run mazda-fuel-calendar-autostart --verbose
powershell -ExecutionPolicy Bypass -File scripts/register_calendar_autostart_task.ps1

# Sync OBD trips & dashboard to Google Sheets, or import Car Scanner ELM OBD2 CSVs
uv run mazda-fuel-sync-sheets --days 90
uv run mazda-fuel-import-carscanner path\to\carscanner.csv
```

## Backfilling from Google Sheets (`Mazda3` tab)
If you already track fill-ups in your `"Mazda3"` Google Sheet, you can backfill or re-sync them into SQLite idempotently:

```powershell
uv sync --all-groups --extra sheets
uv run python scripts/import_sheet.py
```

## Importing Uber Eats Weekly Earnings PDFs
Drop weekly Uber Eats statement PDFs into `./earnings_pdfs` (or configure `EARNINGS_FOLDER`) and run:

```powershell
uv run python scripts/import_earnings.py
# Or: uv run mazda-fuel-import-earnings --no-sheets
# Options: --resync-sheets (push already-imported weeks), --notify (send ntfy digest)

# Log manual Trip A / odometer shift miles (when OBD-II GPS telemetry isn't running)
uv run python scripts/log_shift_miles.py --date 2026-12-07 --shift 2 --miles 149.8
# Or: uv run mazda-fuel-log-miles --date 2026-12-07 --shift 2 --miles 149.8

# Enrich Delivery Orders with pickup/dropoff areas & query tip analytics
uv run mazda-fuel-order-tags enrich
uv run mazda-fuel-order-tags report --lens dropoff --min-orders 2
uv run mazda-fuel-order-tags list --unassigned-only
uv run mazda-fuel-order-tags tag --order 2026-12-10T22:51:00+00:00 --dropoff "Downtown"
uv run mazda-fuel-order-tags alias --raw "Riverton 62707" --canonical "Riverton"
uv run mazda-fuel-order-tags sync-sheets --days 90
```

*(Note: Syncing to the `Uber Eats` worksheet tab requires **Editor** permission for your Google Sheets service account on the `Gas mileage data` spreadsheet.)*

## Antigravity MCP Configuration (`mcp_config.json`)

```json
{
  "mcpServers": {
    "mazda-fuel-advisor": {
      "command": "uv",
      "args": [
        "--directory",
        "/path/to/obd2-spyware",
        "run",
        "mazda-fuel-mcp"
      ]
    }
  }
}
```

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
- **MCP Server (`stdio`):** Exposes `get_live_vehicle_state`, `find_optimal_gas_stops`, `log_refuel_event`, `import_uber_earnings`, `get_earnings_summary`, and `log_shift_mileage` to Antigravity (`agy`).
- **Uber Eats Weekly Earnings & Shift-Mileage Analytics:** Parses weekly Uber Eats statement PDFs (`./earnings_pdfs` or `EARNINGS_FOLDER`), clusters orders into shifts, splits `telemetry_log` GPS miles into `active_delivery`, `in_shift_deadhead`, `shift_bookends`, and `personal`, attributes odometer-scaled mixed-tank fuel + card cashback, computes Schedule C mileage deductions (`2026`: `\$0.725/mi` Jan–Jun, `\$0.760/mi` Jul–Dec) and estimated tax reserves, and dynamically calibrates `hourly_time_value_usd` from your rolling 2-week net `$/hr`.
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

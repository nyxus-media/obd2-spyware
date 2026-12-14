"""Optional pluggable Google Sheets refuel sync adapter."""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from mazda_fuel_advisor.models import RefuelEvent, WeeklyEarningsReport, ensure_utc


class RefuelSyncAdapter(Protocol):
    """Seam for mirroring logged refuels to an external spreadsheet."""

    def sync_refuel(self, event: RefuelEvent) -> bool: ...


class NoOpRefuelSync:
    """Default V1 adapter when Google Sheets sync is not configured."""

    def sync_refuel(self, event: RefuelEvent) -> bool:
        return False


_CARD_DISPLAY_LABELS: dict[str, str] = {
    "costco_visa": "Citi Costco",
    "usaa_amex": "AmEx",
    "discover_it": "Discover",
    "prime_visa": "Prime Visa",
    "chase_freedom_unlimited": "Chase Freedom Unlimited",
}


def format_card_label(card_used: str | None, card_label: str | None = None) -> str:
    """Format an internal card ID or raw label for Google Form Responses 1."""
    if card_label and str(card_label).strip():
        return str(card_label).strip()
    if not card_used:
        return ""
    key = str(card_used).strip()
    if not key:
        return ""
    return _CARD_DISPLAY_LABELS.get(key.lower(), key)


def build_form_response_row(
    event: RefuelEvent,
    tz_name: str = "America/New_York",
) -> list[Any]:
    """Build a 6-column row matching Form Responses 1 (Timestamp, Card, Trip Miles, MPG, $/gal, Gal)."""
    local_dt = _local_dt(event.timestamp, ZoneInfo(tz_name))
    ts_str = (
        f"{local_dt.month}/{local_dt.day}/{local_dt.year} "
        f"{local_dt.hour}:{local_dt.minute:02d}:{local_dt.second:02d}"
    )
    meta = event.metadata or {}
    card_str = format_card_label(event.card_used, meta.get("card_label"))
    trip_miles_raw = meta.get("trip_miles")
    trip_miles: Any = (
        round(float(trip_miles_raw), 1)
        if isinstance(trip_miles_raw, (int, float)) and float(trip_miles_raw) > 0.0
        else ""
    )
    disp_mpg_raw = meta.get("displayed_mpg")
    disp_mpg: Any = (
        round(float(disp_mpg_raw), 1)
        if isinstance(disp_mpg_raw, (int, float)) and float(disp_mpg_raw) > 0.0
        else ""
    )
    return [
        ts_str,
        card_str,
        trip_miles,
        disp_mpg,
        round(float(event.price_per_gal), 3),
        round(float(event.gallons), 3),
    ]


class GoogleSheetsRefuelSync:
    """Optional Google Sheets adapter using gspread service-account credentials."""

    def __init__(
        self,
        spreadsheet_id: str,
        credentials_path: str,
        worksheet_name: str = "Form Responses 1",
        tz_name: str = "America/New_York",
    ) -> None:
        self._spreadsheet_id = spreadsheet_id
        self._credentials_path = credentials_path
        self._worksheet_name = worksheet_name
        self._tz_name = tz_name

    def sync_refuel(self, event: RefuelEvent) -> bool:
        if not self._spreadsheet_id or not self._credentials_path:
            return False
        import gspread  # type: ignore[import-untyped]

        client = gspread.service_account(filename=self._credentials_path)
        sheet = client.open_by_key(self._spreadsheet_id).worksheet(
            self._worksheet_name
        )
        row = build_form_response_row(event, tz_name=self._tz_name)
        sheet.append_row(row, value_input_option="USER_ENTERED")
        return True


_EARNINGS_HEADERS = [
    "Week Start",
    "Week End",
    "Deliveries",
    "Shifts",
    "Active Hrs",
    "Gross ($)",
    "Base ($)",
    "Tips ($)",
    "OIP ($)",
    "Delivery Miles",
    "Bookend Miles",
    "Net Fuel ($)",
    "Cash-Flow Net ($)",
    "Net $/hr",
    "Economic Net ($)",
    "IRS Mileage Ded. ($)",
    "Est. Tax Reserve ($)",
    "Data Status",
]


class WeeklyEarningsSyncAdapter(Protocol):
    """Seam for upserting weekly Uber Eats P&L reports to an external spreadsheet."""

    def sync_weekly_report(self, report: WeeklyEarningsReport) -> bool: ...


class NoOpWeeklyEarningsSync:
    """Default adapter when Google Sheets earnings sync is disabled or unconfigured."""

    def sync_weekly_report(self, report: WeeklyEarningsReport) -> bool:
        return False


class GoogleSheetsWeeklyEarningsSync:
    """Google Sheets adapter that upserts one row per Uber week in the Uber Eats tab."""

    def __init__(
        self,
        spreadsheet_id: str,
        credentials_path: str,
        worksheet_name: str = "Uber Eats",
    ) -> None:
        self._spreadsheet_id = spreadsheet_id
        self._credentials_path = credentials_path
        self._worksheet_name = worksheet_name

    def sync_weekly_report(self, report: WeeklyEarningsReport) -> bool:
        if not self._spreadsheet_id or not self._credentials_path:
            return False
        import gspread  # type: ignore[import-untyped]

        client = gspread.service_account(filename=self._credentials_path)
        sh = client.open_by_key(self._spreadsheet_id)
        try:
            ws = sh.worksheet(self._worksheet_name)
        except gspread.WorksheetNotFound:
            ws = sh.add_worksheet(title=self._worksheet_name, rows=200, cols=len(_EARNINGS_HEADERS))
            ws.append_row(_EARNINGS_HEADERS)

        existing_headers = ws.row_values(1)
        if not existing_headers:
            ws.append_row(_EARNINGS_HEADERS)

        delivery_miles = (
            report.tax_deductible_miles
            if report.tax_deductible_miles is not None
            else ""
        )
        week_end_local = report.period_end_utc.date().isoformat()
        row_values = [
            report.week_start_local,
            week_end_local,
            report.delivery_count,
            report.shift_count,
            report.active_hours,
            report.gross_earnings_usd,
            report.base_fare_usd,
            report.tip_usd,
            report.oip_insurance_usd,
            delivery_miles,
            report.shift_bookend_miles if report.shift_bookend_miles is not None else "",
            report.net_fuel_cost_usd if report.net_fuel_cost_usd is not None else "",
            report.cash_flow_net_usd,
            report.cash_flow_net_per_hr,
            report.economic_net_usd if report.economic_net_usd is not None else "",
            report.irs_mileage_deduction_usd if report.irs_mileage_deduction_usd is not None else "",
            report.estimated_tax_reserve_usd if report.estimated_tax_reserve_usd is not None else "",
            report.data_status,
        ]

        col_a = ws.col_values(1)
        for row_idx, val in enumerate(col_a, start=1):
            if row_idx == 1:
                continue
            if str(val).strip() == report.week_start_local:
                ws.update(f"A{row_idx}:R{row_idx}", [row_values])
                return True

        ws.append_row(row_values)
        return True


_OBD_TRIPS_HEADERS = [
    "Date",
    "Start (Local)",
    "End (Local)",
    "Duration (min)",
    "Category",
    "Destination",
    "Miles",
    "Fuel (gal)",
    "MPG",
    "Moving (gal)",
    "Idle (gal)",
    "Idle (min)",
    "Cold Start (gal)",
    "Restarts",
    "Climb (m)",
    "Warm LTFT (%)",
    "Weather (C)",
    "Trip Key (UTC)",
]


def _local_dt(raw: Any, tz: ZoneInfo) -> datetime:
    dt = raw if isinstance(raw, datetime) else datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    return ensure_utc(dt).astimezone(tz)


def build_obd_trip_row(trip: dict[str, Any], tz_name: str = "America/New_York") -> list[Any]:
    """Convert a serialized TripSummary dict into a row for the OBD Trips Google Sheet tab."""
    tz = ZoneInfo(tz_name)
    start_local = _local_dt(trip["start_utc"], tz)
    end_local = _local_dt(trip["end_utc"], tz)
    dur_min = round(max(0.0, (end_local - start_local).total_seconds()) / 60.0, 1)
    cat = str(trip.get("trip_category", "")).replace("_", " ").title()
    return [
        start_local.date().isoformat(),
        start_local.strftime("%H:%M"),
        end_local.strftime("%H:%M"),
        dur_min,
        cat,
        trip.get("place_label") or "",
        round(float(trip.get("distance_miles", 0.0)), 2),
        round(float(trip.get("fuel_gallons", 0.0)), 3),
        round(float(trip["mpg"]), 1) if trip.get("mpg") is not None else "",
        round(float(trip.get("moving_gallons", 0.0)), 3),
        round(float(trip.get("idle_gallons", 0.0)), 3),
        round(float(trip.get("idle_seconds", 0.0)) / 60.0, 1),
        round(float(trip.get("cold_start_gallons", 0.0)), 3),
        int(trip.get("restart_count", 0)),
        round(float(trip.get("climb_meters", 0.0)), 1),
        round(float(trip["median_warm_ltft_pct"]), 2)
        if trip.get("median_warm_ltft_pct") is not None
        else "",
        round(float(trip["weather_temp_c"]), 1)
        if trip.get("weather_temp_c") is not None
        else "",
        str(trip["start_utc"]),
    ]


def build_obd_dashboard_rows(
    overview: dict[str, Any],
    efficiency: dict[str, Any],
    health: dict[str, Any],
    tz_name: str = "America/New_York",
    refuel_comparisons: list[dict[str, Any]] | None = None,
) -> list[list[Any]]:
    """Build a structured summary grid for the OBD Dashboard Google Sheet tab."""
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(timezone.utc).astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")
    cal = overview.get("calibration") or {}
    totals = efficiency.get("totals") or {}
    anomalies = health.get("active_anomalies") or []
    comparisons = (
        refuel_comparisons
        if refuel_comparisons is not None
        else (overview.get("refuel_comparisons") or [])
    )

    rows: list[list[Any]] = [
        ["obd2 spyware: Mazda3 OBD Telemetry Dashboard", "", f"Last Synced: {now_local}"],
        [],
        ["30-Day Summary", "Value", "Notes"],
        ["Trips Logged", totals.get("trips", 0), ""],
        ["Distance (mi)", round(float(totals.get("miles", 0.0)), 2), ""],
        ["Fuel Burned (gal)", round(float(totals.get("gallons", 0.0)), 3), ""],
        [
            "Overall MPG",
            round(float(totals["mpg"]), 1) if totals.get("mpg") is not None else "--",
            "",
        ],
        ["Moving Fuel (gal)", round(float(totals.get("moving_gallons", 0.0)), 3), ""],
        ["Idle Fuel (gal)", round(float(totals.get("idle_gallons", 0.0)), 3), ""],
        ["Cold-Start Fuel (gal)", round(float(totals.get("cold_start_gallons", 0.0)), 3), ""],
        ["Engine Restarts", totals.get("restart_count", 0), ""],
        [
            "MAF Calibration Factor",
            round(float(cal.get("calibration_factor", 1.0)), 4),
            "Calibrated" if cal.get("is_calibrated") else "Pending 2 full tanks",
        ],
        ["Rolling Tank MPG", round(float(overview.get("rolling_tank_mpg", 0.0)), 1), ""],
        [
            "Active Health Anomalies",
            len(anomalies),
            "; ".join(str(a.get("title", "")) for a in anomalies) if anomalies else "All clear",
        ],
        [],
        ["Speed Band", "Miles", "Gallons", "MPG", "Minutes"],
    ]

    band_labels = [
        ("urban_0_25", "0-25 mph (Urban)"),
        ("arterial_25_45", "25-45 mph (Arterial)"),
        ("highway_45_60", "45-60 mph (Highway)"),
        ("interstate_60_plus", "60+ mph (Interstate)"),
    ]
    by_band = efficiency.get("by_speed_band") or {}
    for key, label in band_labels:
        b = by_band.get(key) or {}
        rows.append(
            [
                label,
                round(float(b.get("miles", 0.0)), 2),
                round(float(b.get("gallons", 0.0)), 3),
                round(float(b["mpg"]), 1) if b.get("mpg") is not None else "--",
                round(float(b.get("seconds", 0.0)) / 60.0, 1),
            ]
        )

    rows.extend([[], ["Trip Category", "Trips", "Miles", "Gallons", "MPG", "Idle (gal)"]])
    by_cat = efficiency.get("by_category") or {}
    for cat_key, c in sorted(by_cat.items()):
        rows.append(
            [
                str(cat_key).replace("_", " ").title(),
                c.get("trips", 0),
                round(float(c.get("miles", 0.0)), 2),
                round(float(c.get("gallons", 0.0)), 3),
                round(float(c["mpg"]), 1) if c.get("mpg") is not None else "--",
                round(float(c.get("idle_gallons", 0.0)), 3),
            ]
        )

    rows.extend(
        [
            [],
            ["Recent Vehicle Health", "Warm LTFT (%)", "Resting (V)", "Charging (V)", "Start ECT (C)", "Warmup (s)"],
        ]
    )
    ltft_by_ts = {str(p["timestamp"]): p.get("median_warm_ltft_pct") for p in (health.get("ltft_series") or [])}
    volt_by_ts = {str(p["timestamp"]): p for p in (health.get("voltage_series") or [])}
    warm_by_ts = {str(p["timestamp"]): p for p in (health.get("warmup_series") or [])}
    all_ts = sorted(set(ltft_by_ts) | set(volt_by_ts) | set(warm_by_ts), reverse=True)[:20]
    for ts in all_ts:
        vp = volt_by_ts.get(ts) or {}
        wp = warm_by_ts.get(ts) or {}
        rows.append(
            [
                _local_dt(ts, tz).strftime("%Y-%m-%d %H:%M"),
                ltft_by_ts[ts] if ts in ltft_by_ts and ltft_by_ts[ts] is not None else "",
                vp.get("resting_voltage_v") if vp.get("resting_voltage_v") is not None else "",
                vp.get("avg_charging_voltage_v") if vp.get("avg_charging_voltage_v") is not None else "",
                wp.get("start_coolant_c") if wp.get("start_coolant_c") is not None else "",
                wp.get("warmup_seconds") if wp.get("warmup_seconds") is not None else "",
            ]
        )

    if comparisons:
        rows.extend(
            [
                [],
                [
                    "Manual vs. OBD2 Refuel Comparison",
                    "Station",
                    "Tank Type",
                    "Manual Miles",
                    "OBD2 Miles",
                    "Miles Delta",
                    "Manual Gal",
                    "OBD2 Raw MAF (gal)",
                    "OBD2 Cal MAF (gal)",
                    "OBD2 Fuel-% Drop (gal)",
                    "Gal Delta",
                    "Gal Err (%)",
                    "Manual MPG",
                    "Dash MPG",
                    "OBD2 MPG",
                    "MPG Delta",
                    "Manual Cost ($)",
                    "OBD2 Est Cost ($)",
                    "Implied Cal",
                    "Coverage",
                ],
            ]
        )
        ordered_comps = sorted(
            comparisons,
            key=lambda c: str(c.get("refuel_timestamp", "")),
            reverse=True,
        )
        covered_comps = [
            c
            for c in ordered_comps
            if c.get("coverage_status") != "No OBD2" and c.get("obd_cal_maf_gallons", 0.0) > 0.0
        ]
        for comp in ordered_comps:
            refuel_date = _local_dt(comp["refuel_timestamp"], tz).date().isoformat()
            rows.append(
                [
                    refuel_date,
                    comp.get("station") or "",
                    "Full" if comp.get("is_full_tank", True) else "Partial",
                    comp["manual_trip_miles"] if comp.get("manual_trip_miles") is not None else "",
                    comp.get("obd_miles", 0.0),
                    comp["miles_delta"] if comp.get("miles_delta") is not None else "",
                    comp.get("manual_gallons", ""),
                    comp.get("obd_raw_maf_gallons", 0.0),
                    comp.get("obd_cal_maf_gallons", 0.0),
                    comp["obd_fuel_level_drop_gallons"]
                    if comp.get("obd_fuel_level_drop_gallons") is not None
                    else "",
                    comp["gallons_delta"] if comp.get("gallons_delta") is not None else "",
                    comp["gallons_error_pct"] if comp.get("gallons_error_pct") is not None else "",
                    comp["manual_mpg"] if comp.get("manual_mpg") is not None else "",
                    comp["displayed_mpg"] if comp.get("displayed_mpg") is not None else "",
                    comp["obd_mpg"] if comp.get("obd_mpg") is not None else "",
                    comp["mpg_delta"] if comp.get("mpg_delta") is not None else "",
                    comp.get("manual_cost_usd", ""),
                    comp["obd_est_cost_usd"] if comp.get("obd_est_cost_usd") is not None else "",
                    comp["implied_calibration_factor"]
                    if comp.get("implied_calibration_factor") is not None
                    else "",
                    comp.get("coverage_status", "No OBD2"),
                ]
            )
        if covered_comps:
            err_vals = [float(c["gallons_error_pct"]) for c in covered_comps if c.get("gallons_error_pct") is not None]
            mpg_deltas = [float(c["mpg_delta"]) for c in covered_comps if c.get("mpg_delta") is not None]
            cal_vals = [float(c["implied_calibration_factor"]) for c in covered_comps if c.get("implied_calibration_factor") is not None]
            rows.append(
                [
                    "Overall OBD2 vs. Manual Avg",
                    f"{len(covered_comps)} covered tanks",
                    "",
                    "",
                    "",
                    "",
                    round(sum(float(c.get("manual_gallons", 0.0)) for c in covered_comps), 3),
                    round(sum(float(c.get("obd_raw_maf_gallons", 0.0)) for c in covered_comps), 3),
                    round(sum(float(c.get("obd_cal_maf_gallons", 0.0)) for c in covered_comps), 3),
                    "",
                    "",
                    round(sum(err_vals) / len(err_vals), 2) if err_vals else "",
                    "",
                    "",
                    "",
                    round(sum(mpg_deltas) / len(mpg_deltas), 1) if mpg_deltas else "",
                    round(sum(float(c.get("manual_cost_usd", 0.0)) for c in covered_comps), 2),
                    round(sum(float(c.get("obd_est_cost_usd") or 0.0) for c in covered_comps), 2),
                    round(sum(cal_vals) / len(cal_vals), 4) if cal_vals else "",
                    "",
                ]
            )
    return rows


class ObdTelemetrySheetsSyncAdapter(Protocol):
    """Seam for syncing OBD trip/dashboard views and reading sheet previews."""

    def sync_obd_views(
        self,
        overview: dict[str, Any],
        trips_report: dict[str, Any],
        efficiency: dict[str, Any],
        health: dict[str, Any],
        tz_name: str,
    ) -> dict[str, Any]: ...

    def read_tab_preview(
        self, tab_name: str | None = None, max_rows: int = 60
    ) -> dict[str, Any]: ...


class NoOpObdTelemetrySheetsSync:
    """Fallback adapter when Google Sheets is not configured."""

    def sync_obd_views(
        self,
        overview: dict[str, Any],
        trips_report: dict[str, Any],
        efficiency: dict[str, Any],
        health: dict[str, Any],
        tz_name: str,
    ) -> dict[str, Any]:
        return {
            "synced": False,
            "trips_synced": 0,
            "spreadsheet_url": "",
            "trips_tab": "OBD Trips",
            "dashboard_tab": "OBD Dashboard",
        }

    def read_tab_preview(
        self, tab_name: str | None = None, max_rows: int = 60
    ) -> dict[str, Any]:
        return {
            "configured": False,
            "spreadsheet_title": "",
            "active_tab": "",
            "active_url": "",
            "available_tabs": [],
            "rows": [],
        }


class GoogleSheetsObdTelemetrySync:
    """Syncs OBD Trips + OBD Dashboard to Google Sheets and reads tab previews."""

    _PRIORITIZED_TABS = ("OBD Dashboard", "OBD Trips", "Uber Eats", "Mazda3", "Form Responses 1")

    def __init__(
        self,
        spreadsheet_id: str,
        credentials_path: str,
        trips_tab: str = "OBD Trips",
        dashboard_tab: str = "OBD Dashboard",
    ) -> None:
        self._spreadsheet_id = spreadsheet_id
        self._credentials_path = credentials_path
        self._trips_tab = trips_tab
        self._dashboard_tab = dashboard_tab

    def _open_spreadsheet(self) -> Any:
        import gspread  # type: ignore[import-untyped]

        client = gspread.service_account(filename=self._credentials_path)
        return client.open_by_key(self._spreadsheet_id)

    @staticmethod
    def _get_or_create_grid_ws(sh: Any, title: str, headers: list[str] | None = None) -> Any:
        import gspread  # type: ignore[import-untyped]

        try:
            ws = sh.worksheet(title)
        except gspread.WorksheetNotFound:
            cols = max(len(headers or []), 10)
            ws = sh.add_worksheet(title=title, rows=500, cols=cols)
            if headers:
                ws.update(values=[headers], range_name="A1")
            return ws
        if headers and not ws.row_values(1):
            ws.update(values=[headers], range_name="A1")
        return ws

    def sync_obd_views(
        self,
        overview: dict[str, Any],
        trips_report: dict[str, Any],
        efficiency: dict[str, Any],
        health: dict[str, Any],
        tz_name: str,
    ) -> dict[str, Any]:
        if not self._spreadsheet_id or not self._credentials_path:
            return NoOpObdTelemetrySheetsSync().sync_obd_views(
                overview, trips_report, efficiency, health, tz_name
            )

        sh = self._open_spreadsheet()
        trips_ws = self._get_or_create_grid_ws(sh, self._trips_tab, _OBD_TRIPS_HEADERS)
        dash_ws = self._get_or_create_grid_ws(sh, self._dashboard_tab)

        trips = sorted(trips_report.get("trips") or [], key=lambda t: str(t.get("start_utc", "")))
        col_keys = trips_ws.col_values(len(_OBD_TRIPS_HEADERS))
        key_to_row: dict[str, int] = {
            str(val).strip(): idx
            for idx, val in enumerate(col_keys, start=1)
            if idx > 1 and str(val).strip()
        }

        batch_updates: list[dict[str, Any]] = [{"range": "A1:R1", "values": [_OBD_TRIPS_HEADERS]}]
        to_append: list[list[Any]] = []
        for t in trips:
            row_vals = build_obd_trip_row(t, tz_name=tz_name)
            key = str(t["start_utc"])
            row_idx = key_to_row.get(key)
            if row_idx is not None:
                batch_updates.append({"range": f"A{row_idx}:R{row_idx}", "values": [row_vals]})
            else:
                to_append.append(row_vals)

        if batch_updates:
            trips_ws.batch_update(batch_updates)
        if to_append:
            trips_ws.append_rows(to_append)

        dash_rows = build_obd_dashboard_rows(overview, efficiency, health, tz_name=tz_name)
        dash_ws.clear()
        if dash_rows:
            dash_ws.update(values=dash_rows, range_name="A1")

        return {
            "synced": True,
            "trips_synced": len(trips),
            "spreadsheet_url": f"https://docs.google.com/spreadsheets/d/{self._spreadsheet_id}/edit#gid={dash_ws.id}",
            "trips_tab": self._trips_tab,
            "dashboard_tab": self._dashboard_tab,
        }

    def read_tab_preview(
        self, tab_name: str | None = None, max_rows: int = 60
    ) -> dict[str, Any]:
        if not self._spreadsheet_id or not self._credentials_path:
            return NoOpObdTelemetrySheetsSync().read_tab_preview(tab_name, max_rows)

        sh = self._open_spreadsheet()
        grid_sheets = [
            ws
            for ws in sh.worksheets()
            if ws._properties.get("sheetType", "GRID") == "GRID"
        ]
        by_name = {ws.title: ws for ws in grid_sheets}
        ordered_names = [t for t in self._PRIORITIZED_TABS if t in by_name]
        if not ordered_names:
            ordered_names = [ws.title for ws in grid_sheets]

        available_tabs = [
            {
                "name": name,
                "gid": int(by_name[name].id),
                "url": f"https://docs.google.com/spreadsheets/d/{self._spreadsheet_id}/edit#gid={by_name[name].id}",
            }
            for name in ordered_names
        ]
        if not ordered_names:
            return {
                "configured": True,
                "spreadsheet_title": sh.title,
                "active_tab": "",
                "active_url": f"https://docs.google.com/spreadsheets/d/{self._spreadsheet_id}/edit",
                "available_tabs": [],
                "rows": [],
            }

        target_name = tab_name if (tab_name and tab_name in by_name) else ordered_names[0]
        ws = by_name[target_name]
        raw_rows = ws.get_all_values()
        # Trim trailing blank rows & columns
        trimmed = [list(r) for r in raw_rows]
        while trimmed and not any(str(c).strip() for c in trimmed[-1]):
            trimmed.pop()

        if len(trimmed) > max_rows:
            if target_name == self._dashboard_tab:
                trimmed = trimmed[:max_rows]
            else:
                header = trimmed[0]
                tail = list(reversed(trimmed[1:]))[: max(1, max_rows - 1)]
                trimmed = [header, *tail]
        elif len(trimmed) > 1 and target_name != self._dashboard_tab:
            trimmed = [trimmed[0], *list(reversed(trimmed[1:]))]

        return {
            "configured": True,
            "spreadsheet_title": sh.title,
            "active_tab": target_name,
            "active_url": f"https://docs.google.com/spreadsheets/d/{self._spreadsheet_id}/edit#gid={ws.id}",
            "available_tabs": available_tabs,
            "rows": trimmed,
        }


def cli_sync_obd_main(argv: list[str] | None = None) -> int:
    from mazda_fuel_advisor.analytics_queries import (
        build_efficiency_breakdown,
        build_overview_payload,
        build_trips_report,
        build_vehicle_health_report,
        resolve_home_geofence,
    )
    from mazda_fuel_advisor.config import RuntimeSettings, load_app_config
    from mazda_fuel_advisor.db import FuelAdvisorStore
    from mazda_fuel_advisor.enrichment import enrich_recent_trips

    parser = argparse.ArgumentParser(description="Sync OBD trips & dashboard to Google Sheets.")
    parser.add_argument("--days", type=int, default=90, help="Lookback window in days.")
    parser.add_argument("--no-enrich", action="store_true", help="Skip USGS/Open-Meteo enrichment.")
    args = parser.parse_args(argv)

    settings = RuntimeSettings()
    config = load_app_config(settings.config_path)
    store = FuelAdvisorStore(settings.db_path)
    try:
        if not settings.google_sheets_spreadsheet_id or not settings.google_sheets_credentials_path:
            print("Google Sheets not configured in .env")
            return 1
        now_utc = datetime.now(timezone.utc)
        home_gf = resolve_home_geofence(settings)
        if not args.no_enrich:
            enr = asyncio.run(
                enrich_recent_trips(
                    store=store,
                    config=config,
                    days=min(args.days, 30),
                    home_geofence=home_gf,
                    as_of=now_utc,
                )
            )
            fetched_tot = sum(r.elevation_fetched for r in enr)
            hits_tot = sum(r.elevation_cache_hits for r in enr)
            print(f"Enriched {len(enr)} GPS trip(s): elev_fetched={fetched_tot}, cache_hits={hits_tot}")
        overview = build_overview_payload(store, config, home_geofence=home_gf, as_of=now_utc)
        trips_rep = build_trips_report(store, config, days=args.days, home_geofence=home_gf, as_of=now_utc)
        efficiency = build_efficiency_breakdown(store, config, days=min(args.days, 30), home_geofence=home_gf, as_of=now_utc)
        health = build_vehicle_health_report(store, config, days=min(args.days, 30), as_of=now_utc)
        adapter = GoogleSheetsObdTelemetrySync(
            spreadsheet_id=settings.google_sheets_spreadsheet_id,
            credentials_path=settings.google_sheets_credentials_path,
        )
        res = adapter.sync_obd_views(
            overview=overview,
            trips_report=trips_rep,
            efficiency=efficiency,
            health=health,
            tz_name=config.vehicle.timezone,
        )
        print(
            f"Synced OBD views to Google Sheets: trips_synced={res['trips_synced']}, "
            f"tabs=[{res['dashboard_tab']}, {res['trips_tab']}], url={res['spreadsheet_url']}"
        )
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(cli_sync_obd_main())

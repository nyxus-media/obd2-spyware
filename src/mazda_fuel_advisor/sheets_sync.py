"""Optional pluggable Google Sheets refuel sync adapter."""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
from typing import Any, Callable, Protocol, Sequence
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
            trips_ws.append_rows(to_append, table_range="A1:R1")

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


_DELIVERY_ORDERS_HEADERS = [
    "Local Date",
    "Local Time",
    "Day",
    "Day Type",
    "Time Block",
    "Season",
    "Pickup Area",
    "Dropoff Area",
    "Base Fare ($)",
    "Tip ($)",
    "Total Payout ($)",
    "Tip Share (%)",
    "Stacked?",
    "Pickup Source",
    "Dropoff Source",
    "Notes",
    "Order Key (UTC)",
]


def build_delivery_orders_rows(
    orders_payload: dict[str, Any],
    tz_name: str = "America/New_York",
) -> list[list[Any]]:
    """Build rows for the Delivery Orders tab (never includes raw customer street addresses)."""
    tz = ZoneInfo(tz_name)
    rows: list[list[Any]] = [_DELIVERY_ORDERS_HEADERS]
    for idx, order in enumerate(orders_payload.get("orders") or [], start=2):
        local_dt = _local_dt(order["order_event_at"], tz)
        day_abbr = local_dt.strftime("%a")
        day_type = "Weekend" if local_dt.weekday() >= 5 else "Weekday"
        rows.append(
            [
                local_dt.date().isoformat(),
                local_dt.strftime("%H:%M"),
                day_abbr,
                day_type,
                order.get("time_of_day_block") or "",
                order.get("season") or "",
                order.get("pickup_area") or "unassigned",
                order.get("dropoff_area") or "unassigned",
                round(float(order.get("base_fare_usd", 0.0)), 2),
                round(float(order.get("tip_usd", 0.0)), 2),
                f"=I{idx}+J{idx}",
                f"=IFERROR(J{idx}/K{idx},0)",
                "Yes" if order.get("is_stacked") else "No",
                order.get("pickup_source") or "unassigned",
                order.get("dropoff_source") or "unassigned",
                order.get("manual_notes") or "",
                str(order["order_event_at"]),
            ]
        )
    return rows


def build_tip_metrics_rows(
    dropoff_analytics: dict[str, Any],
    pickup_analytics: dict[str, Any],
    tz_name: str = "America/New_York",
) -> list[list[Any]]:
    """Build the Tip Metrics tab with live block/season formula rollups and area breakdowns."""
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(timezone.utc).astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")
    rows: list[list[Any]] = [
        ["Uber Eats Tip Metrics by Delivery Area, Time-of-Day Block, and Season", "", f"Last Synced: {now_local}"],
        [],
        ["Live Rollup by Time-of-Day Block", "Orders", "Tipped Orders", "Tip Rate (%)", "Total Tips ($)", "Avg Tip ($)", "Avg Total ($)", "Tip Share (%)"],
    ]
    blocks = ("breakfast", "lunch", "afternoon", "dinner", "late_night", "overnight")
    for r_offset, blk in enumerate(blocks):
        r = 4 + r_offset
        rows.append(
            [
                blk,
                f"=COUNTIF('Delivery Orders'!$E$2:$E, A{r})",
                f"=COUNTIFS('Delivery Orders'!$E$2:$E, A{r}, 'Delivery Orders'!$J$2:$J, \">0\")",
                f"=IFERROR(C{r}/B{r},0)",
                f"=SUMIF('Delivery Orders'!$E$2:$E, A{r}, 'Delivery Orders'!$J$2:$J)",
                f"=IFERROR(E{r}/B{r},0)",
                f"=IFERROR(SUMIF('Delivery Orders'!$E$2:$E, A{r}, 'Delivery Orders'!$K$2:$K)/B{r},0)",
                f"=IFERROR(E{r}/SUMIF('Delivery Orders'!$E$2:$E, A{r}, 'Delivery Orders'!$K$2:$K),0)",
            ]
        )

    rows.extend(
        [
            [],
            ["Live Rollup by Season", "Orders", "Tipped Orders", "Tip Rate (%)", "Total Tips ($)", "Avg Tip ($)", "Avg Total ($)", "Tip Share (%)"],
        ]
    )
    season_start = len(rows) + 1
    for s_offset, s_name in enumerate(("winter", "spring", "summer", "fall")):
        r = season_start + s_offset
        rows.append(
            [
                s_name,
                f"=COUNTIF('Delivery Orders'!$F$2:$F, A{r})",
                f"=COUNTIFS('Delivery Orders'!$F$2:$F, A{r}, 'Delivery Orders'!$J$2:$J, \">0\")",
                f"=IFERROR(C{r}/B{r},0)",
                f"=SUMIF('Delivery Orders'!$F$2:$F, A{r}, 'Delivery Orders'!$J$2:$J)",
                f"=IFERROR(E{r}/B{r},0)",
                f"=IFERROR(SUMIF('Delivery Orders'!$F$2:$F, A{r}, 'Delivery Orders'!$K$2:$K)/B{r},0)",
                f"=IFERROR(E{r}/SUMIF('Delivery Orders'!$F$2:$F, A{r}, 'Delivery Orders'!$K$2:$K),0)",
            ]
        )

    bucket_headers = [
        "Area",
        "Time Block",
        "Season",
        "Orders",
        "Tipped",
        "Tip Rate (%)",
        "Avg Tip ($)",
        "Median Tip ($)",
        "P75 Tip ($)",
        "Total Tip ($)",
        "Avg Base ($)",
        "Avg Total ($)",
        "Tip Share (%)",
    ]

    for title, payload in (
        ("Dropoff Area x Block x Season", dropoff_analytics),
        ("Pickup Area x Block x Season", pickup_analytics),
    ):
        rows.extend([[], [title], bucket_headers])
        for b in payload.get("buckets") or []:
            rows.append(
                [
                    b.get("area", ""),
                    b.get("time_of_day_block", ""),
                    b.get("season", ""),
                    b.get("order_count", 0),
                    b.get("tipped_order_count", 0),
                    round(float(b.get("tip_rate_pct", 0.0)) / 100.0, 4),
                    round(float(b.get("avg_tip_usd", 0.0)), 2),
                    round(float(b.get("median_tip_usd", 0.0)), 2),
                    round(float(b.get("p75_tip_usd", 0.0)), 2),
                    round(float(b.get("total_tip_usd", 0.0)), 2),
                    round(float(b.get("avg_base_fare_usd", 0.0)), 2),
                    round(float(b.get("avg_total_payout_usd", 0.0)), 2),
                    round(float(b.get("tip_share_pct", 0.0)) / 100.0, 4),
                ]
            )
    return rows


def build_shifts_and_weeks_rows(
    earnings_summary: dict[str, Any],
    tz_name: str = "America/New_York",
) -> list[list[Any]]:
    """Build weekly and per-shift P&L tables for the Shifts & Weeks tab."""
    tz = ZoneInfo(tz_name)
    rows: list[list[Any]] = [
        ["Weekly Uber Eats P&L"],
        [
            "Week Start",
            "Deliveries",
            "Shifts",
            "Active Hrs",
            "Gross ($)",
            "Base ($)",
            "Tips ($)",
            "OIP ($)",
            "Tax Miles",
            "Bookend Miles",
            "Net Fuel ($)",
            "Cash-Flow Net ($)",
            "Net $/hr",
            "Economic Net ($)",
            "IRS Deduction ($)",
            "Est. Tax Reserve ($)",
            "Status",
        ],
    ]
    shift_rows: list[list[Any]] = []
    for rep in earnings_summary.get("reports") or []:
        rows.append(
            [
                rep.get("week_start_local", ""),
                rep.get("delivery_count", 0),
                rep.get("shift_count", 0),
                round(float(rep.get("active_hours", 0.0)), 2),
                round(float(rep.get("gross_earnings_usd", 0.0)), 2),
                round(float(rep.get("base_fare_usd", 0.0)), 2),
                round(float(rep.get("tip_usd", 0.0)), 2),
                round(float(rep.get("oip_insurance_usd", 0.0)), 2),
                rep.get("tax_deductible_miles") if rep.get("tax_deductible_miles") is not None else "",
                rep.get("shift_bookend_miles") if rep.get("shift_bookend_miles") is not None else "",
                rep.get("net_fuel_cost_usd") if rep.get("net_fuel_cost_usd") is not None else "",
                round(float(rep.get("cash_flow_net_usd", 0.0)), 2),
                round(float(rep.get("cash_flow_net_per_hr", 0.0)), 2),
                rep.get("economic_net_usd") if rep.get("economic_net_usd") is not None else "",
                rep.get("irs_mileage_deduction_usd") if rep.get("irs_mileage_deduction_usd") is not None else "",
                rep.get("estimated_tax_reserve_usd") if rep.get("estimated_tax_reserve_usd") is not None else "",
                rep.get("data_status", ""),
            ]
        )
        for sh in rep.get("shifts") or []:
            s_local = _local_dt(sh["start_utc"], tz)
            e_local = _local_dt(sh["end_utc"], tz)
            hrs = round(max(0.0, (e_local - s_local).total_seconds()) / 3600.0, 2)
            shift_rows.append(
                [
                    s_local.date().isoformat(),
                    s_local.strftime("%H:%M"),
                    e_local.strftime("%H:%M"),
                    hrs,
                    sh.get("delivery_count", 0),
                    round(float(sh.get("gross_earnings_usd", 0.0)), 2),
                    sh.get("active_delivery_miles") if sh.get("active_delivery_miles") is not None else "",
                    sh.get("in_shift_deadhead_miles") if sh.get("in_shift_deadhead_miles") is not None else "",
                    sh.get("shift_bookend_miles") if sh.get("shift_bookend_miles") is not None else "",
                    sh.get("net_fuel_cost_usd") if sh.get("net_fuel_cost_usd") is not None else "",
                    round(float(sh.get("cash_flow_net_usd", 0.0)), 2),
                    round(float(sh.get("cash_flow_net_per_hr", 0.0)), 2),
                ]
            )

    rows.extend(
        [
            [],
            ["Individual Shifts"],
            [
                "Shift Date",
                "Start (Local)",
                "End (Local)",
                "Hours",
                "Deliveries",
                "Gross ($)",
                "Active Miles",
                "Deadhead Miles",
                "Bookend Miles",
                "Net Fuel ($)",
                "Cash-Flow Net ($)",
                "Net $/hr",
            ],
            *shift_rows,
        ]
    )
    return rows


def build_idle_vs_start_rows(
    idle_analysis: dict[str, Any],
    tz_name: str = "America/New_York",
) -> list[list[Any]]:
    """Build the Idle vs. Start tab with observed rates, decision matrix formulas, and cycle log."""
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(timezone.utc).astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")
    excess_source = idle_analysis.get("warm_restart_excess_source", "benchmark_skyactiv_25l")
    starter_wear = round(float(idle_analysis.get("starter_wear_cost_usd", 0.015)), 4)
    rows: list[list[Any]] = [
        ["Mazda3 Skyactiv-G 2.5L: Idle vs. Restart Analysis", "", f"Last Synced: {now_local}"],
        [],
        ["Observed Metric", "Value", "Units / Notes"],
        ["Warm Idle Burn Rate", round(float(idle_analysis.get("warm_idle_gph", 0.0)), 4), "gal/hr (ECT >= 80 C)"],
        ["Cold Idle Burn Rate", round(float(idle_analysis.get("cold_idle_gph", 0.0)), 4), "gal/hr (ECT < 80 C)"],
        ["Overall Idle Burn Rate", round(float(idle_analysis.get("overall_idle_gph", 0.0)), 4), "gal/hr"],
        ["Avg Gas Price", round(float(idle_analysis.get("avg_gas_price_usd", 0.0)), 3), "$/gal (recent refuels)"],
        ["Warm Idle Cost", "=B4*B7", "$/hr"],
        ["Warm Restart Fuel Penalty", round(float(idle_analysis.get("warm_restart_excess_gal", 0.0)), 6), f"gal/restart ({excess_source})"],
        ["Warm Restart Fuel Cost", "=B9*B7", "$/restart (gas only)"],
        ["Fuel-Only Break-Even", "=IFERROR(B9/(B4/3600),0)", "seconds (gas only; ignores starter wear)"],
        ["Est. Starter & Battery Wear", starter_wear, "$/restart (editable assumption)"],
        ["Total Restart Cost (Fuel + Wear)", "=B10+B12", "$/restart"],
        ["Economic Break-Even", "=IFERROR(B13/(B8/3600),0)", "seconds (practical shut-off threshold)"],
        ["Cold-Start Penalty (median)", round(float(idle_analysis.get("cold_start_penalty_gal", 0.0)), 4), "gal/cold start"],
        ["Total Idle Fuel (Window)", round(float(idle_analysis.get("total_idle_gallons", 0.0)), 4), f"gal ({idle_analysis.get('total_idle_minutes', 0.0)} min)"],
        ["Total Idle Cost (Window)", "=B16*B7", "$"],
        ["Total Fuel Burned (Window)", round(float(idle_analysis.get("total_fuel_gallons", 0.0)), 4), "gal (OBD2 MAF)"],
        ["Idle Share of Total Fuel", "=IFERROR(B16/B18,0)", "% of fuel burned idling"],
        [],
        ["Stop-Duration Decision Matrix", "Idle Burn (gal)", "Idle Cost ($)", "Restart Cost (Fuel+Wear $)", "Net Fuel Saved (gal)", "Net $ Saved / Stop", "Recommendation"],
    ]
    matrix_start = len(rows) + 1
    for idx, secs in enumerate((10, 15, 30, 45, 60, 120, 180, 300, 600, 900)):
        r = matrix_start + idx
        rows.append(
            [
                secs,
                f"=($B$4/3600)*A{r}",
                f"=B{r}*$B$7",
                "=$B$13",
                f"=B{r}-$B$9",
                f"=C{r}-D{r}",
                f'=IF(F{r}>0,"Shut Off",IF(E{r}>0,"Keep Idling (wear > fuel)","Keep Idling"))',
            ]
        )

    rows.extend(
        [
            [],
            ["Ignition Cycle Log"],
            [
                "Start (Local)",
                "End (Local)",
                "Duration (min)",
                "Start Type",
                "Start ECT (C)",
                "End ECT (C)",
                "Warmup (s)",
                "Miles",
                "Total Fuel (gal)",
                "Idle Fuel (gal)",
                "Idle (min)",
                "First-15s Start Burn (gal)",
                "Resting (V)",
                "Avg Charging (V)",
            ],
        ]
    )
    for cyc in reversed(idle_analysis.get("cycles") or []):
        s_loc = _local_dt(cyc["start_utc"], tz)
        e_loc = _local_dt(cyc["end_utc"], tz)
        rows.append(
            [
                s_loc.strftime("%Y-%m-%d %H:%M:%S"),
                e_loc.strftime("%Y-%m-%d %H:%M:%S"),
                round(float(cyc.get("duration_seconds", 0.0)) / 60.0, 1),
                cyc.get("start_type", ""),
                cyc.get("start_coolant_c") if cyc.get("start_coolant_c") is not None else "",
                cyc.get("end_coolant_c") if cyc.get("end_coolant_c") is not None else "",
                cyc.get("warmup_seconds") if cyc.get("warmup_seconds") is not None else "",
                round(float(cyc.get("distance_miles", 0.0)), 2),
                round(float(cyc.get("fuel_gallons", 0.0)), 4),
                round(float(cyc.get("idle_gallons", 0.0)), 5),
                round(float(cyc.get("idle_seconds", 0.0)) / 60.0, 1),
                cyc.get("first_15s_gallons") if cyc.get("first_15s_gallons") is not None else "",
                cyc.get("resting_voltage_v") if cyc.get("resting_voltage_v") is not None else "",
                cyc.get("avg_charging_voltage_v") if cyc.get("avg_charging_voltage_v") is not None else "",
            ]
        )
    return rows


def build_car_efficiency_rows(
    efficiency: dict[str, Any],
    overview: dict[str, Any],
    tz_name: str = "America/New_York",
) -> list[list[Any]]:
    """Build the Car Efficiency tab with speed bands, trip categories, weather, and refuel comparisons."""
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(timezone.utc).astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")
    rows: list[list[Any]] = [
        ["Speed-Band Fuel Efficiency", "Miles", "Gallons", "MPG", "Minutes", "% of Miles", "% of Fuel", f"Last Synced: {now_local}"],
    ]
    by_band = efficiency.get("by_speed_band") or {}
    band_labels = [
        ("urban_0_25", "0-25 mph (Urban)"),
        ("arterial_25_45", "25-45 mph (Arterial)"),
        ("highway_45_60", "45-60 mph (Highway)"),
        ("interstate_60_plus", "60+ mph (Interstate)"),
    ]
    for idx, (key, label) in enumerate(band_labels, start=2):
        b = by_band.get(key) or {}
        rows.append(
            [
                label,
                round(float(b.get("miles", 0.0)), 2),
                round(float(b.get("gallons", 0.0)), 4),
                f"=IFERROR(B{idx}/C{idx},0)",
                round(float(b.get("seconds", 0.0)) / 60.0, 1),
                f"=IFERROR(B{idx}/$B$6,0)",
                f"=IFERROR(C{idx}/$C$6,0)",
            ]
        )
    rows.append(
        [
            "Total Speed Bands",
            "=SUM(B2:B5)",
            "=SUM(C2:C5)",
            "=IFERROR(B6/C6,0)",
            "=SUM(E2:E5)",
            "=IFERROR(B6/B6,0)",
            "=IFERROR(C6/C6,0)",
        ]
    )

    rows.extend(
        [
            [],
            ["Trip Category Breakdown", "Trips", "Miles", "Total Fuel (gal)", "MPG", "Idle Fuel (gal)", "Cold-Start Fuel (gal)", "Idle Share (%)"],
        ]
    )
    cat_start = len(rows) + 1
    for c_idx, (cat_key, c) in enumerate(sorted((efficiency.get("by_category") or {}).items())):
        r = cat_start + c_idx
        rows.append(
            [
                str(cat_key).replace("_", " ").title(),
                c.get("trips", 0),
                round(float(c.get("miles", 0.0)), 2),
                round(float(c.get("gallons", 0.0)), 4),
                f"=IFERROR(C{r}/D{r},0)",
                round(float(c.get("idle_gallons", 0.0)), 4),
                round(float(c.get("cold_start_gallons", 0.0)), 4),
                f"=IFERROR(F{r}/D{r},0)",
            ]
        )

    rows.extend(
        [
            [],
            ["Manual vs. OBD2 Refuel Comparison", "Station", "Tank Type", "Manual Miles", "OBD2 Miles", "Manual Gal", "OBD2 Cal MAF (gal)", "Manual MPG", "OBD2 MPG", "Implied Cal", "Coverage"],
        ]
    )
    for comp in sorted(
        overview.get("refuel_comparisons") or [],
        key=lambda c: str(c.get("refuel_timestamp", "")),
        reverse=True,
    ):
        rows.append(
            [
                _local_dt(comp["refuel_timestamp"], tz).date().isoformat(),
                comp.get("station") or "",
                "Full" if comp.get("is_full_tank", True) else "Partial",
                comp["manual_trip_miles"] if comp.get("manual_trip_miles") is not None else "",
                round(float(comp.get("obd_miles", 0.0)), 2),
                comp.get("manual_gallons", ""),
                round(float(comp.get("obd_cal_maf_gallons", 0.0)), 3),
                comp["manual_mpg"] if comp.get("manual_mpg") is not None else "",
                comp["obd_mpg"] if comp.get("obd_mpg") is not None else "",
                comp["implied_calibration_factor"] if comp.get("implied_calibration_factor") is not None else "",
                comp.get("coverage_status", "No OBD2"),
            ]
        )
    return rows


def build_vehicle_health_rows(
    health: dict[str, Any],
    trips_report: dict[str, Any],
    tz_name: str = "America/New_York",
) -> list[list[Any]]:
    """Build the Vehicle Health tab with active anomalies and per-trip/cycle health metrics."""
    tz = ZoneInfo(tz_name)
    anomalies = health.get("active_anomalies") or []
    rows: list[list[Any]] = [
        ["Active Health Anomalies", "Severity", "Count", "Summary"],
    ]
    if anomalies:
        for a in anomalies:
            rows.append(
                [
                    a.get("title", ""),
                    a.get("severity", ""),
                    a.get("occurrence_count", 1),
                    a.get("detail", ""),
                ]
            )
    else:
        rows.append(["All Clear", "info", 0, "No persistent anomalies detected"])

    rows.extend(
        [
            [],
            ["Trip Health & Driving Log"],
            [
                "Start (Local)",
                "Category",
                "Place",
                "Miles",
                "MPG",
                "Warm LTFT (%)",
                "Harsh Brakes",
                "Harsh Accels",
                "Climb (m)",
                "Weather (C)",
            ],
        ]
    )
    for t in sorted(trips_report.get("trips") or [], key=lambda x: str(x.get("start_utc", "")), reverse=True):
        rows.append(
            [
                _local_dt(t["start_utc"], tz).strftime("%Y-%m-%d %H:%M"),
                str(t.get("trip_category", "")).replace("_", " ").title(),
                t.get("place_label") or "",
                round(float(t.get("distance_miles", 0.0)), 2),
                round(float(t["mpg"]), 1) if t.get("mpg") is not None else "",
                round(float(t["median_warm_ltft_pct"]), 2) if t.get("median_warm_ltft_pct") is not None else "",
                int(t.get("harsh_brake_count", 0)),
                int(t.get("harsh_accel_count", 0)),
                round(float(t.get("climb_meters", 0.0)), 1),
                round(float(t["weather_temp_c"]), 1) if t.get("weather_temp_c") is not None else "",
            ]
        )
    return rows


def build_area_aliases_rows(
    aliases: dict[str, str],
    raw_areas: Sequence[str],
) -> list[list[Any]]:
    """Build the Area Aliases tab listing configured mappings and unaliased raw areas."""
    rows: list[list[Any]] = [
        ["Configured Area Aliases", "Canonical Delivery Area"],
    ]
    for raw_k, canon in sorted(aliases.items()):
        rows.append([raw_k, canon])
    if not aliases:
        rows.append(["(none yet)", ""])

    unaliased = sorted({a for a in raw_areas if a and a != "unassigned" and a not in aliases})
    rows.extend([[], ["Discovered Raw Areas Without Alias"]])
    for raw_k in unaliased:
        rows.append([raw_k])
    return rows


def build_analytics_dashboard_rows(
    overview: dict[str, Any] | None = None,
    tz_name: str = "America/New_York",
) -> list[list[Any]]:
    """Build the Dashboard tab driven by live cross-tab Google Sheets formulas."""
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(timezone.utc).astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")
    cal = (overview or {}).get("calibration") or {}
    rolling_mpg = (overview or {}).get("rolling_tank_mpg")
    return [
        ["Uber Eats & Mazda3 Analytics Dashboard", "", f"Last Synced: {now_local}"],
        [],
        ["Delivery & Tip KPIs", "Value", "Formula / Source"],
        ["Total Orders Tagged", "=COUNTA('Delivery Orders'!$A$2:$A)", "Delivery Orders"],
        ["Tipped Orders", "=COUNTIF('Delivery Orders'!$J$2:$J, \">0\")", "Delivery Orders"],
        ["Overall Tip Rate (%)", "=IFERROR(B5/B4,0)", "Tipped / Total Orders"],
        ["Total Gross Payout ($)", "=SUM('Delivery Orders'!$K$2:$K)", "Base + Tips"],
        ["Total Base Fare ($)", "=SUM('Delivery Orders'!$I$2:$I)", "Delivery Orders"],
        ["Total Customer Tips ($)", "=SUM('Delivery Orders'!$J$2:$J)", "Delivery Orders"],
        ["Overall Avg Tip ($)", "=IFERROR(B9/B4,0)", "All Orders"],
        ["Weekday Avg Tip ($)", "=IFERROR(AVERAGEIF('Delivery Orders'!$D$2:$D, \"Weekday\", 'Delivery Orders'!$J$2:$J),0)", "Mon-Fri"],
        ["Weekend Avg Tip ($)", "=IFERROR(AVERAGEIF('Delivery Orders'!$D$2:$D, \"Weekend\", 'Delivery Orders'!$J$2:$J),0)", "Sat-Sun"],
        ["Avg Weekly Net $/hr", "=IFERROR(AVERAGE('Shifts & Weeks'!$M$3:$M$20),0)", "Shifts & Weeks"],
        ["Total IRS Mileage Deduction ($)", "=SUM('Shifts & Weeks'!$O$3:$O$20)", "Shifts & Weeks"],
        ["Total Est. Tax Reserve ($)", "=SUM('Shifts & Weeks'!$P$3:$P$20)", "Shifts & Weeks"],
        [],
        ["Car & Idle-vs.-Start KPIs", "Value", "Notes"],
        ["Rolling Tank MPG (Pump)", round(float(rolling_mpg), 2) if rolling_mpg else "", "Pump odometer window"],
        ["OBD2 MAF Calibration Factor", round(float(cal.get("calibration_factor", 1.0)), 4), "Calibrated" if cal.get("is_calibrated") else "Pending 2 full tanks"],
        ["30-Day Speed-Band MPG", "='Car Efficiency'!D6", "Car Efficiency"],
        ["Warm Idle Burn Rate (gal/hr)", "='Idle vs. Start'!B4", "Idle vs. Start"],
        ["Warm Idle Cost ($/hr)", "='Idle vs. Start'!B8", "Idle vs. Start"],
        ["Fuel-Only Break-Even (sec)", "='Idle vs. Start'!B11", "Gas only (ignores starter wear)"],
        ["Practical Economic Break-Even (sec)", "='Idle vs. Start'!B14", "Shut off if stopped longer (incl. wear)"],
        ["Idle Share of Total Fuel (%)", "='Idle vs. Start'!B19", "Idle vs. Start"],
        ["Total Idle Cost in Window ($)", "='Idle vs. Start'!B17", "Idle vs. Start"],
    ]


class DeliveryAnalyticsSheetsSyncAdapter(Protocol):
    """Seam for syncing the 8-tab Uber Eats & Mazda3 Analytics workbook."""

    def sync_workbook(
        self,
        *,
        dashboard_rows: list[list[Any]],
        tip_metrics_rows: list[list[Any]],
        delivery_orders_rows: list[list[Any]],
        shifts_and_weeks_rows: list[list[Any]],
        idle_vs_start_rows: list[list[Any]],
        car_efficiency_rows: list[list[Any]],
        vehicle_health_rows: list[list[Any]],
        area_aliases_rows: list[list[Any]],
    ) -> dict[str, Any]: ...


class NoOpDeliveryAnalyticsSheetsSync:
    """Default adapter when DELIVERY_ANALYTICS_SPREADSHEET_ID is not configured."""

    def sync_workbook(
        self,
        *,
        dashboard_rows: list[list[Any]],
        tip_metrics_rows: list[list[Any]],
        delivery_orders_rows: list[list[Any]],
        shifts_and_weeks_rows: list[list[Any]],
        idle_vs_start_rows: list[list[Any]],
        car_efficiency_rows: list[list[Any]],
        vehicle_health_rows: list[list[Any]],
        area_aliases_rows: list[list[Any]],
    ) -> dict[str, Any]:
        return {
            "synced": False,
            "spreadsheet_url": "",
            "tabs": [],
        }


class GoogleSheetsDeliveryAnalyticsSync:
    """Syncs all 8 analytics tabs to the dedicated Uber Eats & Mazda3 Analytics workbook."""

    def __init__(
        self,
        spreadsheet_id: str,
        credentials_path: str,
        spreadsheet_loader: Callable[[], Any] | None = None,
    ) -> None:
        self._spreadsheet_id = spreadsheet_id
        self._credentials_path = credentials_path
        self._spreadsheet_loader = spreadsheet_loader

    def _open_spreadsheet(self) -> Any:
        if self._spreadsheet_loader is not None:
            return self._spreadsheet_loader()
        import gspread  # type: ignore[import-untyped]

        client = gspread.service_account(filename=self._credentials_path)
        return client.open_by_key(self._spreadsheet_id)

    @staticmethod
    def _replace_tab(sh: Any, title: str, rows: list[list[Any]]) -> Any:
        import gspread  # type: ignore[import-untyped]

        max_cols = max((len(r) for r in rows), default=10)
        try:
            ws = sh.worksheet(title)
        except gspread.WorksheetNotFound:
            ws = sh.add_worksheet(
                title=title,
                rows=max(len(rows) + 50, 100),
                cols=max(max_cols, 12),
            )
        ws.clear()
        if rows:
            ws.update(values=rows, range_name="A1", value_input_option="USER_ENTERED")
        return ws

    def sync_workbook(
        self,
        *,
        dashboard_rows: list[list[Any]],
        tip_metrics_rows: list[list[Any]],
        delivery_orders_rows: list[list[Any]],
        shifts_and_weeks_rows: list[list[Any]],
        idle_vs_start_rows: list[list[Any]],
        car_efficiency_rows: list[list[Any]],
        vehicle_health_rows: list[list[Any]],
        area_aliases_rows: list[list[Any]],
    ) -> dict[str, Any]:
        if not self._spreadsheet_id or (not self._credentials_path and self._spreadsheet_loader is None):
            return NoOpDeliveryAnalyticsSheetsSync().sync_workbook(
                dashboard_rows=dashboard_rows,
                tip_metrics_rows=tip_metrics_rows,
                delivery_orders_rows=delivery_orders_rows,
                shifts_and_weeks_rows=shifts_and_weeks_rows,
                idle_vs_start_rows=idle_vs_start_rows,
                car_efficiency_rows=car_efficiency_rows,
                vehicle_health_rows=vehicle_health_rows,
                area_aliases_rows=area_aliases_rows,
            )

        sh = self._open_spreadsheet()
        ordered_tabs = [
            ("Dashboard", dashboard_rows),
            ("Tip Metrics", tip_metrics_rows),
            ("Delivery Orders", delivery_orders_rows),
            ("Shifts & Weeks", shifts_and_weeks_rows),
            ("Idle vs. Start", idle_vs_start_rows),
            ("Car Efficiency", car_efficiency_rows),
            ("Vehicle Health", vehicle_health_rows),
            ("Area Aliases", area_aliases_rows),
        ]
        tab_ids: dict[str, int] = {}
        for title, tab_rows in ordered_tabs:
            ws = self._replace_tab(sh, title, tab_rows)
            tab_ids[title] = int(ws.id)

        return {
            "synced": True,
            "spreadsheet_url": f"https://docs.google.com/spreadsheets/d/{self._spreadsheet_id}/edit#gid={tab_ids['Dashboard']}",
            "tabs": [t for t, _ in ordered_tabs],
            "tab_gids": tab_ids,
        }


def sync_delivery_analytics_workbook(
    store: Any,
    config: Any,
    adapter: DeliveryAnalyticsSheetsSyncAdapter,
    *,
    days: int = 90,
    home_geofence: tuple[float, float, float] | None = None,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Assemble all 8 Delivery & Mazda3 analytics tabs from SQLite and sync to Google Sheets."""
    from mazda_fuel_advisor.analytics_queries import (
        build_efficiency_breakdown,
        build_overview_payload,
        build_trips_report,
        build_vehicle_health_report,
        compute_idle_vs_start_analysis,
    )
    from mazda_fuel_advisor.earnings_pipeline import build_earnings_summary
    from mazda_fuel_advisor.order_tagging import (
        list_delivery_orders,
        query_order_tip_analytics,
    )

    now_utc = ensure_utc(as_of) if as_of is not None else datetime.now(timezone.utc)
    tz_name = config.vehicle.timezone

    orders_payload = list_delivery_orders(store=store, config=config, limit=5000)
    dropoff_analytics = query_order_tip_analytics(
        store=store, config=config, area_lens="dropoff", min_orders=1
    )
    pickup_analytics = query_order_tip_analytics(
        store=store, config=config, area_lens="pickup", min_orders=1
    )
    earnings_summary = build_earnings_summary(
        store=store, config=config, weeks=52, include_shifts=True, as_of=now_utc
    )
    idle_analysis = compute_idle_vs_start_analysis(
        store=store, config=config, days=days, as_of=now_utc
    )
    overview = build_overview_payload(
        store=store, config=config, home_geofence=home_geofence, as_of=now_utc
    )
    trips_rep = build_trips_report(
        store=store, config=config, days=days, home_geofence=home_geofence, as_of=now_utc
    )
    efficiency = build_efficiency_breakdown(
        store=store, config=config, days=min(days, 30), home_geofence=home_geofence, as_of=now_utc
    )
    health = build_vehicle_health_report(
        store=store, config=config, days=min(days, 30), as_of=now_utc
    )
    aliases = store.get_area_aliases()
    raw_areas = [
        area
        for o in orders_payload.get("orders") or []
        for area in (o.get("pickup_raw_area"), o.get("dropoff_raw_area"))
        if area
    ]

    res = adapter.sync_workbook(
        dashboard_rows=build_analytics_dashboard_rows(overview=overview, tz_name=tz_name),
        tip_metrics_rows=build_tip_metrics_rows(
            dropoff_analytics=dropoff_analytics,
            pickup_analytics=pickup_analytics,
            tz_name=tz_name,
        ),
        delivery_orders_rows=build_delivery_orders_rows(orders_payload, tz_name=tz_name),
        shifts_and_weeks_rows=build_shifts_and_weeks_rows(earnings_summary, tz_name=tz_name),
        idle_vs_start_rows=build_idle_vs_start_rows(idle_analysis, tz_name=tz_name),
        car_efficiency_rows=build_car_efficiency_rows(efficiency, overview, tz_name=tz_name),
        vehicle_health_rows=build_vehicle_health_rows(health, trips_rep, tz_name=tz_name),
        area_aliases_rows=build_area_aliases_rows(aliases, raw_areas),
    )
    return {
        **res,
        "orders_synced": orders_payload.get("count", 0),
        "cycles_synced": idle_analysis.get("cycle_count", 0),
    }


if __name__ == "__main__":
    raise SystemExit(cli_sync_obd_main())

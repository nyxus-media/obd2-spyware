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
        tz_name: str = "America/New_York",
    ) -> None:
        self._spreadsheet_id = spreadsheet_id
        self._credentials_path = credentials_path
        self._worksheet_name = worksheet_name
        self._tz_name = tz_name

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
        week_end_local = (
            ensure_utc(report.period_end_utc)
            .astimezone(ZoneInfo(self._tz_name))
            .date()
            .isoformat()
        )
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

    @property
    def is_configured(self) -> bool: ...

    @property
    def spreadsheet_url(self) -> str: ...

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

    @property
    def is_configured(self) -> bool:
        return False

    @property
    def spreadsheet_url(self) -> str:
        return ""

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

    @property
    def is_configured(self) -> bool:
        return bool(self._spreadsheet_id and self._credentials_path)

    @property
    def spreadsheet_url(self) -> str:
        if not self._spreadsheet_id:
            return ""
        return f"https://docs.google.com/spreadsheets/d/{self._spreadsheet_id}/edit"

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


def sync_obd_sheets_from_store(
    *,
    store: Any,
    config: Any,
    obd_sync: ObdTelemetrySheetsSyncAdapter,
    days: int = 90,
    home_geofence: tuple[float, float, float] | None = None,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Compute OBD overview, trips, efficiency, and health payloads and sync to Google Sheets."""
    from mazda_fuel_advisor.analytics_queries import (
        build_efficiency_breakdown,
        build_overview_payload,
        build_trips_report,
        build_vehicle_health_report,
    )

    now_utc = ensure_utc(as_of) if as_of is not None else datetime.now(timezone.utc)
    overview = build_overview_payload(
        store=store, config=config, home_geofence=home_geofence, as_of=now_utc
    )
    trips_rep = build_trips_report(
        store=store, config=config, days=days, home_geofence=home_geofence, as_of=now_utc
    )
    efficiency = build_efficiency_breakdown(
        store=store,
        config=config,
        days=min(days, 30),
        home_geofence=home_geofence,
        as_of=now_utc,
    )
    health = build_vehicle_health_report(
        store=store, config=config, days=min(days, 30), as_of=now_utc
    )
    return obd_sync.sync_obd_views(
        overview=overview,
        trips_report=trips_rep,
        efficiency=efficiency,
        health=health,
        tz_name=config.vehicle.timezone,
    )


async def enrich_and_sync_obd_sheets(
    *,
    store: Any,
    config: Any,
    obd_sync: ObdTelemetrySheetsSyncAdapter,
    days: int = 90,
    enrich: bool = True,
    home_geofence: tuple[float, float, float] | None = None,
    as_of: datetime | None = None,
    elevation_provider: Any | None = None,
    weather_provider: Any | None = None,
    nws_station: str = "",
) -> tuple[dict[str, Any], list[Any]]:
    """Optionally enrich recent GPS trips (USGS 3DEP + Open-Meteo/NWS) and sync OBD views."""
    from mazda_fuel_advisor.enrichment import enrich_recent_trips

    now_utc = ensure_utc(as_of) if as_of is not None else datetime.now(timezone.utc)
    enrichment_results: list[Any] = []
    if enrich:
        enrichment_results = await enrich_recent_trips(
            store=store,
            config=config,
            days=min(days, 30),
            elevation_provider=elevation_provider,
            weather_provider=weather_provider,
            home_geofence=home_geofence,
            as_of=now_utc,
            nws_station=nws_station,
        )
    sync_res = sync_obd_sheets_from_store(
        store=store,
        config=config,
        obd_sync=obd_sync,
        days=days,
        home_geofence=home_geofence,
        as_of=now_utc,
    )
    return sync_res, enrichment_results


def cli_sync_obd_main(argv: list[str] | None = None) -> int:
    from mazda_fuel_advisor.analytics_queries import resolve_home_geofence
    from mazda_fuel_advisor.config import RuntimeSettings, load_app_config
    from mazda_fuel_advisor.db import FuelAdvisorStore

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
        adapter = GoogleSheetsObdTelemetrySync(
            spreadsheet_id=settings.google_sheets_spreadsheet_id,
            credentials_path=settings.google_sheets_credentials_path,
        )
        res, enr = asyncio.run(
            enrich_and_sync_obd_sheets(
                store=store,
                config=config,
                obd_sync=adapter,
                days=args.days,
                enrich=not args.no_enrich,
                home_geofence=home_gf,
                as_of=now_utc,
                nws_station=settings.nws_station,
            )
        )
        if not args.no_enrich:
            fetched_tot = sum(r.elevation_fetched for r in enr)
            hits_tot = sum(r.elevation_cache_hits for r in enr)
            print(f"Enriched {len(enr)} GPS trip(s): elev_fetched={fetched_tot}, cache_hits={hits_tot}")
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
    "Miles",
    "$/mi",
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
        miles_raw = order.get("miles")
        miles_cell: Any = (
            round(float(miles_raw), 2)
            if miles_raw is not None and float(miles_raw) > 0.0
            else ""
        )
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
                miles_cell,
                f'=IF(R{idx}>0,K{idx}/R{idx},"")',
            ]
        )
    return rows


_DOW_ORDER = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_BLOCK_ORDER = ("breakfast", "lunch", "afternoon", "dinner", "late_night", "overnight")


def _build_delivery_orders_rollup_section(
    title: str,
    keys: Sequence[str],
    filter_col_letter: str,
    start_row_1based: int,
) -> list[list[Any]]:
    """Build a 15-column live formula rollup section over Delivery Orders."""
    rows: list[list[Any]] = [
        [
            title,
            "Orders",
            "Tipped Orders",
            "Tip Rate (%)",
            "Total Base ($)",
            "Total Tips ($)",
            "Total Payout ($)",
            "Avg Base ($)",
            "Avg Tip ($)",
            "Median Tip ($)",
            "P75 Tip ($)",
            "Avg Total ($)",
            "Tip Share (%)",
            "GPS Miles",
            "$/mi (Excl. Incentives)",
        ]
    ]
    col_rng = f"'Delivery Orders'!${filter_col_letter}$2:${filter_col_letter}"
    for offset, key in enumerate(keys):
        r = start_row_1based + 1 + offset
        rows.append(
            [
                key,
                f"=COUNTIF({col_rng}, A{r})",
                f"=COUNTIFS({col_rng}, A{r}, 'Delivery Orders'!$J$2:$J, \">0\")",
                f"=IFERROR(C{r}/B{r},0)",
                f"=SUMIF({col_rng}, A{r}, 'Delivery Orders'!$I$2:$I)",
                f"=SUMIF({col_rng}, A{r}, 'Delivery Orders'!$J$2:$J)",
                f"=SUMIF({col_rng}, A{r}, 'Delivery Orders'!$K$2:$K)",
                f"=IFERROR(E{r}/B{r},0)",
                f"=IFERROR(F{r}/B{r},0)",
                f"=IFERROR(MEDIAN(FILTER('Delivery Orders'!$J$2:$J, {col_rng}=A{r})),0)",
                f"=IFERROR(PERCENTILE(FILTER('Delivery Orders'!$J$2:$J, {col_rng}=A{r}), 0.75),0)",
                f"=IFERROR(G{r}/B{r},0)",
                f"=IFERROR(F{r}/G{r},0)",
                f"=SUMIF({col_rng}, A{r}, 'Delivery Orders'!$R$2:$R)",
                f'=IF(N{r}>0,SUMIFS(\'Delivery Orders\'!$K$2:$K,{col_rng},A{r},\'Delivery Orders\'!$R$2:$R,">0")/N{r},"")',
            ]
        )
    return rows


def build_tip_metrics_rows(
    dropoff_analytics: dict[str, Any],
    pickup_analytics: dict[str, Any],
    tz_name: str = "America/New_York",
    *,
    dow_block_analytics: dict[str, Any] | None = None,
) -> list[list[Any]]:
    """Build the Tip Metrics tab with live block/season/day-of-week rollups and area breakdowns."""
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(timezone.utc).astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")
    rows: list[list[Any]] = [
        ["Uber Eats Tip Metrics by Day of Week, Delivery Area, Time-of-Day Block, and Season", "", f"Last Synced: {now_local}"],
        [],
        [
            "Live Rollup by Time-of-Day Block",
            "Orders",
            "Tipped Orders",
            "Tip Rate (%)",
            "Total Tips ($)",
            "Avg Tip ($)",
            "Avg Total ($)",
            "Tip Share (%)",
            "GPS Miles",
            "$/mi (Excl. Incentives)",
        ],
    ]
    for r_offset, blk in enumerate(_BLOCK_ORDER):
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
                f"=SUMIF('Delivery Orders'!$E$2:$E, A{r}, 'Delivery Orders'!$R$2:$R)",
                f'=IF(I{r}>0,SUMIFS(\'Delivery Orders\'!$K$2:$K,\'Delivery Orders\'!$E$2:$E,A{r},\'Delivery Orders\'!$R$2:$R,">0")/I{r},"")',
            ]
        )

    rows.extend(
        [
            [],
            [
                "Live Rollup by Season",
                "Orders",
                "Tipped Orders",
                "Tip Rate (%)",
                "Total Tips ($)",
                "Avg Tip ($)",
                "Avg Total ($)",
                "Tip Share (%)",
                "GPS Miles",
                "$/mi (Excl. Incentives)",
            ],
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
                f"=SUMIF('Delivery Orders'!$F$2:$F, A{r}, 'Delivery Orders'!$R$2:$R)",
                f'=IF(I{r}>0,SUMIFS(\'Delivery Orders\'!$K$2:$K,\'Delivery Orders\'!$F$2:$F,A{r},\'Delivery Orders\'!$R$2:$R,">0")/I{r},"")',
            ]
        )

    rows.append([])
    rows.extend(
        _build_delivery_orders_rollup_section(
            "Live Rollup by Day of Week",
            _DOW_ORDER,
            "C",
            len(rows) + 1,
        )
    )
    rows.append([])
    rows.extend(
        _build_delivery_orders_rollup_section(
            "Live Rollup by Day Type",
            ("Weekday", "Weekend"),
            "D",
            len(rows) + 1,
        )
    )

    dow_rank = {d: i for i, d in enumerate(_DOW_ORDER)}
    blk_rank = {b: i for i, b in enumerate(_BLOCK_ORDER)}
    dow_buckets = sorted(
        (dow_block_analytics or {}).get("buckets") or [],
        key=lambda b: (
            dow_rank.get(str(b.get("day_of_week", "")), 99),
            blk_rank.get(str(b.get("time_of_day_block", "")), 99),
        ),
    )
    rows.extend(
        [
            [],
            ["Day of Week x Time-of-Day Block"],
            [
                "Day",
                "Time Block",
                "Orders",
                "Tipped",
                "Tip Rate (%)",
                "Total Base ($)",
                "Total Tip ($)",
                "Total Payout ($)",
                "Avg Tip ($)",
                "Median Tip ($)",
                "P75 Tip ($)",
                "Avg Total ($)",
                "Tip Share (%)",
                "GPS Miles",
                "$/mi",
            ],
        ]
    )
    for b in dow_buckets:
        ord_cnt = int(b.get("order_count", 0))
        tot_base = (
            float(b["total_base_fare_usd"])
            if b.get("total_base_fare_usd") is not None
            else float(b.get("avg_base_fare_usd", 0.0)) * ord_cnt
        )
        tot_tip = float(b.get("total_tip_usd", 0.0))
        tot_payout = (
            float(b["total_payout_usd"])
            if b.get("total_payout_usd") is not None
            else tot_base + tot_tip
        )
        tot_mi = b.get("total_miles")
        dpm = b.get("earnings_per_mile_usd")
        rows.append(
            [
                b.get("day_of_week", ""),
                b.get("time_of_day_block", ""),
                ord_cnt,
                b.get("tipped_order_count", 0),
                round(float(b.get("tip_rate_pct", 0.0)) / 100.0, 4),
                round(tot_base, 2),
                round(tot_tip, 2),
                round(tot_payout, 2),
                round(float(b.get("avg_tip_usd", 0.0)), 2),
                round(float(b.get("median_tip_usd", 0.0)), 2),
                round(float(b.get("p75_tip_usd", 0.0)), 2),
                round(float(b.get("avg_total_payout_usd", 0.0)), 2),
                round(float(b.get("tip_share_pct", 0.0)) / 100.0, 4),
                round(float(tot_mi), 2) if tot_mi is not None else "",
                round(float(dpm), 2) if dpm is not None else "",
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
        "GPS Miles",
        "$/mi",
    ]

    for title, payload in (
        ("Dropoff Area x Block x Season", dropoff_analytics),
        ("Pickup Area x Block x Season", pickup_analytics),
    ):
        rows.extend([[], [title], bucket_headers])
        for b in payload.get("buckets") or []:
            tot_mi = b.get("total_miles")
            dpm = b.get("earnings_per_mile_usd")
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
                    round(float(tot_mi), 2) if tot_mi is not None else "",
                    round(float(dpm), 2) if dpm is not None else "",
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
            "Incentives ($)",
            "$/mi (Excl. Incentives)",
        ],
    ]
    shift_entries: list[tuple[datetime, datetime, list[Any]]] = []
    for rep in earnings_summary.get("reports") or []:
        gross_v = float(rep.get("gross_earnings_usd", 0.0))
        base_v = float(rep.get("base_fare_usd", 0.0))
        tip_v = float(rep.get("tip_usd", 0.0))
        promo_v = (
            float(rep["promo_other_earnings_usd"])
            if rep.get("promo_other_earnings_usd") is not None
            else max(0.0, round(gross_v - base_v - tip_v, 2))
        )
        rep_dpm = rep.get("earnings_per_mile_usd")
        rows.append(
            [
                rep.get("week_start_local", ""),
                rep.get("delivery_count", 0),
                rep.get("shift_count", 0),
                round(float(rep.get("active_hours", 0.0)), 2),
                round(gross_v, 2),
                round(base_v, 2),
                round(tip_v, 2),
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
                round(promo_v, 2),
                round(float(rep_dpm), 2) if rep_dpm is not None else "",
            ]
        )
        for sh in rep.get("shifts") or []:
            s_local = _local_dt(sh["start_utc"], tz)
            e_local = _local_dt(sh["end_utc"], tz)
            hrs = round(max(0.0, (e_local - s_local).total_seconds()) / 3600.0, 2)
            end_label = (
                e_local.strftime("%Y-%m-%d %H:%M")
                if e_local.date() != s_local.date()
                else e_local.strftime("%H:%M")
            )
            sh_base = round(float(sh.get("base_fare_usd", 0.0)), 2)
            sh_tip = round(float(sh.get("tip_usd", 0.0)), 2)
            sh_gross = round(float(sh.get("gross_earnings_usd", 0.0)), 2)
            sh_order_earn = round(
                float(
                    sh["order_earnings_usd"]
                    if sh.get("order_earnings_usd") is not None
                    else sh_gross
                ),
                2,
            )
            sh_inc = round(float(sh.get("incentives_usd", 0.0)), 2)
            sh_tax_mi = sh.get("tax_deductible_miles")
            shift_entries.append(
                (
                    s_local,
                    e_local,
                    [
                        s_local.date().isoformat(),
                        s_local.strftime("%H:%M"),
                        end_label,
                        hrs,
                        sh.get("delivery_count", 0),
                        sh_gross,
                        sh.get("active_delivery_miles") if sh.get("active_delivery_miles") is not None else "",
                        sh.get("in_shift_deadhead_miles") if sh.get("in_shift_deadhead_miles") is not None else "",
                        sh.get("shift_bookend_miles") if sh.get("shift_bookend_miles") is not None else "",
                        sh.get("net_fuel_cost_usd") if sh.get("net_fuel_cost_usd") is not None else "",
                        round(float(sh.get("cash_flow_net_usd", 0.0)), 2),
                        round(float(sh.get("cash_flow_net_per_hr", 0.0)), 2),
                        sh_order_earn,
                        sh_inc,
                        round(float(sh_tax_mi), 2) if sh_tax_mi is not None else "",
                    ],
                    s_local.strftime("%a"),
                    "Weekend" if s_local.weekday() >= 5 else "Weekday",
                    sh_base,
                    sh_tip,
                )
            )

    shift_entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
    # 10-row Day-of-Week section (blank + title + header + 7 Mon-Sun rows) + 3-row Individual Shifts header (blank + title + header)
    shifts_data_start = len(rows) + 10 + 4
    s = shifts_data_start
    day_rng = f"$Q${s}:$Q"

    dow_rows: list[list[Any]] = [
        [],
        ["Live Rollup: Shifts by Day of Week"],
        [
            "Day",
            "Shifts",
            "Hours",
            "Deliveries",
            "Deliveries/hr",
            "Gross ($)",
            "Base ($)",
            "Tips ($)",
            "Incentives ($)",
            "Tip Share (%)",
            "Avg Tips/Shift ($)",
            "Avg Tips/hr ($)",
            "Total Miles",
            "Net Fuel ($)",
            "Cash-Flow Net ($)",
            "Net $/hr",
            "$/mi (Excl. Incentives)",
        ],
    ]
    dow_first_row = len(rows) + len(dow_rows) + 1
    for offset, day_name in enumerate(_DOW_ORDER):
        r = dow_first_row + offset
        dow_rows.append(
            [
                day_name,
                f"=COUNTIF({day_rng}, A{r})",
                f"=SUMIF({day_rng}, A{r}, $D${s}:$D)",
                f"=SUMIF({day_rng}, A{r}, $E${s}:$E)",
                f"=IFERROR(D{r}/C{r},0)",
                f"=SUMIF({day_rng}, A{r}, $F${s}:$F)",
                f"=SUMIF({day_rng}, A{r}, $S${s}:$S)",
                f"=SUMIF({day_rng}, A{r}, $T${s}:$T)",
                f"=SUMIF({day_rng}, A{r}, $N${s}:$N)",
                f"=IFERROR(H{r}/(G{r}+H{r}),0)",
                f"=IFERROR(H{r}/B{r},0)",
                f"=IFERROR(H{r}/C{r},0)",
                f"=SUMIF({day_rng}, A{r}, $O${s}:$O)",
                f"=SUMIF({day_rng}, A{r}, $J${s}:$J)",
                f"=SUMIF({day_rng}, A{r}, $K${s}:$K)",
                f"=IFERROR(O{r}/C{r},0)",
                f'=IF(M{r}>0,SUMIFS($M${s}:$M,{day_rng},A{r},$O${s}:$O,">0")/M{r},"")',
            ]
        )

    shift_rows: list[list[Any]] = []
    for idx, (_, _, base_row, day_abbr, day_type, sh_base, sh_tip) in enumerate(shift_entries):
        r = shifts_data_start + idx
        shift_rows.append(
            [
                *base_row,
                f'=IF(O{r}>0,M{r}/O{r},"")',
                day_abbr,
                day_type,
                sh_base,
                sh_tip,
                f"=IFERROR(T{r}/M{r},0)",
            ]
        )

    rows.extend(
        [
            *dow_rows,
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
                "Order Earnings ($)",
                "Incentives ($)",
                "Total Miles",
                "$/mi (Excl. Incentives)",
                "Day",
                "Day Type",
                "Base ($)",
                "Tips ($)",
                "Tip Share (%)",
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
            details = a.get("details") if isinstance(a.get("details"), dict) else {}
            occ_count = a.get("occurrence_count")
            if occ_count is None:
                if details.get("affected_cycles") is not None:
                    occ_count = details["affected_cycles"]
                elif details.get("cycles_checked") is not None:
                    occ_count = details["cycles_checked"]
                elif isinstance(details.get("ltft_values"), list) and details["ltft_values"]:
                    occ_count = len(details["ltft_values"])
                else:
                    occ_count = 1
            summary_text = a.get("message") or a.get("detail") or ""
            rows.append(
                [
                    a.get("title", ""),
                    a.get("severity", ""),
                    occ_count,
                    summary_text,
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
    *,
    weeks_end_row: int = 20,
    shifts_start_row: int = 19,
    dow_shifts_start_row: int = 8,
) -> list[list[Any]]:
    """Build the Dashboard tab driven by live cross-tab Google Sheets formulas."""
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(timezone.utc).astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")
    cal = (overview or {}).get("calibration") or {}
    rolling_mpg = (overview or {}).get("rolling_tank_mpg")
    dow_shifts_end_row = dow_shifts_start_row + 6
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
        ["Avg Weekly Net $/hr", f"=IFERROR(AVERAGE('Shifts & Weeks'!$M$3:$M${weeks_end_row}),0)", "Shifts & Weeks"],
        [
            "Overall $/mi (Excl. Incentives)",
            f"=IFERROR(SUMIFS('Shifts & Weeks'!$M${shifts_start_row}:$M$500, 'Shifts & Weeks'!$O${shifts_start_row}:$O$500, \">0\")/SUM('Shifts & Weeks'!$O${shifts_start_row}:$O$500),0)",
            "Order earnings / shift miles",
        ],
        [
            "Avg Shift $/mi (Excl. Incentives)",
            f"=IFERROR(AVERAGE('Shifts & Weeks'!$P${shifts_start_row}:$P$500),0)",
            "Shifts with mileage",
        ],
        [
            "Best Time-of-Day Block ($/mi)",
            "=IFERROR(INDEX('Tip Metrics'!$A$4:$A$9, MATCH(MAX('Tip Metrics'!$J$4:$J$9), 'Tip Metrics'!$J$4:$J$9, 0)), \"--\")",
            "Tip Metrics",
        ],
        [
            "Best Day of Week (Avg Tip $)",
            "=IF(MAX('Tip Metrics'!$I$18:$I$24)>0, INDEX('Tip Metrics'!$A$18:$A$24, MATCH(MAX('Tip Metrics'!$I$18:$I$24), 'Tip Metrics'!$I$18:$I$24, 0)), \"--\")",
            "Tip Metrics (Mon-Sun)",
        ],
        [
            "Best Day of Week (Total Tips $)",
            "=IF(MAX('Tip Metrics'!$F$18:$F$24)>0, INDEX('Tip Metrics'!$A$18:$A$24, MATCH(MAX('Tip Metrics'!$F$18:$F$24), 'Tip Metrics'!$F$18:$F$24, 0)), \"--\")",
            "Tip Metrics (Mon-Sun)",
        ],
        [
            "Best Day of Week ($/mi)",
            "=IF(MAX('Tip Metrics'!$O$18:$O$24)>0, INDEX('Tip Metrics'!$A$18:$A$24, MATCH(MAX('Tip Metrics'!$O$18:$O$24), 'Tip Metrics'!$O$18:$O$24, 0)), \"--\")",
            "Tip Metrics (Mon-Sun)",
        ],
        [
            "Best Day of Week (Net $/hr)",
            f"=IF(MAX('Shifts & Weeks'!$P${dow_shifts_start_row}:$P${dow_shifts_end_row})>0, INDEX('Shifts & Weeks'!$A${dow_shifts_start_row}:$A${dow_shifts_end_row}, MATCH(MAX('Shifts & Weeks'!$P${dow_shifts_start_row}:$P${dow_shifts_end_row}), 'Shifts & Weeks'!$P${dow_shifts_start_row}:$P${dow_shifts_end_row}, 0)), \"--\")",
            "Shifts & Weeks (Mon-Sun)",
        ],
        ["Total IRS Mileage Deduction ($)", f"=SUM('Shifts & Weeks'!$O$3:$O${weeks_end_row})", "Shifts & Weeks"],
        ["Total Est. Tax Reserve ($)", f"=SUM('Shifts & Weeks'!$P$3:$P${weeks_end_row})", "Shifts & Weeks"],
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


def _grid_range(
    sheet_id: int,
    start_row: int,
    end_row: int,
    start_col: int,
    end_col: int,
) -> dict[str, int]:
    return {
        "sheetId": sheet_id,
        "startRowIndex": start_row,
        "endRowIndex": end_row,
        "startColumnIndex": start_col,
        "endColumnIndex": end_col,
    }


def _repeat_cell(
    sheet_id: int,
    start_row: int,
    end_row: int,
    start_col: int,
    end_col: int,
    cell_format: dict[str, Any],
    fields: str,
) -> dict[str, Any]:
    return {
        "repeatCell": {
            "range": _grid_range(sheet_id, start_row, end_row, start_col, end_col),
            "cell": {"userEnteredFormat": cell_format},
            "fields": fields,
        }
    }


def _num_fmt_req(
    sheet_id: int,
    start_row: int,
    end_row: int,
    start_col: int,
    end_col: int,
    pattern: str,
    fmt_type: str = "NUMBER",
) -> dict[str, Any]:
    return _repeat_cell(
        sheet_id,
        start_row,
        end_row,
        start_col,
        end_col,
        {"numberFormat": {"type": fmt_type, "pattern": pattern}},
        "userEnteredFormat.numberFormat",
    )


def _rgb(r: float, g: float, b: float) -> dict[str, float]:
    return {"red": r, "green": g, "blue": b}


def _chart_spec(
    *,
    title: str,
    chart_type: str,
    domain_range: dict[str, int],
    series_defs: list[dict[str, Any]],
    bottom_title: str = "",
    left_title: str = "",
    right_title: str | None = None,
    header_count: int = 1,
) -> dict[str, Any]:
    axes: list[dict[str, Any]] = [
        {
            "position": "BOTTOM_AXIS",
            "title": bottom_title,
            "format": {"fontFamily": "Roboto"},
            "viewWindowOptions": {},
        },
        {
            "position": "LEFT_AXIS",
            "title": left_title,
            "format": {"fontFamily": "Roboto"},
            "viewWindowOptions": {},
        },
    ]
    if right_title is not None:
        axes.append(
            {
                "position": "RIGHT_AXIS",
                "title": right_title,
                "format": {"fontFamily": "Roboto"},
                "viewWindowOptions": {},
            }
        )

    series_list: list[dict[str, Any]] = []
    for sd in series_defs:
        entry: dict[str, Any] = {
            "series": {"sourceRange": {"sources": [sd["range"]]}},
            "targetAxis": sd.get("axis", "LEFT_AXIS"),
            "color": sd["color"],
            "colorStyle": {"rgbColor": sd["color"]},
        }
        if sd.get("type"):
            entry["type"] = sd["type"]
        series_list.append(entry)

    return {
        "title": title,
        "basicChart": {
            "chartType": chart_type,
            "legendPosition": "BOTTOM_LEGEND",
            "axis": axes,
            "domains": [{"domain": {"sourceRange": {"sources": [domain_range]}}}],
            "series": series_list,
            "headerCount": header_count,
        },
        "hiddenDimensionStrategy": "SKIP_HIDDEN_ROWS_AND_COLUMNS",
        "titleTextFormat": {"fontFamily": "Roboto"},
        "fontName": "Roboto",
    }


def _upsert_chart_requests(
    existing_by_title: dict[str, int],
    *,
    sheet_id: int,
    title: str,
    spec: dict[str, Any],
    anchor_row: int,
    anchor_col: int,
    width: int = 540,
    height: int = 320,
) -> list[dict[str, Any]]:
    overlay = {
        "anchorCell": {
            "sheetId": sheet_id,
            "rowIndex": anchor_row,
            "columnIndex": anchor_col,
        },
        "widthPixels": width,
        "heightPixels": height,
    }
    chart_id = existing_by_title.get(title)
    if chart_id is not None:
        return [
            {"updateChartSpec": {"chartId": chart_id, "spec": spec}},
            {
                "updateEmbeddedObjectPosition": {
                    "objectId": chart_id,
                    "newPosition": {"overlayPosition": overlay},
                    "fields": "*",
                }
            },
        ]
    return [
        {
            "addChart": {
                "chart": {
                    "spec": spec,
                    "position": {"overlayPosition": overlay},
                }
            }
        }
    ]


def build_analytics_formatting_and_chart_requests(
    sheet_meta: dict[str, Any],
    *,
    dashboard_rows: list[list[Any]],
    tip_metrics_rows: list[list[Any]],
    delivery_orders_rows: list[list[Any]],
    shifts_and_weeks_rows: list[list[Any]],
) -> list[dict[str, Any]]:
    """Build Sheets batchUpdate requests for formatting new $/mi columns and upserting charts."""
    sheets_by_title: dict[str, dict[str, Any]] = {
        s["properties"]["title"]: s for s in sheet_meta.get("sheets", [])
    }
    required = ("Dashboard", "Tip Metrics", "Delivery Orders", "Shifts & Weeks")
    if not all(t in sheets_by_title for t in required):
        return []

    requests: list[dict[str, Any]] = []
    min_cols_by_tab = {
        "Dashboard": 18,
        "Tip Metrics": 32,
        "Delivery Orders": 32,
        "Shifts & Weeks": 36,
    }
    for tab, min_cols in min_cols_by_tab.items():
        props = sheets_by_title[tab]["properties"]
        cur_cols = int((props.get("gridProperties") or {}).get("columnCount") or 26)
        if cur_cols < min_cols:
            requests.append(
                {
                    "updateSheetProperties": {
                        "properties": {
                            "sheetId": int(props["sheetId"]),
                            "gridProperties": {"columnCount": min_cols},
                        },
                        "fields": "gridProperties.columnCount",
                    }
                }
            )

    dash_id = int(sheets_by_title["Dashboard"]["properties"]["sheetId"])
    tip_id = int(sheets_by_title["Tip Metrics"]["properties"]["sheetId"])
    orders_id = int(sheets_by_title["Delivery Orders"]["properties"]["sheetId"])
    shifts_id = int(sheets_by_title["Shifts & Weeks"]["properties"]["sheetId"])

    banner_fmt = {
        "backgroundColor": _rgb(0.12156863, 0.16078432, 0.21568628),
        "textFormat": {
            "foregroundColor": _rgb(1.0, 1.0, 1.0),
            "fontSize": 11,
            "bold": True,
        },
    }
    header_fmt = {
        "backgroundColor": _rgb(0.88235295, 0.9098039, 0.9372549),
        "textFormat": {
            "foregroundColor": _rgb(0.05882353, 0.08627451, 0.16470589),
            "fontSize": 10,
            "bold": True,
        },
    }
    clear_fmt = {
        "backgroundColor": _rgb(1.0, 1.0, 1.0),
        "textFormat": {
            "foregroundColor": _rgb(0.0, 0.0, 0.0),
            "fontSize": 10,
            "bold": False,
        },
    }

    # Dashboard formatting (handles shifted rows cleanly)
    dash_car_header_idx = next(
        (i for i, r in enumerate(dashboard_rows) if r and r[0] == "Car & Idle-vs.-Start KPIs"),
        23,
    )
    irs_idx = next(
        (i for i, r in enumerate(dashboard_rows) if r and r[0] == "Total IRS Mileage Deduction ($)"),
        20,
    )
    requests.append(
        _repeat_cell(
            dash_id,
            0,
            max(len(dashboard_rows) + 5, 40),
            0,
            3,
            clear_fmt,
            "userEnteredFormat(backgroundColor,textFormat,numberFormat)",
        )
    )
    requests.append(_repeat_cell(dash_id, 0, 1, 0, 3, banner_fmt, "userEnteredFormat(backgroundColor,textFormat)"))
    requests.append(_repeat_cell(dash_id, 2, 3, 0, 3, header_fmt, "userEnteredFormat(backgroundColor,textFormat)"))
    requests.append(
        _repeat_cell(
            dash_id,
            dash_car_header_idx,
            dash_car_header_idx + 1,
            0,
            3,
            header_fmt,
            "userEnteredFormat(backgroundColor,textFormat)",
        )
    )
    requests.extend(
        [
            _num_fmt_req(dash_id, 3, 5, 1, 2, "#,##0"),
            _num_fmt_req(dash_id, 5, 6, 1, 2, "0.00%"),
            _num_fmt_req(dash_id, 6, 15, 1, 2, '"$"#,##0.00', "CURRENCY"),
            _num_fmt_req(dash_id, irs_idx, irs_idx + 2, 1, 2, '"$"#,##0.00', "CURRENCY"),
            _num_fmt_req(dash_id, dash_car_header_idx + 1, dash_car_header_idx + 2, 1, 2, "0.00"),
            _num_fmt_req(dash_id, dash_car_header_idx + 2, dash_car_header_idx + 3, 1, 2, "0.0000"),
            _num_fmt_req(dash_id, dash_car_header_idx + 3, dash_car_header_idx + 4, 1, 2, "0.0"),
            _num_fmt_req(dash_id, dash_car_header_idx + 4, dash_car_header_idx + 5, 1, 2, "0.00"),
            _num_fmt_req(dash_id, dash_car_header_idx + 5, dash_car_header_idx + 6, 1, 2, '"$"#,##0.00', "CURRENCY"),
            _num_fmt_req(dash_id, dash_car_header_idx + 6, dash_car_header_idx + 8, 1, 2, "0.0"),
            _num_fmt_req(dash_id, dash_car_header_idx + 8, dash_car_header_idx + 9, 1, 2, "0.00%"),
            _num_fmt_req(dash_id, dash_car_header_idx + 9, dash_car_header_idx + 10, 1, 2, "$#,##0.00", "CURRENCY"),
        ]
    )

    # Delivery Orders formatting
    orders_end_row = max(2, len(delivery_orders_rows))
    requests.extend(
        [
            _repeat_cell(orders_id, 0, 1, 0, 19, header_fmt, "userEnteredFormat(backgroundColor,textFormat)"),
            _num_fmt_req(orders_id, 1, orders_end_row, 8, 11, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(orders_id, 1, orders_end_row, 11, 12, "0.0%"),
            _num_fmt_req(orders_id, 1, orders_end_row, 17, 18, "0.00"),
            _num_fmt_req(orders_id, 1, orders_end_row, 18, 19, "$#,##0.00", "CURRENCY"),
        ]
    )

    # Tip Metrics formatting & dynamic bounds
    dow_blk_title_idx = next(
        (i for i, r in enumerate(tip_metrics_rows) if r and r[0] == "Day of Week x Time-of-Day Block"),
        29,
    )
    dow_blk_header_idx = dow_blk_title_idx + 1
    dropoff_title_idx = next(
        (i for i, r in enumerate(tip_metrics_rows) if r and r[0] == "Dropoff Area x Block x Season"),
        len(tip_metrics_rows),
    )
    dow_blk_end_row = max(dow_blk_header_idx + 1, dropoff_title_idx - 1)
    dropoff_header_idx = dropoff_title_idx + 1 if dropoff_title_idx < len(tip_metrics_rows) else len(tip_metrics_rows)
    pickup_title_idx = next(
        (i for i, r in enumerate(tip_metrics_rows) if r and r[0] == "Pickup Area x Block x Season"),
        len(tip_metrics_rows),
    )
    dropoff_end_row = max(dropoff_header_idx + 2, pickup_title_idx - 1)
    pickup_header_idx = pickup_title_idx + 1 if pickup_title_idx < len(tip_metrics_rows) else len(tip_metrics_rows)
    tip_end_row = max(len(tip_metrics_rows), dropoff_end_row)

    requests.extend(
        [
            _repeat_cell(
                tip_id,
                0,
                max(len(tip_metrics_rows) + 10, 80),
                0,
                15,
                clear_fmt,
                "userEnteredFormat(backgroundColor,textFormat,numberFormat)",
            ),
            _repeat_cell(tip_id, 0, 1, 0, 15, banner_fmt, "userEnteredFormat(backgroundColor,textFormat)"),
            _repeat_cell(tip_id, 2, 3, 0, 10, header_fmt, "userEnteredFormat(backgroundColor,textFormat)"),
            _repeat_cell(tip_id, 10, 11, 0, 10, header_fmt, "userEnteredFormat(backgroundColor,textFormat)"),
            _repeat_cell(tip_id, 16, 17, 0, 15, header_fmt, "userEnteredFormat(backgroundColor,textFormat)"),
            _repeat_cell(tip_id, 25, 26, 0, 15, header_fmt, "userEnteredFormat(backgroundColor,textFormat)"),
            _repeat_cell(tip_id, dow_blk_header_idx, dow_blk_header_idx + 1, 0, 15, header_fmt, "userEnteredFormat(backgroundColor,textFormat)"),
            # Block & Season formats
            _num_fmt_req(tip_id, 3, 9, 1, 3, "#,##0"),
            _num_fmt_req(tip_id, 3, 9, 3, 4, "0.0%"),
            _num_fmt_req(tip_id, 3, 9, 4, 7, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(tip_id, 3, 9, 7, 8, "0.0%"),
            _num_fmt_req(tip_id, 3, 9, 8, 9, "0.00"),
            _num_fmt_req(tip_id, 3, 9, 9, 10, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(tip_id, 11, 15, 1, 3, "#,##0"),
            _num_fmt_req(tip_id, 11, 15, 3, 4, "0.0%"),
            _num_fmt_req(tip_id, 11, 15, 4, 7, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(tip_id, 11, 15, 7, 8, "0.0%"),
            _num_fmt_req(tip_id, 11, 15, 8, 9, "0.00"),
            _num_fmt_req(tip_id, 11, 15, 9, 10, "$#,##0.00", "CURRENCY"),
            # Day of Week (17..24) & Day Type (26..28) 15-col formats
            _num_fmt_req(tip_id, 17, 24, 1, 3, "#,##0"),
            _num_fmt_req(tip_id, 17, 24, 3, 4, "0.0%"),
            _num_fmt_req(tip_id, 17, 24, 4, 12, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(tip_id, 17, 24, 12, 13, "0.0%"),
            _num_fmt_req(tip_id, 17, 24, 13, 14, "0.00"),
            _num_fmt_req(tip_id, 17, 24, 14, 15, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(tip_id, 26, 28, 1, 3, "#,##0"),
            _num_fmt_req(tip_id, 26, 28, 3, 4, "0.0%"),
            _num_fmt_req(tip_id, 26, 28, 4, 12, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(tip_id, 26, 28, 12, 13, "0.0%"),
            _num_fmt_req(tip_id, 26, 28, 13, 14, "0.00"),
            _num_fmt_req(tip_id, 26, 28, 14, 15, "$#,##0.00", "CURRENCY"),
        ]
    )
    if dow_blk_end_row > dow_blk_header_idx + 1:
        requests.extend(
            [
                _num_fmt_req(tip_id, dow_blk_header_idx + 1, dow_blk_end_row, 2, 4, "#,##0"),
                _num_fmt_req(tip_id, dow_blk_header_idx + 1, dow_blk_end_row, 4, 5, "0.0%"),
                _num_fmt_req(tip_id, dow_blk_header_idx + 1, dow_blk_end_row, 5, 12, "$#,##0.00", "CURRENCY"),
                _num_fmt_req(tip_id, dow_blk_header_idx + 1, dow_blk_end_row, 12, 13, "0.0%"),
                _num_fmt_req(tip_id, dow_blk_header_idx + 1, dow_blk_end_row, 13, 14, "0.00"),
                _num_fmt_req(tip_id, dow_blk_header_idx + 1, dow_blk_end_row, 14, 15, "$#,##0.00", "CURRENCY"),
            ]
        )
    if dropoff_header_idx < len(tip_metrics_rows):
        requests.extend(
            [
                _repeat_cell(tip_id, dropoff_header_idx, dropoff_header_idx + 1, 0, 15, header_fmt, "userEnteredFormat(backgroundColor,textFormat)"),
                _num_fmt_req(tip_id, dropoff_header_idx + 1, tip_end_row, 13, 14, "0.00"),
                _num_fmt_req(tip_id, dropoff_header_idx + 1, tip_end_row, 14, 15, "$#,##0.00", "CURRENCY"),
            ]
        )
    if pickup_header_idx < len(tip_metrics_rows):
        requests.append(
            _repeat_cell(tip_id, pickup_header_idx, pickup_header_idx + 1, 0, 15, header_fmt, "userEnteredFormat(backgroundColor,textFormat)")
        )

    # Shifts & Weeks formatting & dynamic bounds
    dow_shifts_title_idx = next(
        (i for i, r in enumerate(shifts_and_weeks_rows) if r and r[0] == "Live Rollup: Shifts by Day of Week"),
        5,
    )
    dow_shifts_header_idx = dow_shifts_title_idx + 1
    dow_shifts_end_row = dow_shifts_header_idx + 8
    shifts_header_idx = next(
        (i for i, r in enumerate(shifts_and_weeks_rows) if r and r[0] == "Shift Date"),
        17,
    )
    weeks_end_row = max(3, dow_shifts_title_idx - 1)
    shifts_end_row = max(shifts_header_idx + 2, len(shifts_and_weeks_rows))
    requests.extend(
        [
            _repeat_cell(
                shifts_id,
                0,
                max(shifts_end_row + 10, 60),
                0,
                21,
                clear_fmt,
                "userEnteredFormat(backgroundColor,textFormat,numberFormat)",
            ),
            _repeat_cell(shifts_id, 1, 2, 0, 19, header_fmt, "userEnteredFormat(backgroundColor,textFormat)"),
            _repeat_cell(shifts_id, dow_shifts_header_idx, dow_shifts_header_idx + 1, 0, 17, header_fmt, "userEnteredFormat(backgroundColor,textFormat)"),
            _repeat_cell(shifts_id, shifts_header_idx, shifts_header_idx + 1, 0, 21, header_fmt, "userEnteredFormat(backgroundColor,textFormat)"),
            # Weekly P&L formats
            _num_fmt_req(shifts_id, 2, weeks_end_row, 3, 4, "0.00"),
            _num_fmt_req(shifts_id, 2, weeks_end_row, 4, 8, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(shifts_id, 2, weeks_end_row, 8, 10, "0.00"),
            _num_fmt_req(shifts_id, 2, weeks_end_row, 10, 16, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(shifts_id, 2, weeks_end_row, 17, 19, "$#,##0.00", "CURRENCY"),
            # Shifts by Day of Week formats (cols 0..16)
            _num_fmt_req(shifts_id, dow_shifts_header_idx + 1, dow_shifts_end_row, 1, 2, "#,##0"),
            _num_fmt_req(shifts_id, dow_shifts_header_idx + 1, dow_shifts_end_row, 2, 3, "0.00"),
            _num_fmt_req(shifts_id, dow_shifts_header_idx + 1, dow_shifts_end_row, 3, 4, "#,##0"),
            _num_fmt_req(shifts_id, dow_shifts_header_idx + 1, dow_shifts_end_row, 4, 5, "0.00"),
            _num_fmt_req(shifts_id, dow_shifts_header_idx + 1, dow_shifts_end_row, 5, 9, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(shifts_id, dow_shifts_header_idx + 1, dow_shifts_end_row, 9, 10, "0.0%"),
            _num_fmt_req(shifts_id, dow_shifts_header_idx + 1, dow_shifts_end_row, 10, 12, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(shifts_id, dow_shifts_header_idx + 1, dow_shifts_end_row, 12, 13, "0.00"),
            _num_fmt_req(shifts_id, dow_shifts_header_idx + 1, dow_shifts_end_row, 13, 17, "$#,##0.00", "CURRENCY"),
            # Individual Shifts formats (cols 0..20)
            _num_fmt_req(shifts_id, shifts_header_idx + 1, shifts_end_row, 3, 4, "0.00"),
            _num_fmt_req(shifts_id, shifts_header_idx + 1, shifts_end_row, 5, 6, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(shifts_id, shifts_header_idx + 1, shifts_end_row, 6, 9, "0.00"),
            _num_fmt_req(shifts_id, shifts_header_idx + 1, shifts_end_row, 9, 12, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(shifts_id, shifts_header_idx + 1, shifts_end_row, 12, 14, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(shifts_id, shifts_header_idx + 1, shifts_end_row, 14, 15, "0.00"),
            _num_fmt_req(shifts_id, shifts_header_idx + 1, shifts_end_row, 15, 16, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(shifts_id, shifts_header_idx + 1, shifts_end_row, 18, 20, "$#,##0.00", "CURRENCY"),
            _num_fmt_req(shifts_id, shifts_header_idx + 1, shifts_end_row, 20, 21, "0.0%"),
        ]
    )

    def _existing_charts(tab_name: str) -> dict[str, int]:
        out: dict[str, int] = {}
        for ch in sheets_by_title[tab_name].get("charts") or []:
            t = (ch.get("spec") or {}).get("title")
            if t and "chartId" in ch:
                out[str(t)] = int(ch["chartId"])
        return out

    blue = _rgb(0.25882354, 0.52156866, 0.95686275)
    emerald = _rgb(0.0627451, 0.72156864, 0.5058824)
    amber = _rgb(0.9607843, 0.61960787, 0.039215688)
    violet = _rgb(0.54509807, 0.36078432, 0.9647059)

    dash_charts = _existing_charts("Dashboard")
    tip_charts = _existing_charts("Tip Metrics")
    order_charts = _existing_charts("Delivery Orders")
    shift_charts = _existing_charts("Shifts & Weeks")

    # Dashboard charts (cols E+)
    requests.extend(
        _upsert_chart_requests(
            dash_charts,
            sheet_id=dash_id,
            title="$/mi (Excl. Incentives) by Time-of-Day Block",
            spec=_chart_spec(
                title="$/mi (Excl. Incentives) by Time-of-Day Block",
                chart_type="COLUMN",
                domain_range=_grid_range(tip_id, 2, 9, 0, 1),
                series_defs=[{"range": _grid_range(tip_id, 2, 9, 9, 10), "color": emerald}],
                bottom_title="Time-of-Day Block",
                left_title="$/mi (Excl. Incentives)",
            ),
            anchor_row=2,
            anchor_col=4,
        )
    )
    requests.extend(
        _upsert_chart_requests(
            dash_charts,
            sheet_id=dash_id,
            title="Shift $/mi (Excl. Incentives) by Date",
            spec=_chart_spec(
                title="Shift $/mi (Excl. Incentives) by Date",
                chart_type="COLUMN",
                domain_range=_grid_range(shifts_id, shifts_header_idx, shifts_end_row, 0, 1),
                series_defs=[{"range": _grid_range(shifts_id, shifts_header_idx, shifts_end_row, 15, 16), "color": blue}],
                bottom_title="Shift Date",
                left_title="$/mi (Excl. Incentives)",
            ),
            anchor_row=19,
            anchor_col=4,
        )
    )
    requests.extend(
        _upsert_chart_requests(
            dash_charts,
            sheet_id=dash_id,
            title="Total Tips ($) & Avg Tip ($) by Day of Week",
            spec=_chart_spec(
                title="Total Tips ($) & Avg Tip ($) by Day of Week",
                chart_type="COMBO",
                domain_range=_grid_range(tip_id, 16, 24, 0, 1),
                series_defs=[
                    {"range": _grid_range(tip_id, 16, 24, 5, 6), "color": blue, "type": "COLUMN", "axis": "LEFT_AXIS"},
                    {"range": _grid_range(tip_id, 16, 24, 8, 9), "color": emerald, "type": "LINE", "axis": "RIGHT_AXIS"},
                ],
                bottom_title="Day of Week",
                left_title="Total Tips ($)",
                right_title="Avg Tip ($)",
            ),
            anchor_row=2,
            anchor_col=10,
        )
    )
    requests.extend(
        _upsert_chart_requests(
            dash_charts,
            sheet_id=dash_id,
            title="Shift Net $/hr & Hours by Day of Week",
            spec=_chart_spec(
                title="Shift Net $/hr & Hours by Day of Week",
                chart_type="COMBO",
                domain_range=_grid_range(shifts_id, dow_shifts_header_idx, dow_shifts_end_row, 0, 1),
                series_defs=[
                    {"range": _grid_range(shifts_id, dow_shifts_header_idx, dow_shifts_end_row, 15, 16), "color": emerald, "type": "COLUMN", "axis": "LEFT_AXIS"},
                    {"range": _grid_range(shifts_id, dow_shifts_header_idx, dow_shifts_end_row, 2, 3), "color": amber, "type": "LINE", "axis": "RIGHT_AXIS"},
                ],
                bottom_title="Day of Week",
                left_title="Net $/hr",
                right_title="Hours",
            ),
            anchor_row=19,
            anchor_col=10,
        )
    )

    # Tip Metrics charts (cols Q+)
    requests.extend(
        _upsert_chart_requests(
            tip_charts,
            sheet_id=tip_id,
            title="Orders vs. Avg Tip ($) by Time-of-Day Block",
            spec=_chart_spec(
                title="Orders vs. Avg Tip ($) by Time-of-Day Block",
                chart_type="COMBO",
                domain_range=_grid_range(tip_id, 2, 9, 0, 1),
                series_defs=[
                    {"range": _grid_range(tip_id, 2, 9, 1, 2), "color": blue, "type": "COLUMN", "axis": "LEFT_AXIS"},
                    {"range": _grid_range(tip_id, 2, 9, 5, 6), "color": emerald, "type": "LINE", "axis": "RIGHT_AXIS"},
                ],
                bottom_title="Time-of-Day Block",
                left_title="Order Count",
                right_title="Avg Tip ($)",
            ),
            anchor_row=1,
            anchor_col=16,
        )
    )
    requests.extend(
        _upsert_chart_requests(
            tip_charts,
            sheet_id=tip_id,
            title="$/mi (Excl. Incentives) & GPS Miles by Time-of-Day Block",
            spec=_chart_spec(
                title="$/mi (Excl. Incentives) & GPS Miles by Time-of-Day Block",
                chart_type="COMBO",
                domain_range=_grid_range(tip_id, 2, 9, 0, 1),
                series_defs=[
                    {"range": _grid_range(tip_id, 2, 9, 9, 10), "color": emerald, "type": "COLUMN", "axis": "LEFT_AXIS"},
                    {"range": _grid_range(tip_id, 2, 9, 8, 9), "color": amber, "type": "LINE", "axis": "RIGHT_AXIS"},
                ],
                bottom_title="Time-of-Day Block",
                left_title="$/mi (Excl. Incentives)",
                right_title="GPS Miles",
            ),
            anchor_row=1,
            anchor_col=22,
        )
    )
    requests.extend(
        _upsert_chart_requests(
            tip_charts,
            sheet_id=tip_id,
            title="Orders vs. Avg Tip ($) by Day of Week",
            spec=_chart_spec(
                title="Orders vs. Avg Tip ($) by Day of Week",
                chart_type="COMBO",
                domain_range=_grid_range(tip_id, 16, 24, 0, 1),
                series_defs=[
                    {"range": _grid_range(tip_id, 16, 24, 1, 2), "color": blue, "type": "COLUMN", "axis": "LEFT_AXIS"},
                    {"range": _grid_range(tip_id, 16, 24, 8, 9), "color": emerald, "type": "LINE", "axis": "RIGHT_AXIS"},
                ],
                bottom_title="Day of Week",
                left_title="Order Count",
                right_title="Avg Tip ($)",
            ),
            anchor_row=18,
            anchor_col=16,
        )
    )
    requests.extend(
        _upsert_chart_requests(
            tip_charts,
            sheet_id=tip_id,
            title="Total Tips ($) & $/mi (Excl. Incentives) by Day of Week",
            spec=_chart_spec(
                title="Total Tips ($) & $/mi (Excl. Incentives) by Day of Week",
                chart_type="COMBO",
                domain_range=_grid_range(tip_id, 16, 24, 0, 1),
                series_defs=[
                    {"range": _grid_range(tip_id, 16, 24, 5, 6), "color": violet, "type": "COLUMN", "axis": "LEFT_AXIS"},
                    {"range": _grid_range(tip_id, 16, 24, 14, 15), "color": emerald, "type": "LINE", "axis": "RIGHT_AXIS"},
                ],
                bottom_title="Day of Week",
                left_title="Total Tips ($)",
                right_title="$/mi (Excl. Incentives)",
            ),
            anchor_row=18,
            anchor_col=22,
        )
    )
    requests.extend(
        _upsert_chart_requests(
            tip_charts,
            sheet_id=tip_id,
            title="Dropoff Area Volume vs. Avg Tip ($)",
            spec=_chart_spec(
                title="Dropoff Area Volume vs. Avg Tip ($)",
                chart_type="SCATTER",
                domain_range=_grid_range(tip_id, dropoff_header_idx, dropoff_end_row, 3, 4),
                series_defs=[{"range": _grid_range(tip_id, dropoff_header_idx, dropoff_end_row, 6, 7), "color": emerald}],
                bottom_title="Orders in Area/Block",
                left_title="Avg Tip ($)",
            ),
            anchor_row=35,
            anchor_col=16,
            height=340,
        )
    )
    requests.extend(
        _upsert_chart_requests(
            tip_charts,
            sheet_id=tip_id,
            title="Dropoff Area: GPS Miles vs. $/mi (Excl. Incentives)",
            spec=_chart_spec(
                title="Dropoff Area: GPS Miles vs. $/mi (Excl. Incentives)",
                chart_type="SCATTER",
                domain_range=_grid_range(tip_id, dropoff_header_idx, dropoff_end_row, 13, 14),
                series_defs=[{"range": _grid_range(tip_id, dropoff_header_idx, dropoff_end_row, 14, 15), "color": violet}],
                bottom_title="GPS Miles",
                left_title="$/mi (Excl. Incentives)",
            ),
            anchor_row=35,
            anchor_col=22,
            height=340,
        )
    )

    # Delivery Orders charts (cols U+)
    requests.extend(
        _upsert_chart_requests(
            order_charts,
            sheet_id=orders_id,
            title="Uber Base Fare ($) vs. Customer Tip ($)",
            spec=_chart_spec(
                title="Uber Base Fare ($) vs. Customer Tip ($)",
                chart_type="SCATTER",
                domain_range=_grid_range(orders_id, 0, orders_end_row, 8, 9),
                series_defs=[{"range": _grid_range(orders_id, 0, orders_end_row, 9, 10), "color": blue}],
                bottom_title="Base Fare ($)",
                left_title="Customer Tip ($)",
            ),
            anchor_row=1,
            anchor_col=20,
            width=560,
            height=340,
        )
    )
    requests.extend(
        _upsert_chart_requests(
            order_charts,
            sheet_id=orders_id,
            title="Order Distance (mi) vs. $/mi (Excl. Incentives)",
            spec=_chart_spec(
                title="Order Distance (mi) vs. $/mi (Excl. Incentives)",
                chart_type="SCATTER",
                domain_range=_grid_range(orders_id, 0, orders_end_row, 17, 18),
                series_defs=[{"range": _grid_range(orders_id, 0, orders_end_row, 18, 19), "color": emerald}],
                bottom_title="Order Distance (mi)",
                left_title="$/mi (Excl. Incentives)",
            ),
            anchor_row=19,
            anchor_col=20,
            width=560,
            height=340,
        )
    )

    # Shifts & Weeks charts (cols W+, index >= 22 so cols A-U stay clear)
    requests.extend(
        _upsert_chart_requests(
            shift_charts,
            sheet_id=shifts_id,
            title="Shift $/mi (Excl. Incentives) by Date",
            spec=_chart_spec(
                title="Shift $/mi (Excl. Incentives) by Date",
                chart_type="COLUMN",
                domain_range=_grid_range(shifts_id, shifts_header_idx, shifts_end_row, 0, 1),
                series_defs=[{"range": _grid_range(shifts_id, shifts_header_idx, shifts_end_row, 15, 16), "color": blue}],
                bottom_title="Shift Date",
                left_title="$/mi (Excl. Incentives)",
            ),
            anchor_row=1,
            anchor_col=22,
        )
    )
    requests.extend(
        _upsert_chart_requests(
            shift_charts,
            sheet_id=shifts_id,
            title="Weekly $/mi (Excl. Incentives) & Tax Miles",
            spec=_chart_spec(
                title="Weekly $/mi (Excl. Incentives) & Tax Miles",
                chart_type="COMBO",
                domain_range=_grid_range(shifts_id, 1, weeks_end_row, 0, 1),
                series_defs=[
                    {"range": _grid_range(shifts_id, 1, weeks_end_row, 18, 19), "color": emerald, "type": "COLUMN", "axis": "LEFT_AXIS"},
                    {"range": _grid_range(shifts_id, 1, weeks_end_row, 8, 9), "color": amber, "type": "LINE", "axis": "RIGHT_AXIS"},
                ],
                bottom_title="Week Start",
                left_title="$/mi (Excl. Incentives)",
                right_title="Tax Miles",
            ),
            anchor_row=1,
            anchor_col=28,
        )
    )
    requests.extend(
        _upsert_chart_requests(
            shift_charts,
            sheet_id=shifts_id,
            title="Shift Base ($) & Tips ($) by Day of Week",
            spec=_chart_spec(
                title="Shift Base ($) & Tips ($) by Day of Week",
                chart_type="COLUMN",
                domain_range=_grid_range(shifts_id, dow_shifts_header_idx, dow_shifts_end_row, 0, 1),
                series_defs=[
                    {"range": _grid_range(shifts_id, dow_shifts_header_idx, dow_shifts_end_row, 6, 7), "color": blue},
                    {"range": _grid_range(shifts_id, dow_shifts_header_idx, dow_shifts_end_row, 7, 8), "color": emerald},
                ],
                bottom_title="Day of Week",
                left_title="Dollars ($)",
            ),
            anchor_row=18,
            anchor_col=22,
        )
    )
    requests.extend(
        _upsert_chart_requests(
            shift_charts,
            sheet_id=shifts_id,
            title="Shift Cash-Flow Net $/hr & Hours by Day of Week",
            spec=_chart_spec(
                title="Shift Cash-Flow Net $/hr & Hours by Day of Week",
                chart_type="COMBO",
                domain_range=_grid_range(shifts_id, dow_shifts_header_idx, dow_shifts_end_row, 0, 1),
                series_defs=[
                    {"range": _grid_range(shifts_id, dow_shifts_header_idx, dow_shifts_end_row, 15, 16), "color": emerald, "type": "COLUMN", "axis": "LEFT_AXIS"},
                    {"range": _grid_range(shifts_id, dow_shifts_header_idx, dow_shifts_end_row, 2, 3), "color": amber, "type": "LINE", "axis": "RIGHT_AXIS"},
                ],
                bottom_title="Day of Week",
                left_title="Net $/hr",
                right_title="Hours",
            ),
            anchor_row=18,
            anchor_col=28,
        )
    )
    requests.extend(
        _upsert_chart_requests(
            shift_charts,
            sheet_id=shifts_id,
            title="Shift Miles vs. $/mi (Excl. Incentives)",
            spec=_chart_spec(
                title="Shift Miles vs. $/mi (Excl. Incentives)",
                chart_type="SCATTER",
                domain_range=_grid_range(shifts_id, shifts_header_idx, shifts_end_row, 14, 15),
                series_defs=[{"range": _grid_range(shifts_id, shifts_header_idx, shifts_end_row, 15, 16), "color": violet}],
                bottom_title="Shift Total Miles",
                left_title="$/mi (Excl. Incentives)",
            ),
            anchor_row=35,
            anchor_col=22,
        )
    )
    requests.extend(
        _upsert_chart_requests(
            shift_charts,
            sheet_id=shifts_id,
            title="Shift Duration (hrs) vs. Net $/hr",
            spec=_chart_spec(
                title="Shift Duration (hrs) vs. Net $/hr",
                chart_type="SCATTER",
                domain_range=_grid_range(shifts_id, shifts_header_idx, shifts_end_row, 3, 4),
                series_defs=[{"range": _grid_range(shifts_id, shifts_header_idx, shifts_end_row, 11, 12), "color": amber}],
                bottom_title="Shift Duration (hours)",
                left_title="Cash-Flow Net $/hr",
            ),
            anchor_row=35,
            anchor_col=28,
        )
    )
    return requests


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

        if hasattr(sh, "fetch_sheet_metadata") and hasattr(sh, "batch_update"):
            meta = sh.fetch_sheet_metadata()
            reqs = build_analytics_formatting_and_chart_requests(
                meta,
                dashboard_rows=dashboard_rows,
                tip_metrics_rows=tip_metrics_rows,
                delivery_orders_rows=delivery_orders_rows,
                shifts_and_weeks_rows=shifts_and_weeks_rows,
            )
            if reqs:
                sh.batch_update({"requests": reqs})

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
        build_order_mileage_lookup,
        list_delivery_orders,
        query_order_tip_analytics,
    )

    now_utc = ensure_utc(as_of) if as_of is not None else datetime.now(timezone.utc)
    tz_name = config.vehicle.timezone

    order_miles = build_order_mileage_lookup(store=store, config=config)
    orders_payload = list_delivery_orders(
        store=store,
        config=config,
        limit=5000,
        order_miles_by_event_at=order_miles,
    )
    dropoff_analytics = query_order_tip_analytics(
        store=store,
        config=config,
        area_lens="dropoff",
        min_orders=1,
        order_miles_by_event_at=order_miles,
    )
    pickup_analytics = query_order_tip_analytics(
        store=store,
        config=config,
        area_lens="pickup",
        min_orders=1,
        order_miles_by_event_at=order_miles,
    )
    dow_block_analytics = query_order_tip_analytics(
        store=store,
        config=config,
        area_lens="dropoff",
        group_by=("day_of_week", "time_of_day_block"),
        min_orders=1,
        order_miles_by_event_at=order_miles,
    )
    earnings_summary = build_earnings_summary(
        store=store, config=config, weeks=52, include_shifts=True, as_of=now_utc
    )
    shifts_and_weeks_rows = build_shifts_and_weeks_rows(earnings_summary, tz_name=tz_name)
    dow_shifts_title_idx = next(
        (i for i, r in enumerate(shifts_and_weeks_rows) if r and r[0] == "Live Rollup: Shifts by Day of Week"),
        5,
    )
    shifts_header_idx = next(
        (i for i, r in enumerate(shifts_and_weeks_rows) if r and r[0] == "Shift Date"),
        17,
    )
    weeks_end_row = max(3, dow_shifts_title_idx - 1)
    dow_shifts_start_row = dow_shifts_title_idx + 3
    shifts_start_row = shifts_header_idx + 2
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
        dashboard_rows=build_analytics_dashboard_rows(
            overview=overview,
            tz_name=tz_name,
            weeks_end_row=weeks_end_row,
            shifts_start_row=shifts_start_row,
            dow_shifts_start_row=dow_shifts_start_row,
        ),
        tip_metrics_rows=build_tip_metrics_rows(
            dropoff_analytics=dropoff_analytics,
            pickup_analytics=pickup_analytics,
            tz_name=tz_name,
            dow_block_analytics=dow_block_analytics,
        ),
        delivery_orders_rows=build_delivery_orders_rows(orders_payload, tz_name=tz_name),
        shifts_and_weeks_rows=shifts_and_weeks_rows,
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

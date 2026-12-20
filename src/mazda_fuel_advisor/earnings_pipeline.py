"""Orchestration pipeline for importing Uber Eats PDFs, computing reports, and syncing."""

from __future__ import annotations

import argparse
import asyncio
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence
from zoneinfo import ZoneInfo

from pypdf.errors import PdfReadError

from mazda_fuel_advisor.config import AppConfig, RuntimeSettings, load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.earnings_analytics import (
    compute_dynamic_hourly_time_value,
    compute_weekly_earnings_report,
)
from mazda_fuel_advisor.earnings_pdf import parse_uber_statement_pdf
from mazda_fuel_advisor.models import (
    EarningsImportBatchResult,
    EarningsImportFileResult,
    ManualShiftMileage,
    ParsedWeeklyStatement,
    WeeklyEarningsReport,
    ensure_utc,
)
from mazda_fuel_advisor.notifier import (
    Notifier,
    NtfyNotifier,
    build_weekly_earnings_notification,
)
from mazda_fuel_advisor.order_tagging import (
    NominatimReverseGeocoderAdapter,
    ReverseGeocoder,
    enrich_order_tags,
)
from mazda_fuel_advisor.sheets_sync import (
    GoogleSheetsWeeklyEarningsSync,
    NoOpWeeklyEarningsSync,
    WeeklyEarningsSyncAdapter,
)


def compute_report_for_statement(
    statement: ParsedWeeklyStatement,
    store: FuelAdvisorStore,
    config: AppConfig,
) -> WeeklyEarningsReport:
    """Load bracketing refuels and telemetry for a statement and compute its P&L report."""
    refuels = store.get_refuels_between()
    odo_refuels = sorted(
        (r for r in refuels if r.odometer is not None),
        key=lambda r: r.timestamp,
    )

    win_start = statement.period_start_utc - timedelta(hours=2)
    win_end = statement.period_end_utc + timedelta(hours=2)

    prev_odo = max(
        (r.timestamp for r in odo_refuels if r.timestamp <= statement.period_start_utc),
        default=None,
    )
    next_odo = min(
        (r.timestamp for r in odo_refuels if r.timestamp >= statement.period_end_utc),
        default=None,
    )
    if prev_odo is not None:
        win_start = min(win_start, prev_odo)
    if next_odo is not None:
        win_end = max(win_end, next_odo)

    telemetry = store.get_telemetry_between(win_start, win_end, include_stale=False)
    companion_samples = store.get_companion_samples_between(win_start, win_end)
    tz = ZoneInfo(config.vehicle.timezone)
    start_date = (statement.period_start_utc.astimezone(tz).date() - timedelta(days=1)).isoformat()
    end_date = (statement.period_end_utc.astimezone(tz).date() + timedelta(days=1)).isoformat()
    manual_mileage = store.get_manual_shift_mileage_between(start_date, end_date)
    return compute_weekly_earnings_report(
        statement=statement,
        telemetry=telemetry,
        refuels=refuels,
        config=config,
        manual_mileage=manual_mileage,
        companion_samples=companion_samples,
    )


def resolve_hourly_time_value(
    store: FuelAdvisorStore,
    config: AppConfig,
    as_of: datetime | None = None,
) -> float:
    """Resolve effective $/hr from recent imported earnings or static fallback."""
    if not config.earnings.dynamic_time_value.enabled:
        return config.ranking.hourly_time_value_usd
    statements = store.list_weekly_statements(limit=4)
    if not statements:
        return config.ranking.hourly_time_value_usd
    reports = [
        compute_report_for_statement(stmt, store=store, config=config)
        for stmt in statements
    ]
    ref_now = ensure_utc(as_of) if as_of is not None else datetime.now(timezone.utc)
    return compute_dynamic_hourly_time_value(reports, as_of=ref_now, config=config)


def _collect_pdf_paths(target: Path) -> list[Path]:
    if not target.exists():
        raise FileNotFoundError(f"Earnings path does not exist: {target}")
    if target.is_file():
        return [target]
    pdfs = [
        p
        for p in target.iterdir()
        if p.is_file() and p.suffix.lower() == ".pdf"
    ]
    pdfs.sort(key=lambda p: (p.stat().st_mtime, p.name.lower()))
    return pdfs


async def import_earnings_path(
    target: str | Path,
    store: FuelAdvisorStore,
    config: AppConfig,
    sheets_sync: WeeklyEarningsSyncAdapter | None = None,
    notifier: Notifier | None = None,
    notify: bool = False,
    resync_sheets: bool = False,
    as_of: datetime | None = None,
    enrich_tags: bool = False,
    geocoder: ReverseGeocoder | None = None,
) -> EarningsImportBatchResult:
    """Scan a PDF file or directory, upsert statements, compute reports, and sync/notify."""
    target_path = Path(target)
    pdf_paths = _collect_pdf_paths(target_path)
    sync_adapter = sheets_sync or NoOpWeeklyEarningsSync()

    results: list[EarningsImportFileResult] = []
    inserted = 0
    updated = 0
    skipped = 0
    superseded = 0
    errors = 0

    parsed_candidates: list[tuple[Path, ParsedWeeklyStatement, float]] = []
    for pdf_path in pdf_paths:
        try:
            parsed = parse_uber_statement_pdf(
                pdf_path, tz_name=config.vehicle.timezone
            )
            parsed_candidates.append((pdf_path, parsed, pdf_path.stat().st_mtime))
        except (ValueError, PdfReadError, OSError) as exc:
            errors += 1
            results.append(
                EarningsImportFileResult(
                    filename=pdf_path.name,
                    status="error",
                    error=str(exc),
                )
            )

    best_per_week: dict[str, tuple[Path, ParsedWeeklyStatement, float]] = {}
    for item in parsed_candidates:
        wk = item[1].week_start_local
        cur = best_per_week.get(wk)
        if cur is None:
            best_per_week[wk] = item
        else:
            key_new = (item[1].period_end_utc, len(item[1].transactions), item[2])
            key_cur = (cur[1].period_end_utc, len(cur[1].transactions), cur[2])
            if key_new > key_cur:
                best_per_week[wk] = item

    for pdf_path, parsed, _ in parsed_candidates:
        winner = best_per_week[parsed.week_start_local][0]
        if pdf_path != winner:
            superseded += 1
            results.append(
                EarningsImportFileResult(
                    filename=pdf_path.name,
                    status="skipped_superseded",
                    week_start_local=parsed.week_start_local,
                )
            )
            continue

        status = store.upsert_weekly_statement(parsed)
        if status == "skipped_superseded":
            superseded += 1
            results.append(
                EarningsImportFileResult(
                    filename=pdf_path.name,
                    status="skipped_superseded",
                    week_start_local=parsed.week_start_local,
                )
            )
            continue

        if status == "skipped_unchanged":
            skipped += 1
            synced = False
            sheets_err: str | None = None
            report: WeeklyEarningsReport | None = None
            if resync_sheets:
                report = compute_report_for_statement(parsed, store=store, config=config)
                try:
                    synced = sync_adapter.sync_weekly_report(report)
                except Exception as exc:
                    sheets_err = str(exc)
            results.append(
                EarningsImportFileResult(
                    filename=pdf_path.name,
                    status="skipped_unchanged",
                    week_start_local=parsed.week_start_local,
                    sheets_synced=synced,
                    sheets_error=sheets_err,
                    report=report,
                )
            )
            continue

        if status == "inserted":
            inserted += 1
        else:
            updated += 1

        report = compute_report_for_statement(parsed, store=store, config=config)
        synced = False
        sheets_err = None
        try:
            synced = sync_adapter.sync_weekly_report(report)
        except Exception as exc:
            sheets_err = str(exc)
        sent = False
        if notify and notifier is not None:
            payload = build_weekly_earnings_notification(report, config)
            await notifier.send(payload)
            sent = True

        results.append(
            EarningsImportFileResult(
                filename=pdf_path.name,
                status=status,
                week_start_local=parsed.week_start_local,
                sheets_synced=synced,
                sheets_error=sheets_err,
                notified=sent,
                report=report,
            )
        )

    eff_hr = resolve_hourly_time_value(store, config=config, as_of=as_of)
    if enrich_tags:
        adapter = geocoder or NominatimReverseGeocoderAdapter(
            user_agent=config.order_tagging.nominatim_user_agent,
            min_interval_seconds=config.order_tagging.nominatim_min_interval_seconds,
        )
        await enrich_order_tags(store=store, config=config, geocoder=adapter)
    return EarningsImportBatchResult(
        files_scanned=len(pdf_paths),
        inserted=inserted,
        updated=updated,
        skipped_unchanged=skipped,
        skipped_superseded=superseded,
        errors=errors,
        effective_hourly_time_value_usd=eff_hr,
        results=results,
    )


def build_earnings_summary(
    store: FuelAdvisorStore,
    config: AppConfig,
    weeks: int = 4,
    include_shifts: bool = True,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Build structured recent-weeks P&L and mileage summary for CLI and MCP."""
    statements = store.list_weekly_statements(limit=max(1, weeks))
    reports = [
        compute_report_for_statement(stmt, store=store, config=config)
        for stmt in statements
    ]
    eff_hr = resolve_hourly_time_value(store, config=config, as_of=as_of)
    payload_reports = []
    for rep in reports:
        d = rep.model_dump(mode="json")
        if not include_shifts:
            d.pop("shifts", None)
        payload_reports.append(d)

    return {
        "status": "ok" if reports else "no_earnings",
        "weeks_count": len(reports),
        "effective_hourly_time_value_usd": eff_hr,
        "reports": payload_reports,
    }


def format_weekly_report_text(report: WeeklyEarningsReport, tz_name: str = "America/New_York") -> str:
    """Format a WeeklyEarningsReport for concise terminal output."""
    tz = ZoneInfo(tz_name)
    lines = [
        f"Week {report.week_start_local} ({report.source_filename}) [{report.data_status}]:",
        f"  Shifts: {report.shift_count} | Deliveries: {report.delivery_count} ({report.dispatch_count} dispatches) | Active Hrs: {report.active_hours:.2f}",
        f"  Gross: ${report.gross_earnings_usd:.2f} (Base ${report.base_fare_usd:.2f} + Tip ${report.tip_usd:.2f}) | OIP: -${report.oip_insurance_usd:.2f}",
        f"  Cash-Flow Net: ${report.cash_flow_net_usd:.2f} (${report.cash_flow_net_per_hr:.2f}/hr)",
    ]
    if report.tax_deductible_miles is not None:
        if report.has_telemetry:
            lines.append(
                f"  GPS Miles -> Active: {report.active_delivery_miles:.2f}, Deadhead: {report.in_shift_deadhead_miles:.2f}, "
                f"Bookends: {report.shift_bookend_miles:.2f}, Personal: {report.personal_miles:.2f} "
                f"(Tax-deductible: {report.tax_deductible_miles:.2f}, Biz%: {report.business_use_pct}%)"
            )
        else:
            oip_note = (
                f" | Unlogged shifts OIP Ref: ~{report.oip_estimated_miles:.1f} mi"
                if report.oip_estimated_miles is not None
                else ""
            )
            lines.append(
                f"  Delivery Miles: {report.tax_deductible_miles:.2f} (manual){oip_note}"
            )
        lines.append(
            f"  Net Fuel: ${report.net_fuel_cost_usd:.2f} | Wear: ${report.wear_cost_usd:.2f} | "
            f"Economic Net: ${report.economic_net_usd:.2f}"
        )
        lines.append(
            f"  IRS Mileage Ded. (@ ${report.irs_rate_per_mile_usd:.3f}/mi): ${report.irs_mileage_deduction_usd:.2f} | "
            f"Schedule C Net: ${report.schedule_c_net_profit_usd:.2f} | Est. Tax Reserve: ${report.estimated_tax_reserve_usd:.2f}"
        )
    else:
        oip_ref = (
            f" | OIP Ref Est: ~{report.oip_estimated_miles:.1f} mi (not used in tax totals)"
            if report.oip_estimated_miles is not None
            else ""
        )
        lines.append(f"  Telemetry: None logged for this period{oip_ref}")

    for s in report.shifts:
        st_l = s.start_utc.astimezone(tz).strftime("%H:%M")
        en_l = s.end_utc.astimezone(tz).strftime("%H:%M")
        mi_str = (
            f"{s.tax_deductible_miles:.1f} mi [{s.mileage_source}]"
            if s.tax_deductible_miles is not None
            else (f"~{s.oip_estimated_miles:.1f} mi OIP ref" if s.oip_estimated_miles else "no miles")
        )
        lines.append(
            f"    - Shift {s.shift_date_local} #{s.day_shift_index} ({st_l}-{en_l}): "
            f"{s.delivery_count} deliv, {s.active_hours:.2f}h, ${s.gross_earnings_usd:.2f} gross, {mi_str}"
        )
    return "\n".join(lines)


def log_shift_mileage(
    shift_date_local: str,
    miles: float,
    store: FuelAdvisorStore,
    config: AppConfig,
    shift_index: int = 1,
    source: str = "trip_odometer",
    notes: str | None = None,
    sheets_sync: WeeklyEarningsSyncAdapter | None = None,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Save manual shift mileage, recompute the matching week's report, and optionally sync."""
    parsed_date = date.fromisoformat(shift_date_local)
    tz = ZoneInfo(config.vehicle.timezone)
    local_noon = datetime(parsed_date.year, parsed_date.month, parsed_date.day, 12, 0, tzinfo=tz)
    shifted = local_noon - timedelta(hours=4)
    monday = shifted.date() - timedelta(days=shifted.weekday())
    week_start_utc = datetime(monday.year, monday.month, monday.day, 4, 0, tzinfo=tz).astimezone(timezone.utc)

    status = store.upsert_manual_shift_mileage(
        ManualShiftMileage(
            shift_date_local=shift_date_local,
            shift_index=shift_index,
            miles=miles,
            source=source,
            notes=notes,
        )
    )

    stmt = store.get_weekly_statement(week_start_utc)
    report: WeeklyEarningsReport | None = None
    synced = False
    sheets_err: str | None = None
    if stmt is not None:
        report = compute_report_for_statement(stmt, store=store, config=config)
        if sheets_sync is not None:
            try:
                synced = sheets_sync.sync_weekly_report(report)
            except Exception as exc:
                sheets_err = str(exc)

    eff_hr = resolve_hourly_time_value(store, config=config, as_of=as_of)
    return {
        "status": status,
        "shift_date_local": shift_date_local,
        "shift_index": shift_index,
        "miles": round(miles, 2),
        "sheets_synced": synced,
        "sheets_error": sheets_err,
        "effective_hourly_time_value_usd": eff_hr,
        "report": report.model_dump(mode="json") if report is not None else None,
    }


def cli_main(argv: Sequence[str] | None = None) -> None:
    """CLI entrypoint for importing Uber Eats statement PDFs."""
    parser = argparse.ArgumentParser(
        description="Import Uber Eats weekly statement PDFs into SQLite and Google Sheets."
    )
    parser.add_argument(
        "--path",
        default=None,
        help="Optional PDF file or folder path (defaults to EARNINGS_FOLDER or config.yaml).",
    )
    parser.add_argument(
        "--no-sheets",
        action="store_true",
        help="Skip syncing weekly summary rows to Google Sheets.",
    )
    parser.add_argument(
        "--resync-sheets",
        action="store_true",
        help="Re-sync already-imported (unchanged) weeks to Google Sheets.",
    )
    parser.add_argument(
        "--notify",
        action="store_true",
        help="Send an ntfy push digest for newly imported or updated weeks.",
    )
    parser.add_argument(
        "--weeks",
        type=int,
        default=4,
        help="Number of recent weeks to display in the summary (default: 4).",
    )
    parser.add_argument(
        "--enrich-tags",
        action="store_true",
        help="Enrich Delivery Order pickup/dropoff areas via spatial-cached Nominatim.",
    )
    args = parser.parse_args(argv)

    settings = RuntimeSettings()
    config = load_app_config(settings.config_path)
    target_str = args.path or settings.earnings_folder or config.earnings.folder_path

    sheets_sync: WeeklyEarningsSyncAdapter = (
        GoogleSheetsWeeklyEarningsSync(
            spreadsheet_id=settings.google_sheets_spreadsheet_id,
            credentials_path=settings.google_sheets_credentials_path,
            worksheet_name=config.earnings.sheets_worksheet_name,
        )
        if not args.no_sheets
        and settings.google_sheets_spreadsheet_id
        and settings.google_sheets_credentials_path
        else NoOpWeeklyEarningsSync()
    )
    notifier = (
        NtfyNotifier(
            base_url=settings.ntfy_base_url,
            topic=settings.ntfy_topic,
            token=settings.ntfy_token,
        )
        if args.notify and settings.ntfy_topic
        else None
    )

    store = FuelAdvisorStore(settings.db_path)
    try:
        batch = asyncio.run(
            import_earnings_path(
                target=target_str,
                store=store,
                config=config,
                sheets_sync=sheets_sync,
                notifier=notifier,
                notify=args.notify,
                resync_sheets=args.resync_sheets,
                enrich_tags=args.enrich_tags,
            )
        )
        print(
            f"Scanned {batch.files_scanned} PDF(s): "
            f"inserted={batch.inserted}, updated={batch.updated}, "
            f"skipped_unchanged={batch.skipped_unchanged}, "
            f"skipped_superseded={batch.skipped_superseded}, errors={batch.errors}"
        )
        for item in batch.results:
            extra = f" | sheets_synced={item.sheets_synced}" if item.report else ""
            s_err = f" | sheets_error={item.sheets_error}" if item.sheets_error else ""
            err = f" | error={item.error}" if item.error else ""
            print(f"  - {item.filename}: {item.status}{extra}{s_err}{err}")

        statements = store.list_weekly_statements(limit=max(1, args.weeks))
        if statements:
            print("")
            for stmt in statements:
                rep = compute_report_for_statement(stmt, store=store, config=config)
                print(format_weekly_report_text(rep, tz_name=config.vehicle.timezone))
        print(
            f"\nEffective gas-stop hourly_time_value_usd: "
            f"${batch.effective_hourly_time_value_usd:.2f}/hr"
        )
    finally:
        store.close()


def cli_log_miles_main(argv: Sequence[str] | None = None) -> None:
    """CLI entrypoint for logging manual Trip A / odometer shift mileage."""
    parser = argparse.ArgumentParser(
        description="Log manual Trip A / odometer mileage for a delivery shift."
    )
    parser.add_argument("--date", required=True, help="Local shift date (YYYY-MM-DD).")
    parser.add_argument(
        "--shift",
        type=int,
        default=1,
        help="1-based shift index on that local date (default: 1).",
    )
    parser.add_argument("--miles", type=float, required=True, help="Total shift miles.")
    parser.add_argument("--notes", default=None, help="Optional notes.")
    parser.add_argument(
        "--no-sheets",
        action="store_true",
        help="Skip syncing the updated week to Google Sheets.",
    )
    args = parser.parse_args(argv)

    settings = RuntimeSettings()
    config = load_app_config(settings.config_path)
    sheets_sync: WeeklyEarningsSyncAdapter = (
        GoogleSheetsWeeklyEarningsSync(
            spreadsheet_id=settings.google_sheets_spreadsheet_id,
            credentials_path=settings.google_sheets_credentials_path,
            worksheet_name=config.earnings.sheets_worksheet_name,
        )
        if not args.no_sheets
        and settings.google_sheets_spreadsheet_id
        and settings.google_sheets_credentials_path
        else NoOpWeeklyEarningsSync()
    )
    store = FuelAdvisorStore(settings.db_path)
    try:
        res = log_shift_mileage(
            shift_date_local=args.date,
            miles=args.miles,
            store=store,
            config=config,
            shift_index=args.shift,
            notes=args.notes,
            sheets_sync=sheets_sync,
        )
        print(
            f"Shift {res['shift_date_local']} #{res['shift_index']}: "
            f"{res['miles']:.1f} mi ({res['status']}) | sheets_synced={res['sheets_synced']}"
        )
        if res.get("sheets_error"):
            print(f"  sheets_error={res['sheets_error']}")
        if res.get("report"):
            rep = WeeklyEarningsReport.model_validate(res["report"])
            print("")
            print(format_weekly_report_text(rep, tz_name=config.vehicle.timezone))
        print(
            f"\nEffective gas-stop hourly_time_value_usd: "
            f"${res['effective_hourly_time_value_usd']:.2f}/hr"
        )
    finally:
        store.close()

"""Tests for earnings import pipeline, folder scanning, Sheets sync, and ntfy digest (Seam 4)."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mazda_fuel_advisor.config import load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.earnings_pipeline import build_earnings_summary, import_earnings_path
from mazda_fuel_advisor.models import (
    EarningsTransaction,
    NtfyPayload,
    ParsedWeeklyStatement,
    WeeklyEarningsReport,
)


class SpyWeeklySheetsSync:
    def __init__(self) -> None:
        self.reports: list[WeeklyEarningsReport] = []

    def sync_weekly_report(self, report: WeeklyEarningsReport) -> bool:
        self.reports.append(report)
        return True


class SpyNotifier:
    def __init__(self) -> None:
        self.payloads: list[NtfyPayload] = []

    async def send(self, payload: NtfyPayload) -> None:
        self.payloads.append(payload)


def _synthetic_statement(
    pdf_path: Path,
    *,
    week_start_local: str = "2026-11-30",
    period_end_utc: datetime | None = None,
    gross: float = 105.87,
    oip: float = 1.00,
) -> ParsedWeeklyStatement:
    ws_utc = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)
    pe_utc = period_end_utc or datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
    tx_at = ws_utc + timedelta(days=1, hours=10)
    return ParsedWeeklyStatement(
        week_start_utc=ws_utc,
        week_start_local=week_start_local,
        period_start_utc=ws_utc,
        period_end_utc=pe_utc,
        starting_balance_usd=0.0,
        gross_earnings_usd=gross,
        base_fare_usd=round(gross * 0.45, 2),
        tip_usd=round(gross * 0.55, 2),
        oip_insurance_usd=oip,
        ending_balance_usd=round(gross - oip, 2),
        source_filename=pdf_path.name,
        file_sha256=hashlib.sha256(pdf_path.read_bytes()).hexdigest(),
        transactions=[
            EarningsTransaction(
                processed_at=tx_at + timedelta(minutes=20),
                event_at=tx_at,
                event_type="delivery",
                raw_label="Delivery",
                earnings_usd=gross,
                line_index=0,
            ),
            EarningsTransaction(
                processed_at=tx_at + timedelta(minutes=20),
                event_at=tx_at,
                event_type="oip_insurance",
                raw_label="Optional Injury Protection insurance",
                refund_expense_usd=-oip,
                line_index=1,
            ),
        ],
    )


async def test_import_earnings_folder_ignores_temp_files_and_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slice 4.2: Scans PDFs, ignores .crdownload/.tmp, reports error on bad PDF, and is idempotent."""
    folder = tmp_path / "earnings"
    folder.mkdir()
    good_pdf = folder / "statement_week1.pdf"
    good_pdf.write_bytes(b"%PDF-1.4 synthetic-week1")
    (folder / "statement_week1.pdf.crdownload").write_bytes(b"partial")
    (folder / "temp_export.tmp").write_bytes(b"temp")
    (folder / "corrupt.pdf").write_bytes(b"not a real pdf")

    def fake_parse(path: str | Path, tz_name: str = "America/New_York") -> ParsedWeeklyStatement:
        p = Path(path)
        if p.name == "corrupt.pdf":
            raise ValueError("Weekly Statement header not found")
        return _synthetic_statement(p)

    monkeypatch.setattr("mazda_fuel_advisor.earnings_pipeline.parse_uber_statement_pdf", fake_parse)

    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "pipeline.db")
    sheets = SpyWeeklySheetsSync()
    notifier = SpyNotifier()
    as_of = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)

    try:
        res1 = await import_earnings_path(
            target=folder,
            store=store,
            config=cfg,
            sheets_sync=sheets,
            notifier=notifier,
            notify=True,
            as_of=as_of,
        )
        assert res1.files_scanned == 2
        assert res1.inserted == 1
        assert res1.errors == 1
        assert len(sheets.reports) == 1
        assert sheets.reports[0].week_start_local == "2026-11-30"
        assert len(notifier.payloads) == 1
        assert "104.87" in notifier.payloads[0].title

        # Second run with unchanged file must skip without re-syncing or re-notifying
        (folder / "corrupt.pdf").unlink()
        res2 = await import_earnings_path(
            target=folder,
            store=store,
            config=cfg,
            sheets_sync=sheets,
            notifier=notifier,
            notify=True,
            as_of=as_of,
        )
        assert res2.files_scanned == 1
        assert res2.skipped_unchanged == 1
        assert res2.inserted == 0
        assert len(sheets.reports) == 1
        assert len(notifier.payloads) == 1

        summary = build_earnings_summary(store=store, config=cfg, weeks=4, as_of=as_of)
        assert summary["weeks_count"] == 1
        assert summary["reports"][0]["gross_earnings_usd"] == pytest.approx(105.87)
    finally:
        store.close()


async def test_import_records_sheets_error_gracefully_and_resyncs_on_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failing Sheets sync records sheets_error without crashing; resync_sheets=True retries."""
    sample_pdf = tmp_path / "statement_week1.pdf"
    sample_pdf.write_bytes(b"%PDF-1.4 synthetic-week1")

    monkeypatch.setattr(
        "mazda_fuel_advisor.earnings_pipeline.parse_uber_statement_pdf",
        lambda p, tz_name="America/New_York": _synthetic_statement(Path(p)),
    )

    class FailingSheetsSync:
        def sync_weekly_report(self, report: WeeklyEarningsReport) -> bool:
            raise RuntimeError("403 Forbidden")

    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "err_resync.db")
    as_of = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    try:
        res1 = await import_earnings_path(
            target=sample_pdf,
            store=store,
            config=cfg,
            sheets_sync=FailingSheetsSync(),
            as_of=as_of,
        )
        assert res1.inserted == 1
        assert res1.results[0].sheets_synced is False
        assert "403 Forbidden" in (res1.results[0].sheets_error or "")

        # Now resync_sheets=True pushes the already-imported week
        spy = SpyWeeklySheetsSync()
        res2 = await import_earnings_path(
            target=sample_pdf,
            store=store,
            config=cfg,
            sheets_sync=spy,
            resync_sheets=True,
            as_of=as_of,
        )
        assert res2.skipped_unchanged == 1
        assert res2.results[0].sheets_synced is True
        assert len(spy.reports) == 1
    finally:
        store.close()


async def test_import_folder_supersedes_older_partial_week_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keeping both older and newer exports in one folder picks newer and never flip-flops."""
    folder = tmp_path / "earn_multi"
    folder.mkdir()
    older_pdf = folder / "statement_Dec 7, 5_45 AM.pdf"
    newer_pdf = folder / "statement_Dec 8, 9_36 AM.pdf"
    older_pdf.write_bytes(b"%PDF-1.4 older")
    newer_pdf.write_bytes(b"%PDF-1.4 newer")

    def fake_parse(path: str | Path, tz_name: str = "America/New_York") -> ParsedWeeklyStatement:
        p = Path(path)
        if "older" in p.read_bytes().decode("utf-8", errors="ignore"):
            return _synthetic_statement(
                p,
                week_start_local="2026-12-07",
                period_end_utc=datetime(2026, 12, 7, 10, 45, tzinfo=timezone.utc),
                gross=45.00,
                oip=0.50,
            )
        return _synthetic_statement(
            p,
            week_start_local="2026-12-07",
            period_end_utc=datetime(2026, 12, 8, 14, 36, tzinfo=timezone.utc),
            gross=142.46,
            oip=2.30,
        )

    monkeypatch.setattr("mazda_fuel_advisor.earnings_pipeline.parse_uber_statement_pdf", fake_parse)

    cfg = load_app_config("config.example.yaml")
    store = FuelAdvisorStore(tmp_path / "multi.db")
    sheets = SpyWeeklySheetsSync()
    as_of = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    try:
        res1 = await import_earnings_path(
            target=folder, store=store, config=cfg, sheets_sync=sheets, as_of=as_of
        )
        assert res1.inserted == 1
        assert res1.skipped_superseded == 1
        assert len(sheets.reports) == 1
        assert sheets.reports[0].gross_earnings_usd == pytest.approx(142.46)

        res2 = await import_earnings_path(
            target=folder, store=store, config=cfg, sheets_sync=sheets, as_of=as_of
        )
        assert res2.inserted == 0
        assert res2.updated == 0
        assert res2.skipped_unchanged == 1
        assert res2.skipped_superseded == 1
    finally:
        store.close()

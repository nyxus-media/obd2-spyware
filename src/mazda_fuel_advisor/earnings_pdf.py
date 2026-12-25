"""Deep parser for Uber Eats weekly statement PDFs."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Sequence
from zoneinfo import ZoneInfo

from pypdf import PdfReader

from mazda_fuel_advisor.models import EarningsTransaction, ParsedWeeklyStatement

_PERIOD_RE = re.compile(
    r"([A-Za-z]{3}\s+\d{1,2},\s+\d{4}\s+\d{1,2}(?:[:\s]\d{2})?\s*[AP]M)\s*[-–—]\s*"
    r"([A-Za-z]{3}\s+\d{1,2},\s+\d{4}\s+\d{1,2}(?:[:\s]\d{2})?\s*[AP]M)"
)
_PROC_DATE_RE = re.compile(
    r"^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),\s+([A-Za-z]{3})\s+(\d{1,2})$"
)
_TIME_RE = re.compile(r"^(\d{1,2})(?:[:\s](\d{2}))?\s*([AP]M)$")
_EVENT_DT_RE = re.compile(
    r"^([A-Za-z]{3})\s+(\d{1,2})\s+(\d{1,2})(?:[:\s](\d{2}))?\s*([AP]M)$"
)
_MONEY_TOKEN_RE = re.compile(r"(-?\$[\d,]+\.\d{2})")

_MONTH_MAP = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


def _parse_money(token: str) -> float:
    return float(token.replace("$", "").replace(",", ""))


def _parse_period_dt(raw: str, tz: ZoneInfo) -> datetime:
    cleaned = " ".join(raw.strip().split())
    m = re.match(
        r"^([A-Za-z]{3})\s+(\d{1,2}),\s+(\d{4})\s+(\d{1,2})(?:[:\s](\d{2}))?\s*([AP]M)$",
        cleaned,
    )
    if not m:
        raise ValueError(f"Unrecognized statement period timestamp: {raw!r}")
    month = _MONTH_MAP[m.group(1).lower()]
    day = int(m.group(2))
    year = int(m.group(3))
    hour = int(m.group(4))
    minute = int(m.group(5) or 0)
    ampm = m.group(6).upper()
    if ampm == "PM" and hour != 12:
        hour += 12
    elif ampm == "AM" and hour == 12:
        hour = 0
    return datetime(year, month, day, hour, minute, tzinfo=tz)


def uber_week_start_local(period_start_local: datetime, tz: ZoneInfo) -> datetime:
    """Normalize any timestamp inside an Uber week to Monday 04:00 AM local time."""
    shifted = period_start_local - timedelta(hours=4)
    monday_date = shifted.date() - timedelta(days=shifted.weekday())
    return datetime(monday_date.year, monday_date.month, monday_date.day, 4, 0, tzinfo=tz)


_uber_week_start_local = uber_week_start_local


def _extract_labeled_amount(text: str, label_pattern: str) -> float | None:
    m = re.search(
        rf"(?im)^[ \t]*{label_pattern}[ \t]+(-?\$[\d,]+\.\d{{2}})[ \t]*$",
        text,
    )
    return _parse_money(m.group(1)) if m else None


def _resolve_year(month: int, period_start_local: datetime, period_end_local: datetime) -> int:
    if period_start_local.year == period_end_local.year:
        return period_start_local.year
    # Cross-year statement (e.g., Dec 28, 2026 - Jan 4, 2027)
    if month >= period_start_local.month:
        return period_start_local.year
    return period_end_local.year


def _build_local_dt(
    month_abbr: str,
    day: int,
    hour_12: int,
    minute: int,
    ampm: str,
    period_start_local: datetime,
    period_end_local: datetime,
    tz: ZoneInfo,
) -> datetime:
    month = _MONTH_MAP[month_abbr.lower()]
    year = _resolve_year(month, period_start_local, period_end_local)
    hour = hour_12
    if ampm.upper() == "PM" and hour != 12:
        hour += 12
    elif ampm.upper() == "AM" and hour == 12:
        hour = 0
    return datetime(year, month, day, hour, minute, tzinfo=tz)


def _classify_event(label: str, earnings: float, refund_expense: float) -> str:
    lower = label.lower()
    if "optional injury protection" in lower:
        return "oip_insurance"
    if lower == "tip" or lower.startswith("tip "):
        return "tip"
    if lower == "delivery" or lower.startswith("delivery "):
        return "delivery"
    if any(k in lower for k in ("quest", "boost", "promotion", "promo")):
        return "promotion"
    if "adjust" in lower or refund_expense < 0:
        return "adjustment"
    return "other" if earnings == 0.0 else "delivery"


def _parse_transactions(
    pages: Sequence[str],
    period_start_local: datetime,
    period_end_local: datetime,
    tz: ZoneInfo,
) -> list[EarningsTransaction]:
    tx_lines: list[str] = []
    in_tx = False
    for page in pages:
        lines = [line.strip() for line in page.splitlines() if line.strip()]
        for idx, line in enumerate(lines):
            if line == "Transactions":
                in_tx = True
                continue
            if not in_tx:
                continue
            if line.startswith("Processed Event Your earnings"):
                continue
            if _PERIOD_RE.search(line) or line == "Weekly Statement":
                continue
            if idx == 0 and " of " in line:
                continue
            tx_lines.append(line)

    transactions: list[EarningsTransaction] = []
    i = 0
    while i < len(tx_lines):
        m_date = _PROC_DATE_RE.match(tx_lines[i])
        if not m_date:
            i += 1
            continue
        if i + 1 >= len(tx_lines):
            break
        m_time = _TIME_RE.match(tx_lines[i + 1])
        if not m_time:
            i += 1
            continue

        processed_local = _build_local_dt(
            m_date.group(1),
            int(m_date.group(2)),
            int(m_time.group(1)),
            int(m_time.group(2) or 0),
            m_time.group(3),
            period_start_local,
            period_end_local,
            tz,
        )

        j = i + 2
        label_parts: list[str] = []
        event_local: datetime | None = None
        while j < len(tx_lines):
            m_ev = _EVENT_DT_RE.match(tx_lines[j])
            if m_ev:
                event_local = _build_local_dt(
                    m_ev.group(1),
                    int(m_ev.group(2)),
                    int(m_ev.group(3)),
                    int(m_ev.group(4) or 0),
                    m_ev.group(5),
                    period_start_local,
                    period_end_local,
                    tz,
                )
                j += 1
                break
            if _PROC_DATE_RE.match(tx_lines[j]):
                break
            label_parts.append(tx_lines[j])
            j += 1

        if event_local is None:
            i += 1
            continue

        amount = 0.0
        balance: float | None = None
        if j < len(tx_lines):
            tokens = _MONEY_TOKEN_RE.findall(tx_lines[j])
            if tokens:
                amount = _parse_money(tokens[0])
                j += 1
                if j < len(tx_lines):
                    bal_tokens = _MONEY_TOKEN_RE.findall(tx_lines[j])
                    if len(bal_tokens) == 1 and not _PROC_DATE_RE.match(tx_lines[j]):
                        balance = _parse_money(bal_tokens[0])
                        j += 1

        raw_label = " ".join(label_parts).strip()
        earnings_usd = amount if amount >= 0 else 0.0
        refund_expense_usd = amount if amount < 0 else 0.0
        event_type = _classify_event(raw_label, earnings_usd, refund_expense_usd)

        transactions.append(
            EarningsTransaction(
                processed_at=processed_local.astimezone(timezone.utc),
                event_at=event_local.astimezone(timezone.utc),
                event_type=event_type,
                raw_label=raw_label,
                earnings_usd=round(earnings_usd, 2),
                refund_expense_usd=round(refund_expense_usd, 2),
                balance_usd=round(balance, 2) if balance is not None else None,
                line_index=len(transactions),
            )
        )
        i = j

    return transactions


def parse_uber_statement_pages(
    pages: Sequence[str],
    source_filename: str,
    file_sha256: str,
    tz_name: str = "America/New_York",
) -> ParsedWeeklyStatement:
    """Parse extracted text pages from an Uber Eats weekly statement PDF."""
    if not pages:
        raise ValueError(f"Statement {source_filename!r} contains no pages.")

    pages = [page.replace("\x00", ":") for page in pages]
    full_text = "\n".join(pages)
    if "Weekly Statement" not in full_text or "Weekly Summary" not in full_text:
        raise ValueError(
            f"File {source_filename!r} does not appear to be an Uber Weekly Statement."
        )

    m_period = _PERIOD_RE.search(full_text)
    if not m_period:
        raise ValueError(
            f"Could not find statement period header in {source_filename!r}."
        )

    tz = ZoneInfo(tz_name)
    period_start_local = _parse_period_dt(m_period.group(1), tz)
    period_end_local = _parse_period_dt(m_period.group(2), tz)
    week_start_local_dt = _uber_week_start_local(period_start_local, tz)

    page1 = pages[0]
    page2 = pages[1] if len(pages) > 1 else full_text
    page3 = pages[2] if len(pages) > 2 else full_text

    starting_balance = _extract_labeled_amount(
        page1, r"Starting balance at [^\n]+"
    ) or 0.0
    gross_earnings = _extract_labeled_amount(page1, r"Your earnings")
    if gross_earnings is None:
        gross_earnings = _extract_labeled_amount(page2, r"Your earnings")
    if gross_earnings is None:
        raise ValueError(f"Missing 'Your earnings' total in {source_filename!r}.")

    refunds_expenses = _extract_labeled_amount(page1, r"Refunds & Expenses")
    if refunds_expenses is None:
        refunds_expenses = _extract_labeled_amount(page3, r"Refunds & Expenses") or 0.0

    ending_balance = _extract_labeled_amount(
        page1, r"Ending balance at [^\n]+"
    )
    if ending_balance is None:
        ending_balance = round(starting_balance + gross_earnings + refunds_expenses, 2)

    base_fare = _extract_labeled_amount(page2, r"Base")
    if base_fare is None:
        base_fare = _extract_labeled_amount(page2, r"Fare") or 0.0
    tip = _extract_labeled_amount(page2, r"Tip") or 0.0
    promo_other = round(max(0.0, gross_earnings - base_fare - tip), 2)

    oip_signed = _extract_labeled_amount(
        page3, r"Optional Injury Protection\s+insurance"
    )
    oip_insurance = abs(oip_signed) if oip_signed is not None else 0.0

    transactions = _parse_transactions(
        pages=pages,
        period_start_local=period_start_local,
        period_end_local=period_end_local,
        tz=tz,
    )

    return ParsedWeeklyStatement(
        week_start_utc=week_start_local_dt.astimezone(timezone.utc),
        week_start_local=week_start_local_dt.date().isoformat(),
        period_start_utc=period_start_local.astimezone(timezone.utc),
        period_end_utc=period_end_local.astimezone(timezone.utc),
        starting_balance_usd=round(starting_balance, 2),
        gross_earnings_usd=round(gross_earnings, 2),
        base_fare_usd=round(base_fare, 2),
        tip_usd=round(tip, 2),
        promo_other_earnings_usd=promo_other,
        refunds_expenses_usd=round(refunds_expenses, 2),
        oip_insurance_usd=round(oip_insurance, 2),
        ending_balance_usd=round(ending_balance, 2),
        source_filename=source_filename,
        file_sha256=file_sha256,
        transactions=transactions,
    )


def parse_uber_statement_pdf(
    pdf_path: str | Path,
    tz_name: str = "America/New_York",
) -> ParsedWeeklyStatement:
    """Read an Uber Eats weekly statement PDF from disk and parse it."""
    path = Path(pdf_path)
    raw_bytes = path.read_bytes()
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    reader = PdfReader(str(path))
    pages = [page.extract_text() or "" for page in reader.pages]
    return parse_uber_statement_pages(
        pages=pages,
        source_filename=path.name,
        file_sha256=file_sha256,
        tz_name=tz_name,
    )

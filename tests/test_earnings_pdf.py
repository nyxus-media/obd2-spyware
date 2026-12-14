"""Tests for Uber Eats weekly statement PDF parser (Seam 1)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from mazda_fuel_advisor.earnings_pdf import (
    parse_uber_statement_pages,
    parse_uber_statement_pdf,
)

_NY = ZoneInfo("America/New_York")


def test_parse_statement_summary_and_authoritative_page2_split() -> None:
    """Slice 1.1: Summary, Uber week key, and Page 2 base/tip split override ledger mismatch."""
    pages = [
        "\n".join(
            [
                "JANE DOE 1 of 4",
                "Weekly Statement",
                "Nov 30, 2026 4 AM - Dec 7, 2026 1 AM",
                "Weekly Summary",
                "Starting balance at Mon, Nov 30, 4 00 AM $0.00",
                "Your earnings $81.32",
                "Refunds & Expenses -$0.80",
                "Ending balance at Mon, Dec 7, 1 04 AM $80.52",
            ]
        ),
        "\n".join(
            [
                "JANE DOE 2 of 4",
                "Weekly Statement",
                "Nov 30, 2026 4 AM - Dec 7, 2026 1 AM",
                "Breakdown of Your earnings",
                "Fare $46.12",
                "Base $46.12",
                "Tip $35.20",
                "Your earnings $81.32",
            ]
        ),
        "\n".join(
            [
                "JANE DOE 3 of 4",
                "Weekly Statement",
                "Nov 30, 2026 4 AM - Dec 7, 2026 1 AM",
                "Breakdown of Refunds & Expenses",
                "Expenses -$0.80",
                "Optional Injury Protection insurance -$0.80",
                "Refunds & Expenses -$0.80",
            ]
        ),
        "\n".join(
            [
                "JANE DOE 4 of 4",
                "Weekly Statement",
                "Nov 30, 2026 4 AM - Dec 7, 2026 1 AM",
                "Transactions",
                "Sun, Dec 6",
                "10 31 PM",
                "Tip",
                "Dec 6 10 07 PM",
                "$30.20 $30.20",
                "$80.52",
                "Sun, Dec 6",
                "10 31 PM",
                "Delivery",
                "Dec 6 10 07 PM",
                "$51.12 $51.12",
                "$50.32",
            ]
        ),
    ]

    parsed = parse_uber_statement_pages(
        pages=pages,
        source_filename="statement_test.pdf",
        file_sha256="a" * 64,
        tz_name="America/New_York",
    )

    assert parsed.week_start_local == "2026-11-30"
    assert parsed.week_start_utc == datetime(2026, 11, 30, 4, 0, tzinfo=_NY).astimezone(timezone.utc)
    assert parsed.period_start_utc == datetime(2026, 11, 30, 4, 0, tzinfo=_NY).astimezone(timezone.utc)
    assert parsed.period_end_utc == datetime(2026, 12, 7, 1, 0, tzinfo=_NY).astimezone(timezone.utc)
    assert parsed.gross_earnings_usd == pytest.approx(81.32)
    assert parsed.base_fare_usd == pytest.approx(46.12)
    assert parsed.tip_usd == pytest.approx(35.20)
    assert parsed.oip_insurance_usd == pytest.approx(0.80)
    assert parsed.refunds_expenses_usd == pytest.approx(-0.80)
    assert parsed.ending_balance_usd == pytest.approx(80.52)


def test_parse_cross_year_transactions_and_promotions() -> None:
    """Slice 1.2: Multi-page ledger resolves Dec->Jan year boundary and classifies rows."""
    pages = [
        "\n".join(
            [
                "Weekly Statement",
                "Dec 28, 2026 4 AM - Jan 4, 2027 4 AM",
                "Weekly Summary",
                "Starting balance at Mon, Dec 28, 4 00 AM $0.00",
                "Your earnings $25.00",
                "Refunds & Expenses -$0.10",
                "Ending balance at Mon, Jan 4, 4 00 AM $24.90",
            ]
        ),
        "\n".join(
            [
                "Weekly Statement",
                "Breakdown of Your earnings",
                "Base $10.00",
                "Tip $5.00",
                "Your earnings $25.00",
            ]
        ),
        "\n".join(
            [
                "Weekly Statement",
                "Breakdown of Refunds & Expenses",
                "Optional Injury Protection insurance -$0.10",
                "Refunds & Expenses -$0.10",
            ]
        ),
        "\n".join(
            [
                "Weekly Statement",
                "Transactions",
                "Fri, Jan 1",
                "1 15 AM",
                "Quest promotion",
                "Jan 1 1 10 AM",
                "$10.00 $10.00",
                "$24.90",
                "Thu, Dec 31",
                "11 50 PM",
                "Tip",
                "Dec 31 11 20 PM",
                "$5.00 $5.00",
                "$14.90",
                "Thu, Dec 31",
                "11 50 PM",
                "Optional Injury Protection",
                "insurance",
                "Dec 31 11 20 PM",
                "-$0.10 -$0.10",
                "$9.90",
                "Thu, Dec 31",
                "11 50 PM",
                "Delivery",
                "Dec 31 11 20 PM",
                "$10.00 $10.00",
                "$10.00",
            ]
        ),
    ]

    parsed = parse_uber_statement_pages(
        pages=pages,
        source_filename="cross_year.pdf",
        file_sha256="b" * 64,
        tz_name="America/New_York",
    )

    assert parsed.week_start_local == "2026-12-28"
    assert parsed.promo_other_earnings_usd == pytest.approx(10.00)
    assert len(parsed.transactions) == 4
    assert parsed.transactions[0].event_type == "promotion"
    assert parsed.transactions[0].processed_at.astimezone(_NY).year == 2027
    assert parsed.transactions[1].event_type == "tip"
    assert parsed.transactions[1].event_at.astimezone(_NY).year == 2026
    assert parsed.transactions[2].event_type == "oip_insurance"
    assert parsed.transactions[3].event_type == "delivery"


def test_parse_non_statement_raises_value_error() -> None:
    """Slice 1.4: Malformed or non-Uber PDF pages fail loudly with ValueError."""
    with pytest.raises(ValueError, match="Weekly Statement"):
        parse_uber_statement_pages(
            pages=["Random Receipt\nTotal $12.34"],
            source_filename="receipt.pdf",
            file_sha256="c" * 64,
        )

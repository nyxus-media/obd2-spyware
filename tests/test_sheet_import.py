"""Tests for parsing the Mazda3 Google Sheet into RefuelEvent records."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from mazda_fuel_advisor.sheet_import import normalize_card_name, parse_mazda3_sheet_rows


def test_normalize_card_name_maps_user_cards() -> None:
    assert normalize_card_name("Citi Costco") == "costco_visa"
    assert normalize_card_name("Costco Anywhere Visa") == "costco_visa"
    assert normalize_card_name("USAA Amex") == "usaa_amex"
    assert normalize_card_name("Discover it") == "discover_it"
    assert normalize_card_name("Prime Visa") == "prime_visa"
    assert normalize_card_name("Chase Freedom Unlimited") == "chase_freedom_unlimited"
    assert normalize_card_name("") is None
    assert normalize_card_name(None) is None


def test_parse_mazda3_sheet_rows_handles_placeholders_cards_and_trailing_rows() -> None:
    """Parses UNFORMATTED_VALUE rows, skipping monthly placeholders and odometer-only rows."""
    rows = [
        [
            "Date",
            "Odometer",
            "Displayed MPG",
            "Gas $/gal",
            "Fill-up Amount",
            "Card used",
            "Miles",
            "Miles / Day",
            "Calculated MPG",
            "Variance",
            "Calculated MP$",
            "Calculated $/mi",
            "Cost of Fill-up",
            "$ Spent / Day",
        ],
        [45292],  # Monthly placeholder 1/1
        [45323, "", "", "", "", "", "", 0, "", "", "", "", "", 0],  # 2/1 placeholder
        [45389.55032663194, 271, "", "", "", "", 271],  # Initial odometer-only row
        [
            45400.73417159722,  # 2024-04-18 17:37 EDT
            535.5,
            30.1,
            3.499,
            9.032,
            "",
            264.5,
            23.65,
            29.28,
            0.027,
            8.37,
            0.12,
            31.602968,
            2.83,
        ],
        [
            46308.38958333333,  # 2026-10-13 09:21 EDT
            37375.8,
            35.2,
            3.449,
            7.508,
            "Citi Costco",
            261.1,
            17.4,
            34.78,
            0.01,
            10.08,
            0.10,
            25.895092,
            1.73,
        ],
        ["", 37375.8],  # Trailing pre-filled formula row
    ]

    events = parse_mazda3_sheet_rows(rows)
    assert len(events) == 2

    first = events[0]
    assert first.timestamp.tzinfo == timezone.utc
    assert first.timestamp.year == 2024
    assert first.odometer == pytest.approx(535.5)
    assert first.price_per_gal == pytest.approx(3.499)
    assert first.gallons == pytest.approx(9.032)
    assert first.total_cost_usd == pytest.approx(31.60)
    assert first.card_used is None
    assert first.is_costco is False
    assert first.station == "Mazda3 Sheet"
    assert first.metadata["displayed_mpg"] == pytest.approx(30.1)

    second = events[1]
    assert second.timestamp.year == 2026
    assert second.card_used == "costco_visa"
    assert second.is_costco is True
    assert second.station == "Costco Gas"
    assert second.total_cost_usd == pytest.approx(25.90)

"""Parser for importing historical fill-ups from the Mazda3 Google Sheet."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Sequence
from zoneinfo import ZoneInfo

from mazda_fuel_advisor.models import RefuelEvent

_SHEETS_EPOCH = datetime(1899, 12, 30)


def normalize_card_name(raw: Any) -> str | None:
    """Map human-entered card labels from the sheet to internal card IDs."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    lower = text.lower()
    if "costco" in lower:
        return "costco_visa"
    if "usaa" in lower or "amex" in lower:
        return "usaa_amex"
    if "discover" in lower:
        return "discover_it"
    if "prime" in lower or "amazon" in lower:
        return "prime_visa"
    if "freedom" in lower or "cfu" in lower:
        return "chase_freedom_unlimited"
    return lower.replace(" ", "_")


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    cleaned = str(value).strip().replace("$", "").replace(",", "")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_sheet_timestamp(raw_date: Any, tz_name: str) -> datetime | None:
    if isinstance(raw_date, (int, float)) and raw_date > 20000:
        local_dt = (_SHEETS_EPOCH + timedelta(days=float(raw_date))).replace(
            tzinfo=ZoneInfo(tz_name)
        )
        return local_dt.astimezone(timezone.utc)
    if isinstance(raw_date, str) and raw_date.strip():
        try:
            dt = datetime.fromisoformat(raw_date.strip())
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=ZoneInfo(tz_name))
            return dt.astimezone(timezone.utc)
        except ValueError:
            return None
    return None


def parse_mazda3_sheet_rows(
    rows: Sequence[Sequence[Any]],
    tz_name: str = "America/New_York",
) -> list[RefuelEvent]:
    """Parse UNFORMATTED_VALUE rows from the Mazda3 tab into RefuelEvent models."""
    if not rows:
        return []

    header = [str(col).strip().lower() for col in rows[0]]
    col_idx = {name: idx for idx, name in enumerate(header) if name}

    def _cell(row: Sequence[Any], name: str) -> Any:
        idx = col_idx.get(name)
        if idx is None or idx >= len(row):
            return None
        return row[idx]

    events: list[RefuelEvent] = []
    for row_num, row in enumerate(rows[1:], start=2):
        ts = _parse_sheet_timestamp(_cell(row, "date"), tz_name)
        price = _to_float(_cell(row, "gas $/gal"))
        gallons = _to_float(_cell(row, "fill-up amount"))
        if ts is None or price is None or gallons is None or price <= 0 or gallons <= 0:
            continue

        odometer = _to_float(_cell(row, "odometer"))
        displayed_mpg = _to_float(_cell(row, "displayed mpg"))
        total_cost = _to_float(_cell(row, "cost of fill-up"))
        if total_cost is None:
            total_cost = round(gallons * price, 2)
        else:
            total_cost = round(total_cost, 2)

        card_used = normalize_card_name(_cell(row, "card used"))
        is_costco = card_used == "costco_visa"
        station = "Costco Gas" if is_costco else "Mazda3 Sheet"

        metadata: dict[str, Any] = {"sheet_row": row_num}
        if displayed_mpg is not None:
            metadata["displayed_mpg"] = displayed_mpg

        events.append(
            RefuelEvent(
                timestamp=ts,
                gallons=round(gallons, 4),
                price_per_gal=round(price, 4),
                station=station,
                odometer=round(odometer, 1) if odometer is not None else None,
                card_used=card_used,
                is_costco=is_costco,
                total_cost_usd=total_cost,
                metadata=metadata,
            )
        )

    return events

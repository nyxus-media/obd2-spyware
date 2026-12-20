"""Order-level delivery area tagging, time/season classification, and tip analytics."""

from __future__ import annotations

import argparse
import asyncio
import re
import statistics
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence
from zoneinfo import ZoneInfo

import httpx

from mazda_fuel_advisor.config import AppConfig, RuntimeSettings, load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.models import (
    CompanionSample,
    DeliveryOrder,
    EarningsTransaction,
    GeocodeResult,
    NotificationEvent,
    OrderTagEnrichmentResult,
    OrderTagRecord,
    TelemetryReading,
    TimelineVisit,
    ensure_utc,
)

_SEASON_BY_MONTH: dict[int, str] = {
    12: "winter",
    1: "winter",
    2: "winter",
    3: "spring",
    4: "spring",
    5: "spring",
    6: "summer",
    7: "summer",
    8: "summer",
    9: "fall",
    10: "fall",
    11: "fall",
}


def classify_order_time(event_at_utc: datetime, config: AppConfig) -> tuple[str, str]:
    """Return (time_of_day_block, season) in local vehicle timezone for an order timestamp."""
    tz = ZoneInfo(config.vehicle.timezone)
    local_dt = ensure_utc(event_at_utc).astimezone(tz)
    hour = local_dt.hour
    season = _SEASON_BY_MONTH[local_dt.month]

    block_name = "unclassified"
    for block in config.order_tagging.time_of_day_blocks:
        start = block.start_hour % 24
        end = block.end_hour % 24
        if start < end:
            if start <= hour < end:
                block_name = block.name
                break
        elif start > end:
            # Wraps past midnight (e.g., 21 -> 2 covers 21..23 and 0..1)
            if hour >= start or hour < end:
                block_name = block.name
                break
        else:
            block_name = block.name
            break

    return (block_name, season)


def extract_delivery_orders(
    transactions: Sequence[EarningsTransaction],
    max_settlement_lag_hours: float = 6.0,
) -> tuple[list[DeliveryOrder], int]:
    """Group statement transactions by event_at into DeliveryOrders, excluding $0 OIP-only rows."""
    order_txs = [
        t
        for t in transactions
        if t.event_type in {"delivery", "tip", "oip_insurance"}
    ]
    by_event: dict[datetime, list[EarningsTransaction]] = {}
    for tx in order_txs:
        by_event.setdefault(ensure_utc(tx.event_at), []).append(tx)

    max_lag = timedelta(hours=max_settlement_lag_hours)
    orders: list[DeliveryOrder] = []
    skipped_oip_only = 0

    for event_at in sorted(by_event.keys()):
        group = by_event[event_at]
        delivs = [t for t in group if t.event_type == "delivery"]
        tips = [t for t in group if t.event_type == "tip"]
        oips = [t for t in group if t.event_type == "oip_insurance"]

        base_fare = round(sum(t.earnings_usd for t in delivs), 2)
        tip_usd = round(sum(t.earnings_usd for t in tips), 2)
        oip_usd = round(sum(abs(t.refund_expense_usd) for t in oips), 2)

        if not delivs and not tips and base_fare == 0.0 and tip_usd == 0.0:
            skipped_oip_only += 1
            continue

        delivery_processed_at = (
            max(ensure_utc(t.processed_at) for t in delivs) if delivs else None
        )
        settlement_clamped = False
        if delivery_processed_at is not None:
            lag = delivery_processed_at - event_at
            if lag > max_lag or lag < timedelta(0):
                settlement_clamped = True

        orders.append(
            DeliveryOrder(
                event_at=event_at,
                delivery_processed_at=delivery_processed_at,
                base_fare_usd=base_fare,
                tip_usd=tip_usd,
                oip_insurance_usd=oip_usd,
                is_stacked=(len(oips) > 1 or len(delivs) > 1),
                settlement_clamped=settlement_clamped,
            )
        )

    return (orders, skipped_oip_only)


class ReverseGeocoder(Protocol):
    """Seam for reverse-geocoding a WGS84 coordinate into a Delivery Area."""

    async def reverse_geocode(self, lat: float, lon: float) -> GeocodeResult | None: ...


class NominatimReverseGeocoderAdapter:
    """OpenStreetMap Nominatim adapter (ODbL, 1 req/sec throttle, neighborhood-first)."""

    def __init__(
        self,
        user_agent: str = "obd2-spyware/0.4 (local delivery area analytics)",
        min_interval_seconds: float = 1.0,
        http_client: httpx.AsyncClient | None = None,
        monotonic_fn: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._user_agent = user_agent
        self._min_interval = max(0.0, min_interval_seconds)
        self._http_client = http_client
        self._monotonic = monotonic_fn or time.monotonic
        self._sleep = sleep_fn or asyncio.sleep
        self._last_request_at: float | None = None
        self._lock = asyncio.Lock()

    @staticmethod
    def _parse_address(address: dict[str, object]) -> GeocodeResult | None:
        if not address:
            return None

        def _first(*keys: str) -> str | None:
            for k in keys:
                val = address.get(k)
                if isinstance(val, str) and val.strip():
                    return val.strip()
            return None

        neighborhood = _first("neighbourhood", "suburb", "quarter", "hamlet", "residential")
        city = _first("city", "town", "village", "municipality")
        county = _first("county")
        raw_postcode = _first("postcode")
        postcode = raw_postcode.split("-")[0].strip() if raw_postcode else None

        if neighborhood:
            raw_area = neighborhood
        elif city and postcode:
            raw_area = f"{city} {postcode}"
        elif city:
            raw_area = city
        elif county and postcode:
            raw_area = f"{county} {postcode}"
        elif county:
            raw_area = county
        elif postcode:
            raw_area = postcode
        else:
            return None

        return GeocodeResult(
            raw_area=raw_area,
            neighborhood=neighborhood,
            city=city,
            county=county,
            postcode=postcode,
            source="nominatim",
        )

    async def reverse_geocode(self, lat: float, lon: float) -> GeocodeResult | None:
        async with self._lock:
            if self._last_request_at is not None and self._min_interval > 0:
                elapsed = self._monotonic() - self._last_request_at
                if elapsed < self._min_interval:
                    await self._sleep(self._min_interval - elapsed)
            self._last_request_at = self._monotonic()

        url = "https://nominatim.openstreetmap.org/reverse"
        params = {
            "format": "jsonv2",
            "lat": f"{lat:.6f}",
            "lon": f"{lon:.6f}",
            "zoom": "16",
            "addressdetails": "1",
        }
        headers = {"User-Agent": self._user_agent, "Accept": "application/json"}
        try:
            if self._http_client is not None:
                resp = await self._http_client.get(url, params=params, headers=headers, timeout=8.0)
            else:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    resp = await client.get(url, params=params, headers=headers)
            resp.raise_for_status()
            payload = resp.json()
        except Exception:
            return None

        address = payload.get("address")
        if not isinstance(address, dict):
            return None
        return self._parse_address(address)


_GOING_TO_ADDR_RE = re.compile(
    r"^Going to\s+[^,]+,\s*([^,]+),\s*[A-Z]{2}\s+(\d{5})(?:-\d{4})?(?:,\s*US[A]?)?$",
    re.IGNORECASE,
)


def _extract_city_zip_from_notification(title: str | None) -> str | None:
    if not title:
        return None
    m = _GOING_TO_ADDR_RE.match(title.strip())
    if not m:
        return None
    city = " ".join(m.group(1).strip().split())
    postcode = m.group(2).strip()
    return f"{city} {postcode}"


def _valid_coord(lat: float | None, lon: float | None) -> bool:
    return (
        lat is not None
        and lon is not None
        and not (lat == 0.0 and lon == 0.0)
    )


def _nearest_companion_coord(
    samples: Sequence[CompanionSample], target: datetime, tol: timedelta
) -> tuple[float, float] | None:
    best_dt: float | None = None
    best_coord: tuple[float, float] | None = None
    for s in samples:
        if not _valid_coord(s.lat, s.lon):
            continue
        diff = abs((s.timestamp - target).total_seconds())
        if diff <= tol.total_seconds() and (best_dt is None or diff < best_dt):
            best_dt = diff
            best_coord = (float(s.lat), float(s.lon))  # type: ignore[arg-type]
    return best_coord


def _nearest_telemetry_coord(
    readings: Sequence[TelemetryReading], target: datetime, tol: timedelta
) -> tuple[float, float] | None:
    best_dt: float | None = None
    best_coord: tuple[float, float] | None = None
    for r in readings:
        if not _valid_coord(r.lat, r.lon):
            continue
        diff = abs((r.timestamp - target).total_seconds())
        if diff <= tol.total_seconds() and (best_dt is None or diff < best_dt):
            best_dt = diff
            best_coord = (float(r.lat), float(r.lon))
    return best_coord


def _overlapping_timeline_coord(
    visits: Sequence[TimelineVisit], target: datetime, tol: timedelta
) -> tuple[float, float] | None:
    for v in visits:
        if not _valid_coord(v.lat, v.lon):
            continue
        if (v.start_utc - tol) <= target <= (v.end_utc + tol):
            return (float(v.lat), float(v.lon))  # type: ignore[arg-type]
    return None


def _resolve_coord_with_source(
    target: datetime,
    tol: timedelta,
    companion: Sequence[CompanionSample],
    telemetry: Sequence[TelemetryReading],
    visits: Sequence[TimelineVisit],
    source_prefix: str = "",
) -> tuple[tuple[float, float] | None, str]:
    coord = _nearest_companion_coord(companion, target, tol)
    if coord is not None:
        return (coord, f"companion_gps{source_prefix}")
    coord = _nearest_telemetry_coord(telemetry, target, tol)
    if coord is not None:
        return (coord, f"telemetry_gps{source_prefix}")
    coord = _overlapping_timeline_coord(visits, target, tol)
    if coord is not None:
        return (coord, "timeline_visit")
    return (None, "unassigned")


async def enrich_order_tags(
    store: FuelAdvisorStore,
    config: AppConfig,
    geocoder: ReverseGeocoder,
    force_regeocode: bool = False,
) -> OrderTagEnrichmentResult:
    """Resolve pickup/dropoff coordinates and Delivery Areas for all statement orders."""
    transactions = store.list_all_earnings_transactions()
    orders, skipped_oip_only = extract_delivery_orders(
        transactions,
        max_settlement_lag_hours=config.order_tagging.max_settlement_lag_hours,
    )
    if not orders:
        return OrderTagEnrichmentResult(
            orders_scanned=0,
            orders_tagged=0,
            orders_unassigned=0,
            skipped_oip_only=skipped_oip_only,
            geocode_cache_hits=0,
            geocode_fetched=0,
            geocode_failed=0,
        )

    tol = timedelta(minutes=config.order_tagging.gps_tolerance_minutes)
    min_ts = min(o.event_at for o in orders) - timedelta(minutes=15)
    max_ts = max(
        (o.delivery_processed_at or o.event_at) for o in orders
    ) + timedelta(minutes=15)

    companion = store.get_companion_samples_between(min_ts, max_ts)
    telemetry = store.get_telemetry_between(min_ts, max_ts, include_stale=False)
    visits = store.get_timeline_visits_between(min_ts, max_ts)
    notifications = store.get_notification_events_between(min_ts, max_ts)

    cache_hits = 0
    fetched = 0
    failed = 0
    tagged_count = 0
    unassigned_count = 0

    async def _geocode_point(lat: float, lon: float) -> str | None:
        nonlocal cache_hits, fetched, failed
        if not force_regeocode:
            cached = store.get_cached_geocode(lat, lon)
            if cached is not None:
                cache_hits += 1
                return cached.raw_area
        try:
            res = await geocoder.reverse_geocode(lat, lon)
        except Exception:
            failed += 1
            return None
        if res is None:
            failed += 1
            return None
        store.upsert_cached_geocode(lat, lon, res)
        fetched += 1
        return res.raw_area

    for order in orders:
        win_start = order.event_at - timedelta(minutes=2)
        if order.settlement_clamped or order.delivery_processed_at is None:
            win_end = order.event_at + timedelta(minutes=60)
        else:
            win_end = order.delivery_processed_at + timedelta(minutes=2)

        order_notifs = [
            n for n in notifications if win_start <= n.timestamp <= win_end
        ]
        arrivals = [
            n for n in order_notifs
            if (n.title or "").lower().startswith("arrived at ")
        ]
        dropoff_city_zips: list[str] = []
        for n in order_notifs:
            cz = _extract_city_zip_from_notification(n.title)
            if cz is not None and cz not in dropoff_city_zips:
                dropoff_city_zips.append(cz)

        is_stacked = order.is_stacked or len(dropoff_city_zips) >= 2

        # Pickup resolution: Arrived-at notification GPS -> event_at GPS -> timeline -> unassigned
        pickup_coord: tuple[float, float] | None = None
        pickup_source = "unassigned"
        if arrivals:
            pickup_coord, pickup_source = _resolve_coord_with_source(
                arrivals[0].timestamp,
                tol,
                companion,
                telemetry,
                visits,
                source_prefix="_arrival",
            )
        if pickup_coord is None:
            pickup_coord, pickup_source = _resolve_coord_with_source(
                order.event_at, tol, companion, telemetry, visits
            )

        pickup_area: str | None = None
        if pickup_coord is not None:
            pickup_area = await _geocode_point(pickup_coord[0], pickup_coord[1])

        # Dropoff resolution: delivery.processed_at GPS (if not clamped) -> timeline -> notification City+ZIP -> unassigned
        dropoff_coord: tuple[float, float] | None = None
        dropoff_source = "unassigned"
        dropoff_area: str | None = None
        if not order.settlement_clamped and order.delivery_processed_at is not None:
            dropoff_coord, dropoff_source = _resolve_coord_with_source(
                order.delivery_processed_at, tol, companion, telemetry, visits
            )
            if dropoff_coord is not None:
                dropoff_area = await _geocode_point(dropoff_coord[0], dropoff_coord[1])

        if dropoff_area is None and dropoff_city_zips:
            dropoff_area = dropoff_city_zips[-1]
            dropoff_source = "notification_city_zip"

        if pickup_area is not None or dropoff_area is not None:
            tagged_count += 1
        else:
            unassigned_count += 1

        store.upsert_order_tag_auto(
            OrderTagRecord(
                order_event_at=order.event_at,
                delivery_processed_at=order.delivery_processed_at,
                base_fare_usd=order.base_fare_usd,
                tip_usd=order.tip_usd,
                is_stacked=is_stacked,
                pickup_lat=pickup_coord[0] if pickup_coord else None,
                pickup_lon=pickup_coord[1] if pickup_coord else None,
                pickup_raw_area=pickup_area,
                pickup_source=pickup_source,
                dropoff_lat=dropoff_coord[0] if dropoff_coord else None,
                dropoff_lon=dropoff_coord[1] if dropoff_coord else None,
                dropoff_raw_area=dropoff_area,
                dropoff_source=dropoff_source,
                tagged_at=datetime.now(timezone.utc),
            )
        )

    return OrderTagEnrichmentResult(
        orders_scanned=len(orders),
        orders_tagged=tagged_count,
        orders_unassigned=unassigned_count,
        skipped_oip_only=skipped_oip_only,
        geocode_cache_hits=cache_hits,
        geocode_fetched=fetched,
        geocode_failed=failed,
    )


def _resolve_canonical_area(
    manual_area: str | None,
    raw_area: str | None,
    aliases: dict[str, str],
) -> str:
    if manual_area and manual_area.strip():
        return manual_area.strip()
    if raw_area and raw_area.strip():
        raw_clean = raw_area.strip()
        return aliases.get(raw_clean, raw_clean)
    return "unassigned"


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _order_matches_filters(
    *,
    local_dt: datetime,
    resolved_area: str,
    block: str,
    season_val: str,
    season: str | None,
    time_of_day_block: str | None,
    area: str | None,
    day_type: str | None,
    day_of_week: str | None,
    start_date: str | None,
    end_date: str | None,
    include_unassigned: bool,
) -> bool:
    if not include_unassigned and resolved_area == "unassigned":
        return False
    if season and season_val.lower() != season.strip().lower():
        return False
    if time_of_day_block and block.lower() != time_of_day_block.strip().lower():
        return False
    if area and resolved_area.lower() != area.strip().lower():
        return False
    if day_type:
        is_weekend = local_dt.weekday() >= 5
        dt_norm = day_type.strip().lower()
        if dt_norm == "weekend" and not is_weekend:
            return False
        if dt_norm == "weekday" and is_weekend:
            return False
    if day_of_week and local_dt.strftime("%a").lower() != day_of_week.strip()[:3].lower():
        return False
    local_date = local_dt.date().isoformat()
    if start_date and local_date < start_date:
        return False
    if end_date and local_date > end_date:
        return False
    return True


def build_order_mileage_lookup(
    store: FuelAdvisorStore,
    config: AppConfig,
) -> dict[datetime, float]:
    """Compute non-overlapping GPS miles per tagged DeliveryOrder across all imported statements."""
    from mazda_fuel_advisor.earnings_analytics import compute_order_mileage_map

    statements = store.list_weekly_statements(limit=52)
    if not statements:
        return {}
    refuels = store.get_refuels_between()
    odo_refuels = sorted(
        (r for r in refuels if r.odometer is not None),
        key=lambda r: r.timestamp,
    )
    win_start = min(s.period_start_utc for s in statements) - timedelta(hours=2)
    win_end = max(s.period_end_utc for s in statements) + timedelta(hours=2)
    prev_odo = max(
        (r.timestamp for r in odo_refuels if r.timestamp <= win_start),
        default=None,
    )
    next_odo = min(
        (r.timestamp for r in odo_refuels if r.timestamp >= win_end),
        default=None,
    )
    if prev_odo is not None:
        win_start = min(win_start, prev_odo)
    if next_odo is not None:
        win_end = max(win_end, next_odo)

    telemetry = store.get_telemetry_between(win_start, win_end, include_stale=False)
    companion_samples = store.get_companion_samples_between(win_start, win_end)
    valid_events = {r.order_event_at for r in store.list_order_tags()}
    return compute_order_mileage_map(
        statements=statements,
        telemetry=telemetry,
        companion_samples=companion_samples,
        refuels=refuels,
        config=config,
        valid_order_events=valid_events or None,
    )


def query_order_tip_analytics(
    store: FuelAdvisorStore,
    config: AppConfig,
    *,
    area_lens: str = "dropoff",
    group_by: Sequence[str] = ("area", "time_of_day_block", "season"),
    season: str | None = None,
    time_of_day_block: str | None = None,
    area: str | None = None,
    day_type: str | None = None,
    day_of_week: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    min_orders: int = 1,
    include_unassigned: bool = True,
    order_miles_by_event_at: Mapping[datetime, float] | None = None,
) -> dict[str, Any]:
    """Aggregate order tip and payout metrics by Delivery Area, Time-of-Day Block, and Season."""
    lens = area_lens.strip().lower()
    if lens not in {"dropoff", "pickup"}:
        raise ValueError(f"Unsupported area_lens: {area_lens!r}. Expected 'dropoff' or 'pickup'.")

    valid_dims = {"area", "time_of_day_block", "season", "day_of_week"}
    dims = [d.strip() for d in group_by if d.strip()]
    for d in dims:
        if d not in valid_dims:
            raise ValueError(f"Unsupported group_by dimension: {d!r}.")
    if not dims:
        dims = ["area", "time_of_day_block", "season"]

    records = store.list_order_tags()
    aliases = store.get_area_aliases()
    tz = ZoneInfo(config.vehicle.timezone)

    grouped: dict[tuple[str, ...], list[OrderTagRecord]] = {}
    matched_orders = 0

    for rec in records:
        local_dt = rec.order_event_at.astimezone(tz)
        block, season_val = classify_order_time(rec.order_event_at, config)
        if lens == "pickup":
            resolved_area = _resolve_canonical_area(
                rec.manual_pickup_area, rec.pickup_raw_area, aliases
            )
        else:
            resolved_area = _resolve_canonical_area(
                rec.manual_dropoff_area, rec.dropoff_raw_area, aliases
            )

        if not _order_matches_filters(
            local_dt=local_dt,
            resolved_area=resolved_area,
            block=block,
            season_val=season_val,
            season=season,
            time_of_day_block=time_of_day_block,
            area=area,
            day_type=day_type,
            day_of_week=day_of_week,
            start_date=start_date,
            end_date=end_date,
            include_unassigned=include_unassigned,
        ):
            continue

        matched_orders += 1
        dim_values = {
            "area": resolved_area,
            "time_of_day_block": block,
            "season": season_val,
            "day_of_week": local_dt.strftime("%a"),
        }
        key = tuple(dim_values[d] for d in dims)
        grouped.setdefault(key, []).append(rec)

    buckets: list[dict[str, Any]] = []
    for key, items in grouped.items():
        order_count = len(items)
        if order_count < max(1, min_orders):
            continue
        tips = sorted(r.tip_usd for r in items)
        fares = [r.base_fare_usd for r in items]
        tipped_count = sum(1 for t in tips if t > 0.0)
        total_tip = sum(tips)
        total_fare = sum(fares)
        total_payout = total_tip + total_fare

        miles_map = order_miles_by_event_at or {}
        covered_items = [
            (r, float(miles_map[r.order_event_at]))
            for r in items
            if (miles_map.get(r.order_event_at) or 0.0) > 0.0
        ]
        total_miles = sum(m for _, m in covered_items)
        covered_payout = sum(r.base_fare_usd + r.tip_usd for r, _ in covered_items)

        row: dict[str, Any] = {d: val for d, val in zip(dims, key)}
        row.update(
            {
                "order_count": order_count,
                "tipped_order_count": tipped_count,
                "tip_rate_pct": round((tipped_count / order_count) * 100.0, 2),
                "avg_tip_usd": round(total_tip / order_count, 2),
                "median_tip_usd": round(statistics.median(tips), 2),
                "p75_tip_usd": round(_percentile(tips, 0.75), 2),
                "total_tip_usd": round(total_tip, 2),
                "total_base_fare_usd": round(total_fare, 2),
                "total_payout_usd": round(total_payout, 2),
                "avg_base_fare_usd": round(total_fare / order_count, 2),
                "avg_total_payout_usd": round(total_payout / order_count, 2),
                "tip_share_pct": (
                    round((total_tip / total_payout) * 100.0, 2)
                    if total_payout > 0.0
                    else 0.0
                ),
                "gps_order_count": len(covered_items),
                "total_miles": round(total_miles, 2) if total_miles > 0.0 else None,
                "earnings_per_mile_usd": (
                    round(covered_payout / total_miles, 2)
                    if total_miles > 0.0
                    else None
                ),
            }
        )
        buckets.append(row)

    buckets.sort(key=lambda b: (-b["avg_tip_usd"], -b["order_count"], b.get("area", "")))
    return {
        "status": "ok" if records else "no_order_tags",
        "area_lens": lens,
        "group_by": dims,
        "orders_matched": matched_orders,
        "bucket_count": len(buckets),
        "buckets": buckets,
    }


def list_delivery_orders(
    store: FuelAdvisorStore,
    config: AppConfig,
    *,
    limit: int = 50,
    unassigned_only: bool = False,
    season: str | None = None,
    time_of_day_block: str | None = None,
    area: str | None = None,
    order_miles_by_event_at: Mapping[datetime, float] | None = None,
) -> dict[str, Any]:
    """List tagged Delivery Orders with resolved pickup/dropoff areas, time block, and season."""
    records = store.list_order_tags()
    aliases = store.get_area_aliases()
    tz = ZoneInfo(config.vehicle.timezone)
    rows: list[dict[str, Any]] = []

    for rec in reversed(records):
        local_dt = rec.order_event_at.astimezone(tz)
        block, season_val = classify_order_time(rec.order_event_at, config)
        pickup_area = _resolve_canonical_area(
            rec.manual_pickup_area, rec.pickup_raw_area, aliases
        )
        dropoff_area = _resolve_canonical_area(
            rec.manual_dropoff_area, rec.dropoff_raw_area, aliases
        )
        if unassigned_only and not (
            pickup_area == "unassigned" or dropoff_area == "unassigned"
        ):
            continue
        if season and season_val.lower() != season.strip().lower():
            continue
        if time_of_day_block and block.lower() != time_of_day_block.strip().lower():
            continue
        if area and area.strip().lower() not in {
            pickup_area.lower(),
            dropoff_area.lower(),
        }:
            continue
        miles_val = (order_miles_by_event_at or {}).get(rec.order_event_at)
        payout = rec.base_fare_usd + rec.tip_usd
        rows.append(
            {
                "order_event_at": rec.order_event_at.isoformat(),
                "order_local": local_dt.strftime("%Y-%m-%d %H:%M"),
                "time_of_day_block": block,
                "season": season_val,
                "base_fare_usd": rec.base_fare_usd,
                "tip_usd": rec.tip_usd,
                "miles": round(float(miles_val), 2) if (miles_val and miles_val > 0.0) else None,
                "earnings_per_mile_usd": (
                    round(payout / float(miles_val), 2)
                    if (miles_val and miles_val > 0.0)
                    else None
                ),
                "is_stacked": rec.is_stacked,
                "pickup_area": pickup_area,
                "pickup_raw_area": rec.pickup_raw_area,
                "pickup_source": rec.pickup_source,
                "dropoff_area": dropoff_area,
                "dropoff_raw_area": rec.dropoff_raw_area,
                "dropoff_source": rec.dropoff_source,
                "manual_pickup_area": rec.manual_pickup_area,
                "manual_dropoff_area": rec.manual_dropoff_area,
                "manual_notes": rec.manual_notes,
            }
        )
        if len(rows) >= max(1, limit):
            break

    return {
        "status": "ok" if rows else "empty",
        "count": len(rows),
        "orders": rows,
    }


def cli_main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint (`mazda-fuel-order-tags`) for enriching, querying, and tagging orders."""
    parser = argparse.ArgumentParser(
        prog="mazda-fuel-order-tags",
        description="Tag Uber Eats delivery areas and analyze tips by time-of-day block and season.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_enrich = sub.add_parser("enrich", help="Resolve pickup/dropoff Delivery Areas for imported orders.")
    p_enrich.add_argument("--force-regeocode", action="store_true", help="Bypass 200 m geocode cache.")

    p_report = sub.add_parser("report", help="Show tip & payout analytics by area, time block, and season.")
    p_report.add_argument("--lens", choices=("dropoff", "pickup"), default="dropoff")
    p_report.add_argument("--group-by", default="area,time_of_day_block,season")
    p_report.add_argument("--season", default=None)
    p_report.add_argument("--block", default=None)
    p_report.add_argument("--area", default=None)
    p_report.add_argument("--day-type", choices=("weekday", "weekend"), default=None)
    p_report.add_argument("--min-orders", type=int, default=1)
    p_report.add_argument("--exclude-unassigned", action="store_true")

    p_list = sub.add_parser("list", help="List individual Delivery Orders and their area tags.")
    p_list.add_argument("--limit", type=int, default=30)
    p_list.add_argument("--unassigned-only", action="store_true")
    p_list.add_argument("--season", default=None)
    p_list.add_argument("--block", default=None)
    p_list.add_argument("--area", default=None)

    p_tag = sub.add_parser("tag", help="Manually override pickup/dropoff area on a Delivery Order.")
    p_tag.add_argument("--order", required=True, help="Order event_at ISO timestamp.")
    p_tag.add_argument("--dropoff", default=None, help="Manual dropoff Delivery Area.")
    p_tag.add_argument("--pickup", default=None, help="Manual pickup Delivery Area.")
    p_tag.add_argument("--notes", default=None, help="Optional notes.")

    p_alias = sub.add_parser("alias", help="Map a raw geocoded area name to a canonical Delivery Area.")
    p_alias.add_argument("--raw", required=True, help="Raw area label.")
    p_alias.add_argument("--canonical", required=True, help="Canonical Delivery Area label.")

    p_sync = sub.add_parser("sync-sheets", help="Sync the 8-tab Uber Eats & Mazda3 Analytics Google Sheet.")
    p_sync.add_argument("--days", type=int, default=90, help="Lookback window in days for car telemetry (default: 90).")
    p_sync.add_argument("--enrich-orders", action="store_true", help="Run order area enrichment before syncing.")
    p_sync.add_argument("--force-regeocode", action="store_true", help="Bypass 200 m geocode cache when enriching.")

    args = parser.parse_args(list(argv) if argv is not None else None)
    settings = RuntimeSettings()
    config = load_app_config(settings.config_path)
    store = FuelAdvisorStore(settings.db_path)
    try:
        if args.command == "enrich":
            geocoder = NominatimReverseGeocoderAdapter(
                user_agent=config.order_tagging.nominatim_user_agent,
                min_interval_seconds=config.order_tagging.nominatim_min_interval_seconds,
            )
            res = asyncio.run(
                enrich_order_tags(
                    store=store,
                    config=config,
                    geocoder=geocoder,
                    force_regeocode=args.force_regeocode,
                )
            )
            print(
                f"Orders scanned: {res.orders_scanned} | Tagged: {res.orders_tagged} | "
                f"Unassigned: {res.orders_unassigned} | OIP-only skipped: {res.skipped_oip_only}\n"
                f"Geocode -> Cache hits: {res.geocode_cache_hits}, Fetched: {res.geocode_fetched}, "
                f"Failed: {res.geocode_failed}"
            )
            return 0

        if args.command == "report":
            dims = [d.strip() for d in args.group_by.split(",") if d.strip()]
            rep = query_order_tip_analytics(
                store=store,
                config=config,
                area_lens=args.lens,
                group_by=dims,
                season=args.season,
                time_of_day_block=args.block,
                area=args.area,
                day_type=args.day_type,
                min_orders=args.min_orders,
                include_unassigned=not args.exclude_unassigned,
            )
            if not rep["buckets"]:
                print(f"No matching buckets (status={rep['status']}, orders_matched={rep['orders_matched']}).")
                return 0
            print(f"Tip Analytics ({rep['area_lens']} lens, {rep['orders_matched']} orders):")
            for b in rep["buckets"]:
                label = " | ".join(str(b[d]) for d in rep["group_by"])
                print(
                    f"  {label}: n={b['order_count']} (tipped {b['tipped_order_count']}, {b['tip_rate_pct']:.1f}%) | "
                    f"avg tip ${b['avg_tip_usd']:.2f} (med ${b['median_tip_usd']:.2f}, p75 ${b['p75_tip_usd']:.2f}) | "
                    f"avg total ${b['avg_total_payout_usd']:.2f} (tip share {b['tip_share_pct']:.1f}%)"
                )
            return 0

        if args.command == "list":
            res_list = list_delivery_orders(
                store=store,
                config=config,
                limit=args.limit,
                unassigned_only=args.unassigned_only,
                season=args.season,
                time_of_day_block=args.block,
                area=args.area,
            )
            if not res_list["orders"]:
                print("No matching delivery orders.")
                return 0
            for o in res_list["orders"]:
                stack_flag = " [STACKED]" if o["is_stacked"] else ""
                print(
                    f"{o['order_local']} ({o['time_of_day_block']}/{o['season']}){stack_flag} "
                    f"fare=${o['base_fare_usd']:.2f} tip=${o['tip_usd']:.2f} | "
                    f"pickup={o['pickup_area']} ({o['pickup_source']}) -> "
                    f"dropoff={o['dropoff_area']} ({o['dropoff_source']}) | key={o['order_event_at']}"
                )
            return 0

        if args.command == "tag":
            dt = datetime.fromisoformat(args.order)
            rec = store.set_order_manual_tag(
                dt,
                pickup_area=args.pickup,
                dropoff_area=args.dropoff,
                notes=args.notes,
            )
            print(
                f"Updated {rec.order_event_at.isoformat()}: "
                f"manual_pickup={rec.manual_pickup_area}, manual_dropoff={rec.manual_dropoff_area}"
            )
            return 0

        if args.command == "alias":
            store.upsert_area_alias(args.raw, args.canonical)
            print(f"Aliased {args.raw!r} -> {args.canonical!r}")
            return 0

        if args.command == "sync-sheets":
            from mazda_fuel_advisor.analytics_queries import resolve_home_geofence
            from mazda_fuel_advisor.sheets_sync import (
                GoogleSheetsDeliveryAnalyticsSync,
                sync_delivery_analytics_workbook,
            )

            if not settings.delivery_analytics_spreadsheet_id or not settings.google_sheets_credentials_path:
                print("DELIVERY_ANALYTICS_SPREADSHEET_ID or GOOGLE_SHEETS_CREDENTIALS_PATH not configured in .env")
                return 1
            if args.enrich_orders:
                geocoder = NominatimReverseGeocoderAdapter(
                    user_agent=config.order_tagging.nominatim_user_agent,
                    min_interval_seconds=config.order_tagging.nominatim_min_interval_seconds,
                )
                enr = asyncio.run(
                    enrich_order_tags(
                        store=store,
                        config=config,
                        geocoder=geocoder,
                        force_regeocode=args.force_regeocode,
                    )
                )
                print(
                    f"Enriched orders: scanned={enr.orders_scanned}, tagged={enr.orders_tagged}, "
                    f"cache_hits={enr.geocode_cache_hits}, fetched={enr.geocode_fetched}"
                )
            adapter = GoogleSheetsDeliveryAnalyticsSync(
                spreadsheet_id=settings.delivery_analytics_spreadsheet_id,
                credentials_path=settings.google_sheets_credentials_path,
            )
            res_sync = sync_delivery_analytics_workbook(
                store=store,
                config=config,
                adapter=adapter,
                days=args.days,
                home_geofence=resolve_home_geofence(settings),
            )
            print(
                f"Synced {len(res_sync['tabs'])} tabs ({res_sync['orders_synced']} orders, "
                f"{res_sync['cycles_synced']} cycles) -> {res_sync['spreadsheet_url']}"
            )
            return 0
    finally:
        store.close()
    return 0

"""Offline Google Maps Timeline.json importer for semantic TimelineVisit place labels."""

from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.models import TimelineImportResult, TimelineVisit, ensure_utc


def _parse_lat_lng(raw: str | None) -> tuple[float | None, float | None]:
    if not raw or not isinstance(raw, str):
        return (None, None)
    cleaned = raw.strip()
    if cleaned.lower().startswith("geo:"):
        cleaned = cleaned[4:]
    cleaned = cleaned.replace("°", "")
    parts = [p.strip() for p in cleaned.split(",")]
    if len(parts) != 2:
        return (None, None)
    try:
        lat = float(parts[0])
        lon = float(parts[1])
    except ValueError:
        return (None, None)
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return (None, None)
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return (None, None)
    return (lat, lon)


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        return ensure_utc(datetime.fromisoformat(raw.replace("Z", "+00:00")))
    except ValueError:
        return None


def _ingest_payload(
    payload: Mapping[str, Any],
    store: FuelAdvisorStore,
) -> tuple[int, int, int, int, int]:
    segments = payload.get("semanticSegments")
    if not isinstance(segments, list):
        return (0, 0, 0, 0, 0)

    visits: list[TimelineVisit] = []
    ignored_distance_count = 0

    for seg in segments:
        if not isinstance(seg, Mapping):
            continue
        if "activity" in seg or "timelinePath" in seg:
            ignored_distance_count += 1
        visit_obj = seg.get("visit")
        if not isinstance(visit_obj, Mapping):
            continue

        start_utc = _parse_iso(seg.get("startTime"))
        end_utc = _parse_iso(seg.get("endTime"))
        if start_utc is None or end_utc is None:
            continue

        top = visit_obj.get("topCandidate")
        top_map = top if isinstance(top, Mapping) else {}
        loc = top_map.get("placeLocation")
        loc_map = loc if isinstance(loc, Mapping) else {}
        lat, lon = _parse_lat_lng(loc_map.get("latLng"))

        visits.append(
            TimelineVisit(
                start_utc=start_utc,
                end_utc=end_utc,
                place_id=top_map.get("placeId"),
                semantic_type=top_map.get("semanticType"),
                place_name=top_map.get("placeName"),
                lat=lat,
                lon=lon,
            )
        )

    inserted, updated, skipped_unchanged = store.upsert_timeline_visits_batch(visits)
    return (len(visits), inserted, updated, skipped_unchanged, ignored_distance_count)


def import_timeline_json(
    source: str | Path | Mapping[str, Any],
    store: FuelAdvisorStore,
) -> TimelineImportResult:
    """Import TimelineVisit place labels from Timeline.json file(s) or parsed JSON payload.

    Strictly ignores `activity.distanceMeters` and `timelinePath` breadcrumbs so
    OBD/odometer remains the sole source of truth for mileage and fuel accounting.
    """
    if isinstance(source, Mapping):
        vp, ins, upd, skip, ign = _ingest_payload(source, store)
        return TimelineImportResult(
            files_scanned=1,
            visits_parsed=vp,
            inserted=ins,
            updated=upd,
            skipped_unchanged=skip,
            activities_ignored_distance_count=ign,
        )

    target = Path(source)
    if not target.exists():
        raise FileNotFoundError(f"Timeline path does not exist: {target}")
    files = (
        [target]
        if target.is_file()
        else sorted(
            (p for p in target.iterdir() if p.is_file() and p.suffix.lower() == ".json"),
            key=lambda p: p.name.lower(),
        )
    )

    total_vp = total_ins = total_upd = total_skip = total_ign = 0
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, Mapping):
            vp, ins, upd, skip, ign = _ingest_payload(data, store)
            total_vp += vp
            total_ins += ins
            total_upd += upd
            total_skip += skip
            total_ign += ign

    return TimelineImportResult(
        files_scanned=len(files),
        visits_parsed=total_vp,
        inserted=total_ins,
        updated=total_upd,
        skipped_unchanged=total_skip,
        activities_ignored_distance_count=total_ign,
    )

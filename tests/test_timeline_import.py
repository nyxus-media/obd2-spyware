"""Tests for offline Google Maps Timeline.json importer."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.timeline_import import import_timeline_json


def test_import_timeline_json_extracts_visits_ignores_activity_distances_and_is_idempotent(
    tmp_path: Path,
) -> None:
    """Slice 1.4: Imports visit labels, ignores activity/timelinePath distances, never touches telemetry_log."""
    store = FuelAdvisorStore(tmp_path / "timeline.db")
    try:
        payload = {
            "semanticSegments": [
                {
                    "startTime": "2026-12-07T13:00:00.000-05:00",
                    "endTime": "2026-12-07T13:25:00.000-05:00",
                    "visit": {
                        "topCandidate": {
                            "placeId": "ChIJHome123",
                            "semanticType": "INFERRED_HOME",
                            "placeName": "Home",
                            "placeLocation": {"latLng": "39.2905000°, -89.4950000°"},
                        }
                    },
                },
                {
                    "startTime": "2026-12-07T13:25:00.000-05:00",
                    "endTime": "2026-12-07T13:40:00.000-05:00",
                    "activity": {
                        "distanceMeters": 6420.0,
                        "topCandidate": {"type": "IN_PASSENGER_VEHICLE"},
                        "start": {"latLng": "39.2905000°, -89.4950000°"},
                        "end": {"latLng": "39.2950000°, -89.5155000°"},
                    },
                },
                {
                    "startTime": "2026-12-07T13:25:00.000-05:00",
                    "endTime": "2026-12-07T13:40:00.000-05:00",
                    "timelinePath": [
                        {"point": "39.2905°, -89.4950°", "time": "2026-12-07T13:25:00-05:00"},
                        {"point": "39.2950°, -89.5155°", "time": "2026-12-07T13:40:00-05:00"},
                    ],
                },
                {
                    "startTime": "2026-12-07T13:40:00.000-05:00",
                    "endTime": "2026-12-07T14:05:00.000-05:00",
                    "visit": {
                        "topCandidate": {
                            "placeId": "ChIJWegmans456",
                            "semanticType": "UNKNOWN",
                            "placeLocation": {"latLng": "geo:39.2950,-89.5155"},
                        }
                    },
                },
            ]
        }

        tl_file = tmp_path / "Timeline.json"
        tl_file.write_text(json.dumps(payload), encoding="utf-8")

        res1 = import_timeline_json(tl_file, store=store)
        assert res1.files_scanned == 1
        assert res1.visits_parsed == 2
        assert res1.inserted == 2
        assert res1.updated == 0
        assert res1.skipped_unchanged == 0
        assert res1.activities_ignored_distance_count == 2
        assert store.get_latest_telemetry() is None

        visits = store.get_timeline_visits_between(
            datetime(2026, 12, 7, 17, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 7, 20, 0, tzinfo=timezone.utc),
        )
        assert len(visits) == 2
        assert visits[0].place_name == "Home"
        assert visits[0].lat == pytest.approx(39.2905)
        assert visits[0].lon == pytest.approx(-89.4950)
        assert visits[1].place_id == "ChIJWegmans456"
        assert visits[1].lat == pytest.approx(39.2950)
        assert visits[1].lon == pytest.approx(-89.5155)

        # Idempotent re-import
        res2 = import_timeline_json(tl_file, store=store)
        assert res2.inserted == 0
        assert res2.skipped_unchanged == 2

        # Updating placeName on dict import updates the existing row
        payload["semanticSegments"][3]["visit"]["topCandidate"]["placeName"] = "Wegmans"
        res3 = import_timeline_json(payload, store=store)
        assert res3.updated == 1
        assert res3.skipped_unchanged == 1
    finally:
        store.close()

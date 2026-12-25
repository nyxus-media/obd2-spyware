"""Simulate an Uber Eats delivery shift against obd2 spyware."""

from __future__ import annotations

import argparse
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from mazda_fuel_advisor.config import RuntimeSettings, load_app_config
from mazda_fuel_advisor.db import FuelAdvisorStore
from mazda_fuel_advisor.models import NtfyPayload, StationCandidate
from mazda_fuel_advisor.server import create_app


class _SimProvider:
    async def get_candidates(
        self, lat: float, lon: float, now: datetime, force_refresh: bool = False
    ) -> list[StationCandidate]:
        return [
            StationCandidate(
                place_id="pinned_costco_sample",
                name="Costco Gas - Sample",
                address="100 Main St, Springfield, IL 62701",
                lat=39.2905,
                lon=-89.5155,
                is_costco=True,
                price_per_gal=None,
                hours={
                    "mon": "06:00-22:00",
                    "tue": "06:00-22:00",
                    "wed": "06:00-22:00",
                    "thu": "06:00-22:00",
                    "fri": "06:00-22:00",
                    "sat": "06:00-20:30",
                    "sun": "06:00-19:30",
                },
            ),
            StationCandidate(
                place_id="sim_sheetz_main",
                name="Sheetz - Main St",
                address="250 Main St, Springfield, IL 62701",
                lat=39.2912,
                lon=-89.5234,
                is_costco=False,
                price_per_gal=3.05,
                is_open=True,
            ),
        ]


class _SimNotifier:
    def __init__(self) -> None:
        self.sent: list[NtfyPayload] = []

    async def send(self, payload: NtfyPayload) -> None:
        self.sent.append(payload)
        print("\n" + "=" * 60)
        print(f"[ntfy PUSH | priority={payload.priority}] {payload.title}")
        print(payload.body)
        if payload.actions:
            print(f"Actions: {payload.actions}")
        print("=" * 60)


def _build_shift_events() -> list[tuple[str, datetime, float, float, float, float, float]]:
    # Tuesday 2026-12-08 21:29 ET -> 2026-12-09 02:29 UTC (Costco closes at 22:00 ET)
    t = datetime(2026, 12, 9, 2, 29, tzinfo=timezone.utc)
    return [
        # 1. Driving along Main St near Costco at ~44% with slosh jitter -> opportunistic Costco closing alert
        ("Slosh jitter #1 near Main St Costco", t, 45.2, 39.2905, -89.4880, 270.0, 35.0),
        ("Slosh jitter #2 near Main St Costco", t + timedelta(seconds=30), 43.0, 39.2905, -89.4920, 270.0, 35.0),
        ("Slosh jitter #3 near Main St Costco", t + timedelta(seconds=60), 43.8, 39.2905, -89.4960, 270.0, 35.0),
        # 2. 7-minute restaurant pickup stop (engine off, then restart warmup)
        ("Restart after 7m restaurant stop #1", t + timedelta(minutes=8), 19.5, 39.2910, -89.4980, 270.0, 25.0),
        ("Restart after 7m restaurant stop #2", t + timedelta(minutes=8, seconds=30), 19.0, 39.2910, -89.5000, 270.0, 30.0),
        ("Restart after 7m restaurant stop #3 (LOW)", t + timedelta(minutes=9), 18.8, 39.2910, -89.5020, 270.0, 32.0),
        # 3. Escalate to CRITICAL after window clears
        ("Fuel drops to 9.5% (CRITICAL)", t + timedelta(minutes=15), 9.5, 39.2910, -89.5050, 270.0, 30.0),
        # 4. Refuel at Costco -> resets to OK
        ("Refueled at Costco (97%)", t + timedelta(minutes=22), 97.0, 39.2905, -89.5155, 90.0, 15.0),
    ]


def run_dry_run() -> None:
    cfg = load_app_config("config.example.yaml")
    events = _build_shift_events()
    sim_now = events[0][1]

    with tempfile.TemporaryDirectory() as tmp_dir:
        store = FuelAdvisorStore(Path(tmp_dir) / "sim.db")
        notifier = _SimNotifier()
        app = create_app(
            store=store,
            station_provider=_SimProvider(),
            notifier=notifier,
            config=cfg,
            api_key="sim-key",
            now_fn=lambda: sim_now,
        )
        client = TestClient(app)
        try:
            for label, ts, fuel, lat, lon, bearing, speed in events:
                sim_now = ts
                resp = client.post(
                    "/telemetry",
                    json={
                        "timestamp": ts.isoformat(),
                        "fuel_pct": fuel,
                        "lat": lat,
                        "lon": lon,
                        "bearing": bearing,
                        "speed_mph": speed,
                        "source": "simulator",
                        "raw_pid": "0x2F",
                    },
                    headers={"X-API-Key": "sim-key"},
                )
                resp.raise_for_status()
                data = resp.json()
                print(
                    f"[{label}] smoothed={data.get('smoothed_fuel_pct')}% "
                    f"range={data.get('estimated_range_miles')}mi "
                    f"level={data.get('alert_level')} notified={data.get('notified')} "
                    f"reason={data.get('reason')}"
                )
        finally:
            store.close()


def run_live(url: str, api_key: str) -> None:
    endpoint = f"{url.rstrip('/')}/telemetry"
    now = datetime.now(timezone.utc)
    offset = _build_shift_events()[0][1]
    with httpx.Client(timeout=10.0) as client:
        for label, ts, fuel, lat, lon, bearing, speed in _build_shift_events():
            shifted = now + (ts - offset)
            resp = client.post(
                endpoint,
                json={
                    "timestamp": shifted.isoformat(),
                    "fuel_pct": fuel,
                    "lat": lat,
                    "lon": lon,
                    "bearing": bearing,
                    "speed_mph": speed,
                    "source": "simulator",
                    "raw_pid": "0x2F",
                },
                headers={"X-API-Key": api_key},
            )
            resp.raise_for_status()
            print(f"[{label}] -> {resp.json()}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Simulate a Mazda3 Uber Eats shift.")
    parser.add_argument("--dry-run", action="store_true", help="Run in-process with fake adapters.")
    parser.add_argument("--url", default="http://127.0.0.1:8742", help="Target server base URL.")
    parser.add_argument(
        "--api-key",
        default=None,
        help="X-API-Key header value (defaults to TELEMETRY_API_KEY from .env).",
    )
    args = parser.parse_args()

    if args.dry_run:
        run_dry_run()
    else:
        api_key = args.api_key or RuntimeSettings().telemetry_api_key
        run_live(args.url, api_key)


if __name__ == "__main__":
    main()

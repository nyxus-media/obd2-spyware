"""Tests for silent Google Calendar autostart check."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

import httpx
import pytest

from mazda_fuel_advisor.calendar_autostart import (
    GoogleCalendarClient,
    ServerEnsureResult,
    check_and_ensure_server,
    run_ensure_server_script,
)

NY = ZoneInfo("America/New_York")


def test_no_events_on_any_calendar_returns_no_action_without_starting_server() -> None:
    now = datetime(2026, 12, 24, 15, 0, 0, tzinfo=NY)
    launcher_calls = 0

    def list_events(_cal_id: str, _start: datetime, _end: datetime) -> list[dict]:
        return []

    def ensure_server_running() -> ServerEnsureResult:
        nonlocal launcher_calls
        launcher_calls += 1
        raise AssertionError("Should not be called when no events match")

    result = check_and_ensure_server(
        ["cal-work", "cal-shopping"],
        now=now,
        lookahead_minutes=75,
        list_events=list_events,
        ensure_server_running=ensure_server_running,
    )

    assert result.action == "no_action"
    assert result.matched_event is None
    assert launcher_calls == 0


def test_upcoming_timed_shift_within_window_starts_server() -> None:
    now = datetime(2026, 12, 24, 16, 30, 0, tzinfo=NY)
    launcher_calls = 0

    def list_events(cal_id: str, _start: datetime, _end: datetime) -> list[dict]:
        if cal_id == "cal-work":
            return [
                {
                    "status": "confirmed",
                    "summary": "Uber Eats Shift (Dinner Rush)",
                    "start": {"dateTime": "2026-12-24T17:00:00-05:00"},
                    "end": {"dateTime": "2026-12-24T22:30:00-05:00"},
                }
            ]
        return []

    def ensure_server_running() -> ServerEnsureResult:
        nonlocal launcher_calls
        launcher_calls += 1
        return ServerEnsureResult(
            status="started",
            detail="STARTED: http://127.0.0.1:8742/health HTTP 200 (PID 1234)",
        )

    result = check_and_ensure_server(
        ["cal-work", "cal-shopping"],
        now=now,
        lookahead_minutes=75,
        list_events=list_events,
        ensure_server_running=ensure_server_running,
    )

    assert result.action == "started"
    assert result.matched_event is not None
    assert result.matched_event.calendar_id == "cal-work"
    assert result.matched_event.summary == "Uber Eats Shift (Dinner Rush)"
    assert result.matched_event.start == "2026-12-24T17:00:00-05:00"
    assert result.matched_event.end == "2026-12-24T22:30:00-05:00"
    assert launcher_calls == 1


def test_in_progress_timed_shift_returns_already_running() -> None:
    now = datetime(2026, 12, 24, 18, 0, 0, tzinfo=NY)

    def list_events(cal_id: str, _start: datetime, _end: datetime) -> list[dict]:
        if cal_id == "cal-work":
            return [
                {
                    "status": "confirmed",
                    "summary": "Uber Eats Shift (Dinner Rush)",
                    "start": {"dateTime": "2026-12-24T17:00:00-05:00"},
                    "end": {"dateTime": "2026-12-24T19:00:00-05:00"},
                }
            ]
        return []

    def ensure_server_running() -> ServerEnsureResult:
        return ServerEnsureResult(
            status="already_running",
            detail="ALREADY_RUNNING: http://127.0.0.1:8742/health OK",
        )

    result = check_and_ensure_server(
        ["cal-work"],
        now=now,
        lookahead_minutes=75,
        list_events=list_events,
        ensure_server_running=ensure_server_running,
    )

    assert result.action == "already_running"
    assert result.matched_event is not None
    assert result.matched_event.summary == "Uber Eats Shift (Dinner Rush)"
    assert result.detail == "ALREADY_RUNNING: http://127.0.0.1:8742/health OK"


def test_ignores_all_day_and_cancelled_events() -> None:
    now = datetime(2026, 12, 24, 15, 0, 0, tzinfo=NY)
    launcher_calls = 0

    def list_events(_cal_id: str, _start: datetime, _end: datetime) -> list[dict]:
        return [
            {
                "status": "confirmed",
                "summary": "Christmas Eve",
                "start": {"date": "2026-12-24"},
                "end": {"date": "2026-12-25"},
            },
            {
                "status": "cancelled",
                "summary": "Cancelled Shift",
                "start": {"dateTime": "2026-12-24T15:30:00-05:00"},
                "end": {"dateTime": "2026-12-24T17:30:00-05:00"},
            },
        ]

    def ensure_server_running() -> ServerEnsureResult:
        nonlocal launcher_calls
        launcher_calls += 1
        return ServerEnsureResult(status="started", detail="STARTED")

    result = check_and_ensure_server(
        ["cal-work"],
        now=now,
        lookahead_minutes=75,
        list_events=list_events,
        ensure_server_running=ensure_server_running,
    )

    assert result.action == "no_action"
    assert result.matched_event is None
    assert launcher_calls == 0


def test_ignores_events_strictly_outside_window_bounds() -> None:
    now = datetime(2026, 12, 24, 15, 0, 0, tzinfo=NY)
    launcher_calls = 0

    def list_events(_cal_id: str, _start: datetime, _end: datetime) -> list[dict]:
        return [
            {
                "status": "confirmed",
                "summary": "Just Ended",
                "start": {"dateTime": "2026-12-24T13:00:00-05:00"},
                "end": {"dateTime": "2026-12-24T15:00:00-05:00"},
            },
            {
                "status": "confirmed",
                "summary": "Too Far Ahead",
                "start": {"dateTime": "2026-12-24T16:30:00-05:00"},
                "end": {"dateTime": "2026-12-24T18:00:00-05:00"},
            },
        ]

    def ensure_server_running() -> ServerEnsureResult:
        nonlocal launcher_calls
        launcher_calls += 1
        return ServerEnsureResult(status="started", detail="STARTED")

    result = check_and_ensure_server(
        ["cal-work"],
        now=now,
        lookahead_minutes=75,
        list_events=list_events,
        ensure_server_running=ensure_server_running,
    )

    assert result.action == "no_action"
    assert result.matched_event is None
    assert launcher_calls == 0


def test_second_calendar_match_succeeds_even_if_first_calendar_errors() -> None:
    now = datetime(2026, 12, 24, 15, 0, 0, tzinfo=NY)

    def list_events(cal_id: str, _start: datetime, _end: datetime) -> list[dict]:
        if cal_id == "cal-work":
            raise RuntimeError("network timeout")
        return [
            {
                "status": "confirmed",
                "summary": "Costco Run",
                "start": {"dateTime": "2026-12-24T15:30:00-05:00"},
                "end": {"dateTime": "2026-12-24T16:30:00-05:00"},
            }
        ]

    def ensure_server_running() -> ServerEnsureResult:
        return ServerEnsureResult(
            status="already_running",
            detail="ALREADY_RUNNING: http://127.0.0.1:8742/health OK",
        )

    result = check_and_ensure_server(
        ["cal-work", "cal-shopping"],
        now=now,
        lookahead_minutes=75,
        list_events=list_events,
        ensure_server_running=ensure_server_running,
    )

    assert result.action == "already_running"
    assert result.matched_event is not None
    assert result.matched_event.calendar_id == "cal-shopping"
    assert result.calendar_errors == {"cal-work": "network timeout"}


def test_all_calendars_erroring_returns_error_without_starting_server() -> None:
    now = datetime(2026, 12, 24, 15, 0, 0, tzinfo=NY)
    launcher_calls = 0

    def list_events(cal_id: str, _start: datetime, _end: datetime) -> list[dict]:
        raise RuntimeError(f"boom:{cal_id}")

    def ensure_server_running() -> ServerEnsureResult:
        nonlocal launcher_calls
        launcher_calls += 1
        return ServerEnsureResult(status="started", detail="STARTED")

    result = check_and_ensure_server(
        ["cal-work", "cal-shopping"],
        now=now,
        lookahead_minutes=75,
        list_events=list_events,
        ensure_server_running=ensure_server_running,
    )

    assert result.action == "error"
    assert result.matched_event is None
    assert result.calendar_errors == {
        "cal-work": "boom:cal-work",
        "cal-shopping": "boom:cal-shopping",
    }
    assert launcher_calls == 0


def test_google_calendar_client_builds_valid_v3_request_and_returns_items() -> None:
    captured_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(
            200,
            json={
                "kind": "calendar#events",
                "items": [
                    {
                        "id": "evt-1",
                        "status": "confirmed",
                        "summary": "Uber Eats Shift",
                        "start": {"dateTime": "2026-12-24T17:00:00-05:00"},
                        "end": {"dateTime": "2026-12-24T22:00:00-05:00"},
                    }
                ],
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = GoogleCalendarClient(token_provider=lambda: "test-token", http_client=http_client)

    start = datetime(2026, 12, 24, 16, 0, 0, tzinfo=NY)
    end = datetime(2026, 12, 24, 17, 15, 0, tzinfo=NY)
    items = client.list_events("user+work@group.calendar.google.com", start, end, max_results=10)

    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req.method == "GET"
    assert (
        req.url.raw_path.split(b"?", 1)[0]
        == b"/calendar/v3/calendars/user%2Bwork%40group.calendar.google.com/events"
    )
    assert req.headers["Authorization"] == "Bearer test-token"
    assert req.url.params["singleEvents"] == "true"
    assert req.url.params["orderBy"] == "startTime"
    assert req.url.params["maxResults"] == "10"
    assert req.url.params["timeMin"] == "2026-12-24T16:00:00-05:00"
    assert req.url.params["timeMax"] == "2026-12-24T17:15:00-05:00"
    assert len(items) == 1
    assert items[0]["id"] == "evt-1"


def test_google_calendar_client_raises_clear_error_on_non_200_response() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"code": 403, "message": "Forbidden"}})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = GoogleCalendarClient(token_provider=lambda: "test-token", http_client=http_client)

    start = datetime(2026, 12, 24, 16, 0, 0, tzinfo=NY)
    end = datetime(2026, 12, 24, 17, 15, 0, tzinfo=NY)

    with pytest.raises(RuntimeError) as exc_info:
        client.list_events("cal-work@group.calendar.google.com", start, end)

    msg = str(exc_info.value)
    assert "403" in msg
    assert "cal-work@group.calendar.google.com" in msg


def test_run_ensure_server_script_invokes_powershell_silently_and_classifies_output() -> None:
    calls: list[tuple[list[str], dict]] = []
    script_path = Path(r"C:\repo\scripts\ensure_server_running.ps1")

    def fake_runner_already(args: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout="ALREADY_RUNNING: http://127.0.0.1:8742/health OK\n",
            stderr="",
        )

    res_already = run_ensure_server_script(script_path, runner=fake_runner_already)
    assert res_already.status == "already_running"
    assert res_already.detail == "ALREADY_RUNNING: http://127.0.0.1:8742/health OK"
    argv, kwargs = calls[0]
    assert argv == [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path),
    ]
    assert kwargs["capture_output"] is True
    assert kwargs["text"] is True
    if sys.platform == "win32":
        assert kwargs["creationflags"] == subprocess.CREATE_NO_WINDOW

    def fake_runner_started(args: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout="STARTED: http://127.0.0.1:8742/health HTTP 200 (PID 4242)\n",
            stderr="",
        )

    res_started = run_ensure_server_script(script_path, runner=fake_runner_started)
    assert res_started.status == "started"
    assert res_started.detail == "STARTED: http://127.0.0.1:8742/health HTTP 200 (PID 4242)"


def test_run_ensure_server_script_raises_on_nonzero_exit() -> None:
    script_path = Path(r"C:\repo\scripts\ensure_server_running.ps1")

    def fake_runner_fail(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=args,
            returncode=1,
            stdout="",
            stderr="Server failed to respond",
        )

    with pytest.raises(RuntimeError) as exc_info:
        run_ensure_server_script(script_path, runner=fake_runner_fail)

    assert "Server failed to respond" in str(exc_info.value)

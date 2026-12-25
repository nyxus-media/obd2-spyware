"""Silent Google Calendar autostart check for mazda-fuel-server."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any, Callable, Literal, Sequence
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from mazda_fuel_advisor.models import ensure_utc


@dataclass(frozen=True)
class MatchedEvent:
    """First matching timed calendar event in the lookahead window."""

    calendar_id: str
    summary: str
    start: str
    end: str | None


@dataclass(frozen=True)
class ServerEnsureResult:
    """Result from ensuring mazda-fuel-server is running."""

    status: Literal["already_running", "started"]
    detail: str


@dataclass(frozen=True)
class AutostartResult:
    """Outcome of checking calendars and ensuring server state."""

    action: Literal["no_action", "already_running", "started", "error"]
    matched_event: MatchedEvent | None
    detail: str
    calendar_errors: dict[str, str] = field(default_factory=dict)


def _parse_rfc3339(value: str) -> datetime:
    """Parse an RFC3339 timestamp string (including trailing Z)."""
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def check_and_ensure_server(
    calendar_ids: Sequence[str],
    *,
    now: datetime,
    lookahead_minutes: int = 75,
    list_events: Callable[[str, datetime, datetime], list[dict[str, Any]]],
    ensure_server_running: Callable[[], ServerEnsureResult],
) -> AutostartResult:
    """Check calendars for an active or upcoming timed event and start the server if needed."""
    now_ref = ensure_utc(now) if now.tzinfo is None else now
    window_end = now_ref + timedelta(minutes=lookahead_minutes)
    matched: MatchedEvent | None = None
    calendar_errors: dict[str, str] = {}

    for cal_id in calendar_ids:
        try:
            events = list_events(cal_id, now_ref, window_end)
        except Exception as exc:
            calendar_errors[cal_id] = str(exc)
            continue
        for ev in events:
            if ev.get("status") == "cancelled":
                continue
            start_dt_str = (ev.get("start") or {}).get("dateTime")
            if not start_dt_str:
                continue
            end_dt_str = (ev.get("end") or {}).get("dateTime")
            start_dt = ensure_utc(_parse_rfc3339(str(start_dt_str)))
            if start_dt > ensure_utc(window_end):
                continue
            if end_dt_str:
                end_dt = ensure_utc(_parse_rfc3339(str(end_dt_str)))
                if end_dt <= ensure_utc(now_ref):
                    continue
            matched = MatchedEvent(
                calendar_id=cal_id,
                summary=str(ev.get("summary") or "(untitled)"),
                start=str(start_dt_str),
                end=str(end_dt_str) if end_dt_str else None,
            )
            break
        if matched is not None:
            break

    if matched is None:
        if calendar_ids and len(calendar_errors) == len(calendar_ids):
            return AutostartResult(
                action="error",
                matched_event=None,
                detail="All calendar queries failed",
                calendar_errors=calendar_errors,
            )
        return AutostartResult(
            action="no_action",
            matched_event=None,
            detail=f"No shift or shopping trip within {lookahead_minutes} minutes",
            calendar_errors=calendar_errors,
        )

    ensure_res = ensure_server_running()
    return AutostartResult(
        action=ensure_res.status,
        matched_event=matched,
        detail=ensure_res.detail,
        calendar_errors=calendar_errors,
    )


class GoogleCalendarClient:
    """Minimal Google Calendar v3 read-only client."""

    _BASE_URL = "https://www.googleapis.com/calendar/v3"

    def __init__(
        self,
        token_provider: Callable[[], str],
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._token_provider = token_provider
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds

    def list_events(
        self,
        calendar_id: str,
        window_start: datetime,
        window_end: datetime,
        *,
        max_results: int = 10,
    ) -> list[dict[str, Any]]:
        encoded_id = quote(calendar_id, safe="")
        url = f"{self._BASE_URL}/calendars/{encoded_id}/events"
        params = {
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": str(max_results),
            "timeMin": window_start.isoformat(),
            "timeMax": window_end.isoformat(),
        }
        headers = {"Authorization": f"Bearer {self._token_provider()}"}

        if self._http_client is not None:
            resp = self._http_client.get(
                url, params=params, headers=headers, timeout=self._timeout_seconds
            )
        else:
            with httpx.Client(timeout=self._timeout_seconds) as client:
                resp = client.get(url, params=params, headers=headers)

        if resp.status_code != 200:
            raise RuntimeError(
                f"Google Calendar API error {resp.status_code} for {calendar_id}: {resp.text[:300]}"
            )
        data = resp.json()
        return list(data.get("items") or [])


class CachedCalendarShiftEndProvider:
    """Fetches the active/upcoming calendar shift end time with a 10-minute cache."""

    def __init__(
        self,
        calendar_ids: Sequence[str],
        creds_path: Path | None,
        *,
        cache_ttl_seconds: float = 600.0,
        timeout_seconds: float = 2.0,
    ) -> None:
        self._calendar_ids = [c.strip() for c in calendar_ids if c.strip()]
        self._creds_path = creds_path
        self._cache_ttl_seconds = cache_ttl_seconds
        self._timeout_seconds = timeout_seconds
        self._cached_at: datetime | None = None
        self._cached_end: datetime | None = None
        self._client: GoogleCalendarClient | None = None
        self._lock = threading.Lock()

    def _get_client(self) -> GoogleCalendarClient | None:
        if not self._calendar_ids or self._creds_path is None or not self._creds_path.exists():
            return None
        if self._client is None:
            from google.auth.transport.requests import Request
            from google.oauth2 import service_account

            creds = service_account.Credentials.from_service_account_file(
                str(self._creds_path),
                scopes=["https://www.googleapis.com/auth/calendar.readonly"],
            )

            def token_provider() -> str:
                if not creds.valid or not creds.token:
                    creds.refresh(Request())
                return str(creds.token)

            self._client = GoogleCalendarClient(
                token_provider=token_provider,
                timeout_seconds=self._timeout_seconds,
            )
        return self._client

    def __call__(self, now_utc: datetime) -> datetime | None:
        now_ref = ensure_utc(now_utc)
        with self._lock:
            if (
                self._cached_at is not None
                and 0.0 <= (now_ref - self._cached_at).total_seconds() < self._cache_ttl_seconds
            ):
                if self._cached_end is None:
                    return None
                if self._cached_end > now_ref:
                    return self._cached_end

            client = self._get_client()
            if client is None:
                return None

            window_end = now_ref + timedelta(hours=12)
            active_ends: list[datetime] = []
            upcoming_events: list[tuple[datetime, datetime]] = []
            for cal_id in self._calendar_ids:
                try:
                    events = client.list_events(cal_id, now_ref, window_end)
                except Exception:
                    continue
                for ev in events:
                    if ev.get("status") == "cancelled":
                        continue
                    start_str = (ev.get("start") or {}).get("dateTime")
                    end_str = (ev.get("end") or {}).get("dateTime")
                    if not start_str or not end_str:
                        continue
                    start_dt = ensure_utc(_parse_rfc3339(str(start_str)))
                    end_dt = ensure_utc(_parse_rfc3339(str(end_str)))
                    if end_dt <= now_ref:
                        continue
                    if start_dt <= now_ref < end_dt:
                        active_ends.append(end_dt)
                    elif now_ref < start_dt <= now_ref + timedelta(minutes=30):
                        upcoming_events.append((start_dt, end_dt))

            best_end: datetime | None = None
            if active_ends:
                best_end = max(active_ends)
            elif upcoming_events:
                upcoming_events.sort(key=lambda item: (item[0], item[1]))
                best_end = upcoming_events[0][1]

            self._cached_at = now_ref
            self._cached_end = best_end
            return best_end


def run_ensure_server_script(
    script_path: Path,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> ServerEnsureResult:
    """Invoke ensure_server_running.ps1 silently and classify its result."""
    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path),
    ]
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    proc = runner(cmd, **kwargs)
    if proc.returncode != 0:
        err_detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        raise RuntimeError(f"ensure_server_running.ps1 failed: {err_detail}")
    output = (proc.stdout or "").strip()
    status: Literal["already_running", "started"] = (
        "already_running" if "ALREADY_RUNNING" in output else "started"
    )
    return ServerEnsureResult(status=status, detail=output)


def _resolve_project_path(project_root: Path, raw_path: str | Path) -> Path:
    path = Path(raw_path)
    return path if path.is_absolute() else project_root / path


def _append_log_line(log_path: Path, line: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _format_log_line(now: datetime, result: AutostartResult) -> str:
    parts = [now.isoformat(timespec="seconds"), f"action={result.action}"]
    if result.matched_event is not None:
        parts.append(
            f'event="{result.matched_event.summary}" @ {result.matched_event.start}'
        )
    parts.append(f"detail={result.detail}")
    if result.calendar_errors:
        errs = "; ".join(f"{k}: {v}" for k, v in result.calendar_errors.items())
        parts.append(f"calendar_errors={errs}")
    return " | ".join(parts)


def cli_main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for the silent Google Calendar autostart check."""
    parser = argparse.ArgumentParser(
        description="Check Google Calendar and start mazda-fuel-server if a Shift or Shopping Run is active/upcoming."
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print the check summary to stdout.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    from google.auth.transport.requests import Request
    from google.oauth2 import service_account

    from mazda_fuel_advisor.config import RuntimeSettings, load_app_config

    project_root = Path(__file__).resolve().parents[2]
    settings = RuntimeSettings(_env_file=project_root / ".env")
    app_config = load_app_config(_resolve_project_path(project_root, settings.config_path))
    now = datetime.now(ZoneInfo(app_config.vehicle.timezone))
    log_path = _resolve_project_path(project_root, settings.calendar_autostart_log_path)

    calendar_ids = [
        cid.strip() for cid in settings.google_calendar_ids.split(",") if cid.strip()
    ]
    creds_raw = (
        settings.google_calendar_credentials_path
        or settings.google_sheets_credentials_path
    )
    if not calendar_ids or not creds_raw:
        msg = "Missing GOOGLE_CALENDAR_IDS or credentials path in .env"
        _append_log_line(log_path, f"{now.isoformat(timespec='seconds')} | action=error | detail={msg}")
        if args.verbose and sys.stdout is not None:
            print(msg)
        return 1

    creds_path = _resolve_project_path(project_root, creds_raw)
    if not creds_path.exists():
        msg = f"Credentials file not found: {creds_path}"
        _append_log_line(log_path, f"{now.isoformat(timespec='seconds')} | action=error | detail={msg}")
        if args.verbose and sys.stdout is not None:
            print(msg)
        return 1

    creds = service_account.Credentials.from_service_account_file(
        str(creds_path),
        scopes=["https://www.googleapis.com/auth/calendar.readonly"],
    )

    def token_provider() -> str:
        if not creds.valid or not creds.token:
            creds.refresh(Request())
        return str(creds.token)

    client = GoogleCalendarClient(token_provider=token_provider)
    script_path = project_root / "scripts" / "ensure_server_running.ps1"

    try:
        result = check_and_ensure_server(
            calendar_ids,
            now=now,
            lookahead_minutes=settings.calendar_autostart_lookahead_minutes,
            list_events=client.list_events,
            ensure_server_running=lambda: run_ensure_server_script(script_path),
        )
    except Exception as exc:
        msg = f"{now.isoformat(timespec='seconds')} | action=error | detail={exc}"
        _append_log_line(log_path, msg)
        if args.verbose and sys.stdout is not None:
            print(msg)
        return 1

    line = _format_log_line(now, result)
    _append_log_line(log_path, line)
    if args.verbose and sys.stdout is not None:
        print(line)
    return 1 if result.action == "error" else 0


if __name__ == "__main__":
    raise SystemExit(cli_main())

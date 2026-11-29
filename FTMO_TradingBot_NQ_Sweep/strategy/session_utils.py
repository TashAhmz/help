"""Shared IANA-time-zone session helpers."""

from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd


def parse_hhmm(value: str) -> time:
    try:
        return datetime.strptime(value, "%H:%M").time()
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Time must use HH:MM format: {value!r}") from exc


def session_for_timestamp(
    timestamp: pd.Timestamp,
    windows: tuple[dict, ...],
) -> str | None:
    """Return the matching session name for an aware timestamp, else None."""
    ts = pd.Timestamp(timestamp)
    if ts.tzinfo is None:
        raise ValueError("Session timestamps must be timezone-aware")

    ts = ts.tz_convert("UTC")
    matches: list[str] = []

    for window in windows:
        timezone_name = str(window["timezone"])
        try:
            local = ts.tz_convert(ZoneInfo(timezone_name))
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown IANA timezone: {timezone_name}") from exc

        start = parse_hhmm(window["start"])
        end = parse_hhmm(window["end"])
        if not start < end:
            raise ValueError("Session start must be before session end")
        if start <= local.time() < end:
            matches.append(str(window["name"]))

    if len(matches) > 1:
        raise ValueError(f"Overlapping session windows for {ts}: {matches}")
    return matches[0] if matches else None

from __future__ import annotations

import re

from .gtfs import parse_gtfs_time

NON_BOARDING_RE = re.compile(r"посадк.*высадк.*нет")


def is_non_boarding_stop_name(stop_name: str) -> bool:
    return bool(NON_BOARDING_RE.search((stop_name or "").casefold()))


def is_boardable_stop(stop_name: str, location_type: str = "") -> bool:
    """Return True if passengers can normally board/alight at the stop."""
    return (location_type or "").strip() in {"", "0"} and not is_non_boarding_stop_name(stop_name)


def parse_stop_sequence(value: str | None) -> int | None:
    """Parse GTFS non-negative integer stop_sequence, rejecting blanks/negatives."""
    text = (value or "").strip()
    if not text or not text.isdigit():
        return None
    return int(text)


def clean_departure_time(departure_time: str | None, arrival_time: str | None = None) -> int | None:
    """Parse departure_time (falling back to arrival_time) after stripping whitespace."""
    raw = (departure_time or "").strip() or (arrival_time or "").strip()
    if not raw:
        return None
    try:
        return parse_gtfs_time(raw)
    except ValueError:
        return None


def normalize_date_range(
    start_date: str,
    end_date: str,
    *,
    reverse_invalid_ranges: bool,
) -> tuple[str, str]:
    start = (start_date or "").strip()
    end = (end_date or "").strip()
    if reverse_invalid_ranges and start and end and start > end:
        return end, start
    return start, end

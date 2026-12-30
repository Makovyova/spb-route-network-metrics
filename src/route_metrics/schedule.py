from __future__ import annotations

import csv
import zipfile
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .cleaning import normalize_date_range
from .gtfs import iter_table


ANALYSIS_DATES = ("2026-08-13", "2026-08-16")


def active_services(
    archive: zipfile.ZipFile,
    date: str,
    *,
    reverse_invalid_ranges: bool,
) -> set[str]:
    day = datetime.strptime(date, "%Y-%m-%d")
    date_key = day.strftime("%Y%m%d")
    weekday = day.strftime("%A").lower()
    services: set[str] = set()
    if "calendar.txt" in archive.namelist():
        for row in iter_table(archive, "calendar.txt"):
            start, end = normalize_date_range(
                row["start_date"], row["end_date"],
                reverse_invalid_ranges=reverse_invalid_ranges
            )
            if start <= date_key <= end and row.get(weekday) == "1":
                services.add(row["service_id"])
    if "calendar_dates.txt" in archive.namelist():
        exceptions: dict[str, str] = {}
        for row in iter_table(archive, "calendar_dates.txt"):
            if row.get("date") == date_key:
                exceptions[row["service_id"]] = row.get("exception_type", "")
        for service_id, exception_type in exceptions.items():
            if exception_type == "1":
                services.add(service_id)
            elif exception_type == "2":
                services.discard(service_id)
    return services

def select_analysis_dates(
    feed_path: str,
    *,
    threshold_ratio: float = 0.9,
    reverse_invalid_ranges: bool = True,
) -> tuple[str, str]:
    """Pick latest weekday and weekend date with active trips >= threshold_ratio of max."""
    with zipfile.ZipFile(feed_path) as archive:
        trips_by_service: Counter[str] = Counter(
            row["service_id"] for row in iter_table(archive, "trips.txt")
        )
        bounds: list[tuple[str, str]] = []
        if "calendar.txt" in archive.namelist():
            for row in iter_table(archive, "calendar.txt"):
                s, e = normalize_date_range(
                    row.get("start_date", ""), row.get("end_date", ""),
                    reverse_invalid_ranges=reverse_invalid_ranges,
                )
                if len(s) == 8 and len(e) == 8:
                    bounds.append((s, e))
        if not bounds:
            return ANALYSIS_DATES
        min_d = datetime.strptime(min(s for s, _ in bounds), "%Y%m%d")
        max_d = datetime.strptime(max(e for _, e in bounds), "%Y%m%d")
        # Restrict search window to at most 400 days ending at max_d for speed
        if (max_d - min_d).days > 400:
            min_d = max_d - timedelta(days=400)
        weekday_counts: list[tuple[str, int]] = []
        weekend_counts: list[tuple[str, int]] = []
        cur = min_d
        while cur <= max_d:
            iso = cur.strftime("%Y-%m-%d")
            svcs = active_services(archive, iso, reverse_invalid_ranges=reverse_invalid_ranges)
            count = sum(trips_by_service[s] for s in svcs)
            (weekend_counts if cur.weekday() >= 5 else weekday_counts).append((iso, count))
            cur += timedelta(days=1)
    def pick_latest(items: list[tuple[str, int]], fallback: str) -> str:
        if not items:
            return fallback
        peak = max(c for _, c in items)
        if peak == 0:
            return fallback
        eligible = [d for d, c in items if c >= peak * threshold_ratio]
        return eligible[-1] if eligible else fallback
    return pick_latest(weekday_counts, ANALYSIS_DATES[0]), pick_latest(weekend_counts, ANALYSIS_DATES[1])

def compare_calendar_policies(
    feed_path: str,
    dates: tuple[str, ...] = ANALYSIS_DATES,
    wait_by_date: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    rows = []
    with zipfile.ZipFile(feed_path) as archive:
        trips_by_service: Counter[str] = Counter()
        routes_by_service: dict[str, set[str]] = {}
        for trip in iter_table(archive, "trips.txt"):
            service_id = trip["service_id"]
            trips_by_service[service_id] += 1
            routes_by_service.setdefault(service_id, set()).add(trip["route_id"])
        for date in dates:
            for policy, reverse in (("strict_GTFS", False), ("swap_reversed_dates", True)):
                services = active_services(archive, date, reverse_invalid_ranges=reverse)
                active_trips = sum(trips_by_service[s] for s in services)
                routes = set().union(*(routes_by_service.get(s, set()) for s in services)) if services else set()
                rows.append({
                    "date": date,
                    "policy": policy,
                    "active_services": len(services),
                    "active_trips": active_trips,
                    "active_routes": len(routes),
                    "mean_group_expected_wait_seconds": (
                        wait_by_date.get(date, "") if (wait_by_date and active_trips > 0) else ""
                    ),
                })
    return rows

def write_calendar_policy_comparison(
    feed_path: str,
    output_dir: str,
    wait_by_date: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    rows = compare_calendar_policies(feed_path, wait_by_date=wait_by_date)
    path = Path(output_dir) / "calendar_policy_comparison.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return rows

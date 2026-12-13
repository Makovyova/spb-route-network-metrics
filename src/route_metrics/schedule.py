from __future__ import annotations

import csv
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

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
            start, end = row["start_date"], row["end_date"]
            if reverse_invalid_ranges and start > end:
                start, end = end, start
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


def compare_calendar_policies(feed_path: str, dates: tuple[str, ...] = ANALYSIS_DATES) -> list[dict[str, Any]]:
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
                routes = set().union(*(routes_by_service.get(s, set()) for s in services)) if services else set()
                rows.append({
                    "date": date,
                    "policy": policy,
                    "active_services": len(services),
                    "active_trips": sum(trips_by_service[s] for s in services),
                    "active_routes": len(routes),
                })
    return rows


def write_calendar_policy_comparison(feed_path: str, output_dir: str) -> list[dict[str, Any]]:
    rows = compare_calendar_policies(feed_path)
    path = Path(output_dir) / "calendar_policy_comparison.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return rows
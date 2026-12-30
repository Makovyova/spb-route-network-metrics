from __future__ import annotations

import csv
import io
import math
import sqlite3
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterator


REQUIRED_TABLES = ("routes.txt", "trips.txt", "stops.txt", "stop_times.txt")


def parse_gtfs_time(value: str) -> int:
    """Convert HH:MM:SS to seconds, preserving GTFS hours beyond 24."""
    parts = value.split(":")
    if len(parts) != 3:
        raise ValueError(f"Invalid GTFS time: {value!r}")
    hours, minutes, seconds = (int(part) for part in parts)
    if hours < 0 or not 0 <= minutes < 60 or not 0 <= seconds < 60:
        raise ValueError(f"Invalid GTFS time: {value!r}")
    return hours * 3600 + minutes * 60 + seconds


def iter_table(archive: zipfile.ZipFile, table: str) -> Iterator[dict[str, str]]:
    try:
        source = archive.open(table)
    except KeyError as exc:
        raise ValueError(f"Required GTFS table is missing: {table}") from exc
    with source, io.TextIOWrapper(source, encoding="utf-8-sig", newline="") as text:
        yield from csv.DictReader(text)


@dataclass(frozen=True)
class Stop:
    stop_id: str
    name: str
    lat: float
    lon: float


@dataclass
class Audit:
    table_rows: dict[str, int]
    errors: Counter[str]
    warnings: Counter[str]
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, object]:
        return {
            "table_rows": dict(sorted(self.table_rows.items())),
            "errors": dict(sorted(self.errors.items())),
            "warnings": dict(sorted(self.warnings.items())),
            "diagnostics": dict(sorted(self.diagnostics.items())),
        }


def read_stops(archive: zipfile.ZipFile, audit: Audit) -> dict[str, Stop]:
    from .cleaning import is_non_boarding_stop_name

    result: dict[str, Stop] = {}
    seen: set[str] = set()
    count = 0
    for row in iter_table(archive, "stops.txt"):
        count += 1
        stop_id = row.get("stop_id", "").strip()
        if not stop_id:
            audit.errors["stops.missing_stop_id"] += 1
            continue
        if stop_id in seen:
            audit.errors["stops.duplicate_stop_id"] += 1
            continue
        seen.add(stop_id)
        try:
            lat, lon = float(row["stop_lat"]), float(row["stop_lon"])
        except (KeyError, ValueError):
            audit.errors["stops.invalid_coordinates"] += 1
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            audit.errors["stops.invalid_coordinates"] += 1
            continue
        if abs(lat) < 1.0 and abs(lon) < 1.0:
            audit.warnings["stops.near_zero_coordinates"] += 1
        location_type = row.get("location_type", "").strip()
        stop_name = row.get("stop_name", "")
        if location_type in {"", "0"} and is_non_boarding_stop_name(stop_name):
            audit.warnings["stops.non_boarding_terminal_stop"] += 1
        result[stop_id] = Stop(stop_id, row.get("stop_name", ""), lat, lon)
    audit.table_rows["stops.txt"] = count
    return result


def audit_feed(path: str) -> tuple[Audit, dict[str, Stop]]:
    audit = Audit({}, Counter(), Counter())
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        for table in REQUIRED_TABLES:
            if table not in names:
                audit.errors[f"missing_table.{table}"] += 1
        if any(f"missing_table.{table}" in audit.errors for table in REQUIRED_TABLES):
            return audit, {}

        stops = read_stops(archive, audit)
        route_ids: set[str] = set()
        route_count = 0
        for row in iter_table(archive, "routes.txt"):
            route_count += 1
            route_id = row.get("route_id", "").strip()
            if not route_id:
                audit.errors["routes.missing_route_id"] += 1
            elif route_id in route_ids:
                audit.errors["routes.duplicate_route_id"] += 1
            route_ids.add(route_id)
        audit.table_rows["routes.txt"] = route_count

        trip_to_route: dict[str, str] = {}
        trip_meta: dict[str, tuple[str, str, str]] = {}
        trip_count = 0
        for row in iter_table(archive, "trips.txt"):
            trip_count += 1
            trip_id, route_id = row.get("trip_id", "").strip(), row.get("route_id", "").strip()
            service_id = row.get("service_id", "").strip()
            direction_id = row.get("direction_id", "").strip()
            if not trip_id:
                audit.errors["trips.missing_trip_id"] += 1
            elif trip_id in trip_to_route:
                audit.errors["trips.duplicate_trip_id"] += 1
            if route_id not in route_ids:
                audit.errors["trips.unknown_route_id"] += 1
            if not direction_id:
                audit.warnings["trips.blank_direction_id"] += 1
            if trip_id:
                trip_to_route[trip_id] = route_id
                trip_meta[trip_id] = (service_id, route_id, direction_id)
        audit.table_rows["trips.txt"] = trip_count

        service_ids: set[str] = set()
        calendar_count = 0
        for row in iter_table(archive, "calendar.txt") if "calendar.txt" in names else ():
            calendar_count += 1
            service_ids.add(row.get("service_id", ""))
            start, end = row.get("start_date", ""), row.get("end_date", "")
            if not start or not end:
                audit.warnings["calendar.missing_range_boundary"] += 1
            elif start > end:
                audit.warnings["calendar.reversed_date_range"] += 1
        if "calendar.txt" in names:
            audit.table_rows["calendar.txt"] = calendar_count

        if "calendar_dates.txt" in names:
            exception_count = 0
            for row in iter_table(archive, "calendar_dates.txt"):
                exception_count += 1
                if row.get("service_id", "") not in service_ids:
                    audit.warnings["calendar_dates.unknown_service_id"] += 1
                if row.get("exception_type") not in {"1", "2"}:
                    audit.errors["calendar_dates.invalid_exception_type"] += 1
            audit.table_rows["calendar_dates.txt"] = exception_count

        if "frequencies.txt" in names:
            frequency_count = 0
            freq_trip_ids: set[str] = set()
            estimated_expanded_trips = 0
            for row in iter_table(archive, "frequencies.txt"):
                frequency_count += 1
                tid = row.get("trip_id", "").strip()
                if tid in trip_to_route:
                    freq_trip_ids.add(tid)
                exact_times = row.get("exact_times", "").strip()
                audit.warnings[f"frequencies.exact_times_{exact_times or 'blank'}"] += 1
                try:
                    headway = int(row.get("headway_secs", ""))
                    start = parse_gtfs_time(row.get("start_time", ""))
                    end = parse_gtfs_time(row.get("end_time", ""))
                    if headway <= 0 or end <= start:
                        audit.errors["frequencies.invalid_interval"] += 1
                    else:
                        estimated_expanded_trips += math.ceil((end - start) / headway)
                except ValueError:
                    audit.errors["frequencies.invalid_interval"] += 1
            audit.table_rows["frequencies.txt"] = frequency_count
            if freq_trip_ids:
                audit.diagnostics["frequencies_unique_trips_referenced"] = len(freq_trip_ids)
                audit.diagnostics["frequencies_estimated_expanded_trips"] = estimated_expanded_trips
                audit.diagnostics["frequencies_trip_expansion_ratio"] = round(
                        estimated_expanded_trips / max(1, len(freq_trip_ids)), 2
                )
                if estimated_expanded_trips > 5 * max(1, trip_count):
                    audit.warnings["frequencies.implausible_trip_expansion_over_5x"] += len(freq_trip_ids)
        if "transfers.txt" in names:
            audit.table_rows["transfers.txt"] = sum(1 for _ in iter_table(archive, "transfers.txt"))
        else:
            audit.table_rows["transfers.txt"] = 0
            audit.warnings["transfers.optional_table_absent"] += 1

        stop_time_count = 0
        with tempfile.TemporaryDirectory() as temp_dir:
            connection = sqlite3.connect(f"{temp_dir}/audit.sqlite")
            connection.execute(
                "CREATE TABLE seen_trip_sequences (trip_id TEXT, sequence INTEGER, "
                "PRIMARY KEY (trip_id, sequence)) WITHOUT ROWID"
            )
            connection.execute(
                "CREATE TABLE stop_time_order (trip_id TEXT, sequence INTEGER, "
                "arrival INTEGER, departure INTEGER)"
            )
            connection.execute(
                "CREATE TABLE departure_events ("
                "service_id TEXT, route_id TEXT, direction_id TEXT, "
                "stop_id TEXT, departure INTEGER)"
            )
            for row in iter_table(archive, "stop_times.txt"):
                stop_time_count += 1
                trip_id = row.get("trip_id", "").strip()
                stop_id = row.get("stop_id", "").strip()
                sequence_text = row.get("stop_sequence", "").strip()
                if trip_id not in trip_to_route:
                    audit.errors["stop_times.unknown_trip_id"] += 1
                if stop_id not in stops:
                    audit.errors["stop_times.unknown_stop_id"] += 1
                try:
                    sequence = int(sequence_text)
                except ValueError:
                    audit.errors["stop_times.invalid_stop_sequence"] += 1
                    continue
                if sequence < 0:
                    audit.errors["stop_times.negative_stop_sequence"] += 1
                inserted = connection.execute(
                    "INSERT OR IGNORE INTO seen_trip_sequences VALUES (?, ?)",
                    (trip_id, sequence),
                )
                if inserted.rowcount == 0:
                    audit.errors["stop_times.duplicate_trip_sequence"] += 1
                parsed: dict[str, int | None] = {}
                for field in ("arrival_time", "departure_time"):
                    value = row.get(field, "").strip()
                    if not value:
                        audit.warnings[f"stop_times.blank_{field}"] += 1
                        parsed[field] = None
                        continue
                    try:
                        parsed[field] = parse_gtfs_time(value)
                    except ValueError:
                        audit.errors[f"stop_times.invalid_{field}"] += 1
                        parsed[field] = None
                connection.execute(
                    "INSERT INTO stop_time_order VALUES (?, ?, ?, ?)",
                    (trip_id, sequence, parsed["arrival_time"], parsed["departure_time"]),
                )
                eff_dep = parsed["departure_time"] if parsed["departure_time"] is not None else parsed["arrival_time"]
                if trip_id in trip_meta and eff_dep is not None:
                    service_id, route_id, direction_id = trip_meta[trip_id]
                    connection.execute(
                            "INSERT INTO departure_events VALUES (?, ?, ?, ?, ?)",
                            (service_id, route_id, direction_id, stop_id, eff_dep),
                    )
            non_monotonic = connection.execute(
                "SELECT COUNT(*) FROM ("
                "SELECT arrival, departure, "
                "LAG(departure) OVER (PARTITION BY trip_id ORDER BY sequence) AS prior_departure "
                "FROM stop_time_order"
                ") WHERE (arrival IS NOT NULL AND prior_departure IS NOT NULL "
                "AND arrival < prior_departure) OR "
                "(arrival IS NOT NULL AND departure IS NOT NULL AND arrival > departure)"
            ).fetchone()[0]
            if non_monotonic:
                audit.warnings["stop_times.non_monotonic_time_rows"] += non_monotonic
            dup_groups, dup_extra_rows = connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(cnt - 1), 0) FROM ("
                    "SELECT COUNT(*) AS cnt FROM departure_events "
                    "GROUP BY service_id, route_id, direction_id, stop_id, departure "
                    "HAVING COUNT(*) > 1)"
            ).fetchone()
            if dup_extra_rows:
                audit.warnings["stop_times.same_route_duplicate_departure_rows"] += dup_extra_rows
                audit.diagnostics["same_route_duplicate_departure_groups"] = dup_groups
                audit.diagnostics["same_route_duplicate_extra_rows"] = dup_extra_rows
            connection.close()
        audit.table_rows["stop_times.txt"] = stop_time_count
        if not stops:
            audit.warnings["stops.no_valid_coordinates"] += 1
    return audit, stops

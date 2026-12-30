from __future__ import annotations

import csv
import math
import sqlite3
import tempfile
import zipfile
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path
from typing import Any

from .cleaning import clean_departure_time, parse_stop_sequence
from .gtfs import Stop, iter_table
from .schedule import ANALYSIS_DATES, active_services


DEPARTURE_TIMES = range(7 * 3600, 19 * 3600, 5 * 60)
TRANSFER_BUFFERS = (3, 5, 7)


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as source:
        return list(csv.DictReader(source))


def _write_csv(path: Path, rows: list[dict[str, Any]], fields: list[str] | None = None) -> None:
    if not rows and not fields:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=fields or list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _distance_km(first: Stop, second: Stop) -> float:
    earth_radius_km = 6371.0088
    lat1, lat2 = math.radians(first.lat), math.radians(second.lat)
    dlat = lat2 - lat1
    dlon = math.radians(second.lon - first.lon)
    value = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * earth_radius_km * math.asin(min(1.0, math.sqrt(value)))


def _active_trip_times(
    archive: zipfile.ZipFile,
    wanted_directions: set[tuple[str, str]],
    date: str,
) -> dict[str, tuple[str, str]]:
    services = active_services(archive, date, reverse_invalid_ranges=True)
    trips = {
        row["trip_id"]: (row["route_id"], row.get("direction_id", ""))
        for row in iter_table(archive, "trips.txt")
        if row.get("service_id") in services
        and (row.get("route_id", ""), row.get("direction_id", "")) in wanted_directions
    }
    return trips


def _transfer_location_map(
    edge_rows: list[dict[str, str]],
    stop_directions: dict[str, set[tuple[str, str]]],
    stops: dict[str, Stop],
) -> dict[tuple[tuple[str, str], tuple[str, str]], list[tuple[str, str, int]]]:
    result: dict[tuple[tuple[str, str], tuple[str, str]], list[tuple[str, str, int]]] = defaultdict(list)
    for row in edge_rows:
        first = (row["from_route_id"], row["from_direction_id"])
        second = (row["to_route_id"], row["to_direction_id"])
        for location in row.get("locations", "").split(";"):
            if not location:
                continue
            pieces = location.split("|")
            if len(pieces) == 1:
                first_stop = second_stop = pieces[0]
            elif len(pieces) == 2:
                a, b = pieces
                if first in stop_directions.get(a, set()) and second in stop_directions.get(b, set()):
                    first_stop, second_stop = a, b
                elif first in stop_directions.get(b, set()) and second in stop_directions.get(a, set()):
                    first_stop, second_stop = b, a
                else:
                    continue
            else:
                continue
            if first_stop not in stops or second_stop not in stops:
                continue
            walk_seconds = int(math.ceil(_distance_km(stops[first_stop], stops[second_stop]) * 1000 / 1.2))
            result[(first, second)].append((first_stop, second_stop, walk_seconds))
    return result


def _can_reach(
    direction: tuple[str, str],
    origin: str,
    destination: str,
    adjacency: dict[tuple[str, str], dict[str, set[str]]],
) -> bool:
    if origin == destination:
        return True
    outgoing = adjacency.get(direction, {})
    visited, stack = {origin}, [origin]
    while stack:
        current = stack.pop()
        for neighbor in outgoing.get(current, set()):
            if neighbor == destination:
                return True
            if neighbor not in visited:
                visited.add(neighbor)
                stack.append(neighbor)
    return False


def _select_pairs(
    results_dir: Path,
    stops: dict[str, Stop],
    stop_directions: dict[str, set[tuple[str, str]]],
    transfer_locations: dict[tuple[tuple[str, str], tuple[str, str]], list[tuple[str, str, int]]],
    active_directions: set[tuple[str, str]],
    direction_adjacency: dict[tuple[str, str], dict[str, set[str]]],
) -> list[dict[str, Any]]:
    metric_rows = _read_csv(results_dir / "selected_stop_window_metrics.csv")
    origins = []
    seen_origins = set()
    for row in metric_rows:
        if (
            row["date"] == ANALYSIS_DATES[0]
            and row["policy"] == "template_once"
            and row["window"] == "morning"
            and row["stop_id"] not in seen_origins
        ):
            seen_origins.add(row["stop_id"])
            origins.append(row["stop_id"])

    stop_rows = {row["stop_id"]: row for row in _read_csv(results_dir / "stop_metrics.csv")}
    team_stop_ids = {
        row["stop_id"] for row in _read_csv(results_dir / "district_stop_metrics.csv")
        if row.get("boardable") == "True"
    }
    external_destinations = [
        stop_id for stop_id, row in stop_rows.items()
        if stop_id not in team_stop_ids
        and row.get("boardable") == "True"
        and stop_id in stop_directions
    ]
    external_destinations.sort(
        key=lambda stop_id: (-int(stop_rows[stop_id]["route_count"]), stop_id)
    )
    destinations = list(dict.fromkeys(origins + external_destinations[:150]))

    candidates: list[dict[str, Any]] = []
    for origin in origins:
        origin_directions = stop_directions.get(origin, set()) & active_directions
        for destination in destinations:
            if destination == origin or destination not in stops:
                continue
            distance = _distance_km(stops[origin], stops[destination])
            if distance < 2:
                continue
            destination_directions = stop_directions.get(destination, set()) & active_directions
            direct = sorted(
                direction for direction in origin_directions & destination_directions
                if _can_reach(direction, origin, destination, direction_adjacency)
            )
            direct_set = set(direct)
            best_transfer_plan = None
            for (first, second), locations in transfer_locations.items():
                if first in origin_directions and second in destination_directions:
                    if first in direct_set or second in direct_set:
                        continue
                    for first_stop, second_stop, walk in locations:
                        if first_stop == origin or second_stop == destination:
                            continue
                        if not _can_reach(first, origin, first_stop, direction_adjacency):
                            continue
                        if not _can_reach(second, second_stop, destination, direction_adjacency):
                            continue
                        candidate_plan = (first, second, first_stop, second_stop, walk)
                        if best_transfer_plan is None or (
                            candidate_plan[4], candidate_plan[0], candidate_plan[1]
                        ) < (
                            best_transfer_plan[4], best_transfer_plan[0], best_transfer_plan[1]
                        ):
                            best_transfer_plan = candidate_plan
                if second in origin_directions and first in destination_directions:
                    if second in direct_set or first in direct_set:
                        continue
                    for first_stop, second_stop, walk in locations:
                        if second_stop == origin or first_stop == destination:
                            continue
                        if not _can_reach(second, origin, second_stop, direction_adjacency):
                            continue
                        if not _can_reach(first, first_stop, destination, direction_adjacency):
                            continue
                        candidate_plan = (second, first, second_stop, first_stop, walk)
                        if best_transfer_plan is None or (
                            candidate_plan[4], candidate_plan[0], candidate_plan[1]
                        ) < (
                            best_transfer_plan[4], best_transfer_plan[0], best_transfer_plan[1]
                        ):
                            best_transfer_plan = candidate_plan
            if best_transfer_plan is None:
                continue
            origin_row, destination_row = stop_rows[origin], stop_rows[destination]
            candidates.append({
                "origin_stop_id": origin,
                "origin_name": stops[origin].name,
                "origin_district": next(
                    (row["district"] for row in metric_rows if row["stop_id"] == origin),
                    "",
                ),
                "destination_stop_id": destination,
                "destination_name": stops[destination].name,
                "destination_district": "",
                "distance_km": round(distance, 2),
                "direct_directions": direct,
                "transfer_plan": best_transfer_plan,
                "origin_route_count": int(origin_row["route_count"]),
                "destination_route_count": int(destination_row["route_count"]),
                "destination_outside_variant": destination not in team_stop_ids,
            })

    candidates.sort(key=lambda pair: (
        not bool(pair["direct_directions"]),
        -pair["origin_route_count"] - pair["destination_route_count"],
        -pair["distance_km"],
        pair["origin_stop_id"],
        pair["destination_stop_id"],
    ))
    selected: list[dict[str, Any]] = []
    used_pairs: set[tuple[str, str]] = set()
    used_origins: set[str] = set()

    def add_first(options: list[dict[str, Any]]) -> bool:
        for pair in options:
            key = (pair["origin_stop_id"], pair["destination_stop_id"])
            if key not in used_pairs and pair["origin_stop_id"] not in used_origins:
                selected.append(pair)
                used_pairs.add(key)
                used_origins.add(pair["origin_stop_id"])
                return True
        return False

    districts = sorted({pair["origin_district"] for pair in candidates if pair["origin_district"]})
    for district in districts:
        local = [pair for pair in candidates if pair["origin_district"] == district]
        internal = [pair for pair in local if not pair["destination_outside_variant"]]
        add_first(internal or local)
    if not any(pair["transfer_plan"][4] > 0 for pair in selected):
        walking_pairs = [pair for pair in candidates if pair["transfer_plan"][4] > 0]
        if walking_pairs and len(selected) >= 5:
            removed = selected.pop()
            used_pairs.discard((removed["origin_stop_id"], removed["destination_stop_id"]))
            used_origins.discard(removed["origin_stop_id"])
        add_first(walking_pairs)
    if not any(pair["destination_outside_variant"] for pair in selected):
        outside = [pair for pair in candidates if pair["destination_outside_variant"]]
        if not add_first(outside):
            replacement = next(
                (index for index in range(len(selected) - 1, -1, -1)
                 if not selected[index]["destination_outside_variant"]),
                None,
            )
            if replacement is not None and outside:
                removed = selected.pop(replacement)
                used_pairs.discard((removed["origin_stop_id"], removed["destination_stop_id"]))
                used_origins.discard(removed["origin_stop_id"])
                add_first(outside)
    for pair in candidates:
        if len(selected) >= 5:
            break
        add_first([pair])
    return selected


def _trip_options(
    direction: tuple[str, str],
    trip_stops: list[tuple[str, int | None, int | None]],
    pairs: list[dict[str, Any]],
    direct_options: dict[int, list[tuple[int, int]]],
    first_options: dict[int, list[tuple[int, int]]],
    second_options: dict[int, list[tuple[int, int]]],
) -> None:
    positions: dict[str, list[tuple[int, int | None, int | None]]] = defaultdict(list)
    for index, (stop_id, arrival, departure) in enumerate(trip_stops):
        positions[stop_id].append((index, arrival, departure))
    for pair_index, pair in enumerate(pairs):
        if direction in pair["direct_directions"]:
            for origin_index, _, origin_departure in positions.get(pair["origin_stop_id"], []):
                if origin_departure is None:
                    continue
                for destination_index, destination_arrival, destination_departure in positions.get(pair["destination_stop_id"], []):
                    if destination_index > origin_index:
                        arrival = destination_arrival if destination_arrival is not None else destination_departure
                        if arrival is not None:
                            direct_options[pair_index].append((origin_departure, arrival))
        first_direction, second_direction, transfer_from, transfer_to, _walk = pair["transfer_plan"]
        if direction == first_direction:
            for origin_index, _, origin_departure in positions.get(pair["origin_stop_id"], []):
                if origin_departure is None:
                    continue
                for transfer_index, transfer_arrival, transfer_departure in positions.get(transfer_from, []):
                    if transfer_index > origin_index:
                        arrival = transfer_arrival if transfer_arrival is not None else transfer_departure
                        if arrival is not None:
                            first_options[pair_index].append((origin_departure, arrival))
        if direction == second_direction:
            for transfer_index, _, transfer_departure in positions.get(transfer_to, []):
                if transfer_departure is None:
                    continue
                for destination_index, destination_arrival, destination_departure in positions.get(pair["destination_stop_id"], []):
                    if destination_index > transfer_index:
                        arrival = destination_arrival if destination_arrival is not None else destination_departure
                        if arrival is not None:
                            second_options[pair_index].append((transfer_departure, arrival))


def _best_direct(options: list[tuple[int, int]], requested: int) -> int | None:
    arrivals = [arrival for departure, arrival in options if departure >= requested]
    return min(arrivals) if arrivals else None


def _best_transfer(
    first_options: list[tuple[int, int]],
    second_options: list[tuple[int, int]],
    requested: int,
    buffer_seconds: int,
    walking_seconds: int,
) -> tuple[int, int, int] | None:
    second = sorted(second_options)
    departures = [departure for departure, _ in second]
    suffix_best: list[tuple[int, int]] = [(0, 0)] * len(second)
    best = (float("inf"), -1)
    for index in range(len(second) - 1, -1, -1):
        option = second[index]
        if option[1] < best[0]:
            best = (option[1], index)
        suffix_best[index] = best

    best_result = None
    for first_departure, first_arrival in first_options:
        if first_departure < requested:
            continue
        minimum_change = walking_seconds + buffer_seconds
        index = bisect_left(departures, first_arrival + minimum_change)
        if index >= len(second):
            continue
        second_arrival, best_index = suffix_best[index]
        second_departure = second[best_index][0]
        candidate = (second_arrival, first_arrival, second_departure)
        if best_result is None or candidate[0] < best_result[0] or (
            candidate[0] == best_result[0]
            and (candidate[2] - candidate[1]) < (best_result[2] - best_result[1])
        ):
            best_result = candidate
    return best_result


def analyze_transfers(feed_path: str, results_dir: str) -> dict[str, int]:
    root = Path(results_dir)
    root.mkdir(parents=True, exist_ok=True)
    stop_rows = _read_csv(root / "stop_metrics.csv")
    stops = {
        row["stop_id"]: Stop(
            row["stop_id"], row["stop_name"], float(row["latitude"]), float(row["longitude"])
        )
        for row in stop_rows
    }
    membership_rows = _read_csv(root / "stop_route_directions.csv")
    stop_directions: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for row in membership_rows:
        if row.get("boardable", "True") == "True":
            stop_directions[row["stop_id"]].add((row["route_id"], row["direction_id"]))
    edge_rows = _read_csv(root / "route_graph_edges.csv")
    transfer_locations = _transfer_location_map(edge_rows, stop_directions, stops)
    direction_adjacency: dict[tuple[str, str], dict[str, set[str]]] = defaultdict(
        lambda: defaultdict(set)
    )
    for row in _read_csv(root / "route_direction_edges.csv"):
        direction_adjacency[(row["route_id"], row["direction_id"])][row["from_stop_id"]].add(
            row["to_stop_id"]
        )
    date = ANALYSIS_DATES[0]

    with zipfile.ZipFile(feed_path) as archive:
        services = active_services(archive, date, reverse_invalid_ranges=True)
        active_directions = {
            (row["route_id"], row.get("direction_id", ""))
            for row in iter_table(archive, "trips.txt")
            if row.get("service_id") in services
        }
        pairs = _select_pairs(
            root, stops, stop_directions, transfer_locations,
            active_directions, direction_adjacency,
        )
        all_directions = set()
        for pair in pairs:
            all_directions.update(pair["direct_directions"])
            first_direction, second_direction, *_ = pair["transfer_plan"]
            all_directions.add(first_direction)
            all_directions.add(second_direction)
        trip_info = _active_trip_times(archive, all_directions, date)
        direct_options: dict[int, list[tuple[int, int]]] = defaultdict(list)
        first_options: dict[int, list[tuple[int, int]]] = defaultdict(list)
        second_options: dict[int, list[tuple[int, int]]] = defaultdict(list)

        with tempfile.TemporaryDirectory() as temp_dir:
            connection = sqlite3.connect(f"{temp_dir}/selected_stop_times.sqlite")
            connection.execute("PRAGMA journal_mode=OFF")
            connection.execute("PRAGMA synchronous=OFF")
            connection.execute(
                "CREATE TABLE stop_times (trip_id TEXT, sequence INTEGER, stop_id TEXT, "
                "arrival INTEGER, departure INTEGER)"
            )
            connection.executemany(
                "INSERT INTO stop_times VALUES (?, ?, ?, ?, ?)",
                (
                    (trip_id, seq, row.get("stop_id", "").strip(),
                     clean_departure_time(row.get("arrival_time")),
                     clean_departure_time(row.get("departure_time")))
                    for row in iter_table(archive, "stop_times.txt")
                    if (trip_id := row.get("trip_id", "").strip()) in trip_info
                    and (seq := parse_stop_sequence(row.get("stop_sequence"))) is not None
                ),
            )
            connection.execute("CREATE INDEX selected_trip_order ON stop_times (trip_id, sequence)")
            current_trip: str | None = None
            trip_stops: list[tuple[str, int | None, int | None]] = []
            for trip_id, _sequence, stop_id, arrival, departure in connection.execute(
                "SELECT trip_id, sequence, stop_id, arrival, departure "
                "FROM stop_times ORDER BY trip_id, sequence"
            ):
                if current_trip is not None and current_trip != trip_id:
                    _trip_options(
                        trip_info[current_trip], trip_stops, pairs,
                        direct_options, first_options, second_options,
                    )
                    trip_stops = []
                current_trip = trip_id
                trip_stops.append((stop_id, arrival, departure))
            if current_trip is not None:
                _trip_options(
                    trip_info[current_trip], trip_stops, pairs,
                    direct_options, first_options, second_options,
                )
            connection.close()

    pair_rows = []
    for index, pair in enumerate(pairs):
        first_direction, second_direction, first_stop, second_stop, walking = pair["transfer_plan"]
        pair_rows.append({
            "pair_id": index + 1,
            "origin_stop_id": pair["origin_stop_id"],
            "origin_name": pair["origin_name"],
            "origin_district": pair["origin_district"],
            "destination_stop_id": pair["destination_stop_id"],
            "destination_name": pair["destination_name"],
            "destination_outside_variant": pair["destination_outside_variant"],
            "distance_km": pair["distance_km"],
            "direct_directions": ";".join(f"{route}/{direction}" for route, direction in pair["direct_directions"]),
            "transfer_directions": (
                f"{first_direction[0]}/{first_direction[1]}->{second_direction[0]}/{second_direction[1]}"
            ),
            "transfer_stop_ids": f"{first_stop}|{second_stop}",
            "walking_seconds": walking,
        })
    _write_csv(root / "itinerary_pairs.csv", pair_rows, [
        "pair_id", "origin_stop_id", "origin_name", "origin_district",
        "destination_stop_id", "destination_name", "destination_outside_variant",
        "distance_km", "direct_directions", "transfer_directions",
        "transfer_stop_ids", "walking_seconds",
    ])

    profile_rows = []
    for pair_index, pair in enumerate(pairs):
        first_direction, second_direction, _first_stop, _second_stop, walking = pair["transfer_plan"]
        for requested in DEPARTURE_TIMES:
            for buffer_min in TRANSFER_BUFFERS:
                direct_arrival = _best_direct(direct_options[pair_index], requested)
                transfer_result = _best_transfer(
                    first_options[pair_index], second_options[pair_index],
                    requested, buffer_min * 60, walking,
                )
                profile_rows.append({
                    "pair_id": pair_index + 1,
                    "date": date,
                    "departure_time": f"{requested // 3600:02d}:{(requested % 3600) // 60:02d}",
                    "transfer_buffer_min": buffer_min,
                    "direct_travel_min": round((direct_arrival - requested) / 60, 2)
                    if direct_arrival is not None else "",
                    "transfer_travel_min": round((transfer_result[0] - requested) / 60, 2)
                    if transfer_result else "",
                    "actual_transfer_wait_min": round(
                        (transfer_result[2] - transfer_result[1]) / 60, 2
                    ) if transfer_result else "",
                })
    _write_csv(root / "itinerary_profile.csv", profile_rows)

    sensitivity_rows = []
    for pair_index, pair in enumerate(pairs):
        for buffer_min in TRANSFER_BUFFERS:
            rows = [
                row for row in profile_rows
                if row["pair_id"] == pair_index + 1
                and row["transfer_buffer_min"] == buffer_min
            ]
            direct = [float(row["direct_travel_min"]) for row in rows if row["direct_travel_min"] != ""]
            transfers = [float(row["transfer_travel_min"]) for row in rows if row["transfer_travel_min"] != ""]
            t_waits = [float(row["actual_transfer_wait_min"]) for row in rows if row["actual_transfer_wait_min"] != ""]
            s_direct = sorted(direct)
            s_transfers = sorted(transfers)
            p90 = s_transfers[min(len(s_transfers) - 1, int(0.9 * len(s_transfers)))] if s_transfers else ""
            wins = sum(
                float(row["transfer_travel_min"]) < float(row["direct_travel_min"])
                for row in rows if row["transfer_travel_min"] != "" and row["direct_travel_min"] != ""
            )
            sensitivity_rows.append({
                "pair_id": pair_index + 1,
                "origin_stop_id": pair["origin_stop_id"],
                "destination_stop_id": pair["destination_stop_id"],
                "transfer_buffer_min": buffer_min,
                "reachable_transfer_departure_share": round(len(transfers) / max(1, len(rows)), 3),
                "mean_direct_travel_min": round(sum(direct) / len(direct), 2) if direct else "",
                "median_direct_travel_min": round(s_direct[len(s_direct) // 2], 2) if s_direct else "",
                "mean_transfer_travel_min": round(sum(transfers) / len(transfers), 2) if transfers else "",
                "median_transfer_travel_min": round(s_transfers[len(s_transfers) // 2], 2) if s_transfers else "",
                "p90_transfer_travel_min": round(p90, 2) if p90 != "" else "",
                "mean_actual_transfer_wait_min": round(sum(t_waits) / len(t_waits), 2) if t_waits else "",
                "transfer_faster_than_direct_count": wins,
            })
    _write_csv(root / "transfer_sensitivity.csv", sensitivity_rows)
    return {"itinerary_pairs": len(pair_rows), "itinerary_profile_rows": len(profile_rows)}

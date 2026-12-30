from __future__ import annotations

import csv
import json
import math
import sqlite3
import tempfile
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

from .cleaning import clean_departure_time, is_boardable_stop, parse_stop_sequence
from .gtfs import Stop, iter_table
from .daily import analyze_daily_schedules
from .graph_analysis import analyze_route_graph
from .schedule import write_calendar_policy_comparison
from .transfers import analyze_transfers
from .visualize import render_results


WALKING_DISTANCE_KM = 0.4


def haversine_km(a: Stop, b: Stop) -> float:
    radius = 6371.0088
    lat1, lat2 = math.radians(a.lat), math.radians(b.lat)
    dlat = lat2 - lat1
    dlon = math.radians(b.lon - a.lon)
    value = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(value)))


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _point_in_ring(lon: float, lat: float, ring: list[list[float]]) -> bool:
    inside = False
    for index, (x1, y1, *_) in enumerate(ring):
        x2, y2, *_ = ring[(index + 1) % len(ring)]
        if (y1 > lat) != (y2 > lat):
            crossing_lon = (x2 - x1) * (lat - y1) / (y2 - y1) + x1
            if lon < crossing_lon:
                inside = not inside
    return inside


def _point_in_polygon(lon: float, lat: float, rings: list[list[list[float]]]) -> bool:
    if not rings or not _point_in_ring(lon, lat, rings[0]):
        return False
    return not any(_point_in_ring(lon, lat, hole) for hole in rings[1:])


def _geometry_covers(geometry: dict[str, Any], lon: float, lat: float) -> bool:
    kind, coordinates = geometry.get("type"), geometry.get("coordinates", [])
    if kind == "Polygon":
        return _point_in_polygon(lon, lat, coordinates)
    if kind == "MultiPolygon":
        return any(_point_in_polygon(lon, lat, polygon) for polygon in coordinates)
    raise ValueError(f"Unsupported district geometry: {kind}")


def load_districts(path: str) -> dict[str, dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("type") != "FeatureCollection":
        raise ValueError("District file must be a GeoJSON FeatureCollection")
    districts = {}
    for feature in data.get("features", []):
        name = feature.get("properties", {}).get("name")
        if not name or not feature.get("geometry"):
            raise ValueError("Each district feature needs a name and geometry")
        if name in districts:
            raise ValueError(f"Duplicate district name: {name}")
        districts[name] = feature["geometry"]
    if not districts:
        raise ValueError("District file contains no features")
    return districts


def _graph_summary(nodes: set[Any], edges: list[tuple[Any, Any]]) -> dict[str, Any]:
    adjacency: dict[Any, set[Any]] = {node: set() for node in nodes}
    for source, target in edges:
        adjacency.setdefault(source, set()).add(target)
        adjacency.setdefault(target, set()).add(source)
    remaining = set(adjacency)
    components: list[set[Any]] = []
    while remaining:
        root = remaining.pop()
        component, stack = {root}, [root]
        while stack:
            current = stack.pop()
            for neighbor in adjacency[current] & remaining:
                remaining.remove(neighbor)
                component.add(neighbor)
                stack.append(neighbor)
        components.append(component)
    distances = []
    for root in adjacency:
        found, queue = {root: 0}, [root]
        for current in queue:
            for neighbor in adjacency[current]:
                if neighbor not in found:
                    found[neighbor] = found[current] + 1
                    queue.append(neighbor)
        distances.extend(distance for node, distance in found.items() if node != root)
    return {
        "nodes": len(adjacency),
        "edges": len(edges),
        "directed_edges": len(edges),
        "undirected_unique_edges": sum(len(v) for v in adjacency.values()) // 2,
        "weak_components": len(components),
        "largest_component_nodes": max((len(component) for component in components), default=0),
        "mean_shortest_path_within_component": round(sum(distances) / len(distances), 3)
        if distances else None,
        "undirected_note": "components, degree, and shortest paths computed on undirected projection",
        "maximum_degree": max((len(values) for values in adjacency.values()), default=0),
    }


def analyze_feed(feed_path: str, output_dir: str, districts_path: str | None = None) -> dict[str, int]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(feed_path) as archive:
        stops = {}
        boardable_stop_ids = set()
        for row in iter_table(archive, "stops.txt"):
            try:
                stop = Stop(
                    row["stop_id"], row.get("stop_name", ""),
                    float(row["stop_lat"]), float(row["stop_lon"]),
                )
                stops[row["stop_id"]] = stop
                if is_boardable_stop(stop.name, row.get("location_type", "")):
                    boardable_stop_ids.add(stop.stop_id)
            except (KeyError, ValueError):
                continue
        districts = load_districts(districts_path) if districts_path else {}
        stop_districts = {
            stop_id: next(
                (name for name, geometry in districts.items()
                 if _geometry_covers(geometry, stop.lon, stop.lat)),
                "",
            )
            for stop_id, stop in stops.items()
        }
        routes: dict[str, dict[str, str]] = {}
        for row in iter_table(archive, "routes.txt"):
            routes[row["route_id"]] = row
        trip_route: dict[str, str] = {}
        trip_directions: dict[str, str] = {}
        for row in iter_table(archive, "trips.txt"):
            trip_route[row["trip_id"]] = row["route_id"]
            trip_directions[row["trip_id"]] = row.get("direction_id", "")

        route_stops: dict[str, set[str]] = defaultdict(set)
        stop_routes: dict[str, set[str]] = defaultdict(set)
        direction_stops: dict[tuple[str, str], set[str]] = defaultdict(set)
        stop_directions: dict[str, set[tuple[str, str]]] = defaultdict(set)
        neighbors: dict[str, set[str]] = defaultdict(set)
        edge_stats: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
        direction_edge_stats: dict[tuple[str, str, str, str], list[int]] = defaultdict(lambda: [0, 0])
        route_length: dict[str, float] = defaultdict(float)
        route_trip_count: dict[str, int] = defaultdict(int)
        route_detour_sum: dict[str, float] = defaultdict(float)
        route_detour_count: dict[str, int] = defaultdict(int)
        current_trip: str | None = None
        previous_stop: str | None = None
        previous_seq = -1
        trip_first: str | None = None
        trip_length = 0.0
        trip_route_id: str | None = None
        with tempfile.TemporaryDirectory() as temp_dir:
            connection = sqlite3.connect(f"{temp_dir}/stop_times.sqlite")
            connection.execute("PRAGMA journal_mode=OFF")
            connection.execute("PRAGMA synchronous=OFF")
            connection.execute(
                "CREATE TABLE stop_times (trip_id TEXT, sequence INTEGER, stop_id TEXT, "
                "arrival INTEGER, departure INTEGER)"
            )
            connection.executemany(
                "INSERT INTO stop_times VALUES (?, ?, ?, ?, ?)",
                (
                    (row.get("trip_id", "").strip(), seq, row.get("stop_id", "").strip(),
                     clean_departure_time(row.get("arrival_time")),
                     clean_departure_time(row.get("departure_time")))
                    for row in iter_table(archive, "stop_times.txt")
                    if (seq := parse_stop_sequence(row.get("stop_sequence"))) is not None
                ),
            )
            connection.execute("CREATE INDEX stop_times_order ON stop_times (trip_id, sequence)")
            cursor = connection.execute(
                "SELECT trip_id, sequence, stop_id, arrival, departure "
                "FROM stop_times ORDER BY trip_id, sequence"
            )
            for trip_id, sequence, stop_id, arrival, departure in cursor:
                route_id = trip_route.get(trip_id)
                if route_id is None or stop_id not in stops:
                    continue
                if trip_id != current_trip:
                    if trip_route_id and trip_first and previous_stop:
                        route_trip_count[trip_route_id] += 1
                        route_length[trip_route_id] += trip_length
                        direct = haversine_km(stops[trip_first], stops[previous_stop])
                        if direct > 0:
                            route_detour_sum[trip_route_id] += trip_length / direct
                            route_detour_count[trip_route_id] += 1
                    current_trip, previous_stop, previous_seq = trip_id, None, -1
                    previous_departure = None
                    trip_first, trip_length, trip_route_id = None, 0.0, route_id
                if sequence <= previous_seq:
                    continue
                route_stops[route_id].add(stop_id)
                stop_routes[stop_id].add(route_id)
                direction = trip_directions.get(trip_id, "")
                direction_stops[(route_id, direction)].add(stop_id)
                stop_directions[stop_id].add((route_id, direction))
                if trip_first is None:
                    trip_first = stop_id
                if previous_stop is not None and previous_stop != stop_id:
                    neighbors[stop_id].add(previous_stop)
                    neighbors[previous_stop].add(stop_id)
                    trip_length += haversine_km(stops[previous_stop], stops[stop_id])
                    travel_time = arrival - previous_departure if arrival is not None and previous_departure is not None else None
                    if travel_time is not None and travel_time >= 0:
                        stats = edge_stats[(previous_stop, stop_id)]
                        stats[0] += 1
                        stats[1] += travel_time
                        direction_stats = direction_edge_stats[
                            (route_id, direction, previous_stop, stop_id)
                        ]
                        direction_stats[0] += 1
                        direction_stats[1] += travel_time
                previous_stop, previous_seq = stop_id, sequence
                previous_departure = departure
            if trip_route_id and trip_first and previous_stop:
                route_trip_count[trip_route_id] += 1
                route_length[trip_route_id] += trip_length
                direct = haversine_km(stops[trip_first], stops[previous_stop])
                if direct > 0:
                    route_detour_sum[trip_route_id] += trip_length / direct
                    route_detour_count[trip_route_id] += 1
            connection.close()

    route_rows = []
    for route_id, route in routes.items():
        length = route_length[route_id]
        raw_mode = (route.get("route_desc") or route.get("transport_type") or "").strip().casefold()
        rtype = route.get("route_type", "").strip()
        if raw_mode == "trolley" or rtype == "800":
            mode = "trolley"
        elif raw_mode == "tram" or rtype == "0":
            mode = "tram"
        elif raw_mode == "bus" or rtype == "3":
            mode = "bus"
        else:
            mode = raw_mode or rtype or "other"
        route_rows.append({
            "route_id": route_id,
            "short_name": route.get("route_short_name", ""),
            "long_name": route.get("route_long_name", ""),
            "route_type": route.get("route_type", ""),
            "unique_stops": len(route_stops[route_id]),
            "trip_count": route_trip_count[route_id],
            "transport_mode": mode,
            "mean_trip_length_km": round(length / route_trip_count[route_id], 3)
            if route_trip_count[route_id] else "",
            "mean_detour_ratio": round(route_detour_sum[route_id] / route_detour_count[route_id], 3)
            if route_detour_count[route_id] else "",
        })
    stop_rows = [{
        "stop_id": stop_id,
        "stop_name": stop.name,
        "latitude": stop.lat,
        "longitude": stop.lon,
        "route_count": len(stop_routes[stop_id]),
        "neighbor_count": len(neighbors[stop_id]),
        "is_transfer_stop": len(stop_routes[stop_id]) > 1,
        "boardable": stop_id in boardable_stop_ids,
    } for stop_id, stop in stops.items()]

    _write_csv(out / "route_metrics.csv", sorted(route_rows, key=lambda x: x["route_id"]))
    _write_csv(out / "stop_metrics.csv", sorted(stop_rows, key=lambda x: x["stop_id"]))
    direction_membership_rows = [{
        "stop_id": stop_id,
        "route_id": route_id,
        "direction_id": direction,
        "district": stop_districts.get(stop_id, ""),
        "boardable": stop_id in boardable_stop_ids,
    } for stop_id, directions in stop_directions.items() for route_id, direction in sorted(directions)]
    _write_csv(
        out / "stop_route_directions.csv",
        sorted(direction_membership_rows, key=lambda row: (row["stop_id"], row["route_id"], row["direction_id"])),
    )
    summary = {
        "routes": len(route_rows),
        "stops_with_coordinates": len(stop_rows),
        "stops_served": sum(bool(row["route_count"]) for row in stop_rows),
        "transfer_stops": sum(bool(row["is_transfer_stop"]) for row in stop_rows),
        "edges": sum(len(values) for values in neighbors.values()) // 2,
    }
    edge_rows = [{
        "from_stop_id": source,
        "to_stop_id": target,
        "observations": count,
        "mean_travel_seconds": round(total_time / count, 2),
    } for (source, target), (count, total_time) in edge_stats.items()]
    _write_csv(out / "stop_graph_edges.csv", sorted(edge_rows, key=lambda x: (x["from_stop_id"], x["to_stop_id"])))
    direction_edge_rows = [{
        "route_id": route_id,
        "direction_id": direction,
        "from_stop_id": source,
        "to_stop_id": target,
        "observations": count,
        "mean_travel_seconds": round(total_time / count, 2),
    } for (route_id, direction, source, target), (count, total_time) in direction_edge_stats.items()]
    _write_csv(
        out / "route_direction_edges.csv",
        sorted(direction_edge_rows, key=lambda row: (
            row["route_id"], row["direction_id"], row["from_stop_id"], row["to_stop_id"],
        )),
    )

    direction_labels = sorted(direction_stops)
    route_graph_edges: dict[tuple[tuple[str, str], tuple[str, str]], set[str]] = defaultdict(set)
    for stop_id, directions in stop_directions.items():
        if stop_id not in boardable_stop_ids:
            continue
        for i, first in enumerate(sorted(directions)):
            for second in sorted(directions)[i + 1:]:
                route_graph_edges[(first, second)].add(stop_id)
    spatial_cells: dict[tuple[int, int], list[str]] = defaultdict(list)
    lat_cell, lon_cell = 0.0045, 0.008
    for stop_id, stop in stops.items():
        cell = (int(stop.lat / lat_cell), int(stop.lon / lon_cell))
        spatial_cells[cell].append(stop_id)
    for stop_id, stop in stops.items():
        lat_index, lon_index = int(stop.lat / lat_cell), int(stop.lon / lon_cell)
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for other_id in spatial_cells.get((lat_index + di, lon_index + dj), []):
                    if (
                        other_id <= stop_id
                        or stop_id not in boardable_stop_ids
                        or other_id not in boardable_stop_ids
                        or haversine_km(stop, stops[other_id]) > WALKING_DISTANCE_KM
                    ):
                        continue
                    for first in stop_directions.get(stop_id, set()):
                        for second in stop_directions.get(other_id, set()):
                            if first == second:
                                continue
                            key = tuple(sorted((first, second)))
                            route_graph_edges[key].add(f"{stop_id}|{other_id}")
    if districts_path:
        selected_stops = {stop_id for stop_id, district in stop_districts.items() if district}
        selected_directions = {
            direction for direction, values in direction_stops.items()
            if values & selected_stops
        }
        route_graph_edges = {
            edge: locations
            for edge, locations in route_graph_edges.items()
            if edge[0] in selected_directions
            and edge[1] in selected_directions
            and any(
                any(stop_id in selected_stops for stop_id in location.split("|"))
                for location in locations
            )
        }
        district_edge_rows = [
            row for row in edge_rows
            if row["from_stop_id"] in selected_stops
            and row["to_stop_id"] in selected_stops
        ]
        _write_csv(out / "district_stop_graph_edges.csv", district_edge_rows)
        stop_graph_summary = _graph_summary(
            selected_stops,
            [(row["from_stop_id"], row["to_stop_id"]) for row in district_edge_rows],
        )
        (out / "district_stop_graph_metrics.json").write_text(
            json.dumps(stop_graph_summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        direction_labels = sorted(selected_directions)
    graph_rows = [{
        "from_route_id": first[0],
        "from_direction_id": first[1],
        "to_route_id": second[0],
        "to_direction_id": second[1],
        "transfer_locations": len(locations),
        "locations": ";".join(sorted(locations)),
    } for (first, second), locations in route_graph_edges.items()]
    _write_csv(out / "route_graph_edges.csv", sorted(graph_rows, key=lambda x: (x["from_route_id"], x["from_direction_id"], x["to_route_id"], x["to_direction_id"])))
    summary["route_direction_nodes"] = len(direction_labels)
    summary["route_graph_edges"] = len(route_graph_edges)
    degrees: dict[tuple[str, str], int] = defaultdict(int)
    for first, second in route_graph_edges:
        degrees[first] += 1
        degrees[second] += 1
        
    route_node_rows = [{
        "route_id": route_id,
        "direction_id": direction,
        "stop_count": len(direction_stops[(route_id, direction)]),
        "transfer_degree": degrees[(route_id, direction)],
    } for route_id, direction in sorted(direction_labels)]
    _write_csv(out / "route_graph_nodes.csv", route_node_rows)

    served_stops = {
        stop_id for stop_id, routes_at_stop in stop_routes.items()
        if routes_at_stop
    }
    stop_graph_summary = _graph_summary(
        served_stops,
        [(row["from_stop_id"], row["to_stop_id"]) for row in edge_rows],
    )
    (out / "stop_graph_metrics.json").write_text(
        json.dumps(stop_graph_summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    district_stop_rows = []
    district_route_rows = []
    selected_stops = {
        stop_id for stop_id, district in stop_districts.items()
        if district
    }

    for row in stop_rows:
        district = stop_districts.get(row["stop_id"], "")
        if district:
            district_stop_rows.append({**row, "district": district})

    for row in route_rows:
        served_districts = sorted({
            stop_districts[stop_id]
            for stop_id in route_stops[row["route_id"]]
            if stop_districts.get(stop_id)
        })
        if served_districts:
            district_route_rows.append({
                **row,
                "districts": ";".join(served_districts),
            })

    _write_csv(out / "district_stop_metrics.csv", district_stop_rows)
    _write_csv(out / "district_route_metrics.csv", district_route_rows)

    summary["stops_in_selected_districts"] = len(selected_stops)
    summary["routes_in_selected_districts"] = len(district_route_rows)

    summary.update(analyze_daily_schedules(
        feed_path,
        str(out),
        stop_districts,
        boardable_stop_ids,
    ))
    wait_by_date: dict[str, float] = {}
    fps_path = out / "frequency_policy_summary.csv"
    if fps_path.exists():
        per_date: dict[str, list[float]] = defaultdict(list)
        with fps_path.open(encoding="utf-8-sig", newline="") as src:
            for r in csv.DictReader(src):
                if r.get("policy") == "template_once" and r.get("mean_group_expected_wait_seconds"):
                    per_date[r["date"]].append(float(r["mean_group_expected_wait_seconds"]))
        wait_by_date = {d: round(sum(vals) / len(vals), 2) for d, vals in per_date.items() if vals}
    write_calendar_policy_comparison(feed_path, str(out), wait_by_date=wait_by_date)
    summary.update(analyze_route_graph(str(out)))
    summary.update(analyze_transfers(feed_path, str(out)))
    render_results(str(out), districts_path, feed_path)
    (out / "analysis_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return summary

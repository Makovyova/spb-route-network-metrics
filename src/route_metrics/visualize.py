from __future__ import annotations

import csv
import html
from pathlib import Path


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as source:
        return list(csv.DictReader(source))


def _write_svg(path: Path, title: str, content: str, width: int = 1000, height: int = 800) -> None:
    path.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
        f'<rect width="100%" height="100%" fill="white"/>'
        f'<text x="30" y="38" font-family="sans-serif" font-size="21">{html.escape(title)}</text>'
        f'{content}</svg>\n',
        encoding="utf-8",
    )


def render_route_graph(results_dir: str) -> None:
    root = Path(results_dir)
    nodes = _read_csv(root / "route_graph_nodes.csv")
    edges = _read_csv(root / "route_graph_edges.csv")
    nodes.sort(key=lambda row: int(row["transfer_degree"]), reverse=True)
    selected = nodes[:60]
    keys = {(row["route_id"], row["direction_id"]) for row in selected}
    positions = {}
    cx, cy, radius = 500, 420, 325
    import math
    for index, row in enumerate(selected):
        angle = 2 * math.pi * index / max(1, len(selected)) - math.pi / 2
        positions[(row["route_id"], row["direction_id"])] = (
            cx + radius * math.cos(angle), cy + radius * math.sin(angle),
        )
    content = []
    for edge in edges:
        source = (edge["from_route_id"], edge["from_direction_id"])
        target = (edge["to_route_id"], edge["to_direction_id"])
        if source in keys and target in keys:
            x1, y1 = positions[source]
            x2, y2 = positions[target]
            content.append(
                f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                'stroke="#91a4b7" stroke-opacity="0.22" stroke-width="1"/>'
            )
    for row in selected:
        key = (row["route_id"], row["direction_id"])
        x, y = positions[key]
        degree = int(row["transfer_degree"])
        radius_node = 4 + min(7, degree / 10)
        content.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{radius_node:.1f}" fill="#087e8b"/>'
        )
        content.append(
            f'<title>route {key[0]}, direction {key[1]}, degree {degree}</title>'
        )
    content.append(
        '<text x="30" y="770" font-family="sans-serif" font-size="14">'
        '60 directions with highest transfer degree; edges are feasible at shared stops or within 400 m.'
        '</text>'
    )
    _write_svg(root / "route_graph_top60.svg", "Route-direction transfer graph (Team 4 districts)", "".join(content))


def render_stop_metric_map(results_dir: str) -> None:
    root = Path(results_dir)
    stops = {row["stop_id"]: row for row in _read_csv(root / "stop_metrics.csv")}
    metric_rows = [
        row for row in _read_csv(root / "selected_stop_window_metrics.csv")
        if row["date"] == "2026-08-13"
        and row["policy"] == "template_once"
        and row["window"] == "morning"
    ]
    
    points = []
    for row in metric_rows:
        stop = stops.get(row["stop_id"])
        wait = row.get("expected_wait_seconds", "")
        if stop and wait not in {"", None}:
            points.append((
                row,
                float(stop["longitude"]),
                float(stop["latitude"]),
            ))
    if not points:
        return
    
    min_lon, max_lon = min(p[1] for p in points), max(p[1] for p in points)
    min_lat, max_lat = min(p[2] for p in points), max(p[2] for p in points)
    expected_waits = [float(p[0]["expected_wait_seconds"]) for p in points]
    wait_min, wait_max = min(expected_waits), max(expected_waits)
    content = []
    for row, lon, lat in points:
        x = 70 + (lon - min_lon) / max(1e-9, max_lon - min_lon) * 860
        y = 700 - (lat - min_lat) / max(1e-9, max_lat - min_lat) * 600
        wait = float(row["expected_wait_seconds"])
        ratio = (wait - wait_min) / max(1e-9, wait_max - wait_min)
        red, green = int(40 + 190 * ratio), int(170 - 110 * ratio)
        color = f"#{red:02x}{green:02x}55"
        label = html.escape(stops[row["stop_id"]]["stop_name"][:24])
        content.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="8" fill="{color}" stroke="#333">'
            f'<title>{label}; {row["district"]}; expected wait {wait:.1f} sec</title></circle>'
        )
        content.append(
            f'<text x="{x + 9:.1f}" y="{y - 7:.1f}" font-family="sans-serif" font-size="11">'
            f'{html.escape(row["stop_id"])}</text>'
        )
    content.append(
        '<text x="30" y="770" font-family="sans-serif" font-size="14">'
        'Weekday, 07:00–10:00; color encodes modeled mean random-arrival wait (green lower, red higher).'
        '</text>'
    )
    _write_svg(root / "selected_stops_expected_wait.svg", "Selected stops: expected wait (Team 4)", "".join(content))


def render_itinerary_profiles(results_dir: str) -> None:
    root = Path(results_dir)
    path = root / "itinerary_profile.csv"
    if not path.exists():
        return
    rows = [
        row for row in _read_csv(path)
        if row["transfer_buffer_min"] == "5"
    ]
    pair_ids = sorted({int(row["pair_id"]) for row in rows})[:2]
    if not pair_ids:
        return
    selected = [row for row in rows if int(row["pair_id"]) in pair_ids]
    values = [
        float(row[field]) for row in selected
        for field in ("direct_travel_min", "transfer_travel_min")
        if row[field] != ""
    ]
    if not values:
        return
    y_min, y_max = min(values), max(values)
    colors = ("#087e8b", "#d1495b", "#4f772d", "#f4a261")
    content = []
    for pair_index, pair_id in enumerate(pair_ids):
        pair_rows = sorted(
            (row for row in selected if int(row["pair_id"]) == pair_id),
            key=lambda row: row["departure_time"],
        )
        for field_index, field in enumerate(("direct_travel_min", "transfer_travel_min")):
            points = []
            for row in pair_rows:
                if row[field] == "":
                    continue
                hour, minute = (int(value) for value in row["departure_time"].split(":"))
                x = 90 + ((hour * 60 + minute) - 420) / 720 * 820
                y = 700 - (float(row[field]) - y_min) / max(1, y_max - y_min) * 590
                points.append(f"{x:.1f},{y:.1f}")
            if points:
                color = colors[pair_index * 2 + field_index]
                content.append(
                    f'<polyline points="{" ".join(points)}" fill="none" stroke="{color}" '
                    'stroke-width="3"/>'
                )
                label = f"pair {pair_id} {'direct' if field_index == 0 else 'one transfer'}"
                content.append(
                    f'<text x="720" y="{70 + (pair_index * 2 + field_index) * 22}" '
                    f'font-family="sans-serif" font-size="14" fill="{color}">{label}</text>'
                )
    content.extend([
        '<line x1="90" y1="700" x2="910" y2="700" stroke="#333"/>',
        '<line x1="90" y1="110" x2="90" y2="700" stroke="#333"/>',
        '<text x="88" y="730" font-family="sans-serif" font-size="13">07:00</text>',
        '<text x="875" y="730" font-family="sans-serif" font-size="13">19:00</text>',
        '<text x="25" y="95" font-family="sans-serif" font-size="13">minutes</text>',
    ])
    _write_svg(
        root / "itinerary_profile.svg",
        "Weekday journey time by departure moment (5-minute transfer buffer)",
        "".join(content),
    )


def render_results(results_dir: str) -> None:
    render_route_graph(results_dir)
    render_stop_metric_map(results_dir)
    render_itinerary_profiles(results_dir)
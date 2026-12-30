from __future__ import annotations

import io
import csv
import html
import json
import math
import zipfile
from pathlib import Path


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as source:
        return list(csv.DictReader(source))


def _write_svg(path: Path, title: str, content: str, width: int = 1100, height: int = 820) -> None:
    path.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">'
        f'<rect width="100%" height="100%" fill="white"/>'
        f'<text x="30" y="38" font-family="sans-serif" font-size="20" font-weight="bold">'
        f'{html.escape(title)}</text>'
        f'{content}</svg>\n',
        encoding="utf-8",
    )


def _resolve_route_modes(routes: dict[str, dict[str, str]], feed_path: str | None) -> dict[str, str]:
    feed_modes: dict[str, str] = {}
    if feed_path and Path(feed_path).exists():
        with zipfile.ZipFile(feed_path) as zf:
            if "routes.txt" in zf.namelist():
                with zf.open("routes.txt") as raw, io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as txt:
                    for row in csv.DictReader(txt):
                        raw_mode = (row.get("route_desc") or row.get("transport_type") or "").strip().casefold()
                        if raw_mode:
                            feed_modes[row["route_id"]] = raw_mode
    resolved: dict[str, str] = {}
    for rid, rinfo in routes.items():
        mode = feed_modes.get(rid) or rinfo.get("transport_mode", "").strip().casefold()
        rtype = rinfo.get("route_type", "").strip()
        if mode == "trolley" or rtype == "800":
            resolved[rid] = "trolley"
        elif mode == "tram" or rtype == "0":
            resolved[rid] = "tram"
        elif mode == "bus" or rtype == "3":
            resolved[rid] = "bus"
        else:
            resolved[rid] = "other"
    return resolved


def render_route_graph(results_dir: str, feed_path: str | None = None) -> None:
    root = Path(results_dir)
    nodes = _read_csv(root / "route_graph_nodes.csv")
    edges = _read_csv(root / "route_graph_edges.csv")
    routes = {r["route_id"]: r for r in _read_csv(root / "route_metrics.csv")}
    route_modes = _resolve_route_modes(routes, feed_path)

    if not nodes:
        return
    nodes.sort(key=lambda r: int(r["transfer_degree"]), reverse=True)
    # Show top 20 directions so every node label stays legible in PDF/print
    selected = nodes[:20]
    keys = {(r["route_id"], r["direction_id"]) for r in selected}
    cx, cy, radius = 470, 420, 290
    positions = {}
    for idx, row in enumerate(selected):
        angle = 2 * math.pi * idx / max(1, len(selected)) - math.pi / 2
        positions[(row["route_id"], row["direction_id"])] = (
            cx + radius * math.cos(angle),
            cy + radius * math.sin(angle),
        )
    content = []
    shown_edges = 0
    for edge in edges:
        src = (edge["from_route_id"], edge["from_direction_id"])
        dst = (edge["to_route_id"], edge["to_direction_id"])
        locs = int(edge.get("transfer_locations", "1"))
        if src in keys and dst in keys and locs >= 2:
            x1, y1 = positions[src]
            x2, y2 = positions[dst]
            width = min(4.5, 0.5 + locs * 0.25)
            opacity = min(0.65, 0.14 + locs * 0.04)
            content.append(
                f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                f'stroke="#64748b" stroke-opacity="{opacity:.2f}" stroke-width="{width:.1f}"/>'
            )
            shown_edges += 1
    mode_colors = {"bus": "#087e8b", "trolley": "#7c3aed", "tram": "#d1495b", "other": "#64748b"}
    used_modes: set[str] = set()
    for idx, row in enumerate(selected):
        key = (row["route_id"], row["direction_id"])
        x, y = positions[key]
        degree = int(row["transfer_degree"])
        rinfo = routes.get(key[0], {})
        short = rinfo.get("short_name") or key[0]
        mode = route_modes.get(key[0], "other")
        used_modes.add(mode)
        color = mode_colors.get(mode, "#64748b")
        rad = 7 + min(9, degree / 25)
        content.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{rad:.1f}" fill="{color}" stroke="white" stroke-width="1.5">'
                       f'<title>{html.escape(short)} (dir {key[1]}, {mode}), degree={degree}</title></circle>')
        angle = 2 * math.pi * idx / max(1, len(selected)) - math.pi / 2
        lx = cx + (radius + 32) * math.cos(angle)
        ly = cy + (radius + 32) * math.sin(angle) + 4
        anchor = "start" if math.cos(angle) > 0.15 else ("end" if math.cos(angle) < -0.15 else "middle")
        content.append(
            f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="{anchor}" font-family="sans-serif" font-size="11">'
            f'{html.escape(f"{short}/{key[1]} ({degree})")}</text>'
        )
    # Legend
    legend_items = [
        ("Bus (type 3)", "#087e8b", "bus"),
        ("Trolleybus (type 3, trolley)", "#7c3aed", "trolley"),
        ("Tram (type 0)", "#d1495b", "tram"),
    ]
    if "other" in used_modes:
        legend_items.append(("Other mode", "#64748b", "other"))
    box_h = 46 + 24 * len(legend_items)
    content.append(f'<rect x="805" y="90" width="268" height="{box_h}" fill="#f8fafc" stroke="#cbd5e1" rx="6"/>')
    content.append('<text x="821" y="114" font-family="sans-serif" font-size="13" font-weight="bold">Legend</text>')
    for i, (label, col, _key) in enumerate(legend_items):
        yy = 138 + i * 24
        content.append(f'<circle cx="833" cy="{yy - 4}" r="6" fill="{col}"/>')
        content.append(f'<text x="847" y="{yy}" font-family="sans-serif" font-size="12">{label}</text>')
    content.append(
        f'<text x="30" y="790" font-family="sans-serif" font-size="13" fill="#334155">'
        f'Backbone of top 20 of {len(nodes)} directions (label: route/dir (degree)); '
        f'{shown_edges} edges with &gt;=2 shared/400m transfer points.</text>'
    )
    _write_svg(root / "route_graph_top60.svg", "Route-direction transfer backbone (Team 4 districts)", "".join(content))


def _project_polygons(
    geometry: dict,
    min_lon: float, max_lon: float, min_lat: float, max_lat: float,
    cos_lat: float, scale: float, x0: float, y0: float,
) -> list[str]:
    def rings_to_d(rings):
        parts = []
        for ring in rings:
            coords = []
            for lon, lat, *_ in ring:
                x = x0 + (lon - min_lon) * cos_lat * scale
                y = y0 - (lat - min_lat) * scale
                coords.append(f"{x:.1f},{y:.1f}")
            if coords:
                parts.append("M " + " L ".join(coords) + " Z")
        return " ".join(parts)

    kind = geometry.get("type")
    if kind == "Polygon":
        return [rings_to_d(geometry["coordinates"])]
    if kind == "MultiPolygon":
        return [rings_to_d(poly) for poly in geometry["coordinates"]]
    return []


def render_stop_metric_map(results_dir: str, districts_path: str | None = None) -> None:
    root = Path(results_dir)
    stops = {row["stop_id"]: row for row in _read_csv(root / "stop_metrics.csv")}
    metric_rows = [
        row for row in _read_csv(root / "selected_stop_window_metrics.csv")
        if row["date"] == "2026-08-13" and row["policy"] == "template_once" and row["window"] == "morning"
    ]
    points = [
        (row, float(stops[row["stop_id"]]["longitude"]), float(stops[row["stop_id"]]["latitude"]))
        for row in metric_rows
        if row["stop_id"] in stops and row.get("expected_wait_seconds", "") not in {"", None}
    ]
    if not points:
        return
    lons = [p[1] for p in points]
    lats = [p[2] for p in points]
    geo = json.loads(Path(districts_path).read_text(encoding="utf-8")) if districts_path and Path(districts_path).exists() else None
    if geo:
        for feat in geo.get("features", []):
            g = feat["geometry"]
            polys = [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]
            for poly in polys:
                for lon, lat, *_ in poly[0]:
                    lons.append(lon); lats.append(lat)
    min_lon, max_lon = min(lons), max(lons)
    min_lat, max_lat = min(lats), max(lats)
    cos_lat = math.cos(math.radians((min_lat + max_lat) / 2))
    span_x = max(1e-6, (max_lon - min_lon) * cos_lat)
    span_y = max(1e-6, max_lat - min_lat)
    scale = min(880 / span_x, 650 / span_y)
    x0 = 60 + (880 - span_x * scale) / 2
    y0 = 730 - (650 - span_y * scale) / 2
    content = []
    if geo:
        for feat in geo.get("features", []):
            for d in _project_polygons(feat["geometry"], min_lon, max_lon, min_lat, max_lat, cos_lat, scale, x0, y0):
                content.append(f'<path d="{d}" fill="#f1f5f9" stroke="#94a3b8" stroke-width="1"/>')
    waits = [float(p[0]["expected_wait_seconds"]) for p in points]
    wait_min, wait_max = min(waits), max(waits)
    placed_labels: list[tuple[float, float, str]] = []
    projected = sorted(points, key=lambda p: -(y0 - (p[2] - min_lat) * scale), reverse=True)
    for row, lon, lat in projected:

        x = x0 + (lon - min_lon) * cos_lat * scale
        y = y0 - (lat - min_lat) * scale
        wait = float(row["expected_wait_seconds"])
        ratio = (wait - wait_min) / max(1e-9, wait_max - wait_min)
        red, green = int(35 + 195 * ratio), int(170 - 115 * ratio)
        color = f"#{red:02x}{green:02x}55"
        sname = stops[row["stop_id"]]["stop_name"][:26]
        content.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="8" fill="{color}" stroke="#1e293b" stroke-width="1.2">'
            f'<title>{html.escape(sname)} ({row["stop_id"]}); {wait:.1f} s</title></circle>'
        )
        side = "end" if any(abs(y - py) < 16 and abs(x - px) < 220 and ps == "start" for px, py, ps in placed_labels) else "start"
        ly = y + 4
        while any(abs(ly - py) < 13 and ps == side and abs(x - px) < 220 for px, py, ps in placed_labels):
            ly += 13
        lx = x - 11 if side == "end" else x + 11
        placed_labels.append((x, ly, side))
        if abs(ly - (y + 4)) > 4:
            content.append(
                f'<line x1="{x:.1f}" y1="{y:.1f}" x2="{lx:.1f}" y2="{ly - 3:.1f}" '
                'stroke="#64748b" stroke-width="0.8" stroke-dasharray="2,2"/>'
            )
        content.append(
            f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="{side}" font-family="sans-serif" font-size="10.5">'
            f'{html.escape(f"{sname} ({wait:.0f}s)")}</text>'
        )
    # Color legend bar
    content.append('<defs><linearGradient id="waitGrad" x1="0%" y1="0%" x2="100%" y2="0%">'
                   '<stop offset="0%" stop-color="#23aa55"/><stop offset="100%" stop-color="#e63755"/>'
                   '</linearGradient></defs>')
    content.append('<rect x="820" y="65" width="220" height="16" fill="url(#waitGrad)" stroke="#334155"/>')
    content.append(f'<text x="820" y="98" font-family="sans-serif" font-size="11">{wait_min:.1f} s</text>')
    content.append(f'<text x="1040" y="98" text-anchor="end" font-family="sans-serif" font-size="11">{wait_max:.1f} s</text>')
    content.append('<text x="820" y="57" font-family="sans-serif" font-size="12" font-weight="bold">Expected wait (s)</text>')
    content.append(
        '<text x="30" y="790" font-family="sans-serif" font-size="13" fill="#334155">'
        'Weekday 2026-08-13, 07:00–10:00, template_once, cos(lat)-corrected projection.</text>'
    )
    _write_svg(root / "selected_stops_expected_wait.svg", "Selected stops: expected wait (Team 4)", "".join(content))


def render_itinerary_profiles(
    results_dir: str,
    pair_ids_override: list[int] | None = None,
    output_name: str = "itinerary_profile.svg",
) -> None:
    root = Path(results_dir)
    rows = [r for r in _read_csv(root / "itinerary_profile.csv") if r["transfer_buffer_min"] == "5"]
    if not rows:
        return
    pairs = {int(r["pair_id"]): r for r in _read_csv(root / "itinerary_pairs.csv")}
    # Prefer pairs that have both direct and transfer options
    with_direct = sorted({int(r["pair_id"]) for r in rows if r["direct_travel_min"] != ""})
    all_ids = sorted({int(r["pair_id"]) for r in rows})
    pair_ids = [p for p in (pair_ids_override or []) if p in all_ids] or (with_direct + [p for p in all_ids if p not in with_direct])[:2]
    selected = [r for r in rows if int(r["pair_id"]) in pair_ids]
    values = [float(r[f]) for r in selected for f in ("direct_travel_min", "transfer_travel_min") if r[f] != ""]
    if not values:
        return
    y_min = math.floor(min(values) / 10) * 10
    y_max = math.ceil(max(values) / 10) * 10
    colors = ("#087e8b", "#d1495b", "#4f772d", "#f4a261")
    content = []
    # Horizontal gridlines + y-axis ticks
    step = 10 if (y_max - y_min) <= 80 else 20
    for tick in range(y_min, y_max + 1, step):
        y = 690 - (tick - y_min) / max(1, y_max - y_min) * 560
        content.append(f'<line x1="85" y1="{y:.1f}" x2="1040" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        content.append(f'<text x="76" y="{y + 4:.1f}" text-anchor="end" font-family="sans-serif" font-size="11">{tick}</text>')
    # X-axis ticks
    for hour in range(7, 20, 2):
        x = 85 + ((hour * 60) - 420) / 720 * 955
        content.append(f'<line x1="{x:.1f}" y1="690" x2="{x:.1f}" y2="697" stroke="#334155"/>')
        content.append(f'<text x="{x:.1f}" y="716" text-anchor="middle" font-family="sans-serif" font-size="11">{hour:02d}:00</text>')
    for p_idx, pid in enumerate(pair_ids):
        p_rows = sorted((r for r in selected if int(r["pair_id"]) == pid), key=lambda r: r["departure_time"])
        pmeta = pairs.get(pid, {})
        o_name = pmeta.get("origin_name", f"#{pid}")[:18]
        d_name = pmeta.get("destination_name", "")[:18]
        for f_idx, field in enumerate(("direct_travel_min", "transfer_travel_min")):
            pts = []
            for r in p_rows:
                if r[field] == "":
                    continue
                hh, mm = (int(v) for v in r["departure_time"].split(":"))
                x = 85 + ((hh * 60 + mm) - 420) / 720 * 955
                y = 690 - (float(r[field]) - y_min) / max(1, y_max - y_min) * 560
                pts.append(f"{x:.1f},{y:.1f}")
            color = colors[p_idx * 2 + f_idx]
            if pts:
                dash = "" if f_idx == 0 else ' stroke-dasharray="6,3"'
                content.append(f'<polyline points="{" ".join(pts)}" fill="none" stroke="{color}" stroke-width="2.5"{dash}/>')
                mode = "direct" if f_idx == 0 else f"transfer ({pmeta.get('transfer_directions', '')})"
                content.append(
                    f'<text x="95" y="{72 + (p_idx * 2 + f_idx) * 18}" font-family="sans-serif" font-size="11.5" fill="{color}">'
                    f'{html.escape(f"Pair {pid} ({o_name} → {d_name}): {mode}")}</text>'
                )
    content.extend([
        '<line x1="85" y1="690" x2="1040" y2="690" stroke="#334155"/>',
        '<line x1="85" y1="130" x2="85" y2="690" stroke="#334155"/>',
        '<text x="20" y="118" font-family="sans-serif" font-size="12">min</text>',
        '<text x="30" y="790" font-family="sans-serif" font-size="13" fill="#334155">'
        'Weekday 2026-08-13, transfer buffer = 5 min (+ walking time).</text>',
    ])
    _write_svg(root / output_name, "Journey time by departure time (5-min buffer)", "".join(content))

def render_selected_routes_chart(results_dir: str) -> None:
    """Grouped bar chart for the 5 selected routes across 2 windows x weekday/weekend."""
    root = Path(results_dir)
    rows = _read_csv(root / "selected_route_summary.csv")
    routes = {r["route_id"]: r for r in _read_csv(root / "route_metrics.csv")}
    if not rows:
        return
    # Average across directions per (route_id, day_type, window)
    grouped: dict[tuple[str, str, str], list[float]] = {}
    for r in rows:
        if r.get("mean_expected_wait_seconds") in {"", None}:
            continue
        key = (r["route_id"], r["day_type"], r["window"])
        grouped.setdefault(key, []).append(float(r["mean_expected_wait_seconds"]))
    rids = sorted({k[0] for k in grouped})
    combos = (
        ("weekday", "morning", "Weekday 07–10", "#087e8b"),
        ("weekday", "evening", "Weekday 16–19", "#4f772d"),
        ("weekend", "morning", "Weekend 07–10", "#f4a261"),
        ("weekend", "evening", "Weekend 16–19", "#d1495b"),
    )
    max_val = max((sum(v) / len(v) for v in grouped.values()), default=1.0)
    y_max = math.ceil(max_val / 60) * 60
    content = []
    for tick in range(0, int(y_max) + 1, max(60, int(y_max // 6 // 60) * 60 or 60)):
        y = 670 - (tick / max(1, y_max)) * 520
        content.append(f'<line x1="90" y1="{y:.1f}" x2="1040" y2="{y:.1f}" stroke="#e2e8f0"/>')
        content.append(f'<text x="80" y="{y + 4:.1f}" text-anchor="end" font-family="sans-serif" font-size="11">{tick}</text>')
    group_w = 920 / max(1, len(rids))
    bar_w = (group_w - 36) / 4
    for i, rid in enumerate(rids):
        gx = 105 + i * group_w
        rinfo = routes.get(rid, {})
        short = rinfo.get("short_name") or rid
        rtype = "tram" if rinfo.get("route_type") == "0" else "bus"
        for j, (dt, win, _lbl, col) in enumerate(combos):
            vals = grouped.get((rid, dt, win))
            if not vals:
                continue
            v = sum(vals) / len(vals)
            bh = (v / max(1, y_max)) * 520
            bx = gx + j * bar_w
            by = 670 - bh
            content.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w - 3:.1f}" height="{bh:.1f}" fill="{col}"/>')
            content.append(f'<text x="{bx + (bar_w - 3) / 2:.1f}" y="{by - 5:.1f}" text-anchor="middle" font-family="sans-serif" font-size="9.5">{v:.0f}</text>')
        content.append(
            f'<text x="{gx + (group_w - 36) / 2:.1f}" y="695" text-anchor="middle" font-family="sans-serif" font-size="12.5" font-weight="bold">'
            f'{html.escape(f"{short} ({rtype})")}</text>'
        )
    for j, (_dt, _win, lbl, col) in enumerate(combos):
        lx = 110 + j * 210
        content.append(f'<rect x="{lx}" y="68" width="14" height="14" fill="{col}"/>')
        content.append(f'<text x="{lx + 20}" y="80" font-family="sans-serif" font-size="12">{lbl}</text>')
    content.extend([
        '<line x1="90" y1="670" x2="1040" y2="670" stroke="#334155"/>',
        '<line x1="90" y1="145" x2="90" y2="670" stroke="#334155"/>',
        '<text x="20" y="135" font-family="sans-serif" font-size="12">sec</text>',
        '<text x="30" y="790" font-family="sans-serif" font-size="13" fill="#334155">'
        'Mean expected random-arrival wait (s), template_once, averaged across stops &amp; directions.</text>',
    ])
    _write_svg(root / "selected_routes_comparison.svg", "Selected 5 routes: expected wait by window & day type", "".join(content))


def render_results(
    results_dir: str,
    districts_path: str | None = None,
    feed_path: str | None = None,
) -> None:
    render_route_graph(results_dir, feed_path)
    render_stop_metric_map(results_dir, districts_path)
    render_itinerary_profiles(results_dir)
    render_itinerary_profiles(results_dir, pair_ids_override=[5], output_name="itinerary_profile_pair5.svg")
    render_selected_routes_chart(results_dir)

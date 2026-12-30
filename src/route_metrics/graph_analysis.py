from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict, deque
from pathlib import Path
from typing import Any

# Bounding box around Saint Petersburg historic center (Admiralteysky / Nevsky / Palace Sq)
CITY_CENTER_BOUNDS = (59.920, 59.955, 30.280, 30.365)  # lat_min, lat_max, lon_min, lon_max


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as source:
        return list(csv.DictReader(source))


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _connected_components(adjacency: dict[Any, set[Any]]) -> list[set[Any]]:
    seen: set[Any] = set()
    components: list[set[Any]] = []
    for node in adjacency:
        if node in seen:
            continue
        comp, queue = {node}, deque([node])
        seen.add(node)
        while queue:
            cur = queue.popleft()
            for nb in adjacency[cur]:
                if nb not in seen:
                    seen.add(nb)
                    comp.add(nb)
                    queue.append(nb)
        components.append(comp)
    components.sort(key=len, reverse=True)
    return components


def _shortest_path_stats(adjacency: dict[Any, set[Any]]) -> dict[str, Any]:
    total_dist = 0
    pair_count = 0
    diameter = 0
    hist: Counter[int] = Counter()
    for root in adjacency:
        dist = {root: 0}
        queue = deque([root])
        while queue:
            cur = queue.popleft()
            d = dist[cur]
            for nb in adjacency[cur]:
                if nb not in dist:
                    dist[nb] = d + 1
                    queue.append(nb)
        for node, d in dist.items():
            if node != root:
                total_dist += d
                pair_count += 1
                hist[d] += 1
                if d > diameter:
                    diameter = d
    return {
        "ordered_reachable_pairs": pair_count,
        "mean_shortest_path": round(total_dist / pair_count, 3) if pair_count else None,
        "diameter": diameter if pair_count else None,
        "distance_distribution_pairs": {str(k): v // 2 for k, v in sorted(hist.items())},
    }


def _betweenness_centrality(adjacency: dict[Any, set[Any]]) -> dict[Any, float]:
    cb = {node: 0.0 for node in adjacency}
    for s in adjacency:
        stack: list[Any] = []
        pred: dict[Any, list[Any]] = {v: [] for v in adjacency}
        sigma: dict[Any, int] = {v: 0 for v in adjacency}
        dist: dict[Any, int] = {v: -1 for v in adjacency}
        sigma[s] = 1
        dist[s] = 0
        queue = deque([s])
        while queue:
            v = queue.popleft()
            stack.append(v)
            dv = dist[v]
            for w in adjacency[v]:
                if dist[w] < 0:
                    queue.append(w)
                    dist[w] = dv + 1
                if dist[w] == dv + 1:
                    sigma[w] += sigma[v]
                    pred[w].append(v)
        delta: dict[Any, float] = {v: 0.0 for v in adjacency}
        while stack:
            w = stack.pop()
            for v in pred[w]:
                delta[v] += (sigma[v] / sigma[w]) * (1.0 + delta[w])
            if w != s:
                cb[w] += delta[w]
    n = len(adjacency)
    norm = 1.0 / ((n - 1) * (n - 2)) if n > 2 else 0.0
    return {v: val * norm for v, val in cb.items()}


def _remove_route_impact(
    adjacency: dict[tuple[str, str], set[tuple[str, str]]],
    route_id: str,
    label: str,
    baseline_stats: dict[str, Any],
    baseline_comps: int,
    baseline_lcc: int,
) -> dict[str, Any]:
    removed = {node for node in adjacency if node[0] == route_id}
    reduced = {
        node: neighbors - removed
        for node, neighbors in adjacency.items()
        if node not in removed
    }
    comps = _connected_components(reduced)
    stats = _shortest_path_stats(reduced)
    return {
        "criterion": label,
        "removed_route_id": route_id,
        "removed_directions": len(removed),
        "components_before": baseline_comps,
        "components_after": len(comps),
        "largest_component_before": baseline_lcc,
        "largest_component_after": len(comps[0]) if comps else 0,
        "mean_transfers_before": baseline_stats["mean_shortest_path"],
        "mean_transfers_after": stats["mean_shortest_path"],
        "diameter_before": baseline_stats["diameter"],
        "diameter_after": stats["diameter"],
        "reachable_pairs_before": baseline_stats["ordered_reachable_pairs"] // 2,
        "reachable_pairs_after": stats["ordered_reachable_pairs"] // 2,
    }


def _center_connectivity(
    adjacency: dict[tuple[str, str], set[tuple[str, str]]],
    stops: dict[str, dict[str, str]],
    memberships: list[dict[str, str]],
) -> dict[str, Any]:
    lat_min, lat_max, lon_min, lon_max = CITY_CENTER_BOUNDS
    center_stops = {
        sid for sid, row in stops.items()
        if lat_min <= float(row["latitude"]) <= lat_max
        and lon_min <= float(row["longitude"]) <= lon_max
    }
    center_directions = {
        (row["route_id"], row["direction_id"])
        for row in memberships
        if row["stop_id"] in center_stops
        and (row["route_id"], row["direction_id"]) in adjacency
    }
    if not center_directions:
        return {"center_bbox": CITY_CENTER_BOUNDS, "direct_center_directions": 0}
    dist: dict[tuple[str, str], int] = {node: 0 for node in center_directions}
    queue = deque(center_directions)
    while queue:
        cur = queue.popleft()
        for nb in adjacency[cur]:
            if nb not in dist:
                dist[nb] = dist[cur] + 1
                queue.append(nb)
    hop_hist = Counter(dist.values())
    return {
        "center_bbox": CITY_CENTER_BOUNDS,
        "center_stops_in_bbox": len(center_stops),
        "direct_center_directions": len(center_directions),
        "reachable_within_team4_graph": len(dist),
        "unreachable_within_team4_graph": len(adjacency) - len(dist),
        "mean_transfers_to_center_direction": round(sum(dist.values()) / len(dist), 3),
        "transfers_to_center_histogram": {str(k): v for k, v in sorted(hop_hist.items())},
    }


def _analyze_district_stop_components(root: Path, routes: dict[str, dict[str, str]]) -> None:
    d_stops = _read_csv(root / "district_stop_metrics.csv")
    if not d_stops:
        return
    d_edges = _read_csv(root / "district_stop_graph_edges.csv")
    memberships = _read_csv(root / "stop_route_directions.csv")
    stop_to_dist = {r["stop_id"]: r["district"] for r in d_stops}
    stop_types: dict[str, set[str]] = defaultdict(set)
    for row in memberships:
        rt = routes.get(row["route_id"], {}).get("route_type", "?")
        stop_types[row["stop_id"]].add(rt)
    adj: dict[str, set[str]] = {sid: set() for sid in stop_to_dist}
    for e in d_edges:
        u, v = e["from_stop_id"], e["to_stop_id"]
        if u in adj and v in adj:
            adj[u].add(v)
            adj[v].add(u)
    rows = []
    for idx, comp in enumerate(_connected_components(adj), 1):
        d_counts = Counter(stop_to_dist[s] for s in comp)
        t_counts = Counter(rt for s in comp for rt in stop_types.get(s, {"?"}))
        rows.append({
            "component_id": idx,
            "stop_count": len(comp),
            "districts": ";".join(f"{k}:{v}" for k, v in sorted(d_counts.items())),
            "route_types_at_stops": ";".join(f"{k}:{v}" for k, v in sorted(t_counts.items())),
        })
    _write_csv(root / "district_stop_components.csv", rows)


def analyze_route_graph(results_dir: str) -> dict[str, Any]:
    root = Path(results_dir)
    node_rows = _read_csv(root / "route_graph_nodes.csv")
    edge_rows = _read_csv(root / "route_graph_edges.csv")
    routes = {r["route_id"]: r for r in _read_csv(root / "route_metrics.csv")}
    stops = {r["stop_id"]: r for r in _read_csv(root / "stop_metrics.csv")}
    memberships = _read_csv(root / "stop_route_directions.csv")

    adjacency: dict[tuple[str, str], set[tuple[str, str]]] = {
        (r["route_id"], r["direction_id"]): set() for r in node_rows
    }
    for e in edge_rows:
        u = (e["from_route_id"], e["from_direction_id"])
        v = (e["to_route_id"], e["to_direction_id"])
        adjacency.setdefault(u, set()).add(v)
        adjacency.setdefault(v, set()).add(u)

    components = _connected_components(adjacency)
    sp_stats = _shortest_path_stats(adjacency)
    betweenness = _betweenness_centrality(adjacency)
    degrees = {node: len(nbs) for node, nbs in adjacency.items()}

    centrality_rows = []
    for node in sorted(adjacency, key=lambda x: (-betweenness[x], -degrees[x], x)):
        rid, did = node
        rinfo = routes.get(rid, {})
        centrality_rows.append({
            "route_id": rid,
            "short_name": rinfo.get("short_name", ""),
            "route_type": rinfo.get("route_type", ""),
            "direction_id": did,
            "transfer_degree": degrees[node],
            "betweenness_centrality": round(betweenness[node], 6),
        })
    _write_csv(root / "route_graph_centrality.csv", centrality_rows)

    impact_rows = []
    if centrality_rows:
        top_deg_route = max(centrality_rows, key=lambda r: (r["transfer_degree"], r["route_id"]))["route_id"]
        top_btw_route = centrality_rows[0]["route_id"]
        base_lcc = len(components[0]) if components else 0
        impact_rows.append(_remove_route_impact(
            adjacency, top_deg_route, "highest_degree_route", sp_stats, len(components), base_lcc
        ))
        if top_btw_route != top_deg_route:
            impact_rows.append(_remove_route_impact(
                adjacency, top_btw_route, "highest_betweenness_route", sp_stats, len(components), base_lcc
            ))
    _write_csv(root / "route_removal_impact.csv", impact_rows)

    _analyze_district_stop_components(root, routes)

    summary = {
        "nodes": len(adjacency),
        "edges": len(edge_rows),
        "components": len(components),
        "largest_component_nodes": len(components[0]) if components else 0,
        "isolated_nodes": sum(d == 0 for d in degrees.values()),
        "mean_degree": round(sum(degrees.values()) / len(degrees), 2) if degrees else 0,
        "maximum_degree": max(degrees.values(), default=0),
        **sp_stats,
        "city_center_connectivity": _center_connectivity(adjacency, stops, memberships),
    }
    (root / "route_graph_metrics.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return {
        "route_graph_components": summary["components"],
        "route_graph_mean_transfers": summary["mean_shortest_path"],
        "route_graph_diameter": summary["diameter"],
    }

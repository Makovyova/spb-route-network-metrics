"""Compare two GTFS analysis output directories (Bonus task: feed version diff)."""
from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from typing import Any


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: list[dict[str, Any]], fields: list[str] | None = None) -> None:
    if not rows and not fields:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields or list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _num(val: Any) -> float | None:
    if val in (None, ""):
        return None
    try:
        return float(val)
    except ValueError:
        return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--old", default="results_2026_12_13")
    parser.add_argument("--new", default="results")
    parser.add_argument("--out", default="results")
    args = parser.parse_args()

    old_dir, new_dir, out_dir = Path(args.old), Path(args.new), Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    old_audit, new_audit = read_json(old_dir / "audit.json"), read_json(new_dir / "audit.json")
    old_sg, new_sg = (
        read_json(old_dir / "district_stop_graph_metrics.json"),
        read_json(new_dir / "district_stop_graph_metrics.json"),
    )
    old_rg, new_rg = (
        read_json(old_dir / "route_graph_metrics.json"),
        read_json(new_dir / "route_graph_metrics.json"),
    )
    old_cal = {(r["date"], r["policy"]): r for r in read_csv(old_dir / "calendar_policy_comparison.csv")}
    new_cal = {(r["date"], r["policy"]): r for r in read_csv(new_dir / "calendar_policy_comparison.csv")}
    old_fps = {(r["date"], r["policy"], r["window"]): r for r in read_csv(old_dir / "frequency_policy_summary.csv")}
    new_fps = {(r["date"], r["policy"], r["window"]): r for r in read_csv(new_dir / "frequency_policy_summary.csv")}

    summary_rows: list[dict[str, Any]] = []

    def add(metric: str, before: Any, after: Any) -> None:
        nb, na = _num(before), _num(after)
        delta = round(na - nb, 3) if (nb is not None and na is not None) else ""
        summary_rows.append({"metric": metric, "old": before, "new": after, "delta": delta})

    for table in sorted(set(old_audit["table_rows"]) | set(new_audit["table_rows"])):
        add(f"gtfs_rows.{table}", old_audit["table_rows"].get(table, 0), new_audit["table_rows"].get(table, 0))
    for warn in sorted(set(old_audit["warnings"]) | set(new_audit["warnings"])):
        add(f"audit_warning.{warn}", old_audit["warnings"].get(warn, 0), new_audit["warnings"].get(warn, 0))

    for date in ("2026-08-13", "2026-08-16"):
        oc = old_cal.get((date, "swap_reversed_dates"), {})
        nc = new_cal.get((date, "swap_reversed_dates"), {})
        add(f"active_trips.{date}", oc.get("active_trips"), nc.get("active_trips"))
        add(f"active_routes.{date}", oc.get("active_routes"), nc.get("active_routes"))
        for win in ("morning", "evening"):
            of = old_fps.get((date, "template_once", win), {})
            nf = new_fps.get((date, "template_once", win), {})
            add(
                f"team4_mean_wait_s.{date}.{win}",
                of.get("mean_group_expected_wait_seconds"),
                nf.get("mean_group_expected_wait_seconds"),
            )
            add(
                f"team4_departures.{date}.{win}",
                of.get("stop_route_direction_departures"),
                nf.get("stop_route_direction_departures"),
            )

    for key in ("nodes", "edges", "weak_components", "largest_component_nodes", "mean_shortest_path_within_component"):
        add(f"district_stop_graph.{key}", old_sg.get(key), new_sg.get(key))
    for key in ("nodes", "edges", "components", "mean_shortest_path", "diameter", "mean_degree", "maximum_degree"):
        add(f"route_graph.{key}", old_rg.get(key), new_rg.get(key))
    add(
        "route_graph.center_mean_transfers",
        old_rg.get("city_center_connectivity", {}).get("mean_transfers_to_center_direction"),
        new_rg.get("city_center_connectivity", {}).get("mean_transfers_to_center_direction"),
    )
    add(
        "route_graph.direct_center_directions",
        old_rg.get("city_center_connectivity", {}).get("direct_center_directions"),
        new_rg.get("city_center_connectivity", {}).get("direct_center_directions"),
    )
    write_csv(out_dir / "feed_diff_summary.csv", summary_rows)

    # Route-level diff (keyed by route_id)
    old_routes = {r["route_id"]: r for r in read_csv(old_dir / "route_metrics.csv")}
    new_routes = {r["route_id"]: r for r in read_csv(new_dir / "route_metrics.csv")}
    old_team4_r = {r["route_id"]: r["districts"] for r in read_csv(old_dir / "district_route_metrics.csv")}
    new_team4_r = {r["route_id"]: r["districts"] for r in read_csv(new_dir / "district_route_metrics.csv")}
    route_diff_rows = []
    for rid in sorted(set(old_routes) - set(new_routes)):
        r = old_routes[rid]
        route_diff_rows.append({
            "change": "removed", "route_id": rid, "short_name": r["short_name"],
            "route_type": r["route_type"], "long_name": r["long_name"],
            "team4_districts": old_team4_r.get(rid, ""),
            "old_trips": r["trip_count"], "new_trips": 0,
        })
    for rid in sorted(set(new_routes) - set(old_routes)):
        r = new_routes[rid]
        route_diff_rows.append({
            "change": "added", "route_id": rid, "short_name": r["short_name"],
            "route_type": r["route_type"], "long_name": r["long_name"],
            "team4_districts": new_team4_r.get(rid, ""),
            "old_trips": 0, "new_trips": r["trip_count"],
        })
    write_csv(
        out_dir / "feed_diff_routes.csv",
        route_diff_rows,
        ["change", "route_id", "short_name", "route_type", "long_name", "team4_districts", "old_trips", "new_trips"],
    )

    # Team 4 stop-level diff
    old_stops = {r["stop_id"]: r for r in read_csv(old_dir / "district_stop_metrics.csv")}
    new_stops = {r["stop_id"]: r for r in read_csv(new_dir / "district_stop_metrics.csv")}
    stop_diff_rows = []
    for sid in sorted(set(old_stops) - set(new_stops)):
        s = old_stops[sid]
        stop_diff_rows.append({
            "change": "removed", "stop_id": sid, "stop_name": s["stop_name"],
            "district": s["district"], "boardable": s["boardable"],
        })
    for sid in sorted(set(new_stops) - set(old_stops)):
        s = new_stops[sid]
        stop_diff_rows.append({
            "change": "added", "stop_id": sid, "stop_name": s["stop_name"],
            "district": s["district"], "boardable": s["boardable"],
        })
    write_csv(
        out_dir / "feed_diff_stops_team4.csv",
        stop_diff_rows,
        ["change", "stop_id", "stop_name", "district", "boardable"],
    )

    # Shared Team 4 stop wait-time impact (weekday morning, template_once)
    def load_swm(directory: Path) -> dict[str, dict[str, str]]:
        return {
            r["stop_id"]: r for r in read_csv(directory / "stop_window_metrics.csv")
            if r["date"] == "2026-08-13" and r["policy"] == "template_once" and r["window"] == "morning"
        }

    old_swm, new_swm = load_swm(old_dir), load_swm(new_dir)
    wait_diffs = []
    for sid in sorted(set(old_swm) & set(new_swm)):
        o, n = old_swm[sid], new_swm[sid]
        od, nd = int(o["departure_count"]), int(n["departure_count"])
        ow, nw = _num(o["expected_wait_seconds"]), _num(n["expected_wait_seconds"])
        if od != nd or (ow is not None and nw is not None and abs(nw - ow) >= 1.0):
            meta = new_stops.get(sid) or old_stops.get(sid) or {}
            wait_diffs.append({
                "stop_id": sid, "stop_name": meta.get("stop_name", ""),
                "district": n["district"],
                "old_deps": od, "new_deps": nd, "delta_deps": nd - od,
                "old_wait_s": o["expected_wait_seconds"], "new_wait_s": n["expected_wait_seconds"],
                "delta_wait_s": round(nw - ow, 2) if (ow is not None and nw is not None) else "",
            })
    wait_diffs.sort(key=lambda r: (-abs(r["delta_deps"]), -(abs(r["delta_wait_s"]) if r["delta_wait_s"] != "" else 0)))
    write_csv(out_dir / "feed_diff_stop_waits.csv", wait_diffs)

    # Check active departures for added/removed Team 4 routes on analysis dates
    changed_t4 = {r["route_id"] for r in route_diff_rows if r["team4_districts"]}
    print("=== Summary deltas (selected) ===")
    for r in summary_rows:
        if r["delta"] not in (0, 0.0, ""):
            print(f"  {r['metric']}: {r['old']} -> {r['new']} (delta={r['delta']})")
    print(f"\n=== Changed routes: {len(route_diff_rows)} total ({len(changed_t4)} in Team 4) ===")
    for r in route_diff_rows:
        print(f"  [{r['change']}] route_id={r['route_id']} short={r['short_name']} type={r['route_type']} t4={r['team4_districts']} ({r['old_trips']}->{r['new_trips']})")
    print(f"\n=== Changed Team 4 stops: {len(stop_diff_rows)} ===")
    print("  By district/change:", dict(Counter((r["change"], r["district"]) for r in stop_diff_rows)))
    if changed_t4:
        for label, d in (("old", old_dir), ("new", new_dir)):
            hits = Counter()
            for r in read_csv(d / "route_window_metrics.csv"):
                if r["policy"] == "template_once" and r["route_id"] in changed_t4:
                    hits[(r["route_id"], r["date"], r["window"])] += int(r["departure_count"])
            print(f"  Active template_once departures in {label} for changed Team 4 routes: {dict(sorted(hits.items()))}")
    print(f"\n=== Top 10 Team 4 stop wait changes (weekday morning) ===")
    for r in wait_diffs[:10]:
        print(f"  {r['stop_id']} ({r['stop_name'][:28]}, {r['district']}): deps {r['old_deps']}->{r['new_deps']} ({r['delta_deps']:+d}), wait {r['old_wait_s']}->{r['new_wait_s']} s")


if __name__ == "__main__":
    main()

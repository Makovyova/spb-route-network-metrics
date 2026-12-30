import csv
import io
import zipfile
from collections import Counter, defaultdict, deque
from pathlib import Path

ROOT = Path("results")
FEED = Path("data/ru-spb-feed.zip")


def clean_text(s: str) -> str:
    try:
        s = s.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return "".join(ch if ch.isprintable() else " " for ch in s).strip()


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


d_stops = {r["stop_id"]: r for r in read_csv(ROOT / "district_stop_metrics.csv")}
routes = {r["route_id"]: r for r in read_csv(ROOT / "route_metrics.csv")}

stop_to_routes: dict[str, set[str]] = defaultdict(set)
for r in read_csv(ROOT / "stop_route_directions.csv"):
    stop_to_routes[r["stop_id"]].add(r["route_id"])

route_extra: dict[str, dict[str, str]] = {}
if FEED.exists():
    with zipfile.ZipFile(FEED) as zf:
        with zf.open("routes.txt") as raw, io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as txt:
            for row in csv.DictReader(txt):
                route_extra[row["route_id"]] = {
                    "desc": clean_text(row.get("route_desc", "")),
                    "transport": clean_text(row.get("transport_type", "")),
                }

adj: dict[str, set[str]] = {sid: set() for sid in d_stops}
for e in read_csv(ROOT / "district_stop_graph_edges.csv"):
    u, v = e["from_stop_id"], e["to_stop_id"]
    if u in adj and v in adj:
        adj[u].add(v)
        adj[v].add(u)

seen: set[str] = set()
components: list[set[str]] = []
for node in adj:
    if node in seen:
        continue
    comp, q = {node}, deque([node])
    seen.add(node)
    while q:
        cur = q.popleft()
        for nb in adj[cur] - seen:
            seen.add(nb)
            comp.add(nb)
            q.append(nb)
    components.append(comp)
components.sort(key=len, reverse=True)

for cid in (3, 4, 5, 6):
    comp = components[cid - 1]
    rids = sorted({rid for sid in comp for rid in stop_to_routes.get(sid, set())})
    extra_counts = Counter(route_extra.get(rid, {}).get("desc", "") or route_extra.get(rid, {}).get("transport", "") for rid in rids)
    sample_stops = [clean_text(d_stops[sid]["stop_name"]) for sid in sorted(comp)[:5]]
    print(f"\n=== Component {cid} (stops={len(comp)}, routes={len(rids)}, desc={dict(extra_counts)}) ===")
    print("  Sample stops:", sample_stops)
    for rid in rids[:12]:
        r = routes.get(rid, {})
        print(
            f"  route_id={rid}  short={clean_text(r.get('short_name',''))}  "
            f"type={r.get('route_type','')}  {clean_text(r.get('long_name',''))}"
        )
    if len(rids) > 12:
        print(f"  ... (+{len(rids) - 12} more routes)")

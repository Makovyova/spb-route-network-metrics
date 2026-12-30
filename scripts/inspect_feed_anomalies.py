"""Pure-stdlib evidence script for GTFS anomalies (Task 1 & Task 6)."""
from __future__ import annotations

import csv
import io
import math
import zipfile
from collections import Counter, defaultdict

from route_metrics.cleaning import clean_departure_time
from route_metrics.schedule import active_services

FEED = "data/ru-spb-feed.zip"
DATE = "2026-08-13"


def iter_csv(zf: zipfile.ZipFile, name: str):
    with zf.open(name) as raw, io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as txt:
        yield from csv.DictReader(txt)


def main() -> None:
    targets = {("1125", "0", "16396"), ("8429", "0", "35450"), ("9411", "0", "27184"), ("3791", "0", "27447")}
    with zipfile.ZipFile(FEED) as zf:
        svc = active_services(zf, DATE, reverse_invalid_ranges=True)
        trip_meta = {}
        trips_per_route = Counter()
        for row in iter_csv(zf, "trips.txt"):
            if row["service_id"] in svc:
                trip_meta[row["trip_id"]] = (row["route_id"], row.get("direction_id", ""), row.get("trip_headsign", ""))
                trips_per_route[row["route_id"]] += 1

        freq_rows = 0
        freq_expanded = Counter()
        for row in iter_csv(zf, "frequencies.txt"):
            tid = row["trip_id"]
            if tid in trip_meta:
                freq_rows += 1
                s = clean_departure_time(row["start_time"])
                e = clean_departure_time(row["end_time"])
                hw = int(row["headway_secs"])
                if s is not None and e is not None and hw > 0 and e > s:
                    freq_expanded[trip_meta[tid][0]] += math.ceil((e - s) / hw)

        print(f"Active trips on {DATE}: {len(trip_meta)}, matching frequencies.txt rows: {freq_rows}")
        print("Top 5 routes by explicit trips vs frequency-expanded trips:")
        for rid, exp in freq_expanded.most_common(5):
            base = trips_per_route[rid]
            print(f"  route_id={rid}: explicit={base}, expanded={exp} ({exp / max(1, base):.1f}x)")

        wanted = {
            tid: (rid, did, sid)
            for tid, (rid, did, _hs) in trip_meta.items()
            for r2, d2, sid in targets
            if (rid, did) == (r2, d2)
        }
        hits = defaultdict(list)
        trip_endpoints: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for row in iter_csv(zf, "stop_times.txt"):
            tid = row["trip_id"]
            if tid not in wanted:
                continue
            sid = row["stop_id"]
            seq = int(row["stop_sequence"]) if row["stop_sequence"].isdigit() else -1
            trip_endpoints[tid].append((seq, sid))
            if sid == wanted[tid][2]:
                dep = clean_departure_time(row.get("departure_time"), row.get("arrival_time"))
                if dep is not None and 7 * 3600 <= dep < 10 * 3600:
                    hits[wanted[tid]].append((dep, tid))

        print("\nTarget route-stop morning departures (with first->last stop_id):")
        for key in sorted(targets):
            vals = sorted(hits.get(key, []))
            print(f"\n{key}: count={len(vals)}")
            for dep, tid in vals:
                ep = sorted(trip_endpoints[tid])
                first_s, last_s = (ep[0][1], ep[-1][1]) if ep else ("?", "?")
                h, rem = divmod(dep, 3600)
                m, s = divmod(rem, 60)
                print(f"  {h:02d}:{m:02d}:{s:02d}  trip={tid}  {first_s}->{last_s}")


if __name__ == "__main__":
    main()

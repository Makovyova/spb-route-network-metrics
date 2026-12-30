from __future__ import annotations

import csv
import math
import sqlite3
import tempfile
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

from .cleaning import clean_departure_time, parse_stop_sequence
from .gtfs import iter_table
from .schedule import ANALYSIS_DATES, active_services


WINDOWS = (("morning", 7 * 3600, 10 * 3600), ("evening", 16 * 3600, 19 * 3600))
POLICIES = ("template_once", "frequency_headway_model")


def gap_statistics(departures: list[int]) -> dict[str, float | int | None]:
    ordered = sorted(departures)
    gaps = [right - left for left, right in zip(ordered, ordered[1:])]
    duplicate_count = sum(gap == 0 for gap in gaps)
    near_coincident_count = sum(0 < gap <= 60 for gap in gaps)
    if not gaps:
        return {
            "departure_count": len(ordered),
            "mean_headway_seconds": None,
            "headway_cv": None,
            "expected_wait_seconds": None,
            "excess_wait_seconds": None,
            "max_gap_seconds": None,
            "duplicate_departure_count": 0,
            "near_coincident_gap_count": 0,
        }
    mean = sum(gaps) / len(gaps)
    variance = sum((gap - mean) ** 2 for gap in gaps) / len(gaps)
    expected_wait = sum(gap * gap for gap in gaps) / (2 * sum(gaps)) if sum(gaps) else None
    return {
        "departure_count": len(ordered),
        "mean_headway_seconds": round(mean, 2),
        "headway_cv": round(math.sqrt(variance) / mean, 3) if mean else None,
        "expected_wait_seconds": round(expected_wait, 2) if expected_wait is not None else None,
        "excess_wait_seconds": round(expected_wait - mean / 2, 2) if expected_wait is not None else None,
        "max_gap_seconds": max(gaps),
        "duplicate_departure_count": duplicate_count,
        "near_coincident_gap_count": near_coincident_count,
    }

def synthetic_schedule_checks() -> list[dict[str, Any]]:
    """Pre-declared expected values vs computed values for Tasks 3 & 4."""
    cases = [
        ("route", "regular_10min", [0, 600, 1200, 1800], 600.0, 0.0, 300.0, 0.0, 600),
        ("route", "bunched_pairs", [0, 60, 1740, 1800], 600.0, 1.273, 786.0, 486.0, 1680),
        ("route", "one_large_gap", [0, 300, 600, 900, 2700, 3000], 600.0, 1.0, 600.0, 300.0, 1800),
        ("stop_multi_route", "two_routes_in_phase", [0, 60, 600, 660, 1200, 1260, 1800], 300.0, 0.8, 246.0, 96.0, 540),
        ("stop_multi_route", "two_routes_coordinated", [0, 300, 600, 900, 1200, 1500, 1800], 300.0, 0.0, 150.0, 0.0, 300),
    ]
    rows = []
    for level, name, deps, exp_mean, exp_cv, exp_wait, exp_excess, exp_max in cases:
        got = gap_statistics(deps)
        matched = (
            got["mean_headway_seconds"] == exp_mean
            and got["headway_cv"] == exp_cv
            and got["expected_wait_seconds"] == exp_wait
            and got["excess_wait_seconds"] == exp_excess
            and got["max_gap_seconds"] == exp_max
        )
        rows.append({
            "level": level,
            "schedule_name": name,
            "departures_sec": ";".join(str(x) for x in deps),
            "expected_mean_headway_s": exp_mean,
            "got_mean_headway_s": got["mean_headway_seconds"],
            "expected_cv": exp_cv,
            "got_cv": got["headway_cv"],
            "expected_wait_s": exp_wait,
            "got_wait_s": got["expected_wait_seconds"],
            "expected_excess_wait_s": exp_excess,
            "got_excess_wait_s": got["excess_wait_seconds"],
            "expected_max_gap_s": exp_max,
            "got_max_gap_s": got["max_gap_seconds"],
            "exact_match": matched,
        })
    return rows



def metric_property_checks() -> list[dict[str, str]]:
    regular = [0, 600, 1200, 1800]
    with_added_departure = [0, 300, 600, 1200, 1800]
    with_duplicate = [0, 600, 600, 1200, 1800]
    with_late_outlier = [0, 600, 1200, 1800, 3600]
    by_id_a = {"r1": regular}
    by_id_b = {"route_renamed_999": regular}
    checks = [
        (
            "Показатель не зависит от порядка входных отправлений",
            gap_statistics(regular) == gap_statistics(list(reversed(regular))),
            "Перемешать те же четыре отправления",
        ),
        (
            "Показатель не зависит от переименования route_id/stop_id",
            gap_statistics(next(iter(by_id_a.values()))) == gap_statistics(next(iter(by_id_b.values()))),
            "Переименовать идентификатор при тех же временах отправления",
        ),
        (
            "Добавление отправления внутри интервала не повышает ожидаемое ожидание",
            gap_statistics(with_added_departure)["expected_wait_seconds"]
            <= gap_statistics(regular)["expected_wait_seconds"],
            "Добавить отправление в середину интервала; границы окна оставить прежними",
        ),
        (
            "Повтор одного времени может не улучшить ожидаемое ожидание",
            gap_statistics(with_duplicate)["expected_wait_seconds"]
            == gap_statistics(regular)["expected_wait_seconds"],
            "Контрпример: совпавшее отправление даёт нулевой интервал, но не снижает ожидание",
        ),
        (
            "Повтор одного времени ухудшает коэффициент вариации интервалов (headway_cv)",
            gap_statistics(with_duplicate)["headway_cv"]
            > gap_statistics(regular)["headway_cv"],
            "Контрпример: CV вырастает с 0.0 до 0.577 при дублирующемся отправлении",
        ),
        (
            "Добавление рейса вне диапазона [min, max] может повысить interior expected_wait",
            gap_statistics(with_late_outlier)["expected_wait_seconds"]
            > gap_statistics(regular)["expected_wait_seconds"],
            "Контрпример границы окна: +3600 с повышает ожидание с 300 с до 600 с",
        ),
    ]
    return [{
        "property": name,
        "method": method,
        "passed_or_counterexample": "passed" if result else "failed",
    } for name, result, method in checks]


def _read_frequencies(archive: zipfile.ZipFile, trip_ids: set[str]) -> dict[str, list[tuple[int, int, int, str]]]:
    result: dict[str, list[tuple[int, int, int, str]]] = defaultdict(list)
    if "frequencies.txt" not in archive.namelist():
        return result
    for row in iter_table(archive, "frequencies.txt"):
        trip_id = row.get("trip_id", "")
        if trip_id not in trip_ids:
            continue
        try:
            start = clean_departure_time(row["start_time"])
            end = clean_departure_time(row["end_time"])
            if start is None or end is None:
                continue
            headway = int(row["headway_secs"])
        except (KeyError, ValueError):
            continue
        if headway > 0 and end > start:
            result[trip_id].append((start, end, headway, row.get("exact_times", "0")))
    return result


def _add_departure(
    events: dict[tuple[str, str, str, str, str, str], list[int]],
    date: str,
    policy: str,
    route_id: str,
    direction_id: str,
    stop_id: str,
    departure: int,
) -> None:
    for window, start, end in WINDOWS:
        if start <= departure < end:
            events[(date, policy, window, route_id, direction_id, stop_id)].append(departure)


def _collect_trip_events(
    trip_id: str,
    stops: list[tuple[str, int | None]],
    info: dict[str, tuple[str, str]],
    frequencies: dict[str, list[tuple[int, int, int, str]]],
    selected_stops: set[str],
    date: str,
    events: dict[tuple[str, str, str, str, str, str], list[int]],
) -> None:
    route_direction = info.get(trip_id)
    if not route_direction:
        return
    route_id, direction_id = route_direction
    trip_departures = [
        (stop_id, departure)
        for stop_id, departure in stops
        if stop_id in selected_stops and departure is not None
    ]
    if not trip_departures:
        return
    base_departure = next((departure for _, departure in stops if departure is not None), None)
    if base_departure is None:
        return

    for stop_id, departure in trip_departures:
        _add_departure(
            events, date, "template_once", route_id, direction_id, stop_id, departure
        )

    blocks = frequencies.get(trip_id, [])
    if not blocks:
        for stop_id, departure in trip_departures:
            _add_departure(
                events, date, "frequency_headway_model", route_id, direction_id, stop_id, departure
            )
        return
    for stop_id, departure in trip_departures:
        offset = departure - base_departure
        for start, end, headway, _exact_times in blocks:
            for window, window_start, window_end in WINDOWS:
                first = max(0, math.ceil((window_start - offset - start) / headway))
                last = min((end - start - 1) // headway, (window_end - 1 - offset - start) // headway)
                for index in range(first, last + 1):
                    instance_departure = start + index * headway + offset
                    if window_start <= instance_departure < window_end:
                        events[
                            (date, "frequency_headway_model", window, route_id, direction_id, stop_id)
                        ].append(instance_departure)


def _write_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def analyze_daily_schedules(
    feed_path: str,
    output_dir: str,
    stop_districts: dict[str, str],
    boardable_stop_ids: set[str] | None = None,
) -> dict[str, int]:
    events: dict[tuple[str, str, str, str, str, str], list[int]] = defaultdict(list)
    selected_stops = {stop_id for stop_id, district in stop_districts.items() if district}
    if boardable_stop_ids is not None:
        selected_stops &= boardable_stop_ids
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(feed_path) as archive:
        for date in ANALYSIS_DATES:
            services = active_services(archive, date, reverse_invalid_ranges=True)
            trip_info: dict[str, tuple[str, str]] = {}
            for row in iter_table(archive, "trips.txt"):
                if row.get("service_id") in services:
                    trip_info[row["trip_id"]] = (row["route_id"], row.get("direction_id", ""))
            frequencies = _read_frequencies(archive, set(trip_info))
            with tempfile.TemporaryDirectory() as temp_dir:
                connection = sqlite3.connect(f"{temp_dir}/active_stop_times.sqlite")
                connection.execute("PRAGMA journal_mode=OFF")
                connection.execute("PRAGMA synchronous=OFF")
                connection.execute(
                    "CREATE TABLE stop_times (trip_id TEXT, sequence INTEGER, stop_id TEXT, departure INTEGER)"
                )
                connection.executemany(
                    "INSERT INTO stop_times VALUES (?, ?, ?, ?)",
                    (
                        (trip_id, seq, row.get("stop_id", "").strip(),
                         clean_departure_time(row.get("departure_time"), row.get("arrival_time")))
                        for row in iter_table(archive, "stop_times.txt")
                        if (trip_id := row.get("trip_id", "").strip()) in trip_info
                        and (seq := parse_stop_sequence(row.get("stop_sequence"))) is not None
                    ),
                )
                connection.execute("CREATE INDEX active_trip_order ON stop_times (trip_id, sequence)")
                current_trip: str | None = None
                trip_stops: list[tuple[str, int | None]] = []
                for trip_id, _sequence, stop_id, departure in connection.execute(
                    "SELECT trip_id, sequence, stop_id, departure "
                    "FROM stop_times ORDER BY trip_id, sequence"
                ):
                    if current_trip is not None and trip_id != current_trip:
                        _collect_trip_events(
                            current_trip, trip_stops, trip_info, frequencies,
                            selected_stops, date, events,
                        )
                        trip_stops = []
                    current_trip = trip_id
                    trip_stops.append((stop_id, departure))
                if current_trip is not None:
                    _collect_trip_events(
                        current_trip, trip_stops, trip_info, frequencies,
                        selected_stops, date, events,
                    )
                connection.close()

    metric_rows = []
    for (date, policy, window, route_id, direction, stop_id), departures in events.items():
        metric_rows.append({
            "date": date,
            "day_type": "weekday" if date == ANALYSIS_DATES[0] else "weekend",
            "policy": policy,
            "window": window,
            "route_id": route_id,
            "direction_id": direction,
            "stop_id": stop_id,
            "district": stop_districts[stop_id],
            **gap_statistics(departures),
        })
    metric_rows.sort(key=lambda row: (
        row["date"], row["policy"], row["window"], row["route_id"],
        row["direction_id"], row["stop_id"],
    ))
    _write_rows(out / "route_window_metrics.csv", metric_rows)

    stop_totals: dict[tuple[str, str], int] = defaultdict(int)
    policy_totals: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in metric_rows:
        if row["policy"] == "template_once":
            stop_totals[(row["district"], row["stop_id"])] += row["departure_count"]
        policy_totals[(row["date"], row["policy"], row["window"])].append(row)
    selected_stop_ids: set[str] = set()
    for district in sorted({value for value in stop_districts.values() if value}):
        district_stops = sorted(
            ((count, stop_id) for (name, stop_id), count in stop_totals.items() if name == district),
            reverse=True,
        )
        selected_stop_ids.update(stop_id for _, stop_id in district_stops[:3])
    if len(selected_stop_ids) < 8:
        more = sorted(
            ((count, stop_id) for (_, stop_id), count in stop_totals.items() if stop_id not in selected_stop_ids),
            reverse=True,
        )
        selected_stop_ids.update(stop_id for _, stop_id in more[:8 - len(selected_stop_ids)])
    route_totals: dict[str, int] = defaultdict(int)
    for row in metric_rows:
        if row["policy"] == "template_once":
            route_totals[row["route_id"]] += row["departure_count"]
    selected_routes = {
        route_id for route_id, _ in sorted(
            route_totals.items(), key=lambda item: (-item[1], item[0])
        )[:5]
    }
    _write_rows(
        out / "selected_route_metrics.csv",
        [row for row in metric_rows if row["route_id"] in selected_routes],
    )
    route_summary_groups: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in metric_rows:
        if row["route_id"] in selected_routes and row["policy"] == "template_once":
            route_summary_groups[
                (row["date"], row["day_type"], row["window"], row["route_id"], row["direction_id"])
            ].append(row)
    route_summary_rows = []
    for (date, day_type, window, route_id, direction_id), grp in sorted(route_summary_groups.items()):
        waits = [r["expected_wait_seconds"] for r in grp if r["expected_wait_seconds"] is not None]
        headways = [r["mean_headway_seconds"] for r in grp if r["mean_headway_seconds"] is not None]
        cvs = [r["headway_cv"] for r in grp if r["headway_cv"] is not None]
        excess = [r["excess_wait_seconds"] for r in grp if r["excess_wait_seconds"] is not None]
        max_gaps = [r["max_gap_seconds"] for r in grp if r["max_gap_seconds"] is not None]
        deps = sorted(r["departure_count"] for r in grp)
        route_summary_rows.append({
            "date": date, "day_type": day_type, "window": window,
            "route_id": route_id, "direction_id": direction_id,
            "stop_count": len(grp),
            "total_departures": sum(deps),
            "median_departures_per_stop": deps[len(deps) // 2],
            "mean_headway_seconds": round(sum(headways) / len(headways), 2) if headways else "",
            "mean_headway_cv": round(sum(cvs) / len(cvs), 3) if cvs else "",
            "mean_expected_wait_seconds": round(sum(waits) / len(waits), 2) if waits else "",
            "mean_excess_wait_seconds": round(sum(excess) / len(excess), 2) if excess else "",
            "max_gap_seconds": max(max_gaps) if max_gaps else "",
            "duplicate_departure_count": sum(r["duplicate_departure_count"] for r in grp),
        })
    _write_rows(out / "selected_route_summary.csv", route_summary_rows)
    _write_rows(
        out / "route_metrics_at_selected_stops.csv",
        [row for row in metric_rows if row["stop_id"] in selected_stop_ids],
    )
    stop_events: dict[tuple[str, str, str, str, str], list[int]] = defaultdict(list)
    for (date, policy, window, _route_id, _direction, stop_id), departures in events.items():
        stop_events[(date, policy, window, stop_id, stop_districts[stop_id])].extend(departures)
    stop_metric_rows = []
    for (date, policy, window, stop_id, district), departures in stop_events.items():
        stop_metric_rows.append({
            "date": date,
            "day_type": "weekday" if date == ANALYSIS_DATES[0] else "weekend",
            "policy": policy,
            "window": window,
            "stop_id": stop_id,
            "district": district,
            **gap_statistics(departures),
        })
    stop_metric_rows.sort(key=lambda row: (
        row["date"], row["policy"], row["window"], row["stop_id"],
    ))
    _write_rows(out / "stop_window_metrics.csv", stop_metric_rows)
    _write_rows(
        out / "selected_stop_window_metrics.csv",
        [row for row in stop_metric_rows if row["stop_id"] in selected_stop_ids],
    )
    stop_rows = []
    for (date, policy, window), values in sorted(policy_totals.items()):
        waits = [
            row["expected_wait_seconds"] for row in values
            if row["expected_wait_seconds"] is not None
        ]
        stop_rows.append({
            "date": date,
            "policy": policy,
            "window": window,
            "stop_route_direction_departures": sum(row["departure_count"] for row in values),
            "represented_route_stop_groups": len(values),
            "mean_group_expected_wait_seconds": round(sum(waits) / len(waits), 2)
            if waits else "",
        })
    _write_rows(out / "frequency_policy_summary.csv", stop_rows)
    _write_rows(out / "metric_property_checks.csv", metric_property_checks())
    _write_rows(out / "synthetic_schedule_checks.csv", synthetic_schedule_checks())
    baseline_groups: dict[tuple[str, str, str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in metric_rows:
        if row["policy"] == "template_once":
            baseline_groups[(
                row["date"], row["window"], row["route_id"],
                row["direction_id"], row["stop_id"], row["district"],
            )].append(row)
    baseline_rows = []
    for values in baseline_groups.values():
        row = values[0].copy()
        row["departures_per_hour"] = round(row["departure_count"] / 3, 3)
        row["expected_wait_rank"] = ""
        row["frequency_rank"] = ""
        baseline_rows.append(row)
    for group in {(row["date"], row["window"], row["district"]) for row in baseline_rows}:
        subset = [row for row in baseline_rows if (row["date"], row["window"], row["district"]) == group]
        frequency_order = sorted(subset, key=lambda row: (-row["departure_count"], row["route_id"], row["stop_id"]))
        wait_order = sorted(subset, key=lambda row: (
            row["expected_wait_seconds"] is None,
            row["expected_wait_seconds"] if row["expected_wait_seconds"] is not None else float("inf"),
            row["route_id"], row["direction_id"], row["stop_id"],
        ))
        for rank, row in enumerate(frequency_order, 1):
            row["frequency_rank"] = rank
        for rank, row in enumerate(wait_order, 1):
            row["expected_wait_rank"] = rank
    _write_rows(out / "route_quality_vs_frequency.csv", baseline_rows)
    diffs = [
        {**row, "rank_diff": row["frequency_rank"] - row["expected_wait_rank"],
         "abs_rank_diff": abs(row["frequency_rank"] - row["expected_wait_rank"])}
        for row in baseline_rows
        if row["date"] == ANALYSIS_DATES[0] and row["window"] == "morning"
        and row["expected_wait_seconds"] is not None
    ]
    diffs.sort(key=lambda r: (-r["abs_rank_diff"], r["route_id"], r["stop_id"]))
    _write_rows(out / "route_quality_vs_frequency_top_diffs.csv", diffs[:25])
    return {
        "route_window_rows": len(metric_rows),
        "selected_route_count": len(selected_routes),
        "selected_stop_count": len(selected_stop_ids),
    }

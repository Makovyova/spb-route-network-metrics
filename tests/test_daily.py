import csv
import tempfile
import unittest
import zipfile
from pathlib import Path

from route_metrics.daily import (
    analyze_daily_schedules,
    gap_statistics,
    metric_property_checks,
    synthetic_schedule_checks,
)

class DailyScheduleTests(unittest.TestCase):
    def test_gap_metrics_distinguish_regular_from_bunched_service(self):
        regular = gap_statistics([0, 600, 1200, 1800])
        bunched = gap_statistics([0, 60, 1740, 1800])
        self.assertEqual(regular["headway_cv"], 0)
        self.assertGreater(bunched["headway_cv"], regular["headway_cv"])
        self.assertGreater(bunched["expected_wait_seconds"], regular["expected_wait_seconds"])

    def test_synthetic_schedules_match_predeclared_values(self):
        rows = synthetic_schedule_checks()
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(row["exact_match"] for row in rows), rows)

    def test_metric_properties_and_counterexample_are_recorded(self):
        checks = metric_property_checks()
        self.assertTrue(all(row["passed_or_counterexample"] == "passed" for row in checks))
        self.assertEqual(len(checks), 6)

    def test_frequency_headway_model_expands_template_trips(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "feed.zip"
            out = Path(temp) / "output"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(
                    "calendar.txt",
                    "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                    "s1,1,1,1,1,1,1,1,20261210,20191230\n",
                )
                archive.writestr("calendar_dates.txt", "service_id,date,exception_type\n")
                archive.writestr(
                    "trips.txt",
                    "route_id,service_id,trip_id,direction_id\nr1,s1,t1,0\n",
                )
                archive.writestr(
                    "frequencies.txt",
                    "trip_id,start_time,end_time,headway_secs,exact_times\nt1,07:00:00,08:00:00,1800,0\n",
                )
                archive.writestr(
                    "stop_times.txt",
                    "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                    "t1,07:00:00,07:00:00,a,1\nt1,07:10:00,07:10:00,b,2\n",
                )
            result = analyze_daily_schedules(
                str(path), str(out), {"a": "district", "b": "district"},
            )
            with (out / "route_window_metrics.csv").open(newline="", encoding="utf-8") as source:
                rows = list(csv.DictReader(source))
            with (out / "frequency_policy_summary.csv").open(newline="", encoding="utf-8") as source:
                fps_rows = list(csv.DictReader(source))
        expanded = next(
            row for row in rows
            if row["date"] == "2026-08-13"
            and row["policy"] == "frequency_headway_model"
            and row["stop_id"] == "a"
            and row["window"] == "morning"
        )
        self.assertEqual(int(expanded["departure_count"]), 2)
        self.assertEqual(float(expanded["mean_headway_seconds"]), 1800)
        self.assertEqual(result["selected_route_count"], 1)
        self.assertTrue(all(r["policy"] in {"template_once", "frequency_headway_model"} for r in fps_rows))
        self.assertTrue(all(r["window"] in {"morning", "evening"} for r in fps_rows))

    def test_selected_routes_and_stops_use_explicit_stop_times(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "feed.zip"
            out = Path(temp) / "output"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(
                    "calendar.txt",
                    "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                    "s1,1,1,1,1,1,1,1,20261210,20191230\n",
                )
                archive.writestr("calendar_dates.txt", "service_id,date,exception_type\n")
                trips = []
                stop_times = []
                for route, stop, count in (
                    ("r01", "a", 3), ("r02", "b", 3), ("r03", "c", 3),
                    ("r04", "d", 1), ("r05", "e", 1), ("r06", "f", 1),
                    ("r07", "g", 1), ("r08", "h", 1), ("r09", "i", 1),
                    ("r10", "j", 1), ("r11", "k", 1), ("r12", "l", 1),
                ):
                    for index in range(count):
                        trip = f"{route}_t{index}"
                        trips.append(f"{route},s1,{trip},0")
                        departure = 7 * 3600 + index * 60
                        hour, remainder = divmod(departure, 3600)
                        minute, second = divmod(remainder, 60)
                        time = f"{hour:02d}:{minute:02d}:{second:02d}"
                        stop_times.append(f"{trip},{time},{time},{stop},1")
                archive.writestr(
                    "trips.txt",
                    "route_id,service_id,trip_id,direction_id\n" + "\n".join(trips) + "\n",
                )
                archive.writestr(
                    "frequencies.txt",
                    "trip_id,start_time,end_time,headway_secs,exact_times\n"
                    "r06_t0,07:00:00,10:00:00,60,0\n",
                )
                archive.writestr(
                    "stop_times.txt",
                    "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                    + "\n".join(stop_times) + "\n",
                )
            analyze_daily_schedules(
                str(path), str(out), {stop: "district" for stop in "abcdefghijkl"},
            )
            with (out / "selected_route_metrics.csv").open(newline="", encoding="utf-8") as source:
                selected_routes = list(csv.DictReader(source))
            with (out / "selected_stop_window_metrics.csv").open(newline="", encoding="utf-8") as source:
                selected_stops = list(csv.DictReader(source))
        route_ids = {row["route_id"] for row in selected_routes}
        self.assertEqual(route_ids, {"r01", "r02", "r03", "r04", "r05"})
        weekday_morning_stops = {
            row["stop_id"] for row in selected_stops
            if row["date"] == "2026-08-13"
            and row["policy"] == "template_once"
            and row["window"] == "morning"
        }
        self.assertEqual(weekday_morning_stops, {"a", "b", "c", "h", "i", "j", "k", "l"})


if __name__ == "__main__":
    unittest.main()

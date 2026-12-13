import unittest
import csv
import tempfile
import zipfile
from pathlib import Path

from route_metrics.transfers import _best_direct, _best_transfer, analyze_transfers


class TransferTests(unittest.TestCase):
    def test_transfer_buffer_sensitivity_uses_arrival_and_walking_constraints(self):
        first_leg = [(7 * 3600, 7 * 3600 + 20 * 60)]
        second_leg = [
            (7 * 3600 + 23 * 60, 7 * 3600 + 53 * 60),
            (7 * 3600 + 25 * 60, 8 * 3600),
        ]
        self.assertEqual(
            _best_transfer(first_leg, second_leg, 7 * 3600, 180, 0),
            (7 * 3600 + 53 * 60, 7 * 3600 + 20 * 60, 7 * 3600 + 23 * 60),
        )
        self.assertEqual(
            _best_transfer(first_leg, second_leg, 7 * 3600, 300, 0),
            (8 * 3600, 7 * 3600 + 20 * 60, 7 * 3600 + 25 * 60),
        )
        self.assertIsNone(_best_transfer(first_leg, second_leg, 7 * 3600, 420, 0))

    def test_direct_trip_must_depart_after_passenger_arrives(self):
        options = [(7 * 3600, 7 * 3600 + 30 * 60), (8 * 3600, 8 * 3600 + 20 * 60)]
        self.assertEqual(_best_direct(options, 7 * 3600 + 10 * 60), 8 * 3600 + 20 * 60)
        self.assertIsNone(_best_direct(options, 9 * 3600))

    def test_synthetic_transfer_itinerary_and_buffer_sensitivity(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            results = root / "results"
            results.mkdir()
            feed = root / "feed.zip"
            with zipfile.ZipFile(feed, "w") as archive:
                archive.writestr(
                    "calendar.txt",
                    "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                    "s1,1,1,1,1,1,1,1,20261210,20191230\n",
                )
                archive.writestr("calendar_dates.txt", "service_id,date,exception_type\n")
                archive.writestr(
                    "trips.txt",
                    "route_id,service_id,trip_id,direction_id\nr1,s1,t1,0\nr2,s1,t2,0\n",
                )
                archive.writestr(
                    "stop_times.txt",
                    "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                    "t1,07:00:00,07:00:00,a,1\nt1,07:20:00,07:20:00,b,2\n"
                    "t2,07:25:00,07:25:00,b,1\nt2,08:00:00,08:00:00,c,2\n",
                )
                archive.writestr(
                    "frequencies.txt",
                    "trip_id,start_time,end_time,headway_secs,exact_times\n"
                    "t1,06:00:00,10:00:00,60,0\nt2,06:00:00,10:00:00,60,0\n",
                )
            fixtures = {
                "stop_metrics.csv": (
                    "stop_id,stop_name,latitude,longitude,route_count,boardable\n"
                    "a,Origin,0,0,1,True\nb,Transfer,0.05,0.05,2,True\nc,Destination,0.1,0.1,1,True\n"
                ),
                "district_stop_metrics.csv": "stop_id,boardable\na,True\nb,True\n",
                "selected_stop_window_metrics.csv": (
                    "date,policy,window,stop_id,district\n"
                    "2026-08-13,template_once,morning,a,Test District\n"
                ),
                "stop_route_directions.csv": (
                    "stop_id,route_id,direction_id\n"
                    "a,r1,0\nb,r1,0\nb,r2,0\nc,r2,0\n"
                ),
                "route_graph_edges.csv": (
                    "from_route_id,from_direction_id,to_route_id,to_direction_id,locations\n"
                    "r1,0,r2,0,b\n"
                ),
                "route_direction_edges.csv": (
                    "route_id,direction_id,from_stop_id,to_stop_id\n"
                    "r1,0,a,b\nr2,0,b,c\n"
                ),
            }
            for name, content in fixtures.items():
                (results / name).write_text(content, encoding="utf-8")
            summary = analyze_transfers(str(feed), str(results))
            with (results / "itinerary_profile.csv").open(newline="", encoding="utf-8") as source:
                rows = list(csv.DictReader(source))
        self.assertEqual(summary["itinerary_pairs"], 1)
        three = next(row for row in rows if row["departure_time"] == "07:00" and row["transfer_buffer_min"] == "3")
        five = next(row for row in rows if row["departure_time"] == "07:00" and row["transfer_buffer_min"] == "5")
        seven = next(row for row in rows if row["departure_time"] == "07:00" and row["transfer_buffer_min"] == "7")
        self.assertEqual(three["transfer_travel_min"], "60.0")
        self.assertEqual(five["transfer_travel_min"], "60.0")
        self.assertEqual(seven["transfer_travel_min"], "")


if __name__ == "__main__":
    unittest.main()
import tempfile
import unittest
import zipfile
from pathlib import Path

from route_metrics.gtfs import audit_feed, parse_gtfs_time


class GTFSTests(unittest.TestCase):
    def test_time_after_midnight_is_preserved(self):
        self.assertEqual(parse_gtfs_time("25:10:05"), 90_605)

    def test_invalid_time_is_rejected(self):
        for value in ("12:60:00", "12:00", "-1:00:00"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_gtfs_time(value)

    def test_audit_finds_broken_references_and_duplicate_sequences(self):
        tables = {
            "routes.txt": ("route_id,route_short_name", ["r1,1"]),
            "trips.txt": ("route_id,service_id,trip_id", ["r1,s1,t1"]),
            "stops.txt": ("stop_id,stop_name,stop_lat,stop_lon", ["s1,Start,59.9,30.3", "s2,End,59.91,30.31"]),
            "stop_times.txt": (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence",
                ["t1,25:00:00,25:00:00,s1,1", "t1,25:01:00,25:01:00,s2,1", "bad,25:02:00,25:02:00,missing,2"],
            ),
        }
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "feed.zip"
            with zipfile.ZipFile(path, "w") as archive:
                for name, (header, rows) in tables.items():
                    archive.writestr(name, header + "\n" + "\n".join(rows) + "\n")
            audit, stops = audit_feed(str(path))
        self.assertEqual(set(stops), {"s1", "s2"})
        self.assertEqual(audit.errors["stop_times.duplicate_trip_sequence"], 1)
        self.assertEqual(audit.errors["stop_times.unknown_trip_id"], 1)
        self.assertEqual(audit.errors["stop_times.unknown_stop_id"], 1)


if __name__ == "__main__":
    unittest.main()
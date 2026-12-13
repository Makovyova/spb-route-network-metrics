import csv
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from route_metrics.metrics import analyze_feed, load_districts


class MetricsTests(unittest.TestCase):
    def test_geojson_polygon_and_hole_membership(self):
        polygon = {
            "type": "Polygon",
            "coordinates": [
                [[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]],
                [[1, 1], [1, 2], [2, 2], [2, 1], [1, 1]],
            ],
        }
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "districts.geojson"
            path.write_text(json.dumps({
                "type": "FeatureCollection",
                "features": [{"type": "Feature", "properties": {"name": "Test"}, "geometry": polygon}],
            }))
            self.assertIn("Test", load_districts(str(path)))
        from route_metrics.metrics import _geometry_covers
        self.assertTrue(_geometry_covers(polygon, 3, 3))
        self.assertFalse(_geometry_covers(polygon, 1.5, 1.5))

    def test_analyze_writes_directed_edges_and_district_slices(self):
        tables = {
            "routes.txt": ("route_id,route_short_name,route_long_name,route_type", ["r1,1,Line,3", "r2,2,Other,3"]),
            "trips.txt": ("route_id,service_id,trip_id,direction_id", ["r1,s,t1,0", "r2,s,t2,0"]),
            "stops.txt": (
                "stop_id,stop_name,stop_lat,stop_lon",
                ["a,A,0.5,0.5", "b,B,0.6,0.6", "c,C,0.7,0.7"],
            ),
            "stop_times.txt": (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence",
                ["t1,08:00:00,08:00:00,a,1", "t1,08:10:00,08:10:00,b,2",
                 "t2,08:20:00,08:20:00,b,1", "t2,08:30:00,08:30:00,c,2"],
            ),
        }
        district_geojson = {
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "properties": {"name": "Test"},
                "geometry": {"type": "Polygon", "coordinates": [[
                    [0, 0], [1, 0], [1, 1], [0, 1], [0, 0],
                ]]},
            }],
        }
        with tempfile.TemporaryDirectory() as temp:
            feed = Path(temp) / "feed.zip"
            districts = Path(temp) / "districts.geojson"
            output = Path(temp) / "output"
            with zipfile.ZipFile(feed, "w") as archive:
                for name, (header, rows) in tables.items():
                    archive.writestr(name, header + "\n" + "\n".join(rows) + "\n")
            districts.write_text(json.dumps(district_geojson))
            summary = analyze_feed(str(feed), str(output), str(districts))
            with (output / "stop_graph_edges.csv").open(newline="", encoding="utf-8") as source:
                edges = list(csv.DictReader(source))
            with (output / "district_route_metrics.csv").open(newline="", encoding="utf-8") as source:
                district_routes = list(csv.DictReader(source))
        self.assertEqual(summary["stops_in_selected_districts"], 3)
        self.assertEqual(len(edges), 2)
        self.assertEqual({row["from_stop_id"] for row in edges}, {"a", "b"})
        self.assertEqual({row["to_stop_id"] for row in edges}, {"b", "c"})
        self.assertEqual(len(district_routes), 2)


if __name__ == "__main__":
    unittest.main()
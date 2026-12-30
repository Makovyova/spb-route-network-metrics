import json
import tempfile
import unittest
from pathlib import Path

from route_metrics.graph_analysis import analyze_route_graph


class GraphAnalysisTests(unittest.TestCase):
    def test_line_graph_metrics_and_bridge_removal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "route_metrics.csv").write_text(
                "route_id,short_name,route_type\nr1,1,3\nr2,2,3\nr3,3,0\n", encoding="utf-8"
            )
            (root / "stop_metrics.csv").write_text(
                "stop_id,latitude,longitude\ns1,59.93,30.33\ns2,59.80,30.40\ns3,59.70,30.45\n",
                encoding="utf-8",
            )
            (root / "stop_route_directions.csv").write_text(
                "stop_id,route_id,direction_id\ns1,r1,0\ns2,r2,0\ns3,r3,0\n", encoding="utf-8"
            )
            (root / "route_graph_nodes.csv").write_text(
                "route_id,direction_id,stop_count,transfer_degree\n"
                "r1,0,5,1\nr2,0,5,2\nr3,0,5,1\n", encoding="utf-8"
            )
            (root / "route_graph_edges.csv").write_text(
                "from_route_id,from_direction_id,to_route_id,to_direction_id,transfer_locations,locations\n"
                "r1,0,r2,0,1,s1\nr2,0,r3,0,1,s2\n", encoding="utf-8"
            )
            analyze_route_graph(str(root))
            metrics = json.loads((root / "route_graph_metrics.json").read_text(encoding="utf-8"))
            impact = (root / "route_removal_impact.csv").read_text(encoding="utf-8")
            centrality = (root / "route_graph_centrality.csv").read_text(encoding="utf-8").splitlines()
        self.assertEqual(metrics["components"], 1)
        self.assertEqual(metrics["diameter"], 2)
        self.assertEqual(metrics["city_center_connectivity"]["direct_center_directions"], 1)
        self.assertTrue(centrality[1].startswith("r2,2,3,0,2,1.0"))
        self.assertIn("highest_degree_route,r2,1,1,2,3,1,1.333,,2,,3,0", impact)


if __name__ == "__main__":
    unittest.main()

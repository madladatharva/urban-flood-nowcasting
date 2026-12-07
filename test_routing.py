import unittest

from rasterio.transform import from_origin
from rasterio.warp import transform

from routing import Edge, RoadGraph, build_road_graph, route_comparison, shortest_path


class RoutingTests(unittest.TestCase):
    def test_threshold_redirects_route_and_can_remove_all_options(self):
        graph = RoadGraph(
            {1: (0, 0), 2: (2, 0), 3: (1, 1)},
            {1: [Edge(2, 60, (0,)), Edge(3, 40, (1,))], 3: [Edge(2, 40, (2,))]},
        )
        frames = [{"depth_cm": values} for values in ([0, 0, 0], [10, 0, 0], [10, 10, 0])]
        result = route_comparison(graph, 1, 2, [frames])
        dry, flooded, disconnected = result["scenarios"][0]
        self.assertEqual(result["shortest"]["metres"], 60)
        self.assertTrue(dry["same_path"])
        self.assertTrue(flooded["shortest_flagged"])
        self.assertEqual(flooded["alternative"]["metres"], 80)
        self.assertIsNone(disconnected["alternative"])

    def test_depth_screen_excludes_unknown_bridge_depth_even_when_ground_is_dry(self):
        graph = RoadGraph({1: (0, 0), 2: (1, 0)}, {1: [Edge(2, 30, (0,), True)]})
        self.assertIsNotNone(shortest_path(graph, 1, 2))
        self.assertIsNone(shortest_path(graph, 1, 2, set()))

    def test_real_node_topology_respects_reverse_oneway_and_disconnected_crossing(self):
        crs = "EPSG:32643"
        affine = from_origin(277000, 2109000, 30, 30)
        lon, lat = transform(
            crs, "EPSG:4326",
            [277003, 277055, 277030, 277030, 277045],
            [2108970, 2108970, 2108997, 2108945, 2108960],
        )
        elements = [{"type": "node", "id": i, "lon": x, "lat": y}
                    for i, (x, y) in enumerate(zip(lon, lat), start=1)]
        elements += [
            {"type": "way", "id": 10, "nodes": [1, 2],
             "tags": {"highway": "residential", "oneway": "-1", "name": "River Road"}},
            {"type": "way", "id": 11, "nodes": [3, 4], "tags": {"highway": "residential", "ref": "A12"}},
            {"type": "way", "id": 12, "nodes": [4, 5],
             "tags": {"highway": "service", "access": "private", "name": "Private Drive"}},
        ]
        graph = build_road_graph({"elements": elements}, crs=crs, grid_transform=affine, shape=(2, 2))
        self.assertEqual(shortest_path(graph, 2, 1).nodes, (2, 1))
        self.assertIsNone(shortest_path(graph, 1, 2))
        self.assertIsNone(shortest_path(graph, 2, 4))
        self.assertNotIn(5, graph.positions)
        self.assertEqual(graph.street_names, {
            1: ("River Road",), 2: ("River Road",), 3: ("A12",), 4: ("A12",),
        })


if __name__ == "__main__":
    unittest.main()

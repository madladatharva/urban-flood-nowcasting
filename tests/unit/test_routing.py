import unittest
from datetime import datetime, timedelta

from rasterio.transform import from_origin
from rasterio.warp import transform

from pravah.mobility.routing import (
    DEFAULT_PROFILE, TRAVEL_PROFILES, Edge, RoadGraph, Route, RoutingOverlays, build_road_graph, route_comparison,
    route_metrics, screen_route, shortest_path, temporal_advisory, unverified_cautions,
)


class RoutingTests(unittest.TestCase):
    def test_verified_report_can_only_raise_depth_and_closure_blocks_every_mode(self):
        graph = RoadGraph(
            {1: (0, 0), 2: (1, 0), 3: (1, 1)},
            {1: [Edge(2, 60, (0,)), Edge(3, 40, (1,))], 3: [Edge(2, 40, (1,))]},
        )
        shortest = shortest_path(graph, 1, 2)
        profile = TRAVEL_PROFILES["emergency"]
        depths = [3, 5]
        lower = RoutingOverlays({0: 1})
        self.assertEqual(route_metrics(shortest, depths, profile, verified_overlays=lower)["max_depth_cm"], 3)
        raised = RoutingOverlays({0: 40})
        stats = route_metrics(shortest, depths, profile, verified_overlays=raised)
        self.assertEqual((stats["max_depth_cm"], stats["risk_level"]), (40, "unsafe"))
        self.assertEqual(screen_route(graph, shortest, depths, 40, verified_overlays=raised).alternative.metres, 80)
        closed = RoutingOverlays(blocked_cells={0})
        self.assertTrue(route_metrics(shortest, depths, profile, verified_overlays=closed)["intersects_verified_closure"])
        for mode in TRAVEL_PROFILES.values():
            screened = screen_route(graph, shortest, depths, mode.threshold_cm, verified_overlays=closed)
            self.assertTrue(screened.shortest_flagged)
            self.assertEqual(screened.alternative.metres, 80)

    def test_pending_metadata_only_annotates_crossed_cells_and_future_closure_changes_advisory(self):
        route = Route((1, 2), (Edge(2, 60, (1,)),), 60)
        self.assertEqual(unverified_cautions(route, {0: [{"id": 8}], 1: [{"id": 4}]}), [{"id": 4}])
        first = datetime.fromisoformat("2024-07-24T23:30:00Z")
        second = first + timedelta(minutes=30)
        observations = {second: RoutingOverlays(blocked_cells={1})}
        profile = TRAVEL_PROFILES["emergency"]
        advice = temporal_advisory(route, {first: [0, 0], second: [0, 0]}, first, profile,
                                   verified_overlays=observations)
        self.assertEqual(advice["status"], "deteriorating")
        self.assertEqual(advice["first_unsafe_time_utc"], "2024-07-25T00:00:00Z")
        self.assertEqual([frame["safe"] for frame in advice["frame_depths"]], [True, False])

    def test_each_vehicle_uses_a_different_route_on_the_same_depth_grid(self):
        graph = RoadGraph(
            {node: (node, 0) for node in range(1, 6)},
            {
                1: [Edge(2, 10, (0,)), Edge(3, 10, (1,)), Edge(4, 15, (2,)), Edge(5, 20, (3,))],
                3: [Edge(2, 10, (1,))], 4: [Edge(2, 15, (2,))], 5: [Edge(2, 20, (3,))],
            },
        )
        travel = shortest_path(graph, 1, 2)
        depths = [25, 15, 10, 9]
        for mode, expected in (("pedestrian", 40), ("two_wheeler", 30), ("car", 20), ("emergency", 10)):
            with self.subTest(mode=mode):
                result = screen_route(graph, travel, depths, TRAVEL_PROFILES[mode].threshold_cm)
                self.assertEqual(result.alternative.metres, expected)
        self.assertEqual(screen_route(graph, travel, depths, DEFAULT_PROFILE.threshold_cm).alternative.metres, 40)

    def test_water_adjusted_eta_and_risk_include_exact_boundaries(self):
        profile = TRAVEL_PROFILES["car"]
        route = Route((1, 2, 3, 4), (Edge(2, 600, (0,)), Edge(3, 600, (1,)), Edge(4, 600, (2, 3))), 1800)
        for depths, risk in (([0, 1.99, 0, 0], "safe"), ([0, 2, 11, 12], "caution"), ([0, 2, 12, 25], "unsafe")):
            with self.subTest(depths=depths):
                assessment = route_metrics(route, depths, profile)
                self.assertEqual(assessment["vehicle"], "car")
                self.assertEqual(assessment["max_depth_cm"], max(depths))
                self.assertEqual(assessment["risk_level"], risk)
                expected = (60 * 1.8 / 26) if risk == "safe" else (36 / 26) * (1 + 1 / 0.7 + 1 / 0.45)
                self.assertAlmostEqual(assessment["estimated_minutes"], round(expected, 1))

    def test_temporal_advisory_looks_ahead_and_excludes_earlier_frames(self):
        first = datetime.fromisoformat("2024-07-24T23:30:00Z")
        second, third = (first + timedelta(minutes=step) for step in (30, 60))
        route = Route((1, 2), (Edge(2, 120, (0, 1)),), 120)
        frames = {third: [1, 18], first: [3, 7], second: [10, 2]}
        profile = TRAVEL_PROFILES["pedestrian"]
        advisory = temporal_advisory(route, frames, first, profile)
        self.assertEqual(advisory["status"], "deteriorating")
        self.assertTrue(advisory["safe_now"])
        self.assertEqual(advisory["first_unsafe_time_utc"], "2024-07-25T00:00:00Z")
        self.assertEqual(advisory["peak_future_depth_cm"], 18)
        self.assertEqual([frame["safe"] for frame in advisory["frame_depths"]], [True, False, False])
        self.assertIn("05:30 IST", advisory["message"])
        self.assertEqual(temporal_advisory(route, frames, second, profile)["status"], "unsafe_now")
        self.assertEqual(temporal_advisory(route, frames, first, TRAVEL_PROFILES["car"])["status"], "clear_window")
        bridge = Route((1, 2), (Edge(2, 120, (0,), True),), 120)
        unknown = temporal_advisory(bridge, {first: [0]}, first, profile)
        self.assertFalse(unknown["safe_now"])
        self.assertIsNone(unknown["first_unsafe_time_utc"])

    def test_departures_cover_all_six_frames_and_respect_verified_closures(self):
        start = datetime.fromisoformat("2024-07-07T20:30:00Z")
        times = [start + timedelta(minutes=30 * i) for i in range(6)]
        route = Route((1, 2), (Edge(2, 120, (0,)),), 120)
        frames = dict(zip(times, ([0], [1], [2], [14.99], [15], [20]), strict=True))
        closures = {start: RoutingOverlays(blocked_cells={0})}
        lookahead = temporal_advisory(route, frames, times[-1], TRAVEL_PROFILES["two_wheeler"],
                                      verified_overlays=closures)
        strip = lookahead["departure_window"]
        self.assertEqual(len(lookahead["frame_depths"]), 1)
        self.assertEqual(strip["clearance_cm"], 15)
        self.assertEqual([frame["risk"] for frame in strip["frames"]],
                         ["avoid", "clear", "caution", "caution", "avoid", "avoid"])
        self.assertEqual(strip["frames"][0]["modelled_peak_cm"], 0)
        self.assertEqual(strip["recommended_time_utc"], "2024-07-07T21:00:00Z")
        unknown = temporal_advisory(route, frames, times[0], TRAVEL_PROFILES["two_wheeler"], unassessed=True)
        self.assertIsNone(unknown["departure_window"]["recommended_time_utc"])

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

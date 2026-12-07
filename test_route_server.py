from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from real_terrain import DEFAULT_STUDY_AREA
from replay_map import read_drainage_comparisons
from route_server import RouteReplay, handle_get, load_forecast_site, pilot_data_status, serve_response
from routing import Edge, RoadGraph


class RouteAPITests(unittest.TestCase):
    def setUp(self):
        time = datetime(2024, 7, 7, 23, 30, tzinfo=UTC)
        self.replay = RouteReplay(
            graph=RoadGraph(
                {1: (0, 0), 2: (1, 0), 3: (0, 1), 4: (2, 2)},
                {1: [Edge(2, 60, (0,)), Edge(3, 40, (1,))], 3: [Edge(2, 40, (1,))]},
                {1: ("River Road",), 2: ("River Road", "Valley Road")},
            ),
            coordinates={1: (72.88, 19.06), 2: (72.89, 19.06),
                         3: (72.88, 19.07), 4: (72.89, 19.07)},
            scenarios={"baseline": {time: [10, 0]}, "network": {time: [10, 10]}},
        )

    def request(self, **overrides):
        params = {"start": 1, "end": 2, "time": "2024-07-08T05:00:00+05:30", **overrides}
        return handle_get(self.replay, "/api/v1/routes?" + urlencode(params))

    def test_offset_time_and_route_geometry(self):
        status, body = self.request()
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(body["valid_time_utc"], "2024-07-07T23:30:00Z")
        self.assertEqual(body["scenario"], "baseline")
        self.assertTrue(body["shortest"]["intersects_flagged_cells"])
        self.assertEqual(body["window"]["state"], "historical_replay")
        self.assertEqual(body["shortest"]["distance_m"], 60)
        self.assertEqual(body["alternative"]["distance_m"], 80)
        self.assertEqual(body["alternative"]["geometry"]["coordinates"],
                         [(72.88, 19.06), (72.88, 19.07), (72.89, 19.06)])
        self.assertEqual(body["alternative"]["node_ids"], (1, 3, 2))

    def test_no_screened_route_is_a_success_with_a_null_alternative(self):
        status, body = self.request(scenario="network")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIsNone(body["alternative"])
        self.assertFalse(body["same_path"])

    def test_client_errors_distinguish_invalid_requests_from_missing_routes(self):
        for values in (
            {"time": "2024-07-08T05:00:00"}, {"time": "2024-07-07T01:00:00Z"},
            {"start": "a"}, {"start": 2}, {"scenario": "unknown"}, {"extra": 1},
        ):
            with self.subTest(values=values):
                self.assertEqual(self.request(**values)[0], HTTPStatus.BAD_REQUEST)
        for end in (4, 999):
            with self.subTest(end=end):
                self.assertEqual(self.request(end=end)[0], HTTPStatus.NOT_FOUND)

    def test_metadata_and_nodes_are_discoverable(self):
        status, body = handle_get(self.replay, "/api/v1/replay")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(body["valid_times_utc"], ["2024-07-07T23:30:00Z"])
        self.assertEqual(body["scenarios"], ["baseline", "network"])
        status, body = handle_get(self.replay, "/api/v1/nodes")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual([node["id"] for node in body["nodes"]], [1, 2, 3, 4])
        self.assertEqual(body["nodes"][2]["grid_point"], (0, 1))
        start, destination, intermediate, isolated = body["nodes"]
        self.assertEqual(destination["street_names"], ("River Road", "Valley Road"))
        self.assertTrue(start["can_start"])
        self.assertFalse(start["can_end"])
        self.assertFalse(destination["can_start"])
        self.assertTrue(destination["can_end"])
        self.assertTrue(intermediate["can_start"] and intermediate["can_end"])
        self.assertFalse(isolated["can_start"] or isolated["can_end"])

    def test_forecast_requests_use_the_selected_pilots_road_graph(self):
        pune = replace(self.replay, study_area="Sinhagad Road, Pune",
                       graph=RoadGraph({10: (0, 0)}, {}), coordinates={10: (73.82, 18.48)})
        replays = {"/pilots/kurla": self.replay, "/pilots/pune": pune}
        status, body, _ = serve_response(replays, {}, "/pilots/pune/api/v1/nodes")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual([node["id"] for node in json.loads(body)["nodes"]], [10])
        query = "?start=1&end=2&time=2024-07-07T23:30:00Z"
        status, body, _ = serve_response(replays, {}, "/pilots/kurla/api/v1/routes" + query)
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(json.loads(body)["shortest"]["node_ids"], [1, 2])
        status, body, _ = serve_response(replays, {}, "/pilots/pune/api/v1/routes" + query)
        self.assertEqual(status, HTTPStatus.NOT_FOUND)
        self.assertIn("/pilots/pune/api/v1/nodes", json.loads(body)["message"])
        self.assertEqual(serve_response(replays, {}, "/api/v1/nodes")[0], HTTPStatus.NOT_FOUND)

    def test_forecast_site_rejects_pilots_from_different_windows(self):
        time = next(iter(self.replay.scenarios["baseline"]))
        forecast = replace(self.replay, forecast_issued_at_utc="2024-07-07T22:00:00Z")
        different = replace(forecast, scenarios={"baseline": {time + timedelta(hours=1): [10, 0]}})
        with patch("route_server.load_route_replay", side_effect=[forecast, different]):
            with patch("route_server.render_route_viewer", return_value=b"example"):
                with self.assertRaisesRegex(ValueError, "same forecast times"):
                    load_forecast_site(Path("outputs/forecast"))

    def test_forecast_home_opens_mumbai_and_keeps_route_requests_scoped(self):
        forecast = replace(self.replay, forecast_issued_at_utc="2024-07-07T22:00:00Z")
        with patch("route_server.load_route_replay", return_value=forecast):
            with patch("route_server.map_data", side_effect=lambda *args, area, **kwargs: {"study_area": area.name}):
                _, pages = load_forecast_site(Path("outputs/forecast"))
        home = pages["/"]
        self.assertIs(home, pages["/pilots/kurla/"])
        self.assertIn(b'<a href="/pilots/kurla/" aria-current="page">Mumbai</a>', home)
        self.assertIn(b'<a href="/pilots/pune/">Pune</a>', home)
        self.assertIn(b'<a href="/pilots/pcmc/">PCMC</a>', home)
        self.assertIn(b'"route_api":"/pilots/kurla/api/v1/"', home)
        self.assertIn(b'"route_api":"/pilots/pcmc/api/v1/"', pages["/pilots/pcmc/"])
        self.assertIn(b'"status_url":"/api/v1/status"', home)

    def test_forecast_window_expires_at_end_and_does_not_imply_validation(self):
        end = next(iter(self.replay.scenarios["baseline"]))
        start = end - timedelta(minutes=30)
        forecast = replace(
            self.replay, forecast_issued_at_utc="2024-07-07T22:00:00Z",
            rainfall_source="Illustrative forecast input", window_start_utc=start,
        )
        for now, state in (
            (start - timedelta(seconds=1), "upcoming"),
            (start, "in_window"),
            (end - timedelta(seconds=1), "in_window"),
            (end, "archived"),
        ):
            with self.subTest(state=state):
                window = forecast.window_status(now)
                self.assertEqual(window["state"], state)
                self.assertEqual(window["street_depth_validation"], "pending")
                self.assertEqual(window["forecast_issued_at_utc"], "2024-07-07T22:00:00Z")
        report = pilot_data_status({"/pilots/kurla": forecast}, end)
        self.assertEqual(report["pilots"]["kurla"]["coverage_side_m"], 900)
        self.assertEqual(report["pilots"]["kurla"]["end_utc"], "2024-07-07T23:30:00Z")
        self.assertEqual(report["pilots"]["kurla"]["rainfall_source"], "Illustrative forecast input")
        status, body, _ = serve_response({"/pilots/kurla": forecast}, {}, "/api/v1/status")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIn("kurla", json.loads(body)["pilots"])

    def test_forecast_site_rejects_an_incomplete_drainage_comparison(self):
        with TemporaryDirectory() as scratch:
            forecast = Path(scratch)
            (forecast / "kurla_network.tif").touch()
            with self.assertRaisesRegex(ValueError, "network depth file for every pilot"):
                load_forecast_site(forecast)

    def test_blocked_comparison_accepts_only_a_change_in_outfall_capacities(self):
        baseline = {
            "inlets": [], "forcing": ["forecast"], "forecast_issued_at_utc": "issued",
            "model_initialized_at_utc": "cycle", "start": "start",
            "frames": [{"rain_mm": 3, "upstream_l": 0, "downstream_l": 0}],
            "upstream_inflow_source": None, "upstream_inflow_entries": None,
            "downstream_outlet_source": None, "downstream_outlets": None,
        }
        internal = {"source": 0, "target": 1, "capacity_lps": 9}
        outlet = {"source": 1, "target": None, "capacity_lps": 4}
        network = dict(baseline, inlets=["A", "B"], pipes=[internal, outlet], drainage_kind="network")
        blocked_outlet = dict(outlet, capacity_lps=0)
        blocked = dict(network, pipes=[internal, blocked_outlet])
        altered = dict(network, pipes=[dict(internal, capacity_lps=0), blocked_outlet])
        with patch("replay_map.read_replay", side_effect=[network, blocked, network, altered]):
            args = (baseline, Path("open.tif"), Path("blocked.tif"), (30, 30), None)
            self.assertEqual(list(read_drainage_comparisons(*args, area=DEFAULT_STUDY_AREA)), ["network", "blocked"])
            with self.assertRaisesRegex(ValueError, "only its outfalls closed"):
                read_drainage_comparisons(*args, area=DEFAULT_STUDY_AREA)


if __name__ == "__main__":
    unittest.main()

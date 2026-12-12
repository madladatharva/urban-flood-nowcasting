from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from pravah.cities.city_nowcast import CityRun
from pravah.forecast.monsoon_benchmark import PACK_ID, SOURCE, frame_times
from pravah.model.real_terrain import DEFAULT_STUDY_AREA, STUDY_AREAS
from pravah.server.replay_map import read_drainage_comparisons
from pravah.operations.reports_db import ReportsDB
from pravah.server.route_server import RouteReplay, handle_get, handle_post, load_forecast_site, pilot_data_status, serve_post, serve_response
from pravah.mobility.routing import Edge, RoadGraph, utc_stamp
from pravah.forecast.run_manager import JULY_BENCHMARK, RunManager
from pravah.mobility.shelters import Facility
from tests.integration.test_run_manager import await_result, replay_for
from tests.unit.test_city_routing import city_fixture
from tests.unit.test_micro_zoom import city_with_dem
from tests.unit.test_whatif import TIMES, small_inputs
from tests.unit.test_pump_optimizer import separated_puddles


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

    def test_optimizer_simulation_is_used_on_routes_and_advertises_metrics(self):
        inputs = separated_puddles()
        pilot = RouteReplay(inputs.roads.graph, {1: (72.88, 19.06), 2: (72.89, 19.06)},
                            {key: value.frames for key, value in inputs.scenarios.items()},
                            pilot_id="kurla", shape=inputs.elevations.shape, simulation_inputs=inputs)
        path = "/pilots/kurla/api/v1"
        status, opt = serve_post({"/pilots/kurla": pilot}, path + "/optimize-pumps",
                                 {"pump_count": 2, "capacity_l_per_s": 300, "objective": "roads"})
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(len(opt["recommended_pumps"]), 2)
        query = {"time": opt["frames"][-1]["time"], "start": 1, "end": 2, "vehicle": "pedestrian"}
        before_status, before = handle_get(pilot, path + "/routes?" + urlencode(query), api_prefix=path)
        after_status, after = handle_get(pilot, path + "/routes?" + urlencode({**query, "sim_id": opt["sim_id"]}),
                                          api_prefix=path)
        self.assertEqual((before_status, after_status), (HTTPStatus.OK, HTTPStatus.OK))
        self.assertEqual(after["sim_id"], opt["sim_id"])
        self.assertLess(after["shortest"]["max_depth_cm"], before["shortest"]["max_depth_cm"])
        self.assertEqual(serve_post({"/pilots/kurla": pilot}, path + "/optimize-pumps",
                                    {"pump_count": 9})[0], HTTPStatus.BAD_REQUEST)

    def test_tide_scenario_is_carried_into_dispatch_and_advisory(self):
        inputs = small_inputs()
        pilot = RouteReplay(inputs.roads.graph, {1: (72.88, 19.06), 2: (72.89, 19.06)},
                            {key: value.frames for key, value in inputs.scenarios.items()},
                            pilot_id="kurla", shape=inputs.elevations.shape, simulation_inputs=inputs)
        status, run = handle_post(pilot, "/api/v1/simulate", {"tide_level_m": 4.8})
        self.assertEqual(status, HTTPStatus.OK)
        query = urlencode({"time": run["frames"][-1]["time"], "sim_id": run["sim_id"]})
        status, advisory = handle_get(pilot, "/api/v1/advisory?" + query)
        self.assertEqual(status, HTTPStatus.OK)
        self.assertTrue(advisory["boundary_forcing"]["tidal_lock"])
        status, brief = handle_get(pilot, "/api/v1/dispatch?" + query + "&format=text")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIn("High-Tide Outfall Lock active: 4.8 m", brief)

    def test_micro_zoom_endpoint_places_pumps_within_the_zoom(self):
        with TemporaryDirectory() as folder:
            city = city_with_dem("baner", Path(folder))
            status, run = serve_post({}, "/cities/pune/api/v1/micro-zoom",
                                     {"locality_id": "baner", "auto_optimize_pumps": 1,
                                      "rainfall_multiplier": 3}, cities={"pune": city})
            self.assertEqual(status, HTTPStatus.OK)
            self.assertEqual(len(run["recommended_pumps"]), 1)
            self.assertGreater(run["impact"]["total_pumped_litres"], 0)
            self.assertLess(run["impact"]["water_balance_error_litres"], 1e-6)
            status, _ = serve_post({}, "/cities/pune/api/v1/micro-zoom",
                                   {"locality_id": "baner", "auto_optimize_pumps": 0}, cities={"pune": city})
            self.assertEqual(status, HTTPStatus.BAD_REQUEST)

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
        with patch("pravah.server.route_server.load_route_replay", side_effect=[forecast, different]):
            with patch("pravah.server.route_server.render_route_viewer", return_value=b"example"):
                with self.assertRaisesRegex(ValueError, "same forecast times"):
                    load_forecast_site(Path("outputs/forecast"))

    def test_forecast_site_accepts_only_the_declared_multi_date_imerg_windows(self):
        with TemporaryDirectory() as directory:
            pack = Path(directory)
            times = {pilot: frame_times(pilot) for pilot in STUDY_AREAS}
            (pack / "pack.json").write_text(json.dumps({"id": PACK_ID, "source": SOURCE, "valid_times_utc": {
                pilot: [utc_stamp(t) for t in frames] for pilot, frames in times.items()}}), encoding="utf-8")
            for pilot in STUDY_AREAS:
                for suffix in ("network", "blocked"):
                    (pack / f"{pilot}_{suffix}.tif").touch()
            fixtures = [replace(self.replay, pilot_id=pilot, rainfall_source=SOURCE,
                                scenarios={"baseline": dict.fromkeys(frames, [0])}) for pilot, frames in times.items()]
            with patch("pravah.server.route_server.load_route_replay", side_effect=fixtures),                     patch("pravah.server.route_server.render_route_viewer", return_value=b"page"):
                replays, _ = load_forecast_site(pack)
            self.assertEqual(tuple(replays["/pilots/kurla"].scenarios["baseline"]), times["kurla"])
            fixtures[0] = replace(fixtures[0], scenarios=fixtures[1].scenarios)
            with patch("pravah.server.route_server.load_route_replay", side_effect=fixtures):
                with self.assertRaisesRegex(ValueError, "does not match the IMERG benchmark"):
                    load_forecast_site(pack)

    def test_forecast_home_opens_mumbai_and_keeps_route_requests_scoped(self):
        forecast = replace(self.replay, forecast_issued_at_utc="2024-07-07T22:00:00Z")
        with patch("pravah.server.route_server.load_route_replay", return_value=forecast):
            with patch("pravah.server.route_server.map_data", side_effect=lambda *args, area, **kwargs: {"study_area": area.name}):
                _, pages = load_forecast_site(Path("outputs/forecast"))
        home = pages["/"]
        self.assertIs(home, pages["/pilots/kurla/"])
        self.assertIn(b'<a href="/pilots/kurla/" aria-current="page">Mumbai</a>', home)
        self.assertIn(b'<a href="/pilots/pune/">Pune</a>', home)
        self.assertIn(b'<a href="/pilots/pcmc/">PCMC</a>', home)
        self.assertIn(b'"route_api":"/pilots/kurla/api/v1/"', home)
        self.assertIn(b'"route_api":"/pilots/pcmc/api/v1/"', pages["/pilots/pcmc/"])
        self.assertIn(b'"status_url":"/api/v1/status"', home)

    def test_html_paths_allow_queries_and_omitted_trailing_slash(self):
        pages = {"/": b"home", "/pilots/kurla/": b"pilot"}
        replays = {"/pilots/kurla": self.replay}
        for target, expected in (
            ("/?mode=demo", b"home"), ("/pilots/kurla", b"pilot"),
            ("/pilots/kurla?mode=demo", b"pilot"), ("/pilots/kurla/?mode=demo", b"pilot"),
        ):
            with self.subTest(target=target):
                self.assertEqual(serve_response(replays, pages, target), (HTTPStatus.OK, expected, "text/html"))
        self.assertEqual(serve_response(replays, pages, "/pilots/unknown?mode=demo")[0], HTTPStatus.NOT_FOUND)

    def test_cell_api_reads_scenario_frame_and_handles_legacy_replay(self):
        query = {"row": 0, "column": 1, "time": "2024-07-07T23:30:00Z", "scenario": "network"}
        path = "/api/v1/cell?" + urlencode(query)
        self.assertEqual(handle_get(self.replay, path)[0], HTTPStatus.NOT_FOUND)
        time = next(iter(self.replay.scenarios["network"]))
        drivers = {
            "rain_mm": 1.5, "infiltrated_mm": [0.1, 0.2], "net_runoff_mm": [-2, 2],
            "drain_intake_mm": [0, 3], "drain_overflow_mm": [0, 0.4],
        }
        replay = replace(self.replay, cell_drivers={"network": {time: drivers}}, shape=(1, 2))
        status, data = handle_get(replay, path)
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(data, {
            "row": 0, "column": 1, "scenario": "network", "valid_time_utc": query["time"],
            "rain_mm": 1.5, "infiltrated_mm": 0.2, "net_runoff_mm": 2,
            "drain_intake_mm": 3, "drain_overflow_mm": 0.4,
        })
        self.assertEqual(handle_get(replay, "/api/v1/cell?" + urlencode(dict(query, row=-1)))[0],
                         HTTPStatus.BAD_REQUEST)

    def test_routes_keep_legacy_threshold_and_accept_explicit_vehicle_with_all_fields(self):
        status, default = self.request(scenario="baseline")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(default["threshold_cm"], 10)
        self.assertIsNone(default["shortest"]["vehicle"])
        status, car = self.request(scenario="baseline", vehicle="car")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(car["threshold_cm"], 25)
        self.assertEqual(car["shortest"]["vehicle"], "car")
        self.assertEqual(car["shortest"]["max_depth_cm"], 10)
        self.assertEqual(car["shortest"]["risk_level"], "safe")
        self.assertEqual(car["shortest"]["estimated_minutes"], 0.2)
        self.assertTrue(car["same_path"])
        self.assertEqual(car["temporal_advisory"]["status"], "clear_window")
        self.assertEqual(self.request(vehicle="truck")[0], HTTPStatus.BAD_REQUEST)

    def refuge_replay(self):
        time = datetime.fromisoformat("2024-07-07T23:30:00Z")
        graph = RoadGraph(
            {node: (node - 0.75, 0.25) for node in range(1, 10)},
            {1: [Edge(2, 10, (1,)), Edge(3, 80, (7,)), Edge(4, 120, (3,)), Edge(5, 140, (4,)),
                 Edge(6, 150, (5,)), Edge(7, 160, (6,)), Edge(8, 70, (7,)), Edge(9, 30, (8,), True)]},
        )

        def site(node, name, category):
            return Facility(str(node), name, category, "node", 19, 72, 0, node - 1, 20, node,
                            graph.positions[node], 0)

        facilities = [
            site(2, "Transit", "transit"), site(3, "Clinic", "medical"), site(4, "School", "shelter"),
            site(6, "Town Hall", "shelter"), site(7, "Pharmacy", "medical"),
            site(8, "Wet Hospital", "medical"), site(9, "Bridge Clinic", "medical"),
        ]
        return replace(
            self.replay, graph=graph, shape=(1, 9),
            coordinates={node: (72 + node / 100, 19) for node in graph.positions},
            scenarios={"baseline": {time: [0, 0, 0, 1, 0, 0, 0, 12, 0]}},
            facilities=facilities, high_ground={"baseline": [site(5, "High Ground", "high_ground")]},
        )

    def refuge_request(self, endpoint, **params):
        query = {"time": "2024-07-08T05:00:00+05:30", **params}
        return handle_get(self.refuge_replay(), f"/api/v1/{endpoint}?" + urlencode(query))

    def test_shelters_lists_facilities_and_scenario_specific_high_ground(self):
        status, result = self.refuge_request("shelters", scenario="baseline", vehicle="pedestrian")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(result["valid_time_utc"], "2024-07-07T23:30:00Z")
        facilities = {site["name"]: site for site in result["facilities"]}
        self.assertEqual(len(facilities), 8)
        self.assertEqual(facilities["High Ground"]["category"], "high_ground")
        self.assertTrue(facilities["School"]["is_dry"])
        self.assertFalse(facilities["Wet Hospital"]["is_dry"])
        self.assertFalse(facilities["Wet Hospital"]["accessible"])
        status, result = self.refuge_request("shelters", vehicle="car")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertTrue(next(site for site in result["facilities"] if site["name"] == "Wet Hospital")["accessible"])

    def test_evacuation_ranks_screened_dry_destinations_and_excludes_transit(self):
        status, result = self.refuge_request("evacuate", start=1, scenario="baseline", vehicle="car", category="any")
        self.assertEqual(status, HTTPStatus.OK)
        best = result["best"]
        self.assertEqual(best["destination"]["name"], "Clinic")
        self.assertEqual(best["geometry"]["type"], "LineString")
        self.assertEqual(best["max_depth_cm"], 12)
        self.assertEqual(best["distance_m"], 80)
        self.assertEqual(best["temporal_advisory"]["status"], "clear_window")
        self.assertEqual([site["distance_m"] for site in result["alternatives"]], [120, 140, 150])
        _, walking = self.refuge_request("evacuate", start=1, vehicle="pedestrian")
        self.assertEqual(walking["best"]["destination"]["name"], "School")
        _, medical = self.refuge_request("evacuate", start=1, vehicle="pedestrian", category="medical")
        self.assertEqual(medical["best"]["destination"]["name"], "Pharmacy")
        _, unreachable = self.refuge_request("evacuate", start=2, category="medical")
        self.assertIsNone(unreachable["best"])
        self.assertIn("No dry refuge", unreachable["message"])
        _, stationary = self.refuge_request("evacuate", start=5, category="high_ground")
        self.assertEqual(stationary["best"]["distance_m"], 0)
        self.assertEqual(len(stationary["best"]["geometry"]["coordinates"]), 2)

    def test_shelter_and_evacuation_queries_validate_time_scenario_mode_and_category(self):
        for endpoint, query, status in (
            ("shelters", {"time": "2024-07-07T23:30:00"}, HTTPStatus.BAD_REQUEST),
            ("shelters", {"scenario": "absent"}, HTTPStatus.BAD_REQUEST),
            ("shelters", {"vehicle": "bus"}, HTTPStatus.BAD_REQUEST),
            ("shelters", {"start": 1}, HTTPStatus.BAD_REQUEST),
            ("evacuate", {}, HTTPStatus.BAD_REQUEST),
            ("evacuate", {"start": "road"}, HTTPStatus.BAD_REQUEST),
            ("evacuate", {"start": 999}, HTTPStatus.NOT_FOUND),
            ("evacuate", {"start": 1, "category": "transit"}, HTTPStatus.BAD_REQUEST),
            ("evacuate", {"start": 1, "vehicle": ""}, HTTPStatus.BAD_REQUEST),
        ):
            with self.subTest(endpoint=endpoint, query=query):
                self.assertEqual(self.refuge_request(endpoint, **query)[0], status)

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
        with patch("pravah.server.replay_map.read_replay", side_effect=[network, blocked, network, altered]):
            args = (baseline, Path("open.tif"), Path("blocked.tif"), (30, 30), None)
            self.assertEqual(list(read_drainage_comparisons(*args, area=DEFAULT_STUDY_AREA)), ["network", "blocked"])
            with self.assertRaisesRegex(ValueError, "only its outfalls closed"):
                read_drainage_comparisons(*args, area=DEFAULT_STUDY_AREA)


class CitizenReportAPITests(unittest.TestCase):
    def setUp(self):
        self.db = ReportsDB()
        self.addCleanup(self.db.close)
        self.time = "2024-07-24T23:30:00Z"
        self.later = "2024-07-25T00:00:00Z"
        self.graph = RoadGraph(
            {1: (0.5, 0.5), 2: (3.5, 0.5), 3: (2.5, 1.5)},
            {1: [Edge(2, 60, (1,)), Edge(3, 45, (5,))], 3: [Edge(2, 45, (6,))]},
            {1: ("Start Street",), 2: ("End Street",), 3: ("Detour Road",)},
        )
        self.replay = RouteReplay(
            graph=self.graph, shape=(2, 5),
            coordinates={1: (72.88, 19.06), 2: (72.889, 19.06), 3: (72.885, 19.064)},
            scenarios={"baseline": {datetime.fromisoformat(self.time): [0, 1, 0, 0, 0] * 2,
                                    datetime.fromisoformat(self.later): [0, 2, 0, 0, 0] * 2}},
            facilities=[Facility("node/44", "Clinic", "medical", "node", 19.06, 72.889, 0, 3, 17,
                                 2, (3.5, 0.5), 0)],
            reports_db=self.db,
        )

    def post(self, suffix="", body=None, **kwargs):
        return handle_post(self.replay, "/api/v1/reports" + suffix, {} if body is None else body, **kwargs)

    def fetch(self, endpoint, **parameters):
        return handle_get(self.replay, "/api/v1/" + endpoint + "?" + urlencode(parameters))

    def route(self, **params):
        return self.fetch("routes", start=1, end=2, vehicle="emergency", **dict(time=self.time, **params))[1]

    def evacuate(self, **params):
        return self.fetch("evacuate", start=1, time=self.time, vehicle="emergency", category="medical", **params)[1]

    def test_posts_by_grid_or_coordinates_and_validates_fields_and_pilot(self):
        status, first = self.post(body={"row": 0, "col": 1, "severity": "knee", "note": "  Wet road.  "})
        self.assertEqual(status, HTTPStatus.CREATED)
        self.assertEqual((first["row"], first["col"], first["street_name"], first["note"]),
                         (0, 1, "Start Street", "Wet road."))
        status, second = self.post(body={
            "lat": first["lat"], "lon": first["lon"], "severity": "road_blocked", "frame_time_utc": self.later,
        })
        self.assertEqual(status, HTTPStatus.CREATED)
        self.assertEqual((second["row"], second["col"]), (first["row"], first["col"]))
        for body in (
            {"lat": 18.48, "lon": 73.82}, {"lat": 90, "lon": -180}, {"row": 2, "col": 1}, {"row": 0, "col": 5},
            {"row": True, "col": 1}, {"row": 0, "col": 1, "status": "verified"}, {"lat": 19, "col": 0},
        ):
            with self.subTest(body=body):
                self.assertEqual(self.post(body={"severity": "ankle", **body})[0], HTTPStatus.BAD_REQUEST)
        _, filtered = self.fetch("reports", status="pending", time=self.time)
        self.assertEqual([report["id"] for report in filtered["reports"]], [first["id"]])
        _, all_reports = self.fetch("reports", status="all")
        self.assertEqual([report["id"] for report in all_reports["reports"]], [second["id"], first["id"]])
        self.assertEqual(self.fetch("reports", status="bad")[0], HTTPStatus.BAD_REQUEST)

    def test_confirm_and_moderate_with_admin_token_and_pilot_isolation(self):
        _, report = self.post(body={"row": 0, "col": 1, "severity": "knee"})
        report_id = report["id"]
        confirm = f"/{report_id}/confirm"
        moderate = f"/{report_id}/moderate"
        self.assertEqual(self.post(confirm)[1]["confirmations"], 2)
        self.assertEqual(self.post(moderate, {"status": "verified"}, admin_token="separate")[0], HTTPStatus.FORBIDDEN)
        self.assertEqual(self.post(moderate, {"status": "verified"}, admin_token="separate",
                                   supplied_token="wrong")[0], HTTPStatus.FORBIDDEN)
        status, verified = self.post(moderate, {"status": "verified", "officer": "Reviewer"},
                                     admin_token="separate", supplied_token="separate")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(verified["status"], "verified")
        self.assertEqual(verified["moderated_by"], "Reviewer")
        self.assertEqual(self.post(moderate, {"status": "pending"})[0], HTTPStatus.BAD_REQUEST)
        self.assertEqual(handle_post(replace(self.replay, pilot_id="pune"),
                                     "/api/v1/reports" + moderate, {"status": "dismissed"})[0], HTTPStatus.NOT_FOUND)
        self.assertEqual(self.post("/999/confirm")[0], HTTPStatus.NOT_FOUND)
        self.assertEqual(self.post(moderate, {"status": "resolved"})[0], HTTPStatus.OK)
        self.assertEqual(self.post(confirm)[0], HTTPStatus.CONFLICT)

    def test_pending_then_verified_detours_routes_and_refuge_for_depth_and_closure(self):
        for depth_severity in ("knee", "road_blocked"):
            with self.subTest(severity=depth_severity):
                baseline = self.route()
                self.assertEqual(baseline["alternative"]["distance_m"], 60)
                _, report = self.post(body={"row": 0, "col": 1, "severity": depth_severity})
                pending = self.route()
                self.assertEqual(pending["alternative"], baseline["alternative"])
                self.assertEqual(pending["unverified_cautions"][0]["id"], report["id"])
                self.assertEqual(self.evacuate()["best"]["distance_m"], 60)
                self.assertEqual(self.evacuate()["unverified_cautions"][0]["id"], report["id"])
                self.assertEqual(self.post(f'/{report["id"]}/moderate', {"status": "verified"})[0], HTTPStatus.OK)
                verified = self.route()
                self.assertEqual(verified["shortest"]["distance_m"], 60)
                self.assertTrue(verified["shortest"]["intersects_flagged_cells"])
                self.assertEqual(verified["shortest"]["risk_level"], "unsafe")
                self.assertEqual(verified["shortest"]["max_depth_cm"], 40 if depth_severity == "knee" else 1)
                self.assertEqual(verified["alternative"]["distance_m"], 90)
                self.assertEqual(verified["verified_reports_applied"], {"count": 1, "ids": [report["id"]]})
                self.assertNotIn("unverified_cautions", verified)
                refuge = self.evacuate()
                self.assertEqual(refuge["best"]["distance_m"], 90)
                self.assertEqual(refuge["verified_reports_applied"]["ids"], [report["id"]])
                bypass = self.route(include_reports="false")
                baseline["window"].pop("checked_at_utc")
                bypass["window"].pop("checked_at_utc")
                self.assertEqual(bypass, baseline)
                self.assertEqual(self.evacuate(include_reports="false")["best"]["distance_m"], 60)
                self.assertEqual(self.post(f'/{report["id"]}/moderate', {"status": "dismissed"})[0], HTTPStatus.OK)
                self.assertEqual(self.route()["alternative"]["distance_m"], 60)

    def test_summary_shelter_depth_and_forecast_frame_scoping(self):
        _, future = self.post(body={"row": 0, "col": 1, "severity": "knee", "frame_time_utc": self.later})
        self.post(f'/{future["id"]}/moderate', {"status": "verified"})
        route = self.route()
        self.assertEqual(route["alternative"]["distance_m"], 60)
        self.assertEqual(route["temporal_advisory"]["first_unsafe_time_utc"], self.later)
        _, summary = self.fetch("reports/summary", time=self.later, scenario="baseline")
        self.assertEqual(summary["counts"]["verified"], 1)
        self.assertEqual(summary["model_validation"]["mean_abs_error_cm"], 38)
        self.assertEqual(summary["model_validation"]["hit_rate"], 0)
        self.assertEqual(summary["model_validation"]["comparisons"][0]["agreement"], "model_underpredicted")
        _, target = self.post(body={"row": 0, "col": 3, "severity": "knee"})
        self.post(f'/{target["id"]}/moderate', {"status": "verified"})
        _, facilities = self.fetch("shelters", time=self.time, vehicle="car")
        clinic = facilities["facilities"][0]
        self.assertEqual((clinic["depth_cm"], clinic["is_dry"], clinic["accessible"]), (40, False, False))
        self.assertIsNone(self.evacuate()["best"])


class MunicipalAPITests(unittest.TestCase):
    def setUp(self):
        inputs = small_inputs()
        self.replay = RouteReplay(
            inputs.roads.graph, {1: (72.88, 19.06), 2: (72.881, 19.06)},
            {scenario: loaded.frames for scenario, loaded in inputs.scenarios.items()},
            shape=(1, 3), simulation_inputs=inputs,
            facilities=[Facility("node/11", "Modelled Clinic", "medical", "node", 19.06, 72.881,
                                 0, 1, 10, 2, (1.5, 0.5), 0)],
        )
        self.frame = {"time": TIMES[-1].isoformat(), "scenario": "baseline"}

    def get(self, endpoint, **query):
        return handle_get(self.replay, "/api/v1/" + endpoint + "?" + urlencode({**self.frame, **query}))

    def test_pipe_template_upload_changes_depth_and_preserves_mass(self):
        base = "/pilots/kurla/api/v1"
        replays = {"/pilots/kurla": self.replay}
        for format, content_type in (("json", "application/json"), ("geojson", "application/geo+json")):
            with self.subTest(format=format):
                status, body, mimetype = serve_response(replays, {}, base + "/network-template?format=" + format)
                self.assertEqual((status, mimetype), (HTTPStatus.OK, content_type))
                self.assertEqual(body.filename, f"kurla_pipe_template.{format}")
                document = json.loads(body)
                if format == "geojson":
                    document["features"][0]["properties"]["inlet_l_per_s"] = 0
                else:
                    document["junctions"][0]["inlet_lps"] = 0
                status, output = serve_post(replays, base + "/simulate", {"custom_network": document})
                self.assertEqual(status, HTTPStatus.OK)
                summary = output["custom_network_summary"]
                self.assertEqual((summary["junction_count"], summary["pipe_count"], summary["source_format"]), (2, 2, format))
                self.assertEqual(summary["total_inlet_capacity_l_per_s"], 0)
                self.assertGreater(output["impact"]["peak_depth_delta_cm"], 0)
                self.assertLess(output["water_balance"]["max_abs_frame_error_litres"], 1e-6)
                status, cached, _ = serve_response(replays, {}, base + "/simulate?sim_id=" + output["sim_id"])
                self.assertEqual(status, HTTPStatus.OK)
                self.assertEqual(json.loads(cached)["custom_network_overlay"]["inlets"][0]["inlet_lps"], 0)
                _, route = self.get("routes", start=1, end=2, vehicle="pedestrian", sim_id=output["sim_id"])
                self.assertEqual(route["sim_id"], output["sim_id"])
                _, triage = self.get("triage", sim_id=output["sim_id"])
                self.assertEqual(triage["sim_id"], output["sim_id"])

    def test_bad_pipe_uploads_and_bad_formats_return_400(self):
        status, body = handle_get(self.replay, "/api/v1/network-template?format=geojson")
        self.assertEqual(status, HTTPStatus.OK)
        document = json.loads(json.dumps(body.document))
        document["features"][0]["geometry"]["coordinates"] = [0, 0]
        status, body = handle_post(self.replay, "/api/v1/simulate", {"custom_network": document})
        self.assertEqual(status, HTTPStatus.BAD_REQUEST)
        self.assertIn("outside the study area", body["message"])
        for document in ("broken json", {"type": "FeatureCollection", "features": [None]}, {"padding": "x" * (256 * 1024)}):
            self.assertEqual(handle_post(self.replay, "/api/v1/simulate", {"custom_network": document})[0],
                             HTTPStatus.BAD_REQUEST)
        for query in ("format=shp", "format=geojson&format=json"):
            self.assertEqual(handle_get(self.replay, "/api/v1/network-template?" + query)[0], HTTPStatus.BAD_REQUEST)

    def test_virtual_pump_reopens_route_and_updates_refuge_shelter_and_cell(self):
        _, before = self.get("routes", start=1, end=2, vehicle="pedestrian")
        self.assertIsNone(before["alternative"])
        self.assertIsNone(self.get("evacuate", start=1, vehicle="pedestrian", category="medical")[1]["best"])
        self.assertFalse(self.get("shelters", vehicle="pedestrian")[1]["facilities"][0]["is_dry"])
        status, body = handle_post(self.replay, "/api/v1/simulate", {
            "base_scenario": "baseline", "pumps": [{"row": 0, "col": 1, "capacity_l_per_s": 300}],
        })
        self.assertEqual(status, HTTPStatus.OK)
        sim_id = body["sim_id"]
        self.assertEqual(len(body["frames"]), 6)
        self.assertEqual(handle_get(self.replay, "/api/v1/simulate?sim_id=" + sim_id)[1], body)
        _, after = self.get("routes", start=1, end=2, vehicle="pedestrian", sim_id=sim_id, include_reports="false")
        self.assertEqual(after["alternative"]["distance_m"], 30)
        self.assertEqual(after["sim_id"], sim_id)
        _, evacuation = self.get("evacuate", start=1, vehicle="pedestrian", category="medical", sim_id=sim_id,
                                 include_reports="true")
        self.assertEqual(evacuation["best"]["destination"]["name"], "Modelled Clinic")
        _, shelters = self.get("shelters", vehicle="pedestrian", sim_id=sim_id)
        self.assertTrue(shelters["facilities"][0]["is_dry"])
        _, cell = self.get("cell", row=0, column=1, sim_id=sim_id)
        self.assertEqual(cell["depth_cm"], 0)
        self.assertGreater(cell["pump_removed_mm"], 0)
        self.assertIsNone(self.get("routes", start=1, end=2, vehicle="pedestrian")[1]["alternative"])

    def test_unknown_simulation_returns_404_and_invalid_body_returns_400(self):
        for endpoint, params in (("routes", {"start": 1, "end": 2}), ("evacuate", {"start": 1}),
                                 ("shelters", {}), ("cell", {"row": 0, "column": 1}),
                                 ("triage", {}), ("dispatch", {})):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self.get(endpoint, sim_id="expired", **params)[0], HTTPStatus.NOT_FOUND)
        self.assertEqual(handle_get(self.replay, "/api/v1/simulate?sim_id=expired")[0], HTTPStatus.NOT_FOUND)
        self.assertEqual(handle_post(self.replay, "/api/v1/simulate", {"rainfall_mm": [0]})[0],
                         HTTPStatus.BAD_REQUEST)

    def test_advisory_languages_reports_and_simulation_cell_context(self):
        for lang in ("en", "mr", "hi", "all"):
            with self.subTest(lang=lang):
                status, payload = self.get("advisory", lang=lang, row=0, col=1)
                self.assertEqual(status, HTTPStatus.OK)
                self.assertEqual(payload["selected_cell"]["street_name"], "Test Road")
                self.assertEqual(payload["valid_time_ist"], "25 Jul 2024, 06:30 IST")
                if lang in ("mr", "hi"):
                    self.assertRegex(payload["share_text"], r"[\u0900-\u097f]")
                if lang == "all":
                    self.assertEqual(set(payload["advisories"]), {"en", "mr", "hi"})
        self.assertEqual(self.get("advisory", lang="fr")[0], HTTPStatus.BAD_REQUEST)
        self.assertEqual(self.get("advisory", row=0)[0], HTTPStatus.BAD_REQUEST)
        self.assertEqual(self.get("advisory", row=-1, col=1)[0], HTTPStatus.BAD_REQUEST)
        self.assertEqual(self.get("advisory", sim_id="expired")[0], HTTPStatus.NOT_FOUND)
        _, result = handle_post(self.replay, "/api/v1/simulate", {
            "base_scenario": "baseline", "pumps": [{"row": 0, "col": 1, "capacity_l_per_s": 300}],
        })
        _, update = self.get("advisory", row=0, col=1, sim_id=result["sim_id"], include_reports="false")
        self.assertEqual(update["selected_cell"]["depth_cm"], 0)
        self.assertIn("What-if simulation", update["share_text"])
        store = ReportsDB()
        self.addCleanup(store.close)
        self.replay.reports_db = store
        report = store.create_report("kurla", 19.06, 72.88, 0, 1, "road_blocked", street_name="Test Road")
        store.moderate_report(report["id"], "verified")
        _, update = self.get("advisory", row=0, col=1, sim_id=result["sim_id"])
        self.assertEqual(update["verified_road_closures"], ["Test Road"])
        self.assertTrue(update["selected_cell"]["road_blocked"])
        _, bypass = self.get("advisory", row=0, col=1, sim_id=result["sim_id"], include_reports="false")
        self.assertEqual(bypass["verified_road_closures"], [])
        self.assertFalse(bypass["selected_cell"]["road_blocked"])

    def test_dispatch_serves_json_and_plain_text_and_triage_supports_simulation(self):
        status, data = self.get("dispatch")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(data["pilot_summary"]["pilot_id"], "kurla")
        query = urlencode({**self.frame, "format": "text"})
        status, response, content_type = serve_response({"": self.replay}, {}, "/api/v1/dispatch?" + query)
        self.assertEqual((status, content_type), (HTTPStatus.OK, "text/plain"))
        self.assertIn("Municipal planning brief", response.decode("utf-8"))
        self.assertEqual(self.get("dispatch", format="pdf")[0], HTTPStatus.BAD_REQUEST)
        _, new = handle_post(self.replay, "/api/v1/simulate", {"rainfall_mm": [0] * 6, "base_scenario": "baseline"})
        _, triage = self.get("triage", sim_id=new["sim_id"])
        self.assertEqual(triage["alert_level"], "GREEN")
        self.assertEqual(triage["sim_id"], new["sim_id"])


class GroupedRunAPITests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.initial = self.root / JULY_BENCHMARK
        self.other = self.root / "additional-forecast"
        for folder in (self.initial, self.other):
            folder.mkdir()
            (folder / "kurla.tif").touch()
        self.store = ReportsDB()
        self.addCleanup(self.store.close)

    def make_manager(self, **options):
        def loader(folder):
            replay = replay_for() if folder == self.initial else replay_for(26, "NOAA GFS from NOMADS", 0)
            page = b'<meta name="flood-run-token" content="__ACTIVE_RUN_TOKEN__">' + folder.name.encode()
            return {"/pilots/kurla": replay}, {"/": page, "/pilots/kurla/": page}

        manager = RunManager(self.initial, loader, self.store, runs_root=self.root,
                             live_root=self.root / "live", **options)
        self.addCleanup(manager.close)
        return manager

    def get(self, manager, target):
        status, body, kind = serve_response({}, {}, target, manager=manager)
        return status, json.loads(body) if kind == "application/json" else body

    def test_city_cache_selects_overview_without_changing_legacy_grouped_root(self):
        manager = self.make_manager()
        status, root = self.get(manager, "/")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIn(self.initial.name.encode(), root)
        self.assertNotIn(b"Multi-City Command Overview", root)
        status, body, kind = serve_response({}, {}, "/", manager=manager, cities={"pune": city_fixture()})
        self.assertEqual((status, kind), (HTTPStatus.OK, "text/html"))
        self.assertIn(b"Multi-City Command Overview", body)
        self.assertIn(manager.snapshot().summary["token"].encode(), body)

    def test_regional_incidents_count_only_verified_reports_in_the_active_pilot_frame(self):
        manager = self.make_manager()
        archive = city_fixture()
        report = self.store.create_report("kurla", 19.0, 72.8, 0, 0, "ankle", frame_time_utc="2024-07-25T01:00:00Z")
        old_report = self.store.create_report("kurla", 19.0, 72.8, 1, 0, "ankle", frame_time_utc="2024-07-25T00:30:00Z")
        self.store.create_report("kurla", 19.0, 72.8, 2, 0, "ankle")
        self.store.moderate_report(report["id"], "verified")
        self.store.moderate_report(old_report["id"], "verified")

        terrain = replace(archive.terrain, area=replace(archive.terrain.area, pilot="kurla"))
        city = CityRun(terrain, archive.metadata, archive.baseline.run, archive.baseline.rainfall,
                       archive.routing, archive.localities.values())
        _, body, _ = serve_response({}, {}, "/api/v1/cities", manager=manager, cities={"pune": city})
        self.assertEqual(json.loads(body)["cities"]["pune"]["verified_incidents"], 1)

    def test_switch_updates_status_replay_validation_and_html_with_shared_reports(self):
        manager = self.make_manager()
        report = self.store.create_report("kurla", 19.0, 72.8, 0, 0, "ankle")
        status, run_list = self.get(manager, "/api/v1/runs")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(run_list["active_run_id"], "archive")
        self.assertEqual(self.get(manager, "/api/v1/status")[1]["pilots"]["kurla"]["end_utc"], "2024-07-25T01:00:00Z")
        self.assertEqual(serve_post({}, "/api/v1/runs/activate", {}, manager=manager)[0], HTTPStatus.BAD_REQUEST)
        self.assertEqual(serve_post({}, "/api/v1/runs/activate", {"run_id":"unknown"}, manager=manager)[0],
                         HTTPStatus.NOT_FOUND)
        status, result = serve_post({}, "/api/v1/runs/activate", {"run_id":self.other.name}, manager=manager)
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(result["active_run_id"], self.other.name)
        self.assertIn(result["active_run_token"].encode(), self.get(manager, "/pilots/kurla/")[1])
        self.assertIn(self.other.name.encode(), self.get(manager, "/pilots/kurla/")[1])
        self.assertEqual(self.get(manager, "/api/v1/status")[1]["pilots"]["kurla"]["end_utc"], "2024-07-26T01:00:00Z")
        self.assertEqual(self.get(manager, "/pilots/kurla/api/v1/replay")[1]["valid_times_utc"], ["2024-07-26T01:00:00Z"])
        self.assertEqual(self.get(manager, "/api/v1/validation")[1]["run"]["id"], self.other.name)
        self.assertEqual(self.get(manager, "/pilots/kurla/api/v1/reports")[1]["reports"][0]["id"], report["id"])

    def test_network_failure_keeps_the_archive_available(self):
        def offline(root, force, stop):
            raise OSError("Offline")

        manager = self.make_manager(live_fetcher=offline)
        self.assertEqual(serve_post({}, "/api/v1/runs/fetch-live", {"force":"true"}, manager=manager)[0],
                         HTTPStatus.BAD_REQUEST)
        status, payload = serve_post({}, "/api/v1/runs/fetch-live", {}, manager=manager)
        self.assertEqual(status, HTTPStatus.ACCEPTED)
        self.assertEqual(payload["live_fetch"]["state"], "fetching")
        state = await_result(manager)
        self.assertEqual(state["live_fetch"]["state"], "error")
        self.assertIn("connection", state["live_fetch"]["message"])
        self.assertEqual(state["active_run_id"], "archive")
        self.assertEqual(self.get(manager, "/pilots/kurla/api/v1/replay")[1]["valid_times_utc"], ["2024-07-25T01:00:00Z"])
        self.assertIn(self.initial.name.encode(), self.get(manager, "/")[1])


class CityAPITests(unittest.TestCase):
    def setUp(self):
        self.city = city_fixture()
        self.cities = {"pune": self.city}
        self.prefix = "/cities/pune/api/v1/"

    def get(self, path, params=None):
        status, body, _ = serve_response({}, {}, path + ("?" + urlencode(params) if params else ""), cities=self.cities)
        return status, json.loads(body)

    def test_summary_overview_and_three_route_endpoint_formats(self):
        self.assertEqual(self.get("/api/v1/cities")[1]["cities"]["pune"]["active_land_cells"], 100)
        status, overview = self.get(self.prefix + "overview", {"time":"2024-07-25T01:00:00Z"})
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(len(overview["depth_cm_row_major"]), 100)
        self.assertEqual(overview["chokepoint_watchlist"][0]["id"], "hadapsar")
        self.assertEqual(len(overview["chokepoint_watchlist"][0]["timeline"]), 6)
        origin, end = (self.city.localities[key] for key in ("kothrud", "hadapsar"))
        choices = (
            {"start_locality":"kothrud", "end_locality":"hadapsar"},
            {"start_lat":origin.lat, "start_lon":origin.lon, "end_lat":end.lat, "end_lon":end.lon},
            {"start":1, "end":3},
        )
        for pair in choices:
            status, route = self.get(self.prefix + "routes", {**pair, "vehicle":"pedestrian"})
            self.assertEqual(status, HTTPStatus.OK)
            self.assertEqual(route["shortest"]["node_ids"], [1, 2, 3])
            self.assertIsNotNone(route["alternative"])
        self.assertEqual(self.get(self.prefix + "routes", {"start":1, "end":3, "vehicle":"boat"})[0],
                         HTTPStatus.BAD_REQUEST)
        self.assertEqual(self.get(self.prefix + "overview", {"time":"nonsense"})[0], HTTPStatus.BAD_REQUEST)
        self.assertEqual(self.get("/cities/other/api/v1/overview")[0], HTTPStatus.NOT_FOUND)

    def test_simulation_cache_evacuate_and_backwards_compatible_paths(self):
        status, result = serve_post({}, self.prefix + "simulate", {"rainfall_multiplier":2.0}, cities=self.cities)
        self.assertEqual(status, HTTPStatus.OK)
        self.assertLess(result["impact"]["max_absolute_water_balance_error_l"], 1e-6)
        self.assertEqual(self.get(self.prefix + "overview", {"sim_id":result["sim_id"]})[1]["sim_id"], result["sim_id"])
        self.assertEqual(self.get(self.prefix + "overview", {"sim_id":"expired"})[0], HTTPStatus.NOT_FOUND)
        origin = self.city.localities["kothrud"]
        status, refuge = self.get(self.prefix + "evacuate", {"lat":origin.lat, "lon":origin.lon})
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(refuge["best"]["destination"]["name"], "City Hospital")
        self.assertEqual(serve_post({}, self.prefix + "simulate", {"rainfall_multiplier":4}, cities=self.cities)[0],
                         HTTPStatus.BAD_REQUEST)
        self.assertEqual(serve_post({}, self.prefix + "simulate", {"rainfall_mm":[13] * 6}, cities=self.cities)[0],
                         HTTPStatus.OK)
        run = replay_for()
        status, body, _ = serve_response({"":run}, {}, "/api/v1/replay", cities=self.cities)
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(json.loads(body)["valid_times_utc"], ["2024-07-25T01:00:00Z"])

    def test_micro_zoom_http_dispatch_and_input_errors(self):
        with TemporaryDirectory() as temporary:
            cities = {"pune": city_with_dem("baner", Path(temporary))}
            status, output = serve_post({}, self.prefix + "micro-zoom", {"locality_id": "baner"}, cities=cities)
            self.assertEqual(status, HTTPStatus.OK)
            self.assertEqual((output["rows"], len(output["frames"])), (30, 6))
            status, _ = serve_post({}, self.prefix + "micro-zoom", {"lat": 25, "lon": 73}, cities=cities)
            self.assertEqual(status, HTTPStatus.BAD_REQUEST)

    def test_city_exports_triage_and_advisory_route_through_same_selected_run(self):
        status, simulation = serve_post({}, self.prefix + "simulate", {"rainfall_multiplier": 2}, cities=self.cities)
        self.assertEqual(status, HTTPStatus.OK)
        sim_id = simulation["sim_id"]
        for endpoint in ("chokepoints", "triage", "advisory", "sitrep"):
            status, payload = self.get(self.prefix + endpoint, {"sim_id": sim_id})
            self.assertEqual(status, HTTPStatus.OK)
            self.assertEqual(payload["sim_id"], sim_id)
        status, body, content_type = serve_response({}, {}, self.prefix + "sitrep?format=text", cities=self.cities)
        self.assertEqual((status, content_type), (HTTPStatus.OK, "text/plain"))
        self.assertIn(b"City Flood Situation Report", body)
        status, body, content_type = serve_response({}, {}, self.prefix + "export.geojson", cities=self.cities)
        self.assertEqual((status, content_type), (HTTPStatus.OK, "application/geo+json"))
        self.assertEqual(body.filename, "pune_flood_20240725T010000Z.geojson")
        self.assertEqual(self.get(self.prefix + "advisory", {"lang": "xx"})[0], HTTPStatus.BAD_REQUEST)
        self.assertEqual(self.get(self.prefix + "advisory", {"locality_id": "unknown"})[0], HTTPStatus.NOT_FOUND)

    def test_grouped_and_single_pilot_exports_share_geojson_headers(self):
        run = replay_for()
        for pilot, path in (("", "/api/v1/export.geojson"), ("/pilots/kurla", "/pilots/kurla/api/v1/export.geojson")):
            with self.subTest(path=path):
                status, body, content_type = serve_response({pilot: run}, {},
                    path + "?" + urlencode({"time": "2024-07-25T01:00:00Z"}))
                self.assertEqual((status, content_type), (HTTPStatus.OK, "application/geo+json"))
                self.assertEqual(body.filename, "kurla_flood_20240725T010000Z.geojson")
                self.assertEqual(json.loads(body)["type"], "FeatureCollection")


if __name__ == "__main__":
    unittest.main()

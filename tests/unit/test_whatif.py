from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from rasterio.transform import from_origin

from pravah.model.cell_drivers import driver_path, read_drivers, write_drivers
from pravah.model.grid import SOLVER_VERSION, simulate_grid
from pravah.mobility.routing import Edge, RoadGraph
from pravah.model.storm_network import DrainageNetwork, Junction, Pipe
from pravah.model.whatif import LoadedScenario, RoadIndex, SimulationCache, SimulationInputs, run_whatif_simulation

START = datetime(2024, 7, 24, 22, tzinfo=UTC)
TIMES = [START + timedelta(minutes=30 * (index + 1)) for index in range(6)]


def small_inputs():
    elevations = np.zeros((1, 3))
    graph = RoadGraph({1: (0.5, 0.5), 2: (1.5, 0.5)}, {1: [Edge(2, 30, (1,))]},
                      {1: ("Test Road",), 2: ("Test Road",)})
    road_layer = {"names": ["Test Road"], "pieces": [{"road": 0, "cell": 1, "length_m": 30, "unassessed": False}]}
    roads = RoadIndex((1, 3), 30, graph, road_layer)
    rainfall = (24.0,) * 6
    network = DrainageNetwork(
        (Junction("Inlet", 0, 1, 250, 500), Junction("Collector", 0, 2, 0, 1000)),
        (Pipe(0, 1, 200), Pipe(1, None, 450)),
    )
    scenarios = {}
    for label, drain in (("baseline", None), ("network", network), ("blocked", network.with_blocked_outfalls())):
        steps = simulate_grid(elevations, rainfall, cell_area_m2=900, step_minutes=30, network=drain)
        scenario_frames = {time: list(step.depth_cm[0]) for time, step in zip(TIMES, steps)}
        scenarios[label] = LoadedScenario(scenario_frames, rainfall, drain)
    return SimulationInputs("kurla", elevations, scenarios, roads, "EPSG:32643", from_origin(277000, 2109000, 30, 30))


class WhatIfTests(unittest.TestCase):
    def setUp(self):
        self.inputs = small_inputs()

    def test_pump_accounting_local_improvement_and_frame_alignment(self):
        baseline = run_whatif_simulation(self.inputs, {"base_scenario": "baseline"})
        result = run_whatif_simulation(self.inputs, {
            "base_scenario": "baseline", "pumps": [{"row": 0, "col": 1, "capacity_l_per_s": 300, "label": "P1"}],
        })
        self.assertEqual(list(result.depths), TIMES)
        self.assertEqual(result.response["frames"][-1]["depth_cm"][1], 0)
        self.assertGreater(baseline.response["frames"][-1]["depth_cm"][1], 10)
        self.assertAlmostEqual(result.response["water_balance"]["balance_error_litres"], 0.0, places=7)
        self.assertTrue(all(frame["pump_discharge_litres"] > 0 for frame in result.response["frames"]))
        self.assertTrue(all(frame["drivers"]["pump_removed_mm"][1] > 0 for frame in result.response["frames"]))
        self.assertEqual(result.response["impact"]["flagged_road_metres_after"], 0)
        self.assertEqual(result.response["impact"]["top_improved_cells"][0]["street_name"], "Test Road")

    def test_cloudburst_clogging_and_surcharge_use_real_network(self):
        network = run_whatif_simulation(self.inputs, {})
        self.assertEqual(network.scenario, "network")
        cloudburst = run_whatif_simulation(self.inputs, {"rainfall_multiplier": 2})
        self.assertGreater(cloudburst.response["impact"]["peak_depth_after_cm"], network.response["impact"]["peak_depth_after_cm"])
        sealed = run_whatif_simulation(self.inputs, {"global_clog_pct": 100})
        self.assertGreater(sealed.response["impact"]["peak_depth_after_cm"], network.response["impact"]["peak_depth_after_cm"])
        self.assertEqual(max(item["total_overflow_litres"] for item in sealed.junctions), 0)
        # Override the inlet so flow can reach a collector whose outlet is still clogged.
        partial = run_whatif_simulation(self.inputs, {"global_clog_pct": 100, "junction_clogs": {"Inlet": 0}})
        collector = partial.junctions[0]
        self.assertEqual(collector["junction_id"], "Collector")
        self.assertGreater(collector["total_overflow_litres"], 1000)
        self.assertEqual(collector["peak_storage_pct"], 100)
        self.assertEqual(collector["status"], "surcharging")
        self.assertIsNotNone(collector["first_overflow_time_utc"])
        blocked = run_whatif_simulation(self.inputs, {"base_scenario": "blocked"})
        self.assertEqual(blocked.junctions, partial.junctions)

    def test_custom_rainfall_and_validation(self):
        zero = run_whatif_simulation(self.inputs, {"rainfall_mm": [0] * 6})
        self.assertIsNone(zero.response["parameters"]["rainfall_multiplier"])
        self.assertEqual(zero.response["impact"]["peak_depth_after_cm"], 0)
        for body in (
            {"base_scenario": "absent"}, {"rainfall_multiplier": True}, {"rainfall_multiplier": 0.2},
            {"rainfall_mm": [0] * 5}, {"rainfall_mm": [251] * 6}, {"rainfall_mm": [0] * 6, "rainfall_multiplier": 1},
            {"junction_clogs": {"unknown": 0}}, {"global_clog_pct": float("nan")},
            {"pumps": [{"row": 1, "col": 1, "capacity_l_per_s": 100}]},
            {"pumps": [{"row": 0, "col": 1, "capacity_l_per_s": 0}]},
            {"pumps": [{"row": 0, "col": 1, "capacity_l_per_s": 1600}]}, {"surprise": 1},
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                run_whatif_simulation(self.inputs, body)

    def test_cache_evicts_least_recent_and_keeps_pilots_separate(self):
        cache = SimulationCache(2)
        record = run_whatif_simulation(self.inputs, {})
        first, second, third = (replace(record, sim_id=label) for label in ("first", "second", "third"))
        cache.put(first)
        cache.put(second)
        self.assertIsNone(cache.get("second", "pune"))
        self.assertIs(cache.get("first", "kurla"), first)
        cache.put(third)
        self.assertIsNone(cache.get("second", "kurla"))
        self.assertIs(cache.get("third", "kurla"), third)

    def test_pump_cell_driver_sidecar_keeps_older_archives_readable(self):
        steps = simulate_grid(((0,),), (15,), cell_area_m2=900, step_minutes=30, pumps=[(0, 0, 100)])
        time = TIMES[0].isoformat()
        with TemporaryDirectory() as folder:
            path = Path(folder, "depth.tif")
            write_drivers(path, (1, 1), steps, [time])
            frame, = read_drivers(path, (1, 1), [time], SOLVER_VERSION)
            self.assertEqual(frame["pump_removed_mm"], [15])
            sidecar = driver_path(path)
            legacy = json.loads(sidecar.read_text())
            legacy["schema_version"] = 1
            legacy["frames"][0].pop("pump_removed_mm")
            sidecar.write_text(json.dumps(legacy))
            frame, = read_drivers(path, (1, 1), [time], SOLVER_VERSION)
            self.assertNotIn("pump_removed_mm", frame)


if __name__ == "__main__":
    unittest.main()

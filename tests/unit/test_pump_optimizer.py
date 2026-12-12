"""Check deterministic real-solver pump searches and strict improvement."""

from datetime import timedelta
import unittest

import numpy as np
from rasterio.transform import from_origin

from pravah.model.grid import simulate_grid
from pravah.model.pump_optimizer import ALGORITHM, optimize_pumps
from pravah.mobility.routing import Edge, RoadGraph
from tests.unit.test_whatif import START
from pravah.model.whatif import LoadedScenario, RoadIndex, SimulationCache, SimulationInputs


def separated_puddles():
    terrain = np.array([[0., 0., 3., 0., 0.]])
    graph = RoadGraph({1: (0.5, 0.5), 2: (1.5, 0.5)}, {1: [Edge(2, 30, (0, 1))]})
    roads = RoadIndex(terrain.shape, 30, graph, {
        "names": ["West Road", "East Road"],
        "pieces": [{"road": road, "cell": cell, "length_m": 40, "unassessed": False}
                   for cell, road in [(0, 0), (1, 0), (3, 1), (4, 1)]],
    })
    rain = (45.,) * 6
    steps = simulate_grid(terrain, rain, cell_area_m2=900, step_minutes=30)
    frames = {START + timedelta(minutes=30 * i): list(step.depth_cm[0]) for i, step in enumerate(steps, 1)}
    return SimulationInputs("kurla", terrain, {"baseline": LoadedScenario(frames, rain)}, roads, "EPSG:32643",
                            from_origin(277000, 2109000, 30, 30))


class PumpOptimizerTests(unittest.TestCase):
    def test_two_spaced_pumps_reopen_roads_and_reduce_peak_deterministically(self):
        inputs = separated_puddles()
        for objective in ("roads", "peak_depth", "balanced"):
            with self.subTest(objective=objective):
                body = {"pump_count": 2, "capacity_l_per_s": 300, "objective": objective}
                first, second = (optimize_pumps(inputs, body) for _ in range(2))
                out = first.response
                self.assertEqual(out["algorithm"], ALGORITHM)
                self.assertEqual(out["recommended_pumps"], second.response["recommended_pumps"])
                a, b = out["recommended_pumps"]
                self.assertGreaterEqual(abs(a["col"] - b["col"]), 2)
                self.assertGreater(out["impact"]["flagged_road_metres_before"], out["impact"]["flagged_road_metres_after"])
                self.assertGreater(out["impact"]["peak_depth_before_cm"], out["impact"]["peak_depth_after_cm"])
                self.assertLess(out["impact"]["water_balance_error_litres"], 1e-6)
                self.assertLessEqual(out["evaluations_run"], 1 + 10 + 9)
                cache = SimulationCache()
                cache.put(first)
                self.assertIs(cache.get(out["sim_id"], "kurla"), first)

    def test_dry_domain_returns_an_activatable_no_pump_run(self):
        result = optimize_pumps(separated_puddles(), {"rainfall_mm": [0] * 6}).response
        self.assertEqual(result["recommended_pumps"], [])
        self.assertEqual(result["evaluations_run"], 1)
        self.assertEqual(result["impact"]["peak_depth_after_cm"], 0)
        self.assertEqual(len(result["frames"]), 6)

    def test_input_limits(self):
        for body in ({"pump_count": True}, {"pump_count": 5}, {"capacity_l_per_s": 49},
                     {"objective": "unknown"}, {"pumps": []}):
            with self.subTest(body=body), self.assertRaises(ValueError):
                optimize_pumps(separated_puddles(), body)

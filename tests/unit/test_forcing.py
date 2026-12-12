"""Exercise the planning thresholds and verify where every added litre goes."""

from dataclasses import replace
from math import fsum
import unittest

import numpy as np

from pravah.model.forcing import CUSEC_M3S, city_inflow_cells, parse_forcing
from pravah.model.grid_numpy import simulate_surface
from tests.unit.test_whatif import small_inputs
from pravah.model.whatif import run_whatif_simulation


class BoundaryForcingTests(unittest.TestCase):
    def test_tide_thresholds_and_outfall_only_scaling(self):
        network = small_inputs().scenarios["network"].network
        self.assertEqual(parse_forcing("kurla", {}).outfall_efficiency, 1)
        self.assertEqual(parse_forcing("kurla", {"tide_level_m": 3.8}).outfall_efficiency, 1)
        self.assertAlmostEqual(parse_forcing("kurla", {"tide_level_m": 4.15}).outfall_efficiency, .6)
        self.assertEqual(parse_forcing("kurla", {"tide_level_m": 4.5}).outfall_efficiency, 0)
        throttled = parse_forcing("kurla", {"tide_level_m": 4.8}).throttle(network)
        self.assertEqual(throttled.junctions, network.junctions)
        self.assertEqual(throttled.pipes[0], network.pipes[0])
        self.assertEqual(throttled.pipes[-1].capacity_lps, 0)

    def test_kurla_tide_increases_depth_and_balances(self):
        inputs = small_inputs()
        normal = run_whatif_simulation(inputs, {}).response
        locked = run_whatif_simulation(inputs, {"tide_level_m": 4.8}).response
        self.assertGreater(locked["impact"]["peak_depth_after_cm"], normal["impact"]["peak_depth_after_cm"])
        self.assertTrue(all(frame["drained_l"] == 0 for frame in locked["frames"]))
        self.assertLess(locked["water_balance"]["max_abs_frame_error_litres"], 1e-6)

    def test_mumbai_coastal_lock_only_changes_low_land_sea_faces(self):
        elevation = np.array([[0., 1., 6.], [0., 5., 3.]])
        sea = elevation == 0
        locked = parse_forcing("mumbai", {"tide_level_m": 4.8}).locked_coast(elevation, ~sea, sea)
        np.testing.assert_array_equal(locked, [[False, True, False], [False, False, False]])
        normal = simulate_surface(elevation, [50.], cell_size_m=30, sea_mask=sea)
        trial = simulate_surface(elevation, [50.], cell_size_m=30, sea_mask=sea, locked_coast=locked)
        self.assertGreater(trial.depth_cm[0, 0, 1], normal.depth_cm[0, 0, 1])
        self.assertLess(trial.balances[0].surface_discharge_litres, normal.balances[0].surface_discharge_litres)
        self.assertLess(abs(trial.balances[0].balance_error_litres), 1e-6)

    def test_pilot_dam_releases_match_cell_and_basin_books(self):
        for area, release, threshold in [("pune", 45000, 15000), ("pcmc", 15000, 10000)]:
            with self.subTest(area=area):
                inputs = replace(small_inputs(), pilot_id=area)
                options = {"base_scenario": "baseline", "rainfall_mm": [0] * 6}
                normal = run_whatif_simulation(inputs, {**options, "dam_discharge_cusecs": threshold}).response
                trial = run_whatif_simulation(inputs, {**options, "dam_discharge_cusecs": release}).response
                self.assertEqual(normal["boundary_forcing"]["overbank_spill_m3s"], 0)
                self.assertGreater(trial["impact"]["peak_depth_after_cm"], normal["impact"]["peak_depth_after_cm"])
                expected = (release - threshold) * CUSEC_M3S * .001 * 1800 * 1000
                for frame in trial["frames"]:
                    self.assertAlmostEqual(fsum(frame["drivers"]["upstream_inflow_litres"]), expected)
                    self.assertAlmostEqual(frame["upstream_l"], expected)
                self.assertLess(trial["water_balance"]["max_abs_frame_error_litres"], 1e-6)

    def test_city_corridor_allows_interior_inflow_and_preserves_mass(self):
        from pravah.cities.city_areas import CITY_AREAS, CITY_CRS, city_grid
        for area, release in [("pune", 45000), ("pcmc", 15000)]:
            with self.subTest(area=area):
                shape, affine = city_grid(CITY_AREAS[area])
                elevation = np.ones(shape)
                land = np.ones(shape, dtype=bool)
                cells = city_inflow_cells(area, elevation, land, affine, CITY_CRS)
                self.assertTrue(any(0 < row < shape[0] - 1 and 0 < col < shape[1] - 1 for row, col in cells))
                rain = [0.]
                forced = parse_forcing(area, {"dam_discharge_cusecs": release}, city=True)
                trial = simulate_surface(elevation, rain, cell_size_m=200,
                                         floodplain_inflows=forced.inflows(cells, len(rain)))
                self.assertGreater(max(trial.depth_cm[0, row, col] for row, col in cells), 0)
                self.assertAlmostEqual(trial.balances[0].inflow_litres, fsum(v for _, v in trial.upstream_cell_litres[0]))
                self.assertLess(abs(trial.balances[0].balance_error_litres), 1e-6)

    def test_invalid_area_and_nonfinite_inputs(self):
        for area, body in [
            ("pune", {"tide_level_m": 4.8}), ("mumbai", {"dam_discharge_cusecs": 15000}),
            ("kurla", {"tide_level_m": 5.6}), ("pcmc", {"dam_discharge_cusecs": 50001}),
            ("pune", {"dam_discharge_cusecs": float("inf")}), ("pune", {"dam_discharge_cusecs": True}),
        ]:
            with self.subTest(area=area, body=body), self.assertRaises(ValueError):
                parse_forcing(area, body)

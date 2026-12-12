"""Check numerical parity, rectangular forcings and coastal accounting."""

import unittest

import numpy as np

from pravah.model.grid import BoundaryInflow, BoundaryOutlet, simulate_grid
from pravah.model.grid_numpy import simulate_surface


class NumPySurfaceTests(unittest.TestCase):
    def test_matches_30m_pilot_surface_at_all_six_frames(self):
        random = np.random.default_rng(54)
        terrain = random.uniform(1, 4, (30, 30))
        rain = [0.1, 3, 16, 8, 2, 0]
        infiltration = random.uniform(2, 15, terrain.shape)
        coverage = random.uniform(0.2, 0.8, terrain.shape)
        roughness = random.uniform(0.017, 0.11, terrain.shape)
        options = dict(
            step_minutes=30, substep_seconds=60, impervious_fraction=coverage, manning_n=roughness,
            infiltration_rate_mm_per_hr=infiltration,
            boundary_inflows=[BoundaryInflow(0, 4, (0.01, 0.0, 0.1, 0.05, 0.01, 0.0))],
            boundary_outlets=[BoundaryOutlet(0, 4, 0, 0.008)],
            pumps=[(15, 7, 35.0)],
        )
        expected = simulate_grid(terrain, rain, cell_area_m2=900, **options)
        result = simulate_surface(terrain, rain, cell_size_m=30, **options)
        np.testing.assert_allclose(result.depth_cm, [step.depth_cm for step in expected], rtol=1e-11, atol=1e-10)
        for measured, reference in zip(result.balances, expected):
            self.assertAlmostEqual(measured.surface_storage_litres, reference.stored_l, places=6)
            self.assertAlmostEqual(measured.surface_discharge_litres, reference.downstream_l, places=7)
            self.assertAlmostEqual(measured.pump_discharge_litres, reference.pump_discharge_litres, places=7)
            self.assertLess(abs(measured.balance_error_litres), 1e-6)

    def test_sea_is_a_sink_and_has_no_forcing_or_storage(self):
        heights = np.tile([2., 1., 0., np.nan], (3, 1))
        valid = np.isfinite(heights)
        sea = valid & (heights == 0)
        forcing = np.tile([20., 10., 600., 60.], (2, 3, 1))
        result = simulate_surface(heights, forcing, active_mask=valid, sea_mask=sea, cell_size_m=200)
        for frame, budget in zip(result.depth_cm, result.balances):
            self.assertEqual(budget.rain_litres, 3 * 30 * 200 ** 2)
            self.assertGreater(budget.surface_discharge_litres, 0)
            self.assertTrue((frame[:, 2:] == 0).all())
            self.assertLess(abs(budget.balance_error_litres), 1e-6)
        with self.assertRaisesRegex(ValueError, "valid land"):
            simulate_surface(heights, forcing, active_mask=valid, sea_mask=sea, cell_size_m=200,
                             pumps=[(0, 2, 50)])

    def test_large_rectangular_budget_uses_precise_residual(self):
        terrain = np.random.default_rng(5).random((100, 110)) * 7
        result = simulate_surface(terrain, [5, 12, 25, 10, 5, 2], cell_size_m=250)
        self.assertEqual(result.depth_cm.shape, (6, 100, 110))
        self.assertLess(max(abs(item.balance_error_litres) for item in result.balances), 1e-6)


if __name__ == "__main__":
    unittest.main()

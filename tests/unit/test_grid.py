import unittest
from math import sqrt

from pravah.model.grid import BoundaryInflow, BoundaryOutlet, simulate_grid
from pravah.model.storm_network import DrainageNetwork, Junction, Pipe


class GridSimulationTests(unittest.TestCase):
    def test_virtual_pump_removes_water_without_losing_mass_or_overspending_capacity(self):
        dry, dry_next = simulate_grid(((0,),), (8, 3), cell_area_m2=900, step_minutes=2.5)
        pumped, pumped_next = simulate_grid(
            ((0,),), (8, 3), cell_area_m2=900, step_minutes=2.5, pumps=[(0, 0, 5)],
        )
        self.assertEqual(pumped.pump_discharge_litres, 750)
        self.assertEqual(pumped_next.pump_discharge_litres, 750)
        self.assertLess(pumped.depth_cm[0][0], dry.depth_cm[0][0])
        self.assertLess(pumped_next.depth_cm[0][0], dry_next.depth_cm[0][0])
        self.assertAlmostEqual(pumped.drivers.pump_removed_mm[0], 750 / 900)
        self.assertAlmostEqual(pumped.balance_error_l, 0)
        self.assertAlmostEqual(pumped_next.balance_error_l, 0)
        topped, = simulate_grid(((0,),), (8,), cell_area_m2=900, step_minutes=2.5, pumps=[(0, 0, 100)])
        self.assertAlmostEqual(topped.pump_discharge_litres, 7200)
        self.assertEqual(topped.stored_l, 0)

    def test_four_neighbours_share_a_limited_supply(self):
        # The centre starts with 10 litres. Its neighbours each receive 2.5.
        step, = simulate_grid(
            ((0, 0, 0), (0, 1, 0), (0, 0, 0)),
            (10,),
            cell_area_m2=1,
            step_minutes=15,
            substep_seconds=900,
        )
        self.assertEqual(
            step.depth_cm, ((1, 1.25, 1), (1.25, 0, 1.25), (1, 1.25, 1))
        )
        self.assertAlmostEqual(step.stored_l, 90)

    def test_water_crosses_only_shared_edges_per_substep(self):
        step, = simulate_grid(
            ((1, 0, 0), (0, 0, 0)),
            (10,),
            cell_area_m2=1,
            step_minutes=15,
            substep_seconds=900,
        )
        self.assertEqual(step.depth_cm, ((0, 1.5, 1), (1.5, 1, 1)))

    def test_upstream_inflow_is_added_at_the_edge_before_routing_and_draining(self):
        wet, dry = simulate_grid(
            ((0, 0),), (1, 0),
            cell_area_m2=1, step_minutes=1,
            boundary_inflows=(BoundaryInflow(0, 0, (0.002, 0)),),
            drain_capacity_lph=((0, 360),),
        )
        self.assertEqual((wet.upstream_l, dry.upstream_l), (120, 0))
        self.assertEqual(wet.depth_cm, ((10.6, 1),))
        previous_l = 0
        for step in (wet, dry):
            self.assertAlmostEqual(
                previous_l + step.rain_l + step.upstream_l,
                step.stored_l + step.drained_l,
            )
            previous_l = step.stored_l

    def test_upstream_flow_requires_edge_cells_and_one_valid_rate_per_step(self):
        first = BoundaryInflow(0, 0, (0.002,))
        for inflows, expected in (
            ((BoundaryInflow(1, 1, (0.002,)),), "on the grid edge"),
            ((first, first), "listed more than once"),
            ((BoundaryInflow(0, 0, (0.002, 0)),), "one rate per step"),
            ((BoundaryInflow(0, 0, (-0.002,)),), "finite and nonnegative"),
            ((BoundaryInflow(0, 0, (float("nan"),)),), "finite and nonnegative"),
        ):
            with self.subTest(inflows=inflows):
                with self.assertRaisesRegex(ValueError, expected):
                    simulate_grid(
                        ((0, 0, 0),) * 3, (0,),
                        cell_area_m2=1, step_minutes=1, boundary_inflows=inflows,
                    )

    def test_basin_storm_balances_at_every_step(self):
        steps = simulate_grid(
            ((0.08, 0.04, 0.08), (0.04, 0, 0.04), (0.08, 0.04, 0.08)),
            (12, 8, 0, 0),
            cell_area_m2=25,
            step_minutes=15,
            drain_capacity_lph=((0, 0, 0), (0, 600, 0), (0, 0, 0)),
        )
        self.assertGreater(steps[0].depth_cm[1][1], max(steps[0].depth_cm[0]))
        previous_l = 0.0
        for step in steps:
            self.assertLessEqual(step.drained_l, 150)
            self.assertAlmostEqual(previous_l + step.rain_l, step.stored_l + step.drained_l)
            previous_l = step.stored_l

    def test_downstream_outlet_releases_only_water_above_its_crest_up_to_capacity(self):
        steps = simulate_grid(
            ((0,),), (10, 20, 70, 0),
            cell_area_m2=1, step_minutes=1,
            boundary_outlets=(BoundaryOutlet(0, 0, 2, 0.00025),),
        )
        self.assertEqual([step.downstream_l for step in steps], [0, 10, 15, 15])
        self.assertEqual([step.stored_l for step in steps], [10, 20, 75, 60])
        self.assertEqual([step.drained_l for step in steps], [0, 0, 0, 0])

    def test_downstream_outlets_reject_invalid_edge_locations_and_settings(self):
        valid = BoundaryOutlet(0, 0, 2, 0.02)
        for outlets, expected in (
            ((BoundaryOutlet(1, 1, 2, 0.02),), "on the grid edge"),
            ((BoundaryOutlet(-1, 0, 2, 0.02),), "on the grid edge"),
            ((valid, valid), "listed more than once"),
            ((BoundaryOutlet(0, 0, -1, 0.02),), "finite and nonnegative"),
            ((BoundaryOutlet(0, 0, 2, float("inf")),), "finite and nonnegative"),
        ):
            with self.subTest(outlets=outlets):
                with self.assertRaisesRegex(ValueError, expected):
                    simulate_grid(
                        ((0, 0, 0),) * 3, (0,), cell_area_m2=1, step_minutes=1,
                        boundary_outlets=outlets,
                    )

    def test_drain_stops_when_the_cell_is_empty(self):
        wet, dry = simulate_grid(
            ((0,),),
            (2, 0),
            cell_area_m2=10,
            step_minutes=15,
            drain_capacity_lph=((600,),),
        )
        self.assertAlmostEqual(wet.drained_l, 20)
        self.assertEqual(dry.drained_l, 0)
        self.assertEqual(wet.stored_l, 0)

    def test_ragged_terrain_and_mismatched_drains_are_rejected(self):
        for elevations, drains in (
            (((0, 0), (0,)), None),
            (((0, 0),), ((0,),)),
        ):
            with self.subTest(elevations=elevations, drains=drains):
                with self.assertRaises(ValueError):
                    simulate_grid(
                        elevations, (0,), cell_area_m2=1, step_minutes=15,
                        drain_capacity_lph=drains,
                    )

    def test_manning_discharge_uses_upwind_depth_and_mean_roughness(self):
        result, = simulate_grid(
            ((0.09, 0),), (0,), cell_area_m2=900, step_minutes=1 / 60,
            boundary_inflows=(BoundaryInflow(0, 0, (0.9,)),), manning_n=((0.02, 0.06),),
        )
        expected_l = (30 / 0.04) * (0.001 ** (5 / 3)) * sqrt(0.091 / 30) * 1000
        self.assertAlmostEqual(result.depth_cm[0][1] * 9000, expected_l)
        self.assertAlmostEqual(result.stored_l, 900)

    def test_infiltration_and_inflow_use_the_final_remainder(self):
        first, second = simulate_grid(
            ((0,),), (10, 0), cell_area_m2=900, step_minutes=2.5, substep_seconds=60,
            impervious_fraction=((0.25,),), infiltration_rate_mm_per_hr=((16,),),
            boundary_inflows=(BoundaryInflow(0, 0, (0.01, 0)),),
        )
        self.assertAlmostEqual(first.upstream_l, 1500)
        for step in (first, second):
            self.assertAlmostEqual(step.infiltrated_litres, 450)
            self.assertAlmostEqual(step.balance_error_l, 0)
        self.assertAlmostEqual(second.stored_l, 9000 + 1500 - 900)
        exhausted, = simulate_grid(
            ((0,),), (1,), cell_area_m2=900, step_minutes=30, impervious_fraction=((0,),),
            infiltration_rate_mm_per_hr=((16,),),
        )
        self.assertAlmostEqual(exhausted.infiltrated_litres, 900)
        self.assertEqual(exhausted.stored_l, 0)

    def test_substeps_propagate_multiple_cells_consistently_in_half_an_hour(self):
        def run(seconds):
            return simulate_grid(
                ((1.5, 1.2, 0.9, 0.6, 0.3, 0),), (0,), cell_area_m2=900, step_minutes=30,
                substep_seconds=seconds, boundary_inflows=(BoundaryInflow(0, 0, (0.05,)),),
            )[0]

        fine, default, one_pass = (run(seconds) for seconds in (30, 60, 1800))
        self.assertEqual(one_pass.depth_cm[0][-1], 0)
        self.assertGreater(default.depth_cm[0][-1], 5)
        self.assertAlmostEqual(default.depth_cm[0][-1], fine.depth_cm[0][-1], delta=0.2)
        for result in (fine, default, one_pass):
            self.assertAlmostEqual(result.stored_l, 90_000)

    def test_cell_driver_balance_includes_infiltration_boundaries_and_surcharge(self):
        network = DrainageNetwork(
            (Junction("Inlet", 0, 0, 4, 50), Junction("Surcharge", 0, 1, 0, 30)),
            (Pipe(0, 1, 3), Pipe(1, None, 0.05)),
        )
        steps = simulate_grid(
            ((0.1, 0),), (3, 0, 0), cell_area_m2=900, step_minutes=2.5, network=network,
            boundary_inflows=(BoundaryInflow(0, 0, (0.01, 0.005, 0)),),
            boundary_outlets=(BoundaryOutlet(0, 1, 0, 0.001),),
            impervious_fraction=((0.5, 0.8),), infiltration_rate_mm_per_hr=((12, 8),),
        )
        self.assertGreater(sum(step.overflow_l for step in steps), 0)
        self.assertGreater(sum(step.downstream_l for step in steps), 0)
        self.assertGreater(sum(step.drained_l for step in steps), 0)
        prior = (0, 0)
        for step in steps:
            drivers = step.drivers
            for cell, depth_cm in enumerate(step.depth_cm[0]):
                explained = (
                    drivers.rain_mm - drivers.infiltrated_mm[cell] + drivers.net_runoff_mm[cell]
                    - drivers.drain_intake_mm[cell] + drivers.drain_overflow_mm[cell]
                )
                self.assertAlmostEqual(explained, (depth_cm - prior[cell]) * 10)
            self.assertAlmostEqual(step.balance_error_l, 0)
            prior = step.depth_cm[0]

    def test_rejects_invalid_land_cover_and_step_sizes(self):
        for kwargs in (
            {"impervious_fraction": ((1.1,),)}, {"impervious_fraction": ((1, 1),)},
            {"infiltration_rate_mm_per_hr": ((-1,),)}, {"manning_n": ((0,),)}, {"substep_seconds": 0},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                simulate_grid(((0,),), (1,), cell_area_m2=900, step_minutes=30, **kwargs)


if __name__ == "__main__":
    unittest.main()

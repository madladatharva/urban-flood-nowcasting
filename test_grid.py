import unittest

from grid import BoundaryInflow, BoundaryOutlet, simulate_grid


class GridSimulationTests(unittest.TestCase):
    def test_four_neighbours_share_a_limited_supply(self):
        # The centre starts with 10 litres. Its neighbours each receive 2.5.
        step, = simulate_grid(
            ((0, 0, 0), (0, 1, 0), (0, 0, 0)),
            (10,),
            cell_area_m2=1,
            step_minutes=15,
        )
        self.assertEqual(
            step.depth_cm, ((1, 1.25, 1), (1.25, 0, 1.25), (1, 1.25, 1))
        )
        self.assertAlmostEqual(step.stored_l, 90)

    def test_water_crosses_only_shared_edges_per_step(self):
        step, = simulate_grid(
            ((1, 0, 0), (0, 0, 0)),
            (10,),
            cell_area_m2=1,
            step_minutes=15,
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
        self.assertAlmostEqual(steps[0].depth_cm[1][1], 2.6)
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
        self.assertEqual((wet.drained_l, dry.drained_l), (20, 0))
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


if __name__ == "__main__":
    unittest.main()

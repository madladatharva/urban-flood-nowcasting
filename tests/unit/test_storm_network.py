import unittest

from pravah.model.grid import BoundaryInflow, BoundaryOutlet, simulate_grid
from pravah.model.storm_network import DrainageNetwork, Junction, Pipe


class StormNetworkTests(unittest.TestCase):
    def setUp(self):
        self.network = DrainageNetwork(
            (Junction("Inlet", 0, 0, 1, 10), Junction("Bottleneck", 0, 1, 0, 20)),
            (Pipe(0, 1, 0.5), Pipe(1, None, 0.25)),
        )

    def test_pipe_arrival_waits_one_step_and_full_junctions_overflow(self):
        first = self.network.step([100, 0], [0, 0], columns=2, step_minutes=1)
        self.assertEqual(first.surface_l, [60, 10])
        self.assertEqual(first.junctions_l, [10, 20])
        self.assertEqual(first.outfall_l, 0)
        self.assertEqual(first.overflow_l, 30)

        second = self.network.step(first.surface_l, first.junctions_l, columns=2, step_minutes=1)
        self.assertEqual(second.outfall_l, 15)
        self.assertEqual(second.overflow_l, 45)
        self.assertEqual(sum(second.surface_l) + sum(second.junctions_l) + second.outfall_l, 100)

    def test_zero_capacity_pipe_keeps_water_upstream(self):
        closed = DrainageNetwork(self.network.junctions, (Pipe(0, 1, 0), Pipe(1, None, 1)))
        result = closed.step([100, 0], [0, 0], columns=2, step_minutes=1)
        self.assertEqual(result.surface_l, [90, 0])
        self.assertEqual(result.junctions_l, [10, 0])
        self.assertEqual(result.outfall_l, 0)

    def test_blocking_outfalls_keeps_the_network_and_returns_excess_water(self):
        blocked = self.network.with_blocked_outfalls()
        self.assertEqual(blocked.junctions, self.network.junctions)
        self.assertEqual(blocked.pipes, (Pipe(0, 1, 0.5), Pipe(1, None, 0)))
        first = blocked.step([100, 0], [0, 0], columns=2, step_minutes=1)
        closed = blocked.step(first.surface_l, first.junctions_l, columns=2, step_minutes=1)
        opened = self.network.step(first.surface_l, first.junctions_l, columns=2, step_minutes=1)
        self.assertEqual(closed.outfall_l, 0)
        self.assertEqual(closed.overflow_l - opened.overflow_l, opened.outfall_l)
        self.assertEqual(sum(closed.surface_l) + sum(closed.junctions_l), 100)
        with self.assertRaisesRegex(ValueError, "at least one open outfall"):
            blocked.with_blocked_outfalls()

    def test_grid_accounts_for_surface_storage_junction_storage_and_outfall(self):
        steps = simulate_grid(
            ((0, 0),), (100, 100, 0, 0),
            cell_area_m2=1, step_minutes=1, network=self.network,
        )
        previous_l = 0.0
        for step in steps:
            storage_l = step.stored_l + step.network_stored_l
            self.assertAlmostEqual(previous_l + step.rain_l, storage_l + step.drained_l)
            self.assertLessEqual(step.drained_l, 15)
            previous_l = storage_l
        self.assertGreater(sum(step.overflow_l for step in steps), 0)
        self.assertGreater(sum(step.drained_l for step in steps), 0)

    def test_rejects_two_pipes_leaving_one_junction(self):
        ambiguous = DrainageNetwork(self.network.junctions, (Pipe(0, 1, 1), Pipe(0, None, 1)))
        with self.assertRaisesRegex(ValueError, "one outgoing pipe"):
            simulate_grid(((0, 0),), (1,), cell_area_m2=1, step_minutes=1, network=ambiguous)

    def test_upstream_water_is_counted_across_surface_pipes_and_outfall(self):
        first, second = simulate_grid(
            ((0, 0),), (0, 0),
            cell_area_m2=1, step_minutes=1, network=self.network,
            boundary_inflows=(BoundaryInflow(0, 0, (0.002, 0)),),
        )
        self.assertEqual(first.upstream_l, 120)
        self.assertGreater(first.network_stored_l, 0)
        self.assertGreater(first.overflow_l, 0)
        self.assertGreater(second.drained_l, 0)
        self.assertAlmostEqual(
            first.upstream_l,
            second.stored_l + second.network_stored_l + first.drained_l + second.drained_l,
        )

    def test_downstream_discharge_is_counted_separately_from_drainage(self):
        first, second = simulate_grid(
            ((0, 0),), (0, 0), cell_area_m2=1, step_minutes=1, network=self.network,
            boundary_inflows=(BoundaryInflow(0, 0, (0.002, 0)),),
            boundary_outlets=(BoundaryOutlet(0, 0, 0.5, 0.0002),),
        )
        self.assertEqual(first.downstream_l, 12)
        self.assertGreater(second.drained_l, 0)
        previous_l = 0.0
        for step in (first, second):
            storage_l = step.stored_l + step.network_stored_l
            self.assertAlmostEqual(
                previous_l + step.upstream_l,
                storage_l + step.downstream_l + step.drained_l,
            )
            previous_l = storage_l


if __name__ == "__main__":
    unittest.main()

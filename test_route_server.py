from datetime import UTC, datetime
from http import HTTPStatus
import unittest
from urllib.parse import urlencode

from route_server import RouteReplay, handle_get
from routing import Edge, RoadGraph


class RouteAPITests(unittest.TestCase):
    def setUp(self):
        time = datetime(2024, 7, 7, 23, 30, tzinfo=UTC)
        self.replay = RouteReplay(
            graph=RoadGraph(
                {1: (0, 0), 2: (1, 0), 3: (0, 1), 4: (2, 2)},
                {1: [Edge(2, 60, (0,)), Edge(3, 40, (1,))], 3: [Edge(2, 40, (1,))]},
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


if __name__ == "__main__":
    unittest.main()

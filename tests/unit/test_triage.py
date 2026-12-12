from datetime import UTC, datetime, timedelta
import unittest

from pravah.mobility.routing import RoadGraph, RoutingOverlays
from pravah.mobility.shelters import Facility
from pravah.operations.triage import TriageInputs, build_triage, format_dispatch
from pravah.model.whatif import RoadIndex


class TriageTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2024, 7, 24, 23, tzinfo=UTC)
        self.later = self.now + timedelta(minutes=30)
        self.graph = RoadGraph({1: (1.5, 1.5), 2: (7.5, 7.5)}, {}, {1: ("Bazaar Road",), 2: ("Park Road",)})
        self.roads = RoadIndex((10, 10), 30, self.graph, {
            "names": ["Bazaar Road", "Park Road"],
            "pieces": [
                {"road": 0, "cell": 11, "length_m": 25, "unassessed": False},
                {"road": 0, "cell": 12, "length_m": 30, "unassessed": False},
                {"road": 1, "cell": 77, "length_m": 25, "unassessed": False},
            ],
        })
        self.clinic = Facility("node/4", "Clinic", "medical", "node", 19, 72, 1, 1, 10, 1, (1.5, 1.5), 0)
        self.junctions = [
            {"junction_id": "normal", "peak_storage_pct": 55, "total_overflow_litres": 0,
             "first_overflow_time_utc": None, "status": "normal"},
            {"junction_id": "first", "peak_storage_pct": 100, "total_overflow_litres": 1200,
             "first_overflow_time_utc": "2024-07-24T22:30:00Z", "status": "surcharging"},
            {"junction_id": "near", "peak_storage_pct": 88, "total_overflow_litres": 0,
             "first_overflow_time_utc": None, "status": "near_capacity"},
        ]

    def test_hotspots_deduplicate_adjacent_cells_and_score_deterministically(self):
        now, later = [0.0] * 100, [0.0] * 100
        now[11], now[12], now[77] = 24, 23, 18
        later[11], later[77] = 36, 24
        report = {"id": 7, "status": "verified", "severity": "ankle", "row": 1, "col": 1,
                  "reported_depth_cm": 15, "street_name": "Bazaar Road", "frame_time_utc": None}
        overflow = [0.0] * 100
        overflow[11] = 34
        context = TriageInputs(
            "kurla", "Test Pilot", "network", self.now, {self.now: now, self.later: later}, self.roads, [self.clinic],
            drivers={self.now: {"rain_mm": 10, "net_runoff_mm": [20] * 100, "drain_overflow_mm": overflow}},
            reports=[report], junctions=self.junctions,
        )
        result = build_triage(context)
        self.assertEqual(result, build_triage(context))
        self.assertEqual(result["alert_level"], "RED")
        hotspots = result["hotspots"]
        self.assertEqual([(h["row"], h["col"]) for h in hotspots], [(1, 1), (7, 7)])
        top = hotspots[0]
        self.assertEqual(top["dominant_driver"], "Drain surcharge overflow")
        self.assertEqual(top["first_crosses_25cm_utc"], "2024-07-24T23:30:00Z")
        self.assertEqual(top["nearby_flagged_road_metres"], 55)
        self.assertEqual(top["verified_report_ids"], [7])
        self.assertEqual(top["nearest_facility"]["name"], "Clinic")
        self.assertEqual(top["priority_score"], round(sum(top["score_breakdown"].values()), 2))
        self.assertEqual([item["junction_id"] for item in result["drainage_bottlenecks"]], ["first", "near", "normal"])
        brief = format_dispatch(result)
        self.assertEqual(brief["roads_to_barricade"][0]["street_name"], "Bazaar Road")
        self.assertIn("vehicle_windows", brief["roads_to_barricade"][0])
        text = format_dispatch(result, as_text=True)
        self.assertIn("RED | Test Pilot | Municipal planning brief", text)
        self.assertIn("Candidate pump locations", text)
        self.assertIn("Junction and pipe parameters are illustrative.", text)

    def test_verified_medical_corridor_closure_raises_alert_even_on_dry_grid(self):
        context = TriageInputs("kurla", "Test Pilot", "baseline", self.now, {self.now: [0] * 100}, self.roads,
                               [self.clinic], verified_overlays={self.now: RoutingOverlays(blocked_cells={11})})
        result = build_triage(context)
        self.assertEqual(result["alert_level"], "RED")
        self.assertEqual(result["hotspots"], [])
        self.assertTrue(result["facilities_at_risk"][0]["verified_closure_near_medical_road_access"])
        self.assertEqual(len(result["roads_to_barricade"][0]["vehicle_windows"]), 4)

    def test_verified_depth_is_separate_from_the_model_and_changes_tier(self):
        context = TriageInputs("kurla", "Test Pilot", "baseline", self.now, {self.now: [0] * 100}, self.roads,
                               verified_overlays={self.now: RoutingOverlays({77: 23})})
        result = build_triage(context)
        self.assertEqual(result["alert_level"], "ORANGE")
        self.assertEqual(result["hotspots"][0]["effective_depth_cm"], 23)
        self.assertEqual(result["hotspots"][0]["model_depth_cm"], 0)


if __name__ == "__main__":
    unittest.main()

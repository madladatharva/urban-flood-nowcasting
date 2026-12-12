"""Verify adjacent-cell exposure, threshold timings and stage-specific city totals."""

from dataclasses import replace
import unittest

import numpy as np

from pravah.operations.city_triage import official_helplines, summarize_city, watchlist
from pravah.mobility.routing import utc_stamp
from tests.unit.test_city_routing import city_fixture


def staged_city():
    city = city_fixture()
    location, position = city.catalog[0]
    city.catalog[0] = (replace(location, category="underpass", zone="Test ward"), position)
    depths = np.zeros_like(city.baseline.run.depth_cm)
    depths[:, 5, 1] = 3
    depths[:, 5, 2] = [0, 9.99, 10, 19.99, 20, 25]
    depths[5, 2, 7] = 17
    city.baseline = replace(city.baseline, run=replace(city.baseline.run, depth_cm=depths))
    return city


class CityTriageTests(unittest.TestCase):
    def test_neighbor_drives_status_and_first_crossing_times(self):
        city = staged_city()
        at_caution = watchlist(city, city.baseline, 2)[0]
        self.assertEqual((at_caution["status"], at_caution["cell_depth_cm"], at_caution["local_max_depth_cm"]),
                         ("CAUTION", 3, 10))
        self.assertEqual(at_caution["first_caution_utc"], utc_stamp(city.times[2]))
        self.assertEqual(at_caution["first_submerged_utc"], utc_stamp(city.times[4]))
        self.assertEqual(at_caution["minutes_to_submerged"], 60)
        self.assertEqual(at_caution["peak_time_utc"], utc_stamp(city.times[5]))
        self.assertEqual([item["status"] for item in at_caution["timeline"]],
                         ["OPEN", "OPEN", "CAUTION", "CAUTION", "SUBMERGED", "SUBMERGED"])

    def test_triage_reports_current_area_thresholds_and_nearby_assets(self):
        city = staged_city()
        summary = summarize_city(city, city.baseline, 5)
        self.assertEqual((summary["flooded_land_km2_ge_10cm"], summary["flooded_land_km2_ge_20cm"]), (.08, .04))
        self.assertEqual(summary["submerged_chokepoints"][0]["id"], "kothrud")
        self.assertEqual(summary["facilities_at_risk"][0]["name"], "City Hospital")
        self.assertEqual(summary["alert_level"], "ORANGE")
        self.assertGreater(summary["flagged_arterial_km"], 0)
        self.assertEqual(summary["top_priority_localities"][0]["lead_minutes"], 0)
        simulation = city.simulate({"rainfall_multiplier": 2.0})
        simulated, index = city.select({"sim_id": simulation["sim_id"]})
        self.assertGreater(summarize_city(city, simulated, index)["peak_remaining_depth_cm"],
                           summary["peak_remaining_depth_cm"])

    def test_verified_numbers_are_labelled_by_service(self):
        for city, phone in (("mumbai", "1916"), ("pune", "020-25501269"), ("pcmc", "020-67331111")):
            contacts = official_helplines(city)
            self.assertEqual(contacts[0]["phone"], phone)
            self.assertEqual({item["phone"] for item in contacts if "municipal" not in item["kind"]},
                             {"112", "1070", "1077"})
            self.assertTrue(all(item["source"].startswith("https://") for item in contacts))


if __name__ == "__main__":
    unittest.main()

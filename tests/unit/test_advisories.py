from datetime import datetime
import unittest

from pravah.operations.advisories import AdvisoryContext, build_advisory, build_city_advisory
from pravah.operations.city_triage import official_helplines


class AdvisoryTests(unittest.TestCase):
    def test_formats_ist_and_returns_shareable_natural_language_drafts(self):
        context = AdvisoryContext(
            "kurla", "Kurla, Mumbai", datetime.fromisoformat("2024-07-25T01:00:00Z"),
            "blocked", "RED", 66.152, ["Nehru Nagar Police Station Marg", "Mother Dairy Road"],
            [], archived=True,
        )
        payload = build_advisory(context, "all")
        self.assertEqual(payload["valid_time_ist"], "25 Jul 2024, 06:30 IST")
        self.assertEqual(set(payload["advisories"]), {"en", "mr", "hi"})
        for lang, content in payload["advisories"].items():
            with self.subTest(lang=lang):
                self.assertEqual(content["language"], lang)
                self.assertEqual(len(content["travel_guidance"]), 3)
                self.assertLess(len(content["share_text"]), 420)
                self.assertIn("IST", content["share_text"])
                self.assertTrue(content["recommended_action"])
                if lang != "en":
                    self.assertRegex(content["share_text"], r"[\u0900-\u097f]")
                    self.assertIn("०६:३०", content["share_text"])
        self.assertIn("Archived simulation", payload["advisories"]["en"]["share_text"])
        self.assertIn("cannot confirm safe passage", payload["advisories"]["en"]["share_text"])

    def test_closure_and_selected_cell_use_localized_context_and_cap_long_names(self):
        long_street = "Example long mapped road name " * 24
        context = AdvisoryContext(
            "pune", "Sinhagad Road, Pune", datetime.fromisoformat("2024-07-25T01:00:00Z"),
            "network", "ORANGE", 32.1, ["Park Avenue"], [long_street],
            {"street_name":"Park Avenue","depth_cm":7.3,"peak_remaining_depth_cm":19.7,
             "nearest_dry_refuge":"Community hall"}, "demo",
        )
        payload = build_advisory(context)
        self.assertIn("Park Avenue: 7.3 cm", payload["summary"])
        self.assertIn("Confirm access", payload["summary"])
        self.assertIn("Verified closure reports", payload["share_text"])
        self.assertIn("What-if simulation", payload["share_text"])
        self.assertTrue(payload["share_text"].endswith("cannot confirm safe passage."))
        self.assertLess(len(payload["share_text"]), 420)
        with self.assertRaises(ValueError):
            build_advisory(context, "gu")

    def test_city_alerts_keep_the_verified_number_in_each_short_translation(self):
        time = datetime.fromisoformat("2024-07-25T01:00:00Z")
        location = {"id": "baner", "name": "Baner", "status": "CAUTION",
                    "local_max_depth_cm": 14, "peak_depth_cm": 24}
        for city, expected in (("mumbai", "1916"), ("pune", "020-25501269"), ("pcmc", "020-67331111")):
            summary = {"city_id": city, "alert_level": "ORANGE", "peak_remaining_depth_cm": 24,
                       "official_helplines": official_helplines(city),
                       "submerged_chokepoints": [], "caution_chokepoints": [location]}
            collection = build_city_advisory(summary, time, "all", locality=location, sim_id="what-if")
            self.assertEqual(collection["locality"]["status"], "CAUTION")
            for lang in ("en", "mr", "hi"):
                with self.subTest(city=city, lang=lang):
                    rendered = collection["advisories"][lang]
                    self.assertLess(len(rendered["share_text"]), 450)
                    self.assertIn(expected, rendered["share_text"])
                    self.assertIn("112", rendered["share_text"])
                    if lang != "en":
                        self.assertRegex(rendered["share_text"], r"[\u0900-\u097f]")
                    self.assertEqual(build_city_advisory(summary, time, lang, locality=location,
                                                         sim_id="what-if")["share_text"], rendered["share_text"])


if __name__ == "__main__":
    unittest.main()

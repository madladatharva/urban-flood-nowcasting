from datetime import datetime
from io import StringIO
import unittest

import numpy as np
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from pravah.operations.validate_replay import FIELDS, Observation, evaluate_replay, read_observations


class ReplayValidationTests(unittest.TestCase):
    def setUp(self):
        self.memory = MemoryFile()
        self.replay = self.memory.open(
            driver="GTiff", count=2, width=2, height=2, dtype="float32",
            crs="EPSG:4326", transform=from_origin(72, 20, .01, .01),
        )
        self.addCleanup(self.memory.close)
        self.addCleanup(self.replay.close)
        self.replay.write(np.array([[[3, 0], [0, 0]], [[11, 0], [0, 0]]], dtype="float32"))
        self.replay.update_tags(replay_start_utc="2024-07-07T20:30:00Z")
        for band, time in enumerate(("2024-07-07T21:00:00Z", "2024-07-07T21:30:00Z"), start=1):
            self.replay.set_band_unit(band, "cm")
            self.replay.update_tags(band, valid_time_utc=time)

    def observation(self, name, kind, time, lon=72.005, depth=None):
        return Observation(name, 19.995, lon, datetime.fromisoformat(time) if time else None,
                           kind, depth, "Synthetic test only")

    def test_matches_measured_depth_and_keeps_wet_dry_evidence_separate(self):
        result = evaluate_replay(self.replay, [
            self.observation("depth", "depth", "2024-07-08T02:55:00+05:30", depth=7),
            self.observation("wet", "wet", "2024-07-07T21:00:00Z"),
            self.observation("dry", "dry", "2024-07-07T21:00:00Z", lon=72.015),
        ])
        self.assertEqual(result["observations_matched"], 3)
        self.assertEqual(result["mean_absolute_depth_error_cm"], 4)
        self.assertEqual(result["wet_dry_counts"], {"hits": 1, "misses": 0, "false_alarms": 0, "correct_dry": 1})
        self.assertEqual(result["results"][0]["time_gap_minutes"], 5)

    def test_missing_outside_and_ambiguous_evidence_produce_no_score(self):
        result = evaluate_replay(self.replay, [
            self.observation("unknown time", "wet", None),
            self.observation("outside", "wet", "2024-07-07T21:00:00Z", lon=72.025),
            self.observation("too late", "wet", "2024-07-07T21:31:00Z"),
            self.observation("midpoint", "wet", "2024-07-07T21:15:00Z"),
            self.observation("gauge", "context", None),
        ])
        self.assertEqual(result["status"], "no_matched_observations")
        self.assertEqual(result["window_start_utc"], "2024-07-07T20:30:00+00:00")
        self.assertEqual(result["window_end_utc"], "2024-07-07T21:30:00+00:00")
        self.assertIsNone(result["wet_dry_counts"])
        self.assertIsNone(result["mean_absolute_depth_error_cm"])
        self.assertEqual(
            [item["reason"] for item in result["results"]],
            ["missing_observation_time", "outside_study_grid", "outside_replay_window",
             "between_two_equally_close_frames", "context_only"],
        )
        self.assertEqual(result["excluded_by_reason"], {
            "missing_observation_time": 1,
            "outside_study_grid": 1,
            "outside_replay_window": 1,
            "between_two_equally_close_frames": 1,
            "context_only": 1,
        })

    def test_csv_requires_measured_depth_and_timezone(self):
        header = ",".join(FIELDS) + "\n"
        for row, message in (
            ("a,19.995,72.005,2024-07-08T03:00:00,wet,,source,\n", "UTC offset"),
            ("a,19.995,72.005,2024-07-08T03:00:00+05:30,depth,,source,\n", "measured depth"),
        ):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, message):
                read_observations(StringIO(header + row))


if __name__ == "__main__":
    unittest.main()

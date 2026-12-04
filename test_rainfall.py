import unittest
from datetime import datetime, timedelta
from io import StringIO

from rainfall import read_imerg_replay

START = datetime.fromisoformat("2024-07-07T20:30:00Z")


def imerg_csv(rows):
    return StringIO(
        "time,latitude,longitude,precipitation\n"
        "UTC,degrees_north,degrees_east,MM/Hr\n" + "\n".join(rows) + "\n"
    )


class RainfallReplayTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            f"{(START + timedelta(minutes=30 * i)):%Y-%m-%dT%H:%M:%SZ},19.05,72.85,{2 * (i + 1)}"
            for i in range(6)
        ]

    def test_uses_start_labels_and_converts_rates_to_half_hour_depths(self):
        other_time = "2024-07-07T20:00:00Z,19.05,72.85,100"
        local_start = datetime.fromisoformat("2024-07-08T02:00:00+05:30")
        replay = read_imerg_replay(imerg_csv([other_time, *reversed(self.rows)]), local_start)
        self.assertEqual(replay.start_utc.isoformat(), "2024-07-07T20:30:00+00:00")
        self.assertEqual(replay.depths_mm, (1, 2, 3, 4, 5, 6))

    def test_rejects_a_missing_interval_instead_of_assuming_zero_rain(self):
        with self.assertRaisesRegex(ValueError, "Missing rainfall sample .*22:00"):
            read_imerg_replay(imerg_csv(self.rows[:3] + self.rows[4:]), START)

    def test_rejects_duplicate_times_or_a_different_cell(self):
        with self.assertRaisesRegex(ValueError, "Duplicate sample"):
            read_imerg_replay(imerg_csv([*self.rows, self.rows[0]]), START)
        other_cell = self.rows[-1].replace("72.85", "72.95")
        with self.assertRaisesRegex(ValueError, "same grid cell"):
            read_imerg_replay(imerg_csv([*self.rows[:-1], other_cell]), START)


if __name__ == "__main__":
    unittest.main()

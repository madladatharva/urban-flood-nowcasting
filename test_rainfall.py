import unittest
from datetime import datetime, timedelta
from io import StringIO
import json

from gfs_forecast import pilot_forecast
from rainfall import read_imerg_replay, read_rain_forecast

START = datetime.fromisoformat("2024-07-07T20:30:00Z")


def imerg_csv(rows):
    return StringIO(
        "time,latitude,longitude,precipitation\n"
        "UTC,degrees_north,degrees_east,MM/Hr\n" + "\n".join(rows) + "\n"
    )


class RainForecastTests(unittest.TestCase):
    def setUp(self):
        self.forecast = {
            "area": "pune",
            "source": "Illustrative scenario",
            "issued_at_utc": "2024-07-08T01:55:00+05:30",
            "intervals": [
                {"start_utc": (START + timedelta(minutes=30 * index)).isoformat(), "rain_mm": index}
                for index in range(6)
            ],
        }

    def read(self, area="pune"):
        return read_rain_forecast(StringIO(json.dumps(self.forecast)), area)

    def test_reads_interval_depths_and_normalizes_issue_time(self):
        forecast = self.read()
        self.assertEqual(forecast.issued_at_utc, START - timedelta(minutes=5))
        self.assertEqual(forecast.start_utc, START)
        self.assertEqual(forecast.depths_mm, (0, 1, 2, 3, 4, 5))

    def test_rejects_gaps_and_missing_intervals(self):
        intervals = self.forecast["intervals"]
        intervals.pop(2)
        with self.assertRaisesRegex(ValueError, "six|6 half-hour"):
            self.read()
        intervals.append({"start_utc": (START + timedelta(hours=3)).isoformat(), "rain_mm": 1})
        with self.assertRaisesRegex(ValueError, "no gaps"):
            self.read()

    def test_rejects_wrong_area_future_issue_and_invalid_rainfall(self):
        with self.assertRaisesRegex(ValueError, "specify area pcmc"):
            self.read("pcmc")
        self.forecast["issued_at_utc"] = "2024-07-08T02:01:00+05:30"
        with self.assertRaisesRegex(ValueError, "at or before"):
            self.read()
        self.forecast["issued_at_utc"] = "2024-07-08T02:00:00"
        with self.assertRaisesRegex(ValueError, "UTC offset"):
            self.read()
        self.forecast["issued_at_utc"] = START.isoformat()
        for invalid in (-1, float("nan"), None, True):
            with self.subTest(rain_mm=invalid), self.assertRaisesRegex(ValueError, "nonnegative"):
                self.forecast["intervals"][0]["rain_mm"] = invalid
                self.read()


class GFSForecastTests(unittest.TestCase):
    def test_differences_cycle_totals_and_preserves_hourly_rain(self):
        sample = [(73.75, 18.5, value) for value in (4, 14, 14, 17)]
        cycle = START - timedelta(hours=6)
        issued = START - timedelta(hours=2)
        forecast = pilot_forecast("pune", sample, cycle, issued, START)
        result = read_rain_forecast(StringIO(json.dumps(forecast)), "pune")
        self.assertEqual(result.depths_mm, (5, 5, 0, 0, 1.5, 1.5))
        self.assertEqual(result.issued_at_utc, issued)
        self.assertEqual(result.model_initialized_at_utc, cycle)

    def test_rejects_decreasing_accumulations_and_late_publication(self):
        sample = [(73.75, 18.5, value) for value in (4, 14, 13, 15)]
        with self.assertRaisesRegex(ValueError, "accumulation decreased"):
            pilot_forecast("pune", sample, START, START, START)
        with self.assertRaisesRegex(ValueError, "after the forecast window started"):
            pilot_forecast("pune", sample, START, START + timedelta(minutes=1), START)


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

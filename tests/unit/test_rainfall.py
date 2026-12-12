import unittest
from datetime import datetime, timedelta
from io import StringIO
import json

from pravah.operations.evaluate_rainfall import evaluate_pilot
from pravah.forecast.gfs_forecast import accumulation_ranges, pilot_forecast
from pravah.forecast.rainfall import read_imerg_replay, read_rain_forecast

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
    def test_archive_index_selects_only_surface_rain_accumulated_from_cycle_start(self):
        cycle = datetime.fromisoformat("2024-07-24T18:00:00Z")
        inventory = "\n".join((
            "595:100:d=2024072418:PRATE:surface:7 hour fcst:",
            "596:200:d=2024072418:APCP:surface:6-7 hour acc fcst:",
            "597:350:d=2024072418:APCP:surface:0-7 hour acc fcst:",
            "598:570:d=2024072418:ACPCP:surface:0-7 hour acc fcst:",
        ))
        self.assertEqual(accumulation_ranges(inventory, cycle, 7), [(350, 569)])
        with self.assertRaisesRegex(ValueError, "No cycle-to-hour-6"):
            accumulation_ranges(inventory, cycle, 6)

    def test_archive_index_rejects_an_empty_or_oversized_byte_range(self):
        cycle = datetime.fromisoformat("2024-07-24T18:00:00Z")
        for next_offset in (350, 5_000_000):
            inventory = (
                f"597:350:d=2024072418:APCP:surface:0-7 hour acc fcst:\n"
                f"598:{next_offset}:d=2024072418:ACPCP:surface:0-7 hour acc fcst:"
            )
            with self.subTest(next_offset=next_offset), self.assertRaisesRegex(ValueError, "invalid.*range"):
                accumulation_ranges(inventory, cycle, 7)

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


class RainfallEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.times = [START + timedelta(minutes=30 * index) for index in range(6)]
        self.forecast = {
            "area": "kurla",
            "source": "Illustrative scenario",
            "issued_at_utc": (START - timedelta(hours=1)).isoformat(),
            "intervals": [
                {"start_utc": time.isoformat(), "rain_mm": amount}
                for time, amount in zip(self.times, (0, 2, 1, 6, 0, 4), strict=True)
            ],
        }

    def evaluate(self, times, coordinates="19.05,72.85"):
        rows = [f"{time:%Y-%m-%dT%H:%M:%SZ},{coordinates},{2 * (index + 1)}" for index, time in enumerate(times)]
        return evaluate_pilot("kurla", StringIO(json.dumps(self.forecast)), imerg_csv(rows))

    def test_uses_matched_intervals_and_reports_signed_difference_and_mean_absolute_error(self):
        result = self.evaluate(self.times)
        self.assertEqual(result["forecast_total_mm"], 13)
        self.assertEqual(result["imerg_total_mm"], 21)
        self.assertEqual(result["total_difference_mm"], -8)
        self.assertEqual(result["mean_absolute_interval_error_mm"], 2)
        self.assertEqual([row["difference_mm"] for row in result["intervals"]], [-1, 0, -2, 2, -5, -2])

    def test_rejects_a_cell_from_another_pilot_or_a_shifted_first_interval(self):
        with self.assertRaisesRegex(ValueError, "does not cover"):
            self.evaluate(self.times, "18.55,73.85")
        with self.assertRaisesRegex(ValueError, "Missing rainfall sample"):
            self.evaluate([time + timedelta(minutes=30) for time in self.times])


if __name__ == "__main__":
    unittest.main()

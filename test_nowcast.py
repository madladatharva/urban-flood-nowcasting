from datetime import UTC, datetime
from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch

from gfs_forecast import ForecastUnavailable
from nowcast import build_maps, latest_forecast, next_window


class NowcastTests(TestCase):
    def test_falls_back_to_the_newest_complete_cycle_for_the_same_window(self):
        now = datetime(2026, 12, 6, 0, 10, tzinfo=UTC)
        start = next_window(now)
        self.assertEqual(start, datetime(2026, 12, 6, 1, tzinfo=UTC))
        current = datetime(2026, 12, 6, 0, tzinfo=UTC)
        previous = datetime(2026, 12, 5, 18, tzinfo=UTC)
        layers = {"sample.grib2": b"example"}
        forecasts = {"kurla": {"intervals": []}}
        with patch("nowcast.download_forecasts", side_effect=[ForecastUnavailable(), (layers, forecasts)]) as fetch:
            self.assertEqual(latest_forecast(now, start), (previous, layers, forecasts))
            self.assertEqual(fetch.call_args_list, [
                call(current, start, available_by=now),
                call(previous, start, available_by=now),
            ])

    def test_does_not_publish_if_a_later_pilot_fails(self):
        timestamp = datetime(2026, 12, 6, 0, tzinfo=UTC)
        with TemporaryDirectory() as scratch:
            output = Path(scratch, "results", "forecast")

            def run(command, **_):
                if command[4] == "pune":
                    raise CalledProcessError(2, command)
                Path(command[command.index("--output") + 1]).write_text("example", encoding="utf-8")

            with patch("nowcast.subprocess.run", side_effect=run):
                with self.assertRaises(CalledProcessError):
                    build_maps(output, Path(scratch, "inputs"), timestamp, timestamp, {})
            self.assertFalse(output.exists())
            self.assertEqual(list(output.parent.iterdir()), [])

    def test_drainage_maps_compare_two_runs_from_the_same_rainfall(self):
        timestamp = datetime(2026, 12, 6, 0, tzinfo=UTC)
        with TemporaryDirectory() as scratch:
            output = Path(scratch, "forecast")
            forecast_dir = Path(scratch, "inputs")
            forecasts = {area_id: {"intervals": []} for area_id in ("kurla", "pune", "pcmc")}

            def run(command, **_):
                Path(command[command.index("--output") + 1]).touch()

            with patch("nowcast.subprocess.run", side_effect=run) as process:
                build_maps(output, forecast_dir, timestamp, timestamp, forecasts, compare_drainage=True)
            self.assertEqual(process.call_count, 9)
            for index, area_id in enumerate(forecasts):
                baseline, network, viewer = [
                    request.args[0] for request in process.call_args_list[index * 3: index * 3 + 3]
                ]
                self.assertEqual(baseline[:7], network[:7])
                self.assertEqual(Path(network[network.index("--network") + 1]).name,
                                 f"{area_id}_illustrative_network.json")
                self.assertEqual(viewer[viewer.index("--compare-replay") + 1], network[network.index("--output") + 1])
                self.assertTrue((output / f"{area_id}_network.tif").is_file())

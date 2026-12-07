from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch

from gfs_forecast import ForecastUnavailable
from nowcast import build_maps, imported_run_name, latest_forecast, load_forecast_inputs, next_window

START = datetime(2026, 12, 6, 0, tzinfo=UTC)
AREAS = ("kurla", "pune", "pcmc")


def write_forecast(folder: Path, area_id: str, *, start: datetime = START, amount: float = 0) -> None:
    path = folder / f"{area_id}_forecast.json"
    path.write_text(json.dumps({
        "area": area_id,
        "source": "Synthetic test rainfall",
        "issued_at_utc": (START - timedelta(hours=1)).isoformat(),
        "intervals": [
            {"start_utc": (start + timedelta(minutes=30 * step)).isoformat(), "rain_mm": amount}
            for step in range(6)
        ],
    }), encoding="utf-8")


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
        with TemporaryDirectory() as scratch:
            output = Path(scratch, "results", "forecast")
            folder = Path(scratch)
            for area_id in AREAS:
                write_forecast(folder, area_id)
            inputs = load_forecast_inputs(folder)

            def run(command, **_):
                if command[4] == "pune":
                    raise CalledProcessError(2, command)
                Path(command[command.index("--output") + 1]).write_text("example", encoding="utf-8")

            with patch("nowcast.subprocess.run", side_effect=run):
                with self.assertRaises(CalledProcessError):
                    build_maps(output, inputs)
            self.assertFalse(output.exists())
            self.assertEqual(list(output.parent.iterdir()), [])

    def test_drainage_maps_compare_two_runs_from_the_same_rainfall(self):
        with TemporaryDirectory() as scratch:
            output = Path(scratch, "forecast")
            folder = Path(scratch)
            for area_id in AREAS:
                write_forecast(folder, area_id)
            inputs = load_forecast_inputs(folder)

            def run(command, **_):
                if command[2] == "real_terrain.py":
                    supplied = Path(command[command.index("--forecast") + 1])
                    self.assertEqual(supplied.read_bytes(), inputs[command[4]].document)
                Path(command[command.index("--output") + 1]).touch()

            write_forecast(folder, "pune", amount=10)
            with patch("nowcast.subprocess.run", side_effect=run) as process:
                build_maps(output, inputs, compare_drainage=True)
            self.assertEqual(process.call_count, 9)
            for index, area_id in enumerate(AREAS):
                baseline, network, viewer = [
                    request.args[0] for request in process.call_args_list[index * 3: index * 3 + 3]
                ]
                self.assertEqual(baseline[:7], network[:7])
                self.assertEqual(Path(network[network.index("--network") + 1]).name,
                                 f"{area_id}_illustrative_network.json")
                self.assertEqual(viewer[viewer.index("--compare-replay") + 1], network[network.index("--output") + 1])
                self.assertTrue((output / f"{area_id}_network.tif").is_file())

    def test_import_separates_revisions_and_rejects_mixed_forecast_windows(self):
        with TemporaryDirectory() as scratch:
            folder = Path(scratch)
            for area_id in AREAS:
                write_forecast(folder, area_id)
            first = imported_run_name(load_forecast_inputs(folder))
            write_forecast(folder, "pune", amount=1)
            self.assertNotEqual(imported_run_name(load_forecast_inputs(folder)), first)
            write_forecast(folder, "pune", start=START + timedelta(minutes=30))
            with self.assertRaisesRegex(ValueError, "same three-hour window"):
                load_forecast_inputs(folder)

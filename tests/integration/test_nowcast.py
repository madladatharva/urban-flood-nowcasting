from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch

from pravah.model.cell_drivers import driver_path
from pravah.forecast.gfs_forecast import ForecastUnavailable
from pravah.forecast.nowcast import build_maps, imported_run_name, latest_forecast, load_forecast_inputs, next_window
from pravah.operations.reports_db import ReportsDB

START = datetime(2026, 12, 6, 0, tzinfo=UTC)
AREAS = ("kurla", "pune", "pcmc")


def write_build_product(command, **_):
    output = Path(command[command.index("--output") + 1])
    output.write_text("new product", encoding="utf-8")
    if output.suffix == ".tif":
        driver_path(output).touch()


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
        with patch("pravah.forecast.nowcast.download_forecasts", side_effect=[ForecastUnavailable(), (layers, forecasts)]) as fetch:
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
                if command[command.index("--area") + 1] == "pune":
                    raise CalledProcessError(2, command)
                Path(command[command.index("--output") + 1]).write_text("example", encoding="utf-8")

            with patch("pravah.forecast.nowcast.subprocess.run", side_effect=run):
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
                if command[command.index("-m") + 1] == "pravah.model.real_terrain":
                    supplied = Path(command[command.index("--forecast") + 1])
                    self.assertEqual(supplied.read_bytes(), inputs[command[command.index("--area") + 1]].document)
                write_build_product(command)

            write_forecast(folder, "pune", amount=10)
            with patch("pravah.forecast.nowcast.subprocess.run", side_effect=run) as process:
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

    def test_force_replaces_generated_files_only_after_a_complete_build(self):
        with TemporaryDirectory() as scratch:
            folder = Path(scratch)
            output = folder / "run"
            for area_id in AREAS:
                write_forecast(folder, area_id)
            inputs = load_forecast_inputs(folder)
            with patch("pravah.forecast.nowcast.subprocess.run", side_effect=write_build_product) as process:
                build_maps(output, inputs, compare_blockage=True)
                self.assertEqual(process.call_count, 12)
                self.assertTrue(driver_path(output / "kurla_blocked.tif").is_file())
                self.assertIn("solver_version", json.loads((output / "run.json").read_text()))
            (output / "kurla.tif").write_text("old", encoding="utf-8")
            with patch("pravah.forecast.nowcast.subprocess.run") as process:
                build_maps(output, inputs, compare_blockage=True)
                process.assert_not_called()
            with patch("pravah.forecast.nowcast.subprocess.run", side_effect=CalledProcessError(2, "solver")):
                with self.assertRaises(CalledProcessError):
                    build_maps(output, inputs, compare_blockage=True, force=True)
            self.assertEqual((output / "kurla.tif").read_text(), "old")
            with patch("pravah.forecast.nowcast.subprocess.run", side_effect=write_build_product):
                build_maps(output, inputs, compare_blockage=True, force=True)
            self.assertEqual((output / "kurla.tif").read_text(), "new product")
            with patch("pravah.forecast.nowcast.subprocess.run", side_effect=write_build_product) as process:
                build_maps(output, inputs, compare_blockage=True, substep_seconds=30)
                self.assertEqual(process.call_count, 12)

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

    def test_force_rebuild_keeps_the_live_report_database_in_place(self):
        with TemporaryDirectory() as scratch:
            folder = Path(scratch)
            output = folder / "run"
            for area_id in AREAS:
                write_forecast(folder, area_id)
            inputs = load_forecast_inputs(folder)
            with patch("pravah.forecast.nowcast.subprocess.run", side_effect=write_build_product):
                build_maps(output, inputs)
                path = output / "reports.sqlite3"
                store = ReportsDB(path)
                report = store.create_report("kurla", 19.06, 72.88, 0, 1, "ankle")
                inode = path.stat().st_ino
                build_maps(output, inputs, force=True)
            self.assertEqual(path.stat().st_ino, inode)
            self.assertEqual(store.confirm_report(report["id"])["confirmations"], 2)

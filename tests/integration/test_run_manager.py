"""Exercise run publication, discovery and the one-command launcher."""

from dataclasses import replace
import json
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest

from demo import clear_demo_reports, demo_parser, resolve_archive, resolve_startup
from pravah.operations.reports_db import ReportsDB
from pravah.server.route_server import RouteReplay
from pravah.mobility.routing import RoadGraph
from pravah.forecast.monsoon_benchmark import PACK_ID, PACK_LABEL, PACK_PATH, SOURCE, frame_times
from pravah.forecast.open_meteo import LOCATIONS
from pravah.mobility.routing import utc_stamp
from pravah.forecast.run_manager import JULY_BENCHMARK, RunManager


def replay_for(day=25, source="NOAA GFS via archive", depth=12):
    time = datetime(2024, 7, day, 1, tzinfo=UTC)
    return RouteReplay(
        RoadGraph({}, {}), {}, {"baseline": {time: [depth]}}, pilot_id="kurla", shape=(1, 1),
        rainfall_source=source, forecast_issued_at_utc=datetime(2024, 7, day, tzinfo=UTC).isoformat(),
    )


def await_result(manager):
    deadline = monotonic() + 2
    while manager.status()["live_fetch"]["state"] == "fetching" and monotonic() < deadline:
        sleep(0.005)
    return manager.status()


class RunManagerTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.archive = self.root / JULY_BENCHMARK
        self.archive.mkdir()
        self.candidate = self.root / "build" / "new-window"
        self.candidate.mkdir(parents=True)
        self.store = ReportsDB()
        self.addCleanup(self.store.close)
        self.inputs = {
            self.archive: replay_for(),
            self.candidate: replay_for(26, "NOAA GFS from NOMADS", 0),
        }

    def loader(self, path):
        replay = replace(self.inputs[path])
        return {"/pilots/kurla": replay}, {"/": path.name.encode()}

    def test_historical_pack_registers_with_each_pilot_window(self):
        pack = self.root / "imerg"
        pack.mkdir()
        frames = {pilot: frame_times(pilot) for pilot in ("kurla", "pune", "pcmc")}
        (pack / "pack.json").write_text(json.dumps({"id": PACK_ID, "source": SOURCE, "valid_times_utc": {
            pilot: [utc_stamp(t) for t in times] for pilot, times in frames.items()}}), encoding="utf-8")
        replays = {f"/pilots/{pilot}": replace(replay_for(), pilot_id=pilot, forecast_issued_at_utc=None,
                                             rainfall_source=SOURCE, scenarios={"baseline": dict.fromkeys(times, [0])})
                   for pilot, times in frames.items()}

        def loader(path):
            return (replays, {"/": b"IMERG"}) if path == pack else self.loader(path)

        live_root = self.root / "live"
        saved = live_root / "20240726"
        saved.mkdir(parents=True)
        (saved / "kurla.tif").touch()
        self.inputs[saved] = replay_for(26, "NOAA GFS from NOMADS", 0)
        self.inputs[self.candidate] = replay_for(27, "NOAA GFS from NOMADS", 0)
        manager = RunManager(self.archive, loader, self.store, benchmark_path=pack, live_root=live_root,
                             default_run=PACK_ID, live_fetcher=lambda *_: self.candidate)
        self.addCleanup(manager.close)
        self.assertEqual(manager.snapshot().id, PACK_ID)
        self.assertIn("live", {run["id"] for run in manager.status()["runs"]})
        state = manager.status()
        run = next(run for run in state["runs"] if run["id"] == PACK_ID)
        self.assertEqual(run["label"], PACK_LABEL)
        self.assertEqual(run["window_mode"], "per_pilot")
        self.assertNotEqual(run["pilots"]["kurla"]["window_start_utc"], run["pilots"]["pune"]["window_start_utc"])
        self.assertEqual(run["pilots"]["pune"]["window_start_utc"], run["pilots"]["pcmc"]["window_start_utc"])
        manager.start_live_fetch()
        state = await_result(manager)
        self.assertEqual(state["live_fetch"]["state"], "ready")
        self.assertEqual(state["active_run_id"], PACK_ID)
        self.assertEqual(manager.activate("live")["active_run_id"], "live")
        self.assertEqual(manager.snapshot().folder, self.candidate)
        self.assertEqual(manager.activate("archive")["active_run_id"], "archive")

    def test_missing_default_run_keeps_gfs_archive(self):
        for default_run in (PACK_ID, "live"):
            with self.subTest(default_run=default_run):
                manager = RunManager(self.archive, self.loader, self.store, benchmark_path=self.root / "absent",
                                     live_root=self.root / "live", default_run=default_run)
                self.addCleanup(manager.close)
                self.assertEqual(manager.snapshot().id, "archive")

    def test_open_meteo_only_keeps_previous_depths_and_records_partial_status(self):
        def noaa(root, force, stop):
            raise TimeoutError("NOAA offline")

        manager = RunManager(self.archive, self.loader, self.store, live_root=self.root / "live", live_fetcher=noaa,
                             weather_fetcher=lambda points, start: dict.fromkeys(LOCATIONS, (1,) * 6))
        self.addCleanup(manager.close)
        initial = manager.snapshot()
        manager.start_live_fetch()
        state = await_result(manager)
        self.assertEqual(state["live_fetch"]["state"], "partial")
        self.assertEqual(state["ensemble_summary"]["providers"], {"noaa_gfs": "unavailable", "open_meteo": "available"})
        self.assertIs(manager.snapshot(), initial)

    def test_noaa_only_activates_and_persists_partial_comparison(self):
        self.inputs[self.candidate].pilot_audit = {"rainfall": {"forecast_total_mm": 4}}

        def meteo(points, start):
            raise TimeoutError("Open-Meteo offline")

        manager = RunManager(self.archive, self.loader, self.store, live_root=self.root / "live",
                             live_fetcher=lambda *args: self.candidate, weather_fetcher=meteo)
        self.addCleanup(manager.close)
        manager.start_live_fetch()
        state = await_result(manager)
        self.assertEqual(state["active_run_id"], "live")
        self.assertEqual(state["live_fetch"]["state"], "ready")
        saved = json.loads((self.candidate / "ensemble.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, state["ensemble_summary"])
        self.assertEqual(saved["status"], "partial")
        self.assertEqual(saved["locations"]["pilot:kurla"]["gfs_total_mm"], 4)
        self.assertIsNone(saved["locations"]["pilot:kurla"]["agreement"])

    def test_background_job_deduplicates_and_replaces_the_entire_snapshot(self):
        entered, release = Event(), Event()
        calls = []

        def fetch(root, force, stop):
            calls.append((root, force))
            entered.set()
            release.wait(2)
            return self.candidate

        manager = RunManager(self.archive, self.loader, self.store, live_root=self.root / "live", live_fetcher=fetch)
        self.addCleanup(manager.close)
        initial = manager.snapshot()
        self.assertEqual(manager.start_live_fetch(True)["state"], "fetching")
        self.assertTrue(entered.wait(2))
        self.assertEqual(manager.start_live_fetch()["state"], "fetching")
        self.assertIs(manager.snapshot(), initial)
        release.set()
        result = await_result(manager)
        self.assertEqual(calls, [(self.root / "live", True)])
        self.assertEqual(result["live_fetch"]["state"], "ready")
        self.assertEqual(result["active_run_id"], "live")
        self.assertEqual(manager.snapshot().pages["/"], b"new-window")
        self.assertIs(manager.snapshot().replays["/pilots/kurla"].reports_db, self.store)
        manager.activate("archive")
        self.assertEqual(manager.snapshot().pages, initial.pages)
        self.assertIsNot(manager.snapshot().replays["/pilots/kurla"].simulation_cache,
                         initial.replays["/pilots/kurla"].simulation_cache)

    def test_reselecting_the_archive_while_fetching_keeps_it_active(self):
        release = Event()

        def fetch(root, force, stop):
            release.wait(2)
            return self.candidate

        manager = RunManager(self.archive, self.loader, self.store, live_root=self.root / "live", live_fetcher=fetch)
        self.addCleanup(manager.close)
        manager.start_live_fetch()
        manager.activate("archive")
        release.set()
        result = await_result(manager)
        self.assertEqual(result["active_run_id"], "archive")
        self.assertEqual(result["live_fetch"]["run_id"], "live")

    def test_discovers_grouped_candidates_without_requiring_a_directory(self):
        (self.candidate / "kurla.tif").touch()
        manager = RunManager(self.archive, self.loader, self.store, runs_root=self.candidate.parent,
                             live_root=self.root / "missing")
        self.addCleanup(manager.close)
        self.assertEqual({item["id"] for item in manager.status()["runs"]}, {"archive", "new-window"})
        self.assertEqual(manager.activate("new-window")["active_run_id"], "new-window")

    def test_duplicate_live_windows_share_one_option_and_distinct_windows_have_unique_ist_labels(self):
        live = self.root / "live"
        copied = live / "archive" / "copy"
        newest = live / "20240727"
        older = live / "20240726"
        for folder, day in [(copied, 27), (newest, 27), (older, 26)]:
            folder.mkdir(parents=True)
            (folder / "kurla.tif").touch()
            self.inputs[folder] = replay_for(day, "NOAA GFS from NOMADS")
        manager = RunManager(self.archive, self.loader, self.store, live_root=live)
        self.addCleanup(manager.close)
        options = manager.status()["runs"]
        self.assertEqual([item["id"] for item in options], ["archive", "live", older.name])
        self.assertEqual(len({item["label"] for item in options}), 3)
        self.assertTrue(options[1]["label"].startswith("Live GFS · 27 Jul 2024,"))
        self.assertTrue(options[1]["label"].endswith(" IST"))
        # Previously saved identifiers still work without appearing twice in the selector.
        active = manager.activate("copy")
        self.assertEqual(active["active_run_id"], "copy")
        self.assertEqual(len(active["runs"]), 3)


class DemoLauncherTests(unittest.TestCase):
    def test_arguments_and_default_archive(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            parser = demo_parser()
            self.assertEqual(parser.parse_args([]).port, 8001)
            options = parser.parse_args(["--port", "8101", "--fresh-db", "--admin-token", "local"])
            self.assertEqual((options.port, options.fresh_db, options.admin_token), (8101, True, "local"))
            with self.assertRaises(FileNotFoundError):
                resolve_archive(root=root)
            folder = root / "outputs" / "forecasts" / "archive" / JULY_BENCHMARK
            folder.mkdir(parents=True)
            for pilot in ("kurla", "pune", "pcmc"):
                for suffix in ("", "_network", "_blocked"):
                    (folder / f"{pilot}{suffix}.tif").touch()
            self.assertEqual(resolve_archive(root=root), folder)
            self.assertEqual(resolve_archive(folder, root=root), folder.resolve())

    def test_default_run_cli_supports_showcase_archive_and_saved_live(self):
        parser = demo_parser()
        self.assertEqual(parser.parse_args([]).default_run, PACK_ID)
        for preferred in (PACK_ID, "archive", "live"):
            self.assertEqual(parser.parse_args(["--default-run", preferred]).default_run, preferred)

    def test_launch_can_use_monsoon_pack_without_a_local_gfs_archive(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            pack = root / PACK_PATH
            pack.mkdir(parents=True)
            (pack / "run.json").touch()
            pilots = ("kurla", "pune", "pcmc")
            (pack / "pack.json").write_text(json.dumps({"id": PACK_ID, "source": SOURCE, "valid_times_utc": {
                pilot: [utc_stamp(t) for t in frame_times(pilot)] for pilot in pilots}}), encoding="utf-8")
            for pilot in pilots:
                (pack / f"{pilot}.tif").touch()
            self.assertEqual(resolve_startup(root=root), pack)

    def test_fresh_demo_database_leaves_other_reports_untouched(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            demo, archive = root / "demo_reports.sqlite3", root / "reports.sqlite3"
            for path in (demo, archive):
                store = ReportsDB(path)
                store.create_report("kurla", 19.0, 72.8, 0, 0, "ankle")
                store.close()
            clear_demo_reports(demo)
            self.assertEqual(ReportsDB(demo).list_reports("kurla"), [])
            self.assertEqual(len(ReportsDB(archive).list_reports("kurla")), 1)


if __name__ == "__main__":
    unittest.main()

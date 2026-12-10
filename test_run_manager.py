"""Exercise run publication, discovery and the one-command launcher."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest

from demo import clear_demo_reports, demo_parser, resolve_archive
from reports_db import ReportsDB
from route_server import RouteReplay
from routing import RoadGraph
from run_manager import JULY_BENCHMARK, RunManager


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
    def test_arguments_and_archive_priority(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            parser = demo_parser()
            self.assertEqual(parser.parse_args([]).port, 8001)
            options = parser.parse_args(["--port", "8101", "--fresh-db", "--admin-token", "local"])
            self.assertEqual((options.port, options.fresh_db, options.admin_token), (8101, True, "local"))
            with self.assertRaises(FileNotFoundError):
                resolve_archive(root=root)
            for source in ("nowcasts", "sprint1"):
                folder = root / "outputs" / source / "archive" / JULY_BENCHMARK
                folder.mkdir(parents=True)
                for pilot in ("kurla", "pune", "pcmc"):
                    for suffix in ("", "_network", "_blocked"):
                        (folder / f"{pilot}{suffix}.tif").touch()
                self.assertEqual(resolve_archive(root=root), folder)
            self.assertEqual(resolve_archive(folder, root=root), folder.resolve())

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

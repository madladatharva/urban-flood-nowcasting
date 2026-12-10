"""Switch whole three-pilot forecast snapshots and refresh GFS in the background."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
import logging
import os
import signal
import subprocess
import sys
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from rasterio.errors import RasterioError

from nowcast import lock_build_directory
from routing import IST, utc_stamp
from whatif import SimulationCache

ROOT = Path(__file__).resolve().parent
LIVE_ROOT = ROOT / "outputs" / "live_nowcasts"
FETCH_TIMEOUT_SECONDS = 180
JULY_BENCHMARK = "20240724T18Z_20240724T22Z_blockage"


class LiveFetchError(Exception):
    """A fetch failure with a short user-facing explanation."""


def fetch_noaa_run(root, force, stop):
    root = root.resolve()
    args = [sys.executable, "-B", "nowcast.py", "--compare-blockage", "--output-root", str(root)]
    if force:
        args.append("--force")
    deadline = monotonic() + FETCH_TIMEOUT_SECONDS
    with subprocess.Popen(args, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, start_new_session=True) as process:
        try:
            while not stop.is_set() and monotonic() < deadline:
                try:
                    stdout, stderr = process.communicate(timeout=min(1, max(0.01, deadline - monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    continue
            else:
                raise LiveFetchError("NOAA GFS refresh was stopped or took too long. Try again when connected.")
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.communicate()
    if process.returncode != 0:
        logging.warning("NOAA GFS refresh failed: %s", stderr.strip()[-2000:])
        raise LiveFetchError("Could not download or build the NOAA GFS forecast. Check your connection and try again.")
    announcement = next((line for line in reversed(stdout.splitlines())
                         if line.startswith("Open ") and line.endswith(" to see all three forecast maps.")), "")
    index = Path(announcement.removeprefix("Open ").removesuffix(" to see all three forecast maps.")).resolve()
    if index.name != "index.html" or index.parent.parent != root or not index.is_file():
        raise LiveFetchError("NOAA GFS did not produce a complete live run.")
    return index.parent


@dataclass(frozen=True)
class RunSnapshot:
    id: str
    label: str
    kind: str
    folder: Path
    replays: dict
    pages: dict
    summary: dict


def run_summary(run_id, label, kind, replays):
    pilots = {}
    for replay in replays.values():
        audit = replay.pilot_audit or {}
        scenarios = audit.get("physics", {}).get("scenarios", {})
        peak = (max(item["peak_depth_cm"] for item in scenarios.values()) if scenarios else
                max(max(frame) for scenario in replay.scenarios.values() for frame in scenario.values()))
        rain = audit.get("rainfall", {}).get("forecast_total_mm")
        pilots[replay.pilot_id] = {"total_rain_mm": rain, "max_depth_cm": peak, "source": replay.rainfall_source}
    reference = next(iter(replays.values()))
    window = reference.window_status(datetime.now(UTC))
    known_rain = [item["total_rain_mm"] for item in pilots.values() if item["total_rain_mm"] is not None]
    return {
        "id": run_id, "label": label, "kind": kind, "token": uuid4().hex, "window_start_utc": window["start_utc"],
        "window_end_utc": window["end_utc"], "source": reference.rainfall_source,
        "max_depth_cm": max(item["max_depth_cm"] for item in pilots.values()),
        # Rain is a depth per pilot. The summary uses the wettest pilot rather than adding depths across cities.
        "total_rain_mm": max(known_rain, default=None), "pilots": pilots,
    }


class RunManager:
    def __init__(self, startup, loader, reports_db, *, runs_root=None, live_root=LIVE_ROOT,
                 live_fetcher=fetch_noaa_run):
        self.loader = loader
        self.reports_db = reports_db
        self.live_root = Path(live_root).resolve()
        self.live_fetcher = live_fetcher
        self._lock = Lock()
        self._stop = Event()
        self._worker = None
        self._selection = 0
        self._fetch = {"state": "idle", "started_at_utc": None, "finished_at_utc": None,
                       "message": "Fetch a new forecast from NOAA when connected.", "error": None, "run_id": None}
        initial = self._load(Path(startup).resolve(), "archive" if Path(startup).name == JULY_BENCHMARK else None)
        self._runs = {initial.id: initial}
        self._active = initial
        self._discover(Path(runs_root).resolve() if runs_root else None)

    def _load(self, folder, run_id=None):
        with lock_build_directory(folder.parent, shared=True):
            replays, pages = self.loader(folder)
        reference = next(iter(replays.values()))
        window = reference.window_status(datetime.now(UTC))
        live = run_id == "live" or "NOMADS" in (reference.rainfall_source or "")
        benchmark = folder.name == JULY_BENCHMARK and not live
        kind = "live" if live else "archive" if window["state"] in ("historical_replay", "archived") else "loaded"
        run_id = run_id or ("live" if live else "archive" if kind == "archive" else "loaded")
        start = datetime.fromisoformat(window["start_utc"]).astimezone(IST)
        end = datetime.fromisoformat(window["end_utc"]).astimezone(IST)
        end_label = end.strftime("%H:%M" if start.date() == end.date() else "%d %b %H:%M")
        label = (f"Live GFS · {start:%d %b %Y, %H:%M}–{end_label} IST" if live else
                 "Jul 2024 Flood Benchmark" if benchmark else
                 f"Archive · {start:%d %b %Y %H:%M IST}" if kind == "archive" else
                 f"Loaded forecast · {start:%d %b %H:%M IST}")
        for replay in replays.values():
            replay.reports_db = self.reports_db
        return RunSnapshot(run_id, label, kind, folder, replays, pages, run_summary(run_id, label, kind, replays))

    def _discover(self, runs_root):
        roots = dict.fromkeys(root for root in (runs_root, self.live_root) if root and root.is_dir())
        folders = set()
        for root in roots:
            for directory in (root, root / "archive", root / "imported"):
                if directory.is_dir():
                    folders.update(path.resolve() for path in directory.iterdir()
                                   if path.is_dir() and (path / "kurla.tif").is_file())
        folders.discard(self._active.folder)
        for folder in sorted(folders, reverse=True):
            run_id = folder.name
            if run_id in self._runs:
                run_id = f"{folder.parent.name}-{run_id}"
                if run_id in self._runs:
                    continue
            try:
                candidate = self._load(folder, run_id)
            except (OSError, ValueError, RasterioError) as error:
                logging.warning("Skipping incomplete forecast %s: %s", folder.name, error)
                continue
            if candidate.kind == "live" and folder.parent == self.live_root and "live" not in self._runs:
                candidate = replace(candidate, id="live", summary={**candidate.summary, "id": "live"})
            self._runs[candidate.id] = candidate

    def snapshot(self):
        with self._lock:
            return self._active

    def _status(self):
        active = self._active
        windows = {}
        others = []
        for run in self._runs.values():
            if run.kind != "live":
                others.append(run)
                continue
            key = (run.summary["window_start_utc"], run.summary["window_end_utc"])
            if key not in windows or run.id in ("live", active.id):
                windows[key] = run
        if active.kind == "live":
            key = (active.summary["window_start_utc"], active.summary["window_end_utc"])
            windows[key] = active
        live = sorted(windows.values(), key=lambda item: item.summary["window_start_utc"], reverse=True)
        return {"active_run_id": active.id,
                "active_run_token": active.summary["token"],
                "runs": [dict(item.summary) for item in others + live],
                "live_fetch": self._fetch.copy()}

    def status(self):
        with self._lock:
            return self._status()

    def _activate(self, run):
        cache = SimulationCache()
        self._active = replace(run, replays={key: replace(replay, simulation_cache=cache)
                                            for key, replay in run.replays.items()})

    def activate(self, run_id):
        with self._lock:
            run = self._runs[run_id]
            self._selection += 1
            if (self._active.id, self._active.summary["token"]) != (run_id, run.summary["token"]):
                self._activate(run)
            return self._status()

    def start_live_fetch(self, force=False):
        with self._lock:
            if self._fetch["state"] == "fetching":
                return self._fetch.copy()
            self._fetch = {"state": "fetching", "started_at_utc": utc_stamp(datetime.now(UTC)),
                           "finished_at_utc": None, "error": None, "run_id": None,
                           "message": "Downloading NOAA GFS and building three pilot maps…"}
            self._worker = Thread(target=self._refresh, args=(force, self._selection), daemon=True, name="gfs-refresh")
            self._worker.start()
            return self._fetch.copy()

    def _refresh(self, force, selection):
        try:
            folder = self.live_fetcher(self.live_root, force, self._stop)
            if self._stop.is_set():
                return
            loaded = self._load(folder, "live")
        except Exception as error:
            if isinstance(error, LiveFetchError):
                message = str(error)
            elif isinstance(error, OSError):
                message = "Could not load NOAA GFS. Check your connection and try again."
            else:
                logging.exception("Live forecast could not be installed")
                message = "The NOAA GFS run could not be verified. The previous run is still available."
            with self._lock:
                self._finish("error", message, error=message)
            return
        with self._lock:
            if self._stop.is_set():
                return
            old_live = self._runs.get("live")
            if old_live and (old_live.summary["window_start_utc"], old_live.summary["window_end_utc"]) != (
                    loaded.summary["window_start_utc"], loaded.summary["window_end_utc"]):
                saved_id = f"live-{old_live.folder.name}"
                prior = replace(old_live, id=saved_id, summary={**old_live.summary, "id": saved_id})
                self._runs[saved_id] = prior
                if self._active is not None and self._active.summary["token"] == old_live.summary["token"]:
                    self._active = replace(self._active, id=saved_id, summary=prior.summary)
            self._runs["live"] = loaded
            if selection == self._selection:
                self._activate(loaded)
            self._finish("ready", "Live NOAA GFS is ready.", run_id="live")

    def _finish(self, state, message, **fields):
        self._fetch.update(state=state, message=message, finished_at_utc=utc_stamp(datetime.now(UTC)), **fields)

    def close(self):
        self._stop.set()
        with self._lock:
            worker = self._worker
        if worker is not None:
            worker.join(timeout=2)

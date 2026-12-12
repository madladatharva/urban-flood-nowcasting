"""Switch three-pilot snapshots and refresh GFS plus a weather comparison in the background."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
import json
from math import fsum
from tempfile import NamedTemporaryFile
import logging
import os
import signal
import subprocess
import sys
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from rasterio.errors import RasterioError

from pravah.forecast.gfs_forecast import read_accumulation, run_name
from pravah.forecast.monsoon_benchmark import PACK_ID, PACK_LABEL, read_pack
from pravah.forecast.nowcast import lock_build_directory, next_window
from pravah.forecast.open_meteo import CITY_CENTRES, LOCATIONS, fetch_precipitation, summarize_ensemble
from pravah.mobility.routing import IST, utc_stamp
from pravah.model.whatif import SimulationCache
from pravah.paths import FORECASTS, ROOT

LIVE_ROOT = ROOT / FORECASTS / "live"
FETCH_TIMEOUT_SECONDS = 180
JULY_BENCHMARK = "20240724T18Z_20240724T22Z_blockage"


class LiveFetchError(Exception):
    """A fetch failure with a short user-facing explanation."""


def fetch_noaa_run(root, force, stop):
    root = root.resolve()
    args = [sys.executable, "-B", "-m", "pravah.forecast.nowcast", "--compare-blockage", "--output-root", str(root)]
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
    now = datetime.now(UTC)
    for replay in replays.values():
        audit = replay.pilot_audit or {}
        scenarios = audit.get("physics", {}).get("scenarios", {})
        peak = (max(item["peak_depth_cm"] for item in scenarios.values()) if scenarios else
                max(max(frame) for scenario in replay.scenarios.values() for frame in scenario.values()))
        rain = audit.get("rainfall", {}).get("forecast_total_mm")
        window = replay.window_status(now)
        pilots[replay.pilot_id] = {"total_rain_mm": rain, "max_depth_cm": peak, "source": replay.rainfall_source,
                                  "window_start_utc": window["start_utc"], "window_end_utc": window["end_utc"]}
    reference = next(iter(replays.values()))
    windows = {(row["window_start_utc"], row["window_end_utc"]) for row in pilots.values()}
    known_rain = [item["total_rain_mm"] for item in pilots.values() if item["total_rain_mm"] is not None]
    return {
        "id": run_id, "label": label, "kind": kind, "token": uuid4().hex, "window_start_utc": min(start for start, _ in windows),
        "window_end_utc": max(end for _, end in windows), "source": reference.rainfall_source,
        "window_mode": "per_pilot" if len(windows) > 1 else "synchronized",
        "max_depth_cm": max(item["max_depth_cm"] for item in pilots.values()),
        # Rain is a depth per pilot. The summary uses the wettest pilot rather than adding depths across cities.
        "total_rain_mm": max(known_rain, default=None), "pilots": pilots,
    }


def gfs_totals(snapshot, start):
    totals = {f"pilot:{pilot}": info["total_rain_mm"] for pilot, info in snapshot.summary["pilots"].items()}
    cycle_text = next(iter(snapshot.replays.values())).model_initialized_at_utc
    if not cycle_text:
        return totals
    cycle = datetime.fromisoformat(cycle_text)
    try:
        folder = ROOT / "data" / "gfs" / run_name(cycle, start)
        end = datetime.fromisoformat(snapshot.summary["window_end_utc"])
        samples = []
        for time in (start, end):
            lead = int((time - cycle).total_seconds() / 3600)
            path = folder / f"gfs.t{cycle:%H}z.pgrb2.0p25.f{lead:03}.grib2"
            samples.append(read_accumulation(path.read_bytes(), cycle, time, centres=CITY_CENTRES))
        first, last = samples
        totals.update({f"city:{key}": last[key][2] - first[key][2] for key in CITY_CENTRES
                       if last[key][:2] == first[key][:2] and last[key][2] >= first[key][2]})
    except (OSError, ValueError, RasterioError) as error:
        logging.warning("Could not read GFS city-centre rain: %s", error)
    return totals


def write_ensemble(folder, summary):
    with NamedTemporaryFile(dir=folder, mode="w", encoding="utf-8", delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_text(json.dumps(summary, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(folder / "ensemble.json")
    finally:
        temporary.unlink(missing_ok=True)


def read_ensemble(folder, run):
    try:
        data = json.loads((folder / "ensemble.json").read_text(encoding="utf-8"))
        if (isinstance(data, dict) and data.get("status") in {"complete", "partial", "unavailable"}
                and isinstance(data.get("locations"), dict)
                and all(data.get(key) == run[key] for key in ("window_start_utc", "window_end_utc"))):
            return data
    except (OSError, ValueError):
        pass
    return None


class RunManager:
    def __init__(self, startup, loader, reports_db, *, runs_root=None, live_root=LIVE_ROOT,
                 live_fetcher=fetch_noaa_run, weather_fetcher=None, benchmark_path=None, default_run=None):
        self.loader = loader
        self.reports_db = reports_db
        self.live_root = Path(live_root).resolve()
        self.live_fetcher = live_fetcher
        self.weather_fetcher = fetch_precipitation if weather_fetcher is None and live_fetcher is fetch_noaa_run else weather_fetcher
        self._lock = Lock()
        self._stop = Event()
        self._worker = None
        self._selection = 0
        self._keep_showcase_selected = default_run == PACK_ID
        self._fetch = {"state": "idle", "started_at_utc": None, "finished_at_utc": None,
                       "message": "Fetch a new forecast from NOAA when connected.", "error": None, "run_id": None}
        initial = self._load(Path(startup).resolve(), "archive" if Path(startup).name == JULY_BENCHMARK else None)
        self._runs = {initial.id: initial}
        self._active = initial
        self._discover(Path(runs_root).resolve() if runs_root else None, benchmark_path)
        if default_run in self._runs:
            self._activate(self._runs[default_run])

    def _load(self, folder, run_id=None):
        with lock_build_directory(folder.parent, shared=True):
            replays, pages = self.loader(folder)
            imerg = read_pack(folder)
        reference = next(iter(replays.values()))
        window = reference.window_status(datetime.now(UTC))
        live = run_id == "live" or "NOMADS" in (reference.rainfall_source or "")
        benchmark = folder.name == JULY_BENCHMARK and not live
        kind = "live" if live else "archive" if window["state"] in ("historical_replay", "archived") else "loaded"
        run_id = PACK_ID if imerg else run_id or ("live" if live else "archive" if kind == "archive" else "loaded")
        start = datetime.fromisoformat(window["start_utc"]).astimezone(IST)
        end = datetime.fromisoformat(window["end_utc"]).astimezone(IST)
        end_label = end.strftime("%H:%M" if start.date() == end.date() else "%d %b %H:%M")
        label = (f"Live GFS · {start:%d %b %Y, %H:%M}–{end_label} IST" if live else
                 PACK_LABEL if imerg else "Jul 2024 Forecast (NOAA GFS)" if benchmark else
                 f"Archive · {start:%d %b %Y %H:%M IST}" if kind == "archive" else
                 f"Loaded forecast · {start:%d %b %H:%M IST}")
        for replay in replays.values():
            replay.reports_db = self.reports_db
        summary = run_summary(run_id, label, kind, replays)
        if live and (ensemble := read_ensemble(folder, summary)) is not None:
            summary["ensemble_summary"] = ensemble
        return RunSnapshot(run_id, label, kind, folder, replays, pages, summary)

    def _discover(self, runs_root, benchmark_path):
        roots = dict.fromkeys(root for root in (runs_root, self.live_root) if root and root.is_dir())
        folders = set()
        for root in roots:
            for directory in (root, root / "archive", root / "imported"):
                if directory.is_dir():
                    folders.update(path.resolve() for path in directory.iterdir()
                                   if path.is_dir() and (path / "kurla.tif").is_file())
        if benchmark_path and (benchmark_path / "pack.json").is_file():
            folders.add(benchmark_path.resolve())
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

    def latest_live_ensemble(self):
        with self._lock:
            latest = self._fetch.get("ensemble_summary")
            if latest is not None:
                return latest
            saved = (run for run in self._runs.values() if run.kind == "live" and run.summary.get("ensemble_summary"))
            newest = max(saved, key=lambda run: run.summary["window_start_utc"], default=None)
            return newest.summary["ensemble_summary"] if newest else None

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
                "live_fetch": self._fetch.copy(),
                "ensemble_summary": active.summary.get("ensemble_summary") or self._fetch.get("ensemble_summary")}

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
                           "message": "Fetching NOAA GFS and Open-Meteo for the three-hour forecast…"}
            self._worker = Thread(target=self._refresh, args=(force, self._selection), daemon=True, name="gfs-refresh")
            self._worker.start()
            return self._fetch.copy()

    def _refresh(self, force, selection):
        start = next_window(datetime.now(UTC))
        loaded, message = None, None
        try:
            folder = self.live_fetcher(self.live_root, force, self._stop)
            if self._stop.is_set():
                return
            loaded = self._load(folder, "live")
            start = datetime.fromisoformat(loaded.summary["window_start_utc"])
        except Exception as error:
            if isinstance(error, LiveFetchError):
                message = str(error)
            elif isinstance(error, OSError):
                message = "Could not load NOAA GFS. Check your connection and try again."
            else:
                logging.exception("Live forecast could not be installed")
                message = "The NOAA GFS run could not be verified. The previous run is still available."
        if self._stop.is_set():
            return
        meteo = {}
        if self.weather_fetcher is not None:
            try:
                meteo = {key: fsum(values) for key, values in self.weather_fetcher(LOCATIONS, start).items()}
            except (OSError, ValueError) as error:
                logging.warning("Open-Meteo refresh failed: %s", error)
        ensemble = summarize_ensemble(start, gfs_totals(loaded, start) if loaded else {}, meteo)
        if loaded is None:
            with self._lock:
                if self._stop.is_set():
                    return
                if meteo:
                    self._finish("partial", "Open-Meteo is available in Audit. The current flood model stays active.",
                                 ensemble_summary=ensemble, error=message)
                else:
                    self._finish("error", message, ensemble_summary=ensemble, error=message)
            return
        loaded = replace(loaded, summary={**loaded.summary, "ensemble_summary": ensemble})
        try:
            write_ensemble(loaded.folder, ensemble)
        except OSError as error:
            logging.warning("Could not save the ensemble comparison: %s", error)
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
            showcase_active = self._keep_showcase_selected and self._active.id == PACK_ID
            if selection == self._selection and not showcase_active:
                self._activate(loaded)
            message = "Live NOAA GFS is ready."
            if showcase_active:
                message += " Select it from the run menu to open it."
            if self.weather_fetcher is not None and ensemble["status"] != "complete":
                message += " The Audit shows partial forecast coverage."
            self._finish("ready", message, run_id="live", ensemble_summary=ensemble)

    def _finish(self, state, message, **fields):
        self._fetch.update(state=state, message=message, finished_at_utc=utc_stamp(datetime.now(UTC)), **fields)

    def close(self):
        self._stop.set()
        with self._lock:
            worker = self._worker
        if worker is not None:
            worker.join(timeout=2)

"""Build the two-date July 2024 IMERG replay pack from public satellite estimates."""

from argparse import ArgumentParser
from datetime import datetime, timedelta
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import quote
from urllib.request import urlopen

import numpy as np

from pravah.cities.city_areas import CITY_AREAS, load_city_terrain
from pravah.forecast.nowcast import lock_build_directory, publish_maps
from pravah.forecast.rainfall import REPLAY_STEPS, STEP_MINUTES, read_imerg_replay
from pravah.model.real_terrain import STUDY_AREAS
from pravah.mobility.routing import IST, utc_stamp
from pravah.paths import IMERG_PACK, dataset_path

PACK_ID = "imerg_monsoon"
PACK_LABEL = "Monsoon Deluge · NASA IMERG Jul 2024"
PACK_PATH = IMERG_PACK
SOURCE = "NASA GPM IMERG Final V07 via NOAA ERDDAP"
ERDDAP = "https://erddap.aoml.noaa.gov/hdb/erddap/griddap/precipitation_2024_v07.csv"
CELLS = {"kurla": (19.05, 72.85), "pune": (18.45, 73.85), "pcmc": (18.55, 73.85)}
STARTS = {key: datetime.fromisoformat(area.replay_start_utc) for key, area in STUDY_AREAS.items()}


def frame_times(pilot):
    return tuple(STARTS[pilot] + timedelta(minutes=i * STEP_MINUTES) for i in range(1, REPLAY_STEPS + 1))


def read_pack(folder):
    path = folder / "pack.json"
    if not path.is_file():
        return False
    manifest = json.loads(path.read_text(encoding="utf-8"))
    expected = {pilot: [utc_stamp(time) for time in frame_times(pilot)] for pilot in STARTS}
    if manifest != {"id": PACK_ID, "source": SOURCE, "valid_times_utc": expected}:
        raise ValueError("The IMERG benchmark manifest has unexpected rainfall windows.")
    return True


def rainfall_file(pilot, directory):
    start = STARTS[pilot]
    path = dataset_path(directory, "imerg", f"{pilot}_imerg_{start.astimezone(IST).date()}.csv")

    def read(csv_path):
        with csv_path.open(newline="", encoding="utf-8") as file:
            return read_imerg_replay(file, start, area_centre=STUDY_AREAS[pilot].centre)

    if path.is_file():
        return path, read(path)
    end = frame_times(pilot)[-2]
    lat, lon = CELLS[pilot]
    query = f"precipitation[({utc_stamp(start)}):1:({utc_stamp(end)})][({lat})][({lon})]"
    with urlopen(ERDDAP + "?" + quote(query, safe=":"), timeout=15) as response:
        content = response.read(65_537)
    if len(content) > 65_536:
        raise ValueError(f"Unexpected IMERG response size for {pilot}.")
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as scratch:
        download = Path(scratch) / path.name
        download.write_bytes(content)
        sample = read(download)
        download.replace(path)
    return path, sample


def build_pack(output, data_dir):
    from pravah.cities.city_nowcast import SOLVER_VERSION, write_city

    output.parent.mkdir(parents=True, exist_ok=True)
    with lock_build_directory(output.parent), TemporaryDirectory(dir=output.parent) as scratch:
        if output.is_symlink() or (output.exists() and not output.is_dir()):
            raise ValueError("Use an ordinary generated directory for the benchmark.")
        staging = Path(scratch) / "products"
        staging.mkdir()
        rain = {pilot: rainfall_file(pilot, data_dir) for pilot in STARTS}
        for pilot, (path, _) in rain.items():
            network = Path("examples", f"{pilot}_illustrative_network.json")
            command = [sys.executable, "-m", "pravah.model.real_terrain", "--area", pilot, "--rainfall", str(path),
                       "--elevation", str(dataset_path(data_dir, "terrain", STUDY_AREAS[pilot].elevation_path.name)),
                       "--roads", str(dataset_path(data_dir, "roads", f"{pilot}_osm_map.json"))]
            for suffix, options in (("", []), ("_network", ["--network", str(network)]),
                                    ("_blocked", ["--network", str(network), "--block-outfalls"])):
                subprocess.run([*command, *options, "--output", str(staging / f"{pilot}{suffix}.tif")],
                               check=True, stdout=subprocess.DEVNULL)
        for area in CITY_AREAS.values():
            terrain = load_city_terrain(area, data_dir)
            path, sample = rain[area.pilot]
            rainfall = np.broadcast_to(np.array(sample.depths_mm)[:, None, None], (REPLAY_STEPS, *terrain.land.shape))
            source = {"name": SOURCE, "file": path.name, "cells": [{"lat": sample.latitude, "lon": sample.longitude}],
                      "method": "One 0.1° satellite rainfall cell applied uniformly across the city grid."}
            write_city(staging, terrain, (rainfall, source), frame_times(area.pilot))
        (staging / "run.json").write_text(json.dumps({"run_id": PACK_ID, "cities": list(CITY_AREAS),
                                                    "solver_version": SOLVER_VERSION}) + "\n", encoding="utf-8")
        manifest = {"id": PACK_ID, "source": SOURCE,
                    "valid_times_utc": {pilot: [utc_stamp(t) for t in frame_times(pilot)] for pilot in STARTS}}
        (staging / "pack.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        publish_maps(staging, output, Path(scratch) / "previous")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=PACK_PATH)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args()
    try:
        build_pack(args.output, args.data_dir)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
    print(f"Built {PACK_LABEL} at {args.output}")


if __name__ == "__main__":
    main()

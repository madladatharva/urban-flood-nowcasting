"""Build three-hour flood forecast maps from NOAA GFS or local rainfall files."""

from argparse import ArgumentParser
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fcntl import LOCK_EX, LOCK_SH, flock
from hashlib import sha256
from html import escape
from io import StringIO
import json
from math import isfinite
import os
from shutil import copy2
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from rasterio.errors import RasterioError

from pravah.model.cell_drivers import DRIVER_SCHEMA_VERSION, driver_path
from pravah.forecast.gfs_forecast import HORIZON_HOURS, ForecastUnavailable, download_forecasts, run_name, save_forecasts, utc_hour
from pravah.model.grid import DEFAULT_SUBSTEP_SECONDS, SOLVER_VERSION
from pravah.forecast.rainfall import RainForecast, read_rain_forecast
from pravah.model.real_terrain import STUDY_AREAS
from pravah.paths import DATA, FORECASTS, dataset_path

IST = ZoneInfo("Asia/Kolkata")


@contextmanager
def lock_build_directory(directory: Path, *, shared=False):
    """Serialize publishers without leaving lock files in the run tree."""
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        flock(descriptor, LOCK_SH if shared else LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def publish_maps(staging: Path, output: Path, backup: Path) -> None:
    if not output.exists():
        staging.rename(output)
        return

    # Keep the run directory and its SQLite database in place. Only replace
    # generated products, writing the manifest last under the publication lock.
    backup.mkdir()
    products = sorted(staging.iterdir(), key=lambda path: (path.name == "run.json", path.name))
    for source in products:
        previous = output / source.name
        if previous.exists() or previous.is_symlink():
            copy2(previous, backup / source.name, follow_symlinks=False)
    published = []
    try:
        for source in products:
            destination = output / source.name
            published.append(destination)
            source.replace(destination)
    except BaseException:
        for destination in reversed(published):
            previous = backup / destination.name
            if previous.exists() or previous.is_symlink():
                previous.replace(destination)
            else:
                destination.unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class ForecastInput:
    rainfall: RainForecast
    document: bytes


def next_window(now: datetime) -> datetime:
    return now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)


def latest_forecast(now: datetime, start: datetime) -> tuple[datetime, dict[str, bytes], dict[str, dict]]:
    cycle = now.replace(hour=now.hour // 6 * 6, minute=0, second=0, microsecond=0)
    for _ in range(4):
        try:
            downloads, forecasts = download_forecasts(cycle, start, available_by=now)
        except ForecastUnavailable:
            cycle -= timedelta(hours=6)
        else:
            return cycle, downloads, forecasts
    raise ForecastUnavailable("None of the four latest NOAA GFS cycles serves the full forecast window yet.")


def load_forecast_inputs(folder: Path) -> dict[str, ForecastInput]:
    inputs = {}
    for area_id in STUDY_AREAS:
        path = folder / f"{area_id}_forecast.json"
        document = path.read_bytes()
        try:
            rainfall = read_rain_forecast(StringIO(document.decode("utf-8")), area_id)
        except ValueError as error:
            raise ValueError(f"{path}: {error}") from error
        inputs[area_id] = ForecastInput(rainfall, document)
    if len({item.rainfall.start_utc for item in inputs.values()}) != 1:
        raise ValueError("All three pilot forecasts must cover the same three-hour window.")
    return inputs


def imported_run_name(inputs: dict[str, ForecastInput]) -> str:
    start = next(iter(inputs.values())).rainfall.start_utc
    payload = b"\0".join(inputs[area_id].document for area_id in STUDY_AREAS)
    digest = sha256(payload).hexdigest()[:12]
    return f"{start:%Y%m%dT%H%M%SZ}_{digest}"


def write_index(
    folder: Path, inputs: dict[str, ForecastInput], *, cycle: datetime | None, archive: bool,
    compare_drainage: bool, compare_blockage: bool,
) -> None:
    start = next(iter(inputs.values())).rainfall.start_utc
    end = start + timedelta(hours=HORIZON_HOURS)
    window = f"{start.astimezone(IST):%d %b %Y, %H:%M} to {end.astimezone(IST):%d %b %Y, %H:%M} IST"
    entries = []
    for area_id, area in STUDY_AREAS.items():
        rainfall = inputs[area_id].rainfall
        rain = sum(rainfall.depths_mm)
        source = f" · {escape(rainfall.source)}" if cycle is None else ""
        entries.append(f'<li><a href="{area_id}.html">{escape(area.name)}</a> · {rain:g} mm forecast rain{source}</li>')
    links = "\n".join(entries)
    title = "Archived three-hour flood forecast maps" if archive else "Three-hour flood forecast maps"
    model_cycle = f"<p>Rain source is NOAA GFS ({cycle:%d %b %Y, %H:%M} UTC model cycle).</p>" if cycle else ""
    comparison = ""
    if compare_blockage:
        comparison = "<p>Use the drainage selector to compare no drains, an open network, and blocked outfalls.</p>"
    elif compare_drainage:
        comparison = "<p>Use each map’s drain toggle to compare the same rain with an illustrative pipe network.</p>"
    (folder / "index.html").write_text(
        f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
  <style>
    body {{ max-width: 42rem; margin: 3rem auto; padding: 0 1rem; font: 1rem/1.6 system-ui, sans-serif; }}
    h1 {{ line-height: 1.2; }}
  </style>
</head>
<body>
  <main>
    <h1>{title}</h1>
    <p>{window}</p>
    {model_cycle}
    <ul>
      {links}
    </ul>
    {comparison}
    <p>Each map covers a 900 m square and shows simulated surface water from forecast rain.</p>
  </main>
</body>
</html>
""",
        encoding="utf-8",
    )


def build_maps(
    output: Path, inputs: dict[str, ForecastInput], *, cycle: datetime | None = None,
    archive: bool = False, compare_drainage: bool = False, compare_blockage: bool = False,
    force: bool = False, substep_seconds: float = DEFAULT_SUBSTEP_SECONDS,
) -> Path:
    if not isfinite(substep_seconds) or substep_seconds <= 0:
        raise ValueError("substep_seconds must be finite and greater than zero.")
    compare_drainage = compare_drainage or compare_blockage
    expected = ["index.html"]
    for area_id in STUDY_AREAS:
        expected.extend((f"{area_id}.tif", f"{area_id}.html"))
        if compare_drainage:
            expected.append(f"{area_id}_network.tif")
        if compare_blockage:
            expected.append(f"{area_id}_blocked.tif")

    required_maps = tuple(expected)
    expected += [driver_path(Path(name)).name for name in required_maps if name.endswith(".tif")]
    manifest = {
        "solver_version": SOLVER_VERSION,
        "driver_schema_version": DRIVER_SCHEMA_VERSION,
        "substep_seconds": substep_seconds,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with lock_build_directory(output.parent), TemporaryDirectory(dir=output.parent) as scratch:
        if output.is_symlink() or (output.exists() and not output.is_dir()):
            raise ValueError(f"Expected a generated forecast directory at {output}.")
        if output.exists() and not force:
            if not all((output / name).is_file() for name in required_maps):
                raise ValueError(f"An incomplete forecast folder exists at {output}. Use --force to replace it.")
            metadata = output / "run.json"
            if metadata.is_file():
                try:
                    current = json.loads(metadata.read_text(encoding="utf-8"))
                except ValueError:
                    current = None
                if current == manifest and all((output / name).is_file() for name in expected):
                    return output / "index.html"
        staging = Path(scratch) / "maps"
        staging.mkdir()
        # Run every scenario from the same bytes we validated, even if a feed updates during the run.
        for area_id in STUDY_AREAS:
            rainfall = Path(scratch) / f"{area_id}_forecast.json"
            rainfall.write_bytes(inputs[area_id].document)
            depth = staging / f"{area_id}.tif"
            roads = dataset_path(DATA, "roads", f"{area_id}_osm_map.json")
            road_args = []
            if roads.is_file():
                snapshot = Path(scratch) / roads.name
                snapshot.write_bytes(roads.read_bytes())
                road_args = ["--roads", str(snapshot)]
            terrain = [sys.executable, "-B", "-m", "pravah.model.real_terrain", "--area", area_id, "--forecast", str(rainfall),
                       "--substep-seconds", str(substep_seconds), *road_args]
            subprocess.run([*terrain, "--output", str(depth)], check=True, stdout=subprocess.DEVNULL)
            compare_args = []
            if compare_drainage:
                network = Path("examples", f"{area_id}_illustrative_network.json")
                network_depth = staging / f"{area_id}_network.tif"
                subprocess.run(
                    [*terrain, "--network", str(network), "--output", str(network_depth)],
                    check=True, stdout=subprocess.DEVNULL,
                )
                compare_args = ["--compare-replay", str(network_depth)]
                if compare_blockage:
                    blocked_depth = staging / f"{area_id}_blocked.tif"
                    subprocess.run(
                        [*terrain, "--network", str(network), "--block-outfalls", "--output", str(blocked_depth)],
                        check=True, stdout=subprocess.DEVNULL,
                    )
                    compare_args.extend(("--blocked-replay", str(blocked_depth)))
            subprocess.run(
                [sys.executable, "-B", "-m", "pravah.server.replay_map", "--area", area_id, "--replay", str(depth), *compare_args,
                 "--output", str(staging / f"{area_id}.html"), *road_args],
                check=True, stdout=subprocess.DEVNULL,
            )
        write_index(staging, inputs, cycle=cycle, archive=archive,
                    compare_drainage=compare_drainage, compare_blockage=compare_blockage)
        if not all((staging / name).is_file() for name in expected):
            raise ValueError("The forecast build did not generate all expected products.")
        (staging / "run.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        publish_maps(staging, output, Path(scratch) / "previous")
    return output / "index.html"


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--cycle-utc", type=utc_hour, help="Model run to replay from the NOAA archive")
    parser.add_argument("--start-utc", type=utc_hour, help="First hour of the archive forecast window")
    parser.add_argument("--forecast-dir", type=Path, help="Use three local <area>_forecast.json files in place of GFS")
    parser.add_argument("--compare-drainage", action="store_true", help="Add an illustrative pipe-network scenario")
    parser.add_argument("--compare-blockage", action="store_true", help="Compare no drains, open drains, and blocked outfalls")
    parser.add_argument("--force", action="store_true", help="Rebuild and replace the generated forecast folder")
    parser.add_argument("--substep-seconds", type=float, default=DEFAULT_SUBSTEP_SECONDS, help="Maximum solver substep")
    parser.add_argument("--output-root", type=Path, help="Override the parent directory for generated forecast runs")
    args = parser.parse_args()
    archive = args.cycle_utc is not None
    if archive != (args.start_utc is not None):
        parser.error("Supply --cycle-utc and --start-utc together to replay an archived forecast.")
    if args.forecast_dir and archive:
        parser.error("Choose either --forecast-dir or the NOAA cycle and start timestamps.")
    try:
        for elevation in {area.elevation_path for area in STUDY_AREAS.values()}:
            if not elevation.is_file():
                raise FileNotFoundError(f"Missing elevation tile {elevation}. See the README for downloads.")
        output = args.output_root or (FORECASTS if archive or args.forecast_dir else FORECASTS / "live")
        if args.forecast_dir:
            cycle = None
            inputs = load_forecast_inputs(args.forecast_dir)
            output /= "imported"
            name = imported_run_name(inputs)
        else:
            if archive:
                cycle, start = args.cycle_utc, args.start_utc
                downloads, forecasts = download_forecasts(cycle, start, archive=True)
                output /= "archive"
            else:
                now = datetime.now(UTC)
                start = next_window(now)
                cycle, downloads, forecasts = latest_forecast(now, start)
            forecast_dir = save_forecasts(cycle, start, downloads, forecasts, archive=archive)
            inputs = load_forecast_inputs(forecast_dir)
            name = run_name(cycle, start)
        if args.compare_blockage:
            name += "_blockage"
        elif args.compare_drainage:
            name += "_drainage"
        index = build_maps(
            output / name, inputs, cycle=cycle, archive=archive, compare_drainage=args.compare_drainage,
            compare_blockage=args.compare_blockage, force=args.force, substep_seconds=args.substep_seconds,
        )
    except subprocess.CalledProcessError as error:
        module = error.cmd[error.cmd.index("-m") + 1]
        area = error.cmd[error.cmd.index("--area") + 1]
        parser.error(f"{module} could not build the map for {area}.")
    except (OSError, RasterioError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(f"Open {index} to see all three forecast maps.")


if __name__ == "__main__":
    main()

"""Build three-hour flood forecast maps from NOAA GFS or local rainfall files."""

from argparse import ArgumentParser
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from errno import EEXIST, ENOTEMPTY
from hashlib import sha256
from html import escape
from io import StringIO
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from rasterio.errors import RasterioError

from gfs_forecast import HORIZON_HOURS, ForecastUnavailable, download_forecasts, run_name, save_forecasts, utc_hour
from rainfall import RainForecast, read_rain_forecast
from real_terrain import STUDY_AREAS

IST = ZoneInfo("Asia/Kolkata")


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
) -> Path:
    compare_drainage = compare_drainage or compare_blockage
    expected = ["index.html"]
    for area_id in STUDY_AREAS:
        expected.extend((f"{area_id}.tif", f"{area_id}.html"))
        if compare_drainage:
            expected.append(f"{area_id}_network.tif")
        if compare_blockage:
            expected.append(f"{area_id}_blocked.tif")

    if all((output / name).is_file() for name in expected):
        return output / "index.html"
    if output.exists():
        raise ValueError(f"An incomplete forecast folder already exists at {output}.")

    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as scratch:
        staging = Path(scratch) / "maps"
        staging.mkdir()
        # Run every scenario from the same bytes we validated, even if a feed updates during the run.
        for area_id in STUDY_AREAS:
            rainfall = Path(scratch) / f"{area_id}_forecast.json"
            rainfall.write_bytes(inputs[area_id].document)
            depth = staging / f"{area_id}.tif"
            roads = Path("data", f"{area_id}_osm_map.json")
            road_args = ["--roads", str(roads)] if roads.is_file() else []
            terrain = [sys.executable, "-B", "real_terrain.py", "--area", area_id,
                       "--forecast", str(rainfall)]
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
                [sys.executable, "-B", "replay_map.py", "--area", area_id, "--replay", str(depth), *compare_args,
                 "--output", str(staging / f"{area_id}.html"), *road_args],
                check=True, stdout=subprocess.DEVNULL,
            )
        write_index(staging, inputs, cycle=cycle, archive=archive,
                    compare_drainage=compare_drainage, compare_blockage=compare_blockage)
        try:
            staging.rename(output)
        except OSError as error:
            if error.errno not in (EEXIST, ENOTEMPTY) or not all((output / name).is_file() for name in expected):
                raise
    return output / "index.html"


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--cycle-utc", type=utc_hour, help="Model run to replay from the NOAA archive")
    parser.add_argument("--start-utc", type=utc_hour, help="First hour of the archive forecast window")
    parser.add_argument("--forecast-dir", type=Path, help="Use three local <area>_forecast.json files in place of GFS")
    parser.add_argument("--compare-drainage", action="store_true", help="Add an illustrative pipe-network scenario")
    parser.add_argument("--compare-blockage", action="store_true", help="Compare no drains, open drains, and blocked outfalls")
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
        output = Path("outputs", "nowcasts")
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
            compare_blockage=args.compare_blockage,
        )
    except subprocess.CalledProcessError as error:
        parser.error(f"{error.cmd[2]} could not build the map for {error.cmd[4]}.")
    except (OSError, RasterioError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(f"Open {index} to see all three forecast maps.")


if __name__ == "__main__":
    main()

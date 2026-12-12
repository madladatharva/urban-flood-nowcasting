"""Download NOAA GFS surface precipitation and prepare three-hour pilot forecasts."""

from argparse import ArgumentParser, ArgumentTypeError
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from itertools import pairwise
import json
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from rasterio.errors import RasterioError
from rasterio.io import MemoryFile
from rasterio.windows import Window

from pravah.forecast.rainfall import REPLAY_STEPS, STEP_MINUTES
from pravah.model.real_terrain import STUDY_AREAS

NOMADS = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl"
ARCHIVE = "https://noaa-gfs-bdp-pds.s3.amazonaws.com"
HORIZON_HOURS = REPLAY_STEPS * STEP_MINUTES // 60
Sample = tuple[float, float, float]  # Longitude, latitude and accumulated rain in mm.


class ForecastUnavailable(ValueError):
    """NOAA has not made all the requested layers available."""


def accumulation_bands(grid, cycle, valid):
    if grid.driver != "GRIB" or grid.crs is None or not grid.crs.is_geographic or grid.res != (0.25, 0.25):
        raise ValueError("Expected the regular NOAA GFS 0.25° geographic grid.")
    bands = []
    for band in grid.indexes:
        tags = grid.tags(band)
        if (
            tags.get("GRIB_ELEMENT", "").startswith("APCP")
            and tags.get("GRIB_SHORT_NAME") == "0-SFC"
            and tags.get("GRIB_UNIT") == "[kg/(m^2)]"
            and tags.get("GRIB_FORECAST_SECONDS") == "0"
            and tags.get("GRIB_REF_TIME") == str(int(cycle.timestamp()))
            and tags.get("GRIB_VALID_TIME") == str(int(valid.timestamp()))
        ):
            bands.append(band)
    if not bands:
        raise ValueError(f"No surface precipitation accumulated from the requested GFS cycle to {valid.isoformat()}.")
    return bands


def read_accumulation(data: bytes, cycle: datetime, valid: datetime, *, centres=None) -> dict[str, Sample]:
    """Sample the cycle's accumulation at specified longitude/latitude centres."""
    if centres is None:
        centres = {key: area.centre for key, area in STUDY_AREAS.items()}
    with MemoryFile(data) as memory, memory.open() as grid:
        bands = accumulation_bands(grid, cycle, valid)

        samples = {}
        for area_id, centre in centres.items():
            row, column = grid.index(*centre)
            if not (0 <= row < grid.height and 0 <= column < grid.width):
                raise ValueError(f"The GFS subset does not cover {area_id}.")
            values = grid.read(bands, window=Window(column, row, 1, 1), masked=True).ravel()
            if values.count() != len(bands) or any(not isfinite(value) or value < 0 for value in values):
                raise ValueError(f"GFS precipitation is missing or invalid at {area_id}.")
            if any(value != values[0] for value in values):
                raise ValueError(f"Duplicate GFS accumulations disagree at {area_id}.")
            longitude, latitude = grid.xy(row, column)
            samples[area_id] = (longitude, latitude, float(values[0]))
        return samples


def pilot_forecast(
    area_id: str, samples: list[Sample], cycle: datetime, issued: datetime, start: datetime,
    *, archive: bool = False,
) -> dict:
    if issued > start:
        raise ValueError("The requested GFS layers reached the archive after the forecast window started.")
    if len(samples) != HORIZON_HOURS + 1:
        raise ValueError("The forecast needs an accumulation at the start and at the end of each hour.")
    longitude, latitude, _ = samples[0]
    if any(sample[:2] != (longitude, latitude) for sample in samples):
        raise ValueError(f"The GFS grid cell changed during the forecast for {area_id}.")

    intervals = []
    for before, after in zip(samples, samples[1:]):
        hourly_mm = after[2] - before[2]  # 1 kg/m² of liquid water is 1 mm of depth.
        if hourly_mm < 0:
            raise ValueError(f"The GFS precipitation accumulation decreased for {area_id}.")
        for _ in range(2):
            begins = start + timedelta(minutes=STEP_MINUTES * len(intervals))
            intervals.append({"start_utc": begins.isoformat(), "rain_mm": hourly_mm / 2})
    provider = "the NOAA public archive" if archive else "NOMADS"
    return {
        "area": area_id,
        "source": (
            f"NOAA GFS 0.25° via {provider}. Grid centre {latitude:.2f}° N, {longitude:.2f}° E. "
            "Hourly totals split evenly. Issue time is NOAA's archive availability."
        ),
        "issued_at_utc": issued.isoformat(),
        "model_initialized_at_utc": cycle.isoformat(),
        "intervals": intervals,
    }


def utc_hour(raw: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as error:
        raise ArgumentTypeError("Supply an ISO timestamp with a UTC offset.") from error
    if parsed.utcoffset() is None:
        raise ArgumentTypeError("Supply a timestamp with a UTC offset.")
    utc = parsed.astimezone(UTC)
    if utc.minute or utc.second or utc.microsecond:
        raise ArgumentTypeError("Select a whole UTC hour.")
    return utc


def _open_layer(request: str | Request, timeout: int):
    try:
        return urlopen(request, timeout=timeout)
    except HTTPError as error:
        if error.code in (403, 404):
            error.close()
            raise ForecastUnavailable(f"NOAA layer unavailable (HTTP {error.code}): {error.url}") from error
        raise


def accumulation_ranges(inventory: str, cycle: datetime, lead: int) -> list[tuple[int, int]]:
    """Read the precipitation message locations from NOAA's GRIB inventory."""
    target = [f"d={cycle:%Y%m%d%H}", "APCP", "surface", f"0-{lead} hour acc fcst"]
    ranges = []
    records = (line.split(":") for line in inventory.splitlines() if line.strip())
    for record, following in pairwise(records):
        if record[2:6] == target:
            first, after = int(record[1]), int(following[1])
            if first < 0 or not 0 < after - first <= 4_000_000:
                raise ValueError("NOAA archive index gave an invalid precipitation message range.")
            ranges.append((first, after - 1))
    if not ranges:
        raise ValueError(f"No cycle-to-hour-{lead} surface precipitation in the NOAA archive index.")
    return ranges


def _archived_accumulation(url: str, cycle: datetime, lead: int) -> bytes:
    with _open_layer(url + ".idx", timeout=25) as response:
        inventory = response.read(250_001)
    if len(inventory) > 250_000:
        raise ValueError("The NOAA archive index exceeded the expected size.")

    messages = []
    for first, last in accumulation_ranges(inventory.decode("ascii"), cycle, lead):
        request = Request(url, headers={"Range": f"bytes={first}-{last}"})
        length = last - first + 1
        with _open_layer(request, timeout=25) as response:
            if response.status != 206 or not response.headers.get("Content-Range", "").startswith(
                f"bytes {first}-{last}/"
            ):
                raise ValueError("The NOAA archive did not return the requested precipitation range.")
            data = response.read(length + 1)
        if len(data) != length:
            raise ValueError("The NOAA archive returned an incomplete precipitation message.")
        messages.append(data)
    return b"".join(messages)


def _nomads_accumulation(directory: str, filename: str) -> bytes:
    longitudes, latitudes = zip(*(area.centre for area in STUDY_AREAS.values()))
    query = urlencode({
        "file": filename, "var_APCP": "on", "lev_surface": "on", "subregion": "",
        "dir": "/" + directory,
        "leftlon": min(longitudes) - 0.25, "rightlon": max(longitudes) + 0.25,
        "bottomlat": min(latitudes) - 0.25, "toplat": max(latitudes) + 0.25,
    })
    with _open_layer(f"{NOMADS}?{query}", timeout=25) as response:
        data = response.read(1_000_001)
    if len(data) > 1_000_000:
        raise ValueError("The NOAA response was larger than the requested regional subset.")
    return data


def download_forecasts(
    cycle: datetime, start: datetime, *, available_by: datetime | None = None, archive: bool = False,
) -> tuple[dict[str, bytes], dict[str, dict]]:
    first_lead, remainder = divmod(start - cycle, timedelta(hours=1))
    if cycle.hour % 6 or cycle.minute or cycle.second or cycle.microsecond or remainder or not (
        1 <= first_lead <= 120 - HORIZON_HOURS
    ):
        raise ValueError("Choose a GFS cycle at 00, 06, 12 or 18 UTC and a window within its first 120 hours.")
    directory = f"gfs.{cycle:%Y%m%d}/{cycle:%H}/atmos"
    layers = {
        lead: f"gfs.t{cycle:%H}z.pgrb2.0p25.f{lead:03}"
        for lead in range(first_lead, first_lead + HORIZON_HOURS + 1)
    }
    publications = []
    # Check the final lead first, since it is usually the last layer NOAA publishes.
    for filename in reversed(layers.values()):
        request = Request(f"{ARCHIVE}/{directory}/{filename}", method="HEAD")
        with _open_layer(request, timeout=20) as response:
            publications.append(parsedate_to_datetime(response.headers["Last-Modified"]).astimezone(UTC))
    issued = max(publications)
    if issued > (available_by if available_by is not None else start):
        raise ForecastUnavailable("The requested GFS layers reached the archive after the availability cutoff.")

    downloads = {}
    samples = {area_id: [] for area_id in STUDY_AREAS}
    for lead, filename in layers.items():
        if archive:
            data = _archived_accumulation(f"{ARCHIVE}/{directory}/{filename}", cycle, lead)
        else:
            data = _nomads_accumulation(directory, filename)
        valid = cycle + timedelta(hours=lead)
        for area_id, value in read_accumulation(data, cycle, valid).items():
            samples[area_id].append(value)
        downloads[filename + ".grib2"] = data
    forecasts = {
        area_id: pilot_forecast(area_id, samples[area_id], cycle, issued, start, archive=archive)
        for area_id in STUDY_AREAS
    }
    return downloads, forecasts


def run_name(cycle: datetime, start: datetime) -> str:
    return f"{cycle:%Y%m%dT%HZ}_{start:%Y%m%dT%HZ}"


def save_forecasts(
    cycle: datetime, start: datetime, downloads: dict[str, bytes], forecasts: dict[str, dict], *, archive: bool = False,
) -> Path:
    output = Path("data", "gfs")
    if archive:
        output /= "archive"
    output /= run_name(cycle, start)
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as scratch:
        staging = Path(scratch)
        for filename, data in downloads.items():
            (staging / filename).write_bytes(data)
        for area_id, forecast in forecasts.items():
            filename = f"{area_id}_forecast.json"
            (staging / filename).write_text(json.dumps(forecast, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for path in sorted(staging.iterdir()):
            path.replace(output / path.name)
    return output


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--cycle-utc", required=True, type=utc_hour, help="Available GFS cycle at 00, 06, 12 or 18 UTC")
    parser.add_argument("--start-utc", required=True, type=utc_hour, help="First hour of the three-hour window")
    args = parser.parse_args()
    try:
        downloads, forecasts = download_forecasts(args.cycle_utc, args.start_utc)
        output = save_forecasts(args.cycle_utc, args.start_utc, downloads, forecasts)
    except (OSError, RasterioError, TypeError, ValueError) as error:
        parser.error(str(error))
    for area_id, forecast in forecasts.items():
        total = sum(slot["rain_mm"] for slot in forecast["intervals"])
        print(f"{area_id}: {total:g} mm in three hours. {output / f'{area_id}_forecast.json'}")


if __name__ == "__main__":
    main()

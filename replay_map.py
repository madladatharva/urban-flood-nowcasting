"""Export the Kurla elevation and historical replay as an offline map."""

from argparse import ArgumentParser
from datetime import datetime, timedelta
import json
from math import isfinite
from pathlib import Path

import numpy as np
import rasterio
from rasterio.errors import RasterioError
from rasterio.transform import xy
from rasterio.warp import transform

from rainfall import REPLAY_STEPS, STEP_MINUTES
from real_terrain import load_study_elevations

TEMPLATE = Path(__file__).with_name("replay_map.template.html")


def _timestamp(tags: dict[str, str], key: str) -> datetime:
    result = datetime.fromisoformat(tags.get(key, ""))
    if result.utcoffset() is None:
        raise ValueError(f"Replay metadata must give a UTC offset for {key}.")
    return result


def map_data(elevation_path: Path, replay_path: Path) -> dict:
    elevations, study_transform = load_study_elevations(elevation_path)
    with rasterio.open(replay_path) as replay:
        if (
            replay.crs is None
            or replay.crs.to_epsg() != 32643
            or replay.shape != elevations.shape
            or not replay.transform.almost_equals(study_transform)
        ):
            raise ValueError("The depth layers must match the extent and projection of the Kurla elevation grid.")
        if replay.count != REPLAY_STEPS or any(unit != "cm" for unit in replay.units):
            raise ValueError("Expected six historical replay depth layers in centimetres.")

        start = _timestamp(replay.tags(), "replay_start_utc")
        frames = []
        for band in replay.indexes:
            tags = replay.tags(band)
            time = _timestamp(tags, "valid_time_utc")
            if time != start + timedelta(minutes=band * STEP_MINUTES):
                raise ValueError(f"The timestamp on layer {band} does not match the expected interval.")
            rain_mm = float(tags.get("rainfall_mm", "nan"))
            depths_cm = replay.read(band, masked=True).filled(np.nan)
            if not isfinite(rain_mm) or rain_mm < 0:
                raise ValueError(f"Layer {band} is missing a valid rainfall amount.")
            if not np.isfinite(depths_cm).all() or (depths_cm < 0).any():
                raise ValueError(f"Layer {band} contains missing or negative depths.")
            frames.append({
                "time": time.isoformat(),
                "rain_mm": rain_mm,
                "depth_cm": depths_cm.astype("float64").round(3).ravel().tolist(),
            })

        rows, columns = np.indices(replay.shape)
        eastings, northings = xy(replay.transform, rows.ravel(), columns.ravel())
        longitudes, latitudes = transform(replay.crs, "EPSG:4326", eastings, northings)
        return {
            "start": start.isoformat(),
            "rows": replay.height,
            "columns": replay.width,
            "cell_size_m": replay.res[0],
            "coordinates": [[round(lat, 5), round(lon, 5)] for lat, lon in zip(latitudes, longitudes)],
            "elevation_m": elevations.astype("float64").round(2).ravel().tolist(),
            "frames": frames,
        }


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--elevation", type=Path, default=Path("data/kurla_copernicus.tif"))
    parser.add_argument("--replay", type=Path, default=Path("outputs/kurla_replay_depth.tif"))
    parser.add_argument("--output", type=Path, default=Path("outputs/kurla_replay_map.html"))
    args = parser.parse_args()
    protected = (args.elevation, args.replay, TEMPLATE)
    if any(args.output.resolve() == path.resolve() for path in protected):
        parser.error("The map output must differ from its inputs.")
    try:
        data = map_data(args.elevation, args.replay)
        template = TEMPLATE.read_text(encoding="utf-8")
        encoded = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(template.replace("__REPLAY_DATA__", encoded, 1), encoding="utf-8")
    except (OSError, RasterioError, ValueError) as error:
        parser.error(str(error))
    print(f"Open {args.output} in a browser to view the six replay layers.")


if __name__ == "__main__":
    main()

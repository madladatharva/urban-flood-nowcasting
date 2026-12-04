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
from roads import read_osm, road_layer
from routing import build_road_graph, route_comparison

TEMPLATE = Path(__file__).with_name("replay_map.template.html")
ROUTE_PICKER = Path(__file__).with_name("replay_route_picker.js")


def _timestamp(tags: dict[str, str], key: str) -> datetime:
    result = datetime.fromisoformat(tags.get(key, ""))
    if result.utcoffset() is None:
        raise ValueError(f"Replay metadata must give a UTC offset for {key}.")
    return result


def read_replay(path: Path, shape: tuple[int, int], study_transform) -> dict:
    with rasterio.open(path) as replay:
        if (
            replay.crs is None
            or replay.crs.to_epsg() != 32643
            or replay.shape != shape
            or not replay.transform.almost_equals(study_transform)
        ):
            raise ValueError("The depth layers must match the extent and projection of the Kurla elevation grid.")
        if replay.count != REPLAY_STEPS or any(unit != "cm" for unit in replay.units):
            raise ValueError("Expected six historical replay depth layers in centimetres.")

        metadata = replay.tags()
        start = _timestamp(metadata, "replay_start_utc")
        inlets = json.loads(metadata.get("inlets", "[]"))
        if not isinstance(inlets, list) or any(
            not isinstance(inlet, dict)
            or type(inlet.get("row")) is not int
            or type(inlet.get("column")) is not int
            or not 0 <= inlet["row"] < shape[0]
            or not 0 <= inlet["column"] < shape[1]
            for inlet in inlets
        ):
            raise ValueError("The replay contains invalid inlet positions.")
        drainage_kind = metadata.get("drainage_kind", "inlets" if inlets else "none")
        pipes = json.loads(metadata.get("pipes", "[]"))
        if not isinstance(pipes, list) or any(
            not isinstance(pipe, dict)
            or type(pipe.get("source")) is not int
            or not 0 <= pipe["source"] < len(inlets)
            or "target" not in pipe
            or (pipe["target"] is not None and (
                type(pipe["target"]) is not int or not 0 <= pipe["target"] < len(inlets)
            ))
            for pipe in pipes
        ):
            raise ValueError("The replay contains invalid pipe connections.")
        frames = []
        for band in replay.indexes:
            tags = replay.tags(band)
            time = _timestamp(tags, "valid_time_utc")
            if time != start + timedelta(minutes=band * STEP_MINUTES):
                raise ValueError(f"The timestamp on layer {band} does not match the expected interval.")
            rain_mm = float(tags.get("rainfall_mm", "nan"))
            drained_l = float(tags.get("drained_l", "nan" if inlets else "0"))
            network_default = "nan" if drainage_kind == "network" else "0"
            network_stored_l = float(tags.get("network_stored_l", network_default))
            overflow_l = float(tags.get("overflow_l", network_default))
            depths_cm = replay.read(band, masked=True).filled(np.nan)
            if not isfinite(rain_mm) or rain_mm < 0:
                raise ValueError(f"Layer {band} is missing a valid rainfall amount.")
            if any(not isfinite(volume) or volume < 0 for volume in (drained_l, network_stored_l, overflow_l)):
                raise ValueError(f"Layer {band} is missing a valid drainage volume.")
            if not np.isfinite(depths_cm).all() or (depths_cm < 0).any():
                raise ValueError(f"Layer {band} contains missing or negative depths.")
            frames.append({
                "time": time.isoformat(),
                "rain_mm": rain_mm,
                "drained_l": drained_l,
                "network_stored_l": network_stored_l,
                "overflow_l": overflow_l,
                "depth_cm": depths_cm.astype("float64").round(3).ravel().tolist(),
            })

        return {
            "start": start.isoformat(),
            "forcing": [
                metadata.get(key) for key in (
                    "rainfall_source", "rainfall_cell_latitude", "rainfall_cell_longitude"
                )
            ],
            "inlets": inlets,
            "pipes": pipes,
            "drainage_kind": drainage_kind,
            "frames": frames,
        }


def validate_replay_comparison(baseline: dict, comparison: dict) -> None:
    if baseline["inlets"] or not comparison["inlets"]:
        raise ValueError("A comparison needs a baseline with no drains and a replay with inlets.")
    if (
        comparison["forcing"] != baseline["forcing"]
        or comparison["start"] != baseline["start"]
        or any(
            first["rain_mm"] != second["rain_mm"]
            for first, second in zip(baseline["frames"], comparison["frames"])
        )
    ):
        raise ValueError("The baseline and comparison must use the same rainfall and times.")


def map_data(
    elevation_path: Path,
    replay_path: Path,
    comparison_path: Path | None = None,
    roads_path: Path | None = None,
    route_nodes: tuple[int, int] | None = None,
) -> dict:
    elevations, study_transform = load_study_elevations(elevation_path)
    baseline = read_replay(replay_path, elevations.shape, study_transform)
    rows, columns = np.indices(elevations.shape)
    eastings, northings = xy(study_transform, rows.ravel(), columns.ravel())
    longitudes, latitudes = transform("EPSG:32643", "EPSG:4326", eastings, northings)
    data = {
        "start": baseline["start"],
        "inlets": baseline["inlets"],
        "pipes": baseline["pipes"],
        "drainage_kind": baseline["drainage_kind"],
        "frames": baseline["frames"],
        "rows": elevations.shape[0],
        "columns": elevations.shape[1],
        "cell_size_m": study_transform.a,
        "coordinates": [[round(lat, 5), round(lon, 5)] for lat, lon in zip(latitudes, longitudes)],
        "elevation_m": elevations.astype("float64").round(2).ravel().tolist(),
    }
    if comparison_path:
        comparison = read_replay(comparison_path, elevations.shape, study_transform)
        validate_replay_comparison(baseline, comparison)
        data["comparison"] = {
            key: comparison[key] for key in ("inlets", "pipes", "drainage_kind", "frames")
        }
    if roads_path:
        with roads_path.open(encoding="utf-8") as source:
            data["roads"] = road_layer(
                source, crs="EPSG:32643", grid_transform=study_transform, shape=elevations.shape
            )
    if route_nodes:
        if roads_path is None:
            raise ValueError("A route comparison needs OpenStreetMap road data.")
        with roads_path.open(encoding="utf-8") as source:
            graph = build_road_graph(
                read_osm(source), crs="EPSG:32643", grid_transform=study_transform, shape=elevations.shape
            )
        scenarios = [data["frames"]]
        if "comparison" in data:
            scenarios.append(data["comparison"]["frames"])
        data["routes"] = route_comparison(graph, *route_nodes, scenarios)
    return data


def render_map_html(data: dict) -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    script = ROUTE_PICKER.read_text(encoding="utf-8") if data.get("live_routes") else ""
    encoded = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    return template.replace("__ROUTE_PICKER_JS__", script, 1).replace("__REPLAY_DATA__", encoded, 1)


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--elevation", type=Path, default=Path("data/kurla_copernicus.tif"))
    parser.add_argument("--replay", type=Path, default=Path("outputs/kurla_replay_depth.tif"))
    parser.add_argument("--compare-replay", type=Path, help="Replay GeoTIFF with drainage enabled")
    parser.add_argument("--roads", type=Path, help="OpenStreetMap map extract in JSON format")
    parser.add_argument("--route", type=int, nargs=2, metavar=("START_NODE", "END_NODE"),
                        help="Compare routes between two OpenStreetMap road node IDs")
    parser.add_argument("--output", type=Path, help="Path for the resulting offline map")
    args = parser.parse_args()
    default_output = "kurla_replay_map.html"
    if args.route:
        default_output = "kurla_route_comparison.html"
    elif args.roads:
        default_output = "kurla_road_screening.html"
    elif args.compare_replay:
        default_output = "kurla_drainage_comparison.html"
    output_path = args.output or Path("outputs", default_output)
    protected = (args.elevation, args.replay, args.compare_replay, args.roads, TEMPLATE, ROUTE_PICKER)
    if any(path and output_path.resolve() == path.resolve() for path in protected):
        parser.error("The map output must differ from its inputs.")
    try:
        data = map_data(args.elevation, args.replay, args.compare_replay, args.roads,
                        tuple(args.route) if args.route else None)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(render_map_html(data), encoding="utf-8")
    except (OSError, RasterioError, ValueError) as error:
        parser.error(str(error))
    print(f"Open {output_path} in a browser to view the replay.")


if __name__ == "__main__":
    main()

"""Export a pilot's terrain and timed flood depths as an offline map."""

from argparse import ArgumentParser
from datetime import datetime, timedelta
from html import escape
import json
from math import isfinite
from pathlib import Path

import numpy as np
import rasterio
from rasterio.errors import RasterioError
from rasterio.transform import xy
from rasterio.warp import transform

from rainfall import REPLAY_STEPS, STEP_MINUTES
from real_terrain import (
    DEFAULT_STUDY_AREA, STUDY_AREAS, STUDY_CRS, StudyArea, add_area_argument, load_study_elevations,
)
from roads import read_osm, road_layer
from routing import build_road_graph, route_comparison
from validate_replay import evaluate_replay, read_observations

TEMPLATE = Path(__file__).with_name("replay_map.template.html")
STYLE = Path(__file__).with_name("replay_map.css")
ROUTE_PICKER = Path(__file__).with_name("replay_route_picker.js")


def _timestamp(tags: dict[str, str], key: str) -> datetime:
    result = datetime.fromisoformat(tags.get(key, ""))
    if result.utcoffset() is None:
        raise ValueError(f"Replay metadata must give a UTC offset for {key}.")
    return result


def read_replay(
    path: Path, shape: tuple[int, int], study_transform, *, area: StudyArea = DEFAULT_STUDY_AREA,
) -> dict:
    with rasterio.open(path) as replay:
        if (
            replay.crs is None
            or replay.crs != STUDY_CRS
            or replay.shape != shape
            or not replay.transform.almost_equals(study_transform)
        ):
            raise ValueError(f"The depth layers must match the extent and projection of {area.name}.")
        if replay.count != REPLAY_STEPS or any(unit != "cm" for unit in replay.units):
            raise ValueError("Expected six timed depth layers in centimetres.")

        metadata = replay.tags()
        start = _timestamp(metadata, "replay_start_utc")
        forecast_issued_at = None
        model_initialized_at = None
        rainfall_source = metadata.get("rainfall_source")
        if "forecast_issued_at_utc" in metadata:
            issued = _timestamp(metadata, "forecast_issued_at_utc")
            if issued > start or not rainfall_source or not rainfall_source.strip():
                raise ValueError("A forecast needs a rainfall source and an issue time at or before its start.")
            forecast_issued_at = issued.isoformat()
            if "model_initialized_at_utc" in metadata:
                initialized = _timestamp(metadata, "model_initialized_at_utc")
                if initialized > issued:
                    raise ValueError("Forecast model initialization must be at or before the issue time.")
                model_initialized_at = initialized.isoformat()
        inflow_source = metadata.get("upstream_inflow_source")
        outlet_source = metadata.get("downstream_outlet_source")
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
            upstream_l = float(tags.get("upstream_l", "nan" if inflow_source else "0"))
            downstream_l = float(tags.get("downstream_l", "nan" if outlet_source else "0"))
            drained_l = float(tags.get("drained_l", "nan" if inlets else "0"))
            network_default = "nan" if drainage_kind == "network" else "0"
            network_stored_l = float(tags.get("network_stored_l", network_default))
            overflow_l = float(tags.get("overflow_l", network_default))
            depths_cm = replay.read(band, masked=True).filled(np.nan)
            if not isfinite(rain_mm) or rain_mm < 0:
                raise ValueError(f"Layer {band} is missing a valid rainfall amount.")
            if not isfinite(upstream_l) or upstream_l < 0 or (upstream_l > 0 and not inflow_source):
                raise ValueError(f"Layer {band} needs a valid upstream volume and its source.")
            if not isfinite(downstream_l) or downstream_l < 0 or (downstream_l > 0 and not outlet_source):
                raise ValueError(f"Layer {band} needs a valid downstream volume and its outlet source.")
            if any(not isfinite(volume) or volume < 0 for volume in (drained_l, network_stored_l, overflow_l)):
                raise ValueError(f"Layer {band} is missing a valid drainage volume.")
            if not np.isfinite(depths_cm).all() or (depths_cm < 0).any():
                raise ValueError(f"Layer {band} contains missing or negative depths.")
            frames.append({
                "time": time.isoformat(),
                "rain_mm": rain_mm,
                "upstream_l": upstream_l,
                "downstream_l": downstream_l,
                "drained_l": drained_l,
                "network_stored_l": network_stored_l,
                "overflow_l": overflow_l,
                "depth_cm": depths_cm.astype("float64").round(3).ravel().tolist(),
            })

        return {
            "start": start.isoformat(),
            "forecast_issued_at_utc": forecast_issued_at,
            "model_initialized_at_utc": model_initialized_at,
            "rainfall_source": rainfall_source,
            "upstream_inflow_source": inflow_source,
            "upstream_inflow_entries": metadata.get("upstream_inflow_entries", "[]"),
            "downstream_outlet_source": outlet_source,
            "downstream_outlets": metadata.get("downstream_outlets", "[]"),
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
        or comparison["forecast_issued_at_utc"] != baseline["forecast_issued_at_utc"]
        or comparison["model_initialized_at_utc"] != baseline["model_initialized_at_utc"]
        or comparison["start"] != baseline["start"]
        or any(
            first["rain_mm"] != second["rain_mm"]
            for first, second in zip(baseline["frames"], comparison["frames"])
        )
    ):
        raise ValueError("The baseline and comparison must use the same rainfall and times.")
    if (
        comparison["upstream_inflow_source"] != baseline["upstream_inflow_source"]
        or comparison["upstream_inflow_entries"] != baseline["upstream_inflow_entries"]
        or any(
            first["upstream_l"] != second["upstream_l"]
            for first, second in zip(baseline["frames"], comparison["frames"])
        )
    ):
        raise ValueError("A drainage comparison must use the same upstream inflow in both runs.")
    if (
        comparison["downstream_outlet_source"] != baseline["downstream_outlet_source"]
        or comparison["downstream_outlets"] != baseline["downstream_outlets"]
    ):
        raise ValueError("A drainage comparison must use the same downstream outlet settings in both runs.")


def read_drainage_comparisons(
    baseline: dict, network_path: Path | None, blocked_path: Path | None,
    shape: tuple[int, int], grid_transform, *, area: StudyArea,
) -> dict[str, dict]:
    if blocked_path and not network_path:
        raise ValueError("A blocked-outfall comparison needs the matching open network replay.")
    if not network_path:
        return {}
    network = read_replay(network_path, shape, grid_transform, area=area)
    validate_replay_comparison(baseline, network)
    comparisons = {"network": network}
    if blocked_path:
        blocked = read_replay(blocked_path, shape, grid_transform, area=area)
        validate_replay_comparison(baseline, blocked)
        expected_pipes = [
            dict(pipe, capacity_lps=0) if pipe["target"] is None else pipe for pipe in network["pipes"]
        ]
        if (
            network["drainage_kind"] != "network"
            or blocked["drainage_kind"] != "network"
            or network["inlets"] != blocked["inlets"]
            or network["pipes"] == expected_pipes
            or blocked["pipes"] != expected_pipes
        ):
            raise ValueError("The blocked replay must match the open network with only its outfalls closed.")
        comparisons["blocked"] = blocked
    return comparisons


def map_data(
    elevation_path: Path,
    replay_path: Path,
    comparison_path: Path | None = None,
    roads_path: Path | None = None,
    route_nodes: tuple[int, int] | None = None,
    *,
    area: StudyArea = DEFAULT_STUDY_AREA,
    blocked_path: Path | None = None,
    observations_path: Path | None = None,
) -> dict:
    elevations, study_transform = load_study_elevations(elevation_path, area)
    baseline = read_replay(replay_path, elevations.shape, study_transform, area=area)
    rows, columns = np.indices(elevations.shape)
    eastings, northings = xy(study_transform, rows.ravel(), columns.ravel())
    longitudes, latitudes = transform(STUDY_CRS, "EPSG:4326", eastings, northings)
    data = {
        "study_area": area.name,
        "start": baseline["start"],
        "forecast_issued_at_utc": baseline["forecast_issued_at_utc"],
        "model_initialized_at_utc": baseline["model_initialized_at_utc"],
        "rainfall_source": baseline["rainfall_source"],
        "upstream_inflow_source": baseline["upstream_inflow_source"],
        "downstream_outlet_source": baseline["downstream_outlet_source"],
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
    comparisons = read_drainage_comparisons(
        baseline, comparison_path, blocked_path, elevations.shape, study_transform, area=area,
    )
    for scenario, comparison in comparisons.items():
        data["comparison" if scenario == "network" else "blocked_comparison"] = {
            key: comparison[key] for key in ("inlets", "pipes", "drainage_kind", "frames")
        }
    if observations_path:
        with observations_path.open(newline="", encoding="utf-8") as source:
            observations = read_observations(source)
        validation = {}
        for scenario, path in (("baseline", replay_path), ("network", comparison_path), ("blocked", blocked_path)):
            if path is not None:
                with rasterio.open(path) as replay:
                    report = evaluate_replay(replay, observations)
                validation[scenario] = {
                    key: report[key] for key in ("status", "observations_checked", "observations_matched")
                }
        data["validation"] = validation
    if roads_path:
        with roads_path.open(encoding="utf-8") as source:
            data["roads"] = road_layer(
                source, crs=STUDY_CRS, grid_transform=study_transform, shape=elevations.shape
            )
    if route_nodes:
        if roads_path is None:
            raise ValueError("A route comparison needs OpenStreetMap road data.")
        with roads_path.open(encoding="utf-8") as source:
            graph = build_road_graph(
                read_osm(source), crs=STUDY_CRS, grid_transform=study_transform, shape=elevations.shape
            )
        scenarios = [data["frames"], *(value["frames"] for value in comparisons.values())]
        data["routes"] = route_comparison(graph, *route_nodes, scenarios)
    return data


def render_map_html(
    data: dict, *, pilot_links: dict[str, str] | None = None, current_pilot: str | None = None,
) -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    template = template.replace("__REPLAY_STYLE__", STYLE.read_text(encoding="utf-8"), 1)
    forecast = bool(data.get("forecast_issued_at_utc"))
    template = template.replace("__RUN_TITLE__", "flood forecast scenario" if forecast else "flood replay")
    template = template.replace("__RUN_LABEL__", "Forecast scenario" if forecast else "Historical replay")
    template = template.replace("__STUDY_AREA__", escape(data["study_area"]))
    heading = data["study_area"].partition(",")[0] if pilot_links else data["study_area"]
    template = template.replace("__PILOT_HEADING__", escape(heading), 1)
    nav = ""
    if pilot_links:
        links = []
        for path, name in pilot_links.items():
            current = ' aria-current="page"' if path == current_pilot else ""
            links.append(f'<a href="{escape(path, quote=True)}"{current}>{escape(name)}</a>')
        nav = '<nav aria-label="Choose a city">' + " ".join(links) + "</nav>"
    template = template.replace("__PILOT_NAV__", nav, 1)
    script = ROUTE_PICKER.read_text(encoding="utf-8") if data.get("live_routes") else ""
    encoded = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    return template.replace("__ROUTE_PICKER_JS__", script, 1).replace("__REPLAY_DATA__", encoded, 1)


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    add_area_argument(parser)
    parser.add_argument("--elevation", type=Path, help="Override the elevation tile for this pilot")
    parser.add_argument("--replay", type=Path, help="Override the baseline replay for this pilot")
    parser.add_argument("--compare-replay", type=Path, help="Replay GeoTIFF with drainage enabled")
    parser.add_argument("--blocked-replay", type=Path, help="Same network replay with its outfalls closed")
    parser.add_argument("--roads", type=Path, help="OpenStreetMap map extract in JSON format")
    parser.add_argument("--observations", type=Path, help="Show the count of matched local observations from a CSV")
    parser.add_argument("--route", type=int, nargs=2, metavar=("START_NODE", "END_NODE"),
                        help="Compare routes between two OpenStreetMap road node IDs")
    parser.add_argument("--output", type=Path, help="Path for the resulting offline map")
    args = parser.parse_args()
    area = STUDY_AREAS[args.area]
    elevation_path = args.elevation or area.elevation_path
    replay_path = args.replay or Path(f"outputs/{args.area}_replay_depth.tif")
    output_kind = "replay_map"
    if args.route:
        output_kind = "route_comparison"
    elif args.roads:
        output_kind = "road_screening"
    elif args.compare_replay:
        output_kind = "drainage_comparison"
    output_path = args.output or Path(f"outputs/{args.area}_{output_kind}.html")
    protected = (elevation_path, replay_path, args.compare_replay, args.blocked_replay, args.roads,
                 args.observations, TEMPLATE, STYLE, ROUTE_PICKER)
    if any(path and output_path.resolve() == path.resolve() for path in protected):
        parser.error("The map output must differ from its inputs.")
    try:
        data = map_data(elevation_path, replay_path, args.compare_replay, args.roads,
                        tuple(args.route) if args.route else None, area=area, blocked_path=args.blocked_replay,
                        observations_path=args.observations)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(render_map_html(data), encoding="utf-8")
    except (OSError, RasterioError, ValueError) as error:
        parser.error(str(error))
    kind = "forecast scenario" if data["forecast_issued_at_utc"] else "replay"
    print(f"Open {output_path} in a browser to view the {kind}.")


if __name__ == "__main__":
    main()

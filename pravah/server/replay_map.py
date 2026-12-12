"""Export a pilot's terrain and timed flood depths as an offline map."""

from argparse import ArgumentParser
from datetime import datetime, timedelta
from html import escape
import json
from math import hypot, isfinite
from pathlib import Path

import numpy as np
import rasterio
from rasterio.errors import RasterioError
from rasterio.transform import xy
from rasterio.warp import transform

from pravah.operations.advisories import AdvisoryContext, build_advisory, depth_level, top_road_names
from pravah.model.cell_drivers import read_drivers
from pravah.forecast.rainfall import REPLAY_STEPS, STEP_MINUTES
from pravah.model.real_terrain import (
    DEFAULT_STUDY_AREA, STUDY_AREAS, STUDY_CRS, StudyArea, add_area_argument, load_study_elevations,
)
from pravah.mobility.roads import project_road_layer, projected_ways, read_osm, split_across_cells
from pravah.mobility.routing import build_road_graph, route_comparison
from pravah.mobility.shelters import extract_facilities
from pravah.model.whatif import RoadIndex
from pravah.operations.validate_replay import evaluate_replay, read_observations
from pravah.operations.city_triage import official_helplines
from pravah.operations.validation_report import build_pilot_audit, validation_payload
from pravah.paths import REPLAYS, ROOT

WEB_ROOT = ROOT / "web"
ASSETS = WEB_ROOT / "assets"
TEMPLATE = WEB_ROOT / "templates" / "replay_map.template.html"
STYLE = ASSETS / "replay_map.css"
THEME = ASSETS / "ui_theme.css"
ROUTE_PICKER = ASSETS / "replay_route_picker.js"
VIEWER_ASSETS = tuple(ASSETS / name for name in (
    "ui_shell.js", "replay_map_view.js", "replay_charts.js", "replay_run_controls.js", "showcase_tour.js", "replay_ui.js",
))
PILOT_SUBTITLES = {"kurla": "Kurla", "pune": "Sinhagad Rd", "pcmc": "Old Sangvi"}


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
                "peak_depth_cm": float(depths_cm.max()),
                **{key: float(tags[key]) for key in (
                    "rain_l", "stored_l", "infiltrated_litres", "pump_discharge_litres", "balance_error_l",
                ) if key in tags and isfinite(float(tags[key]))},
            })

        return {
            "start": start.isoformat(),
            "forecast_issued_at_utc": forecast_issued_at,
            "model_initialized_at_utc": model_initialized_at,
            "rainfall_source": rainfall_source,
            "solver_version": metadata.get("solver_version"),
            "landcover_source": metadata.get("landcover_source"),
            "substep_seconds": metadata.get("substep_seconds"),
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
    for key in ("solver_version", "landcover_source", "substep_seconds"):
        if baseline.get(key) != comparison.get(key):
            raise ValueError("A drainage comparison needs the same solver and land-cover settings.")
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


def map_bounds(study_transform, shape):
    nrows, ncols = shape
    x, y = xy(study_transform, [0, 0, nrows, nrows], [0, ncols, 0, ncols], offset="ul")
    lon, lat = transform(STUDY_CRS, "EPSG:4326", x, y)
    return {"south": min(lat), "west": min(lon), "north": max(lat), "east": max(lon),
            "corners": dict(zip(("nw", "ne", "sw", "se"), zip(lat, lon)))}


def map_labels(osm, facilities, *, grid_transform, shape):
    priorities = {"motorway": 0, "trunk": 0, "primary": 1, "secondary": 2, "tertiary": 3,
                  "unclassified": 4, "residential": 5, "living_street": 6}
    choices = {}
    for way, points in projected_ways(osm, crs=STUDY_CRS, grid_transform=grid_transform):
        tags = way["tags"]
        road_type = tags["highway"].removesuffix("_link")
        name = (tags.get("name") or "").strip()
        if not name or road_type not in priorities:
            continue
        pieces = [
            (hypot(piece.end[0] - piece.start[0], piece.end[1] - piece.start[1]), piece)
            for a, b in zip(points, points[1:])
            for piece in split_across_cells(a, b, rows=shape[0], columns=shape[1])
        ]
        length = sum(distance for distance, _ in pieces)
        if length < (1.5 if priorities[road_type] < 5 else 2.4):
            continue
        midpoint = length / 2
        for distance, piece in pieces:
            if midpoint <= distance:
                position = tuple(a + (b - a) * midpoint / distance for a, b in zip(piece.start, piece.end))
                break
            midpoint -= distance
        rank = priorities[road_type], -length
        if name not in choices or rank < choices[name][0]:
            choices[name] = rank, position
    labels = []

    def add(name, point, category):
        if any(hypot(point[0] - other["point"][0], point[1] - other["point"][1]) < 3 for other in labels):
            return False
        labels.append({"name": name, "point": [round(value, 3) for value in point], "kind": category})
        return True

    for category in ("medical", "shelter", "transit"):
        limit = 2 if category == "medical" else 1
        matches = sorted((site for site in facilities if site.category == category),
                         key=lambda site: (site.name.startswith("Mapped "), site.road_offset_m, site.id))
        for site in matches:
            if add(site.name, site.grid_point, category):
                limit -= 1
                if limit == 0:
                    break
    available = 8
    for name, (_, position) in sorted(choices.items(), key=lambda item: (*item[1][0], item[0])):
        if add(name, position, "street"):
            available -= 1
            if available == 0:
                break
    return labels


def embedded_advisories(pilot_id, area_name, scenario, frames, roads):
    depths = np.asarray([frame["depth_cm"] for frame in frames])
    advisories = []
    for index, frame in enumerate(frames):
        peaks = depths[index:].max(axis=0)
        peak = float(peaks.max())
        advisories.append(build_advisory(AdvisoryContext(
            pilot_id, area_name, datetime.fromisoformat(frame["time"]), scenario, depth_level(peak), peak,
            top_road_names(roads, peaks) if roads else [], [], archived=True,
        ), "all"))
    return advisories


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
    offline: bool = True,
    facilities=None,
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
        "wgs84_bounds": map_bounds(study_transform, elevations.shape),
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
    road_index = None
    graph = None
    if roads_path:
        with roads_path.open(encoding="utf-8") as source:
            osm = read_osm(source)
        spatial = {"crs": STUDY_CRS, "grid_transform": study_transform, "shape": elevations.shape}
        data["roads"] = project_road_layer(osm, **spatial)
        if route_nodes:
            graph = build_road_graph(osm, **spatial)
        elif offline and facilities is None:
            # Geometry-only ways can be drawn, but cannot snap a facility to a routable node.
            routable_elements = [
                item for item in osm["elements"] if item.get("type") != "way" or (
                    isinstance(item.get("nodes"), list)
                    and (item.get("geometry") is None or (
                        isinstance(item["geometry"], list) and len(item["nodes"]) == len(item["geometry"])
                    ))
                )
            ]
            graph = build_road_graph({"elements": routable_elements}, **spatial)
        if facilities is None and graph is not None:
            facilities = extract_facilities(osm, elevations, graph, crs=STUDY_CRS, grid_transform=study_transform)
        data["map_labels"] = map_labels(osm, facilities or (), grid_transform=study_transform, shape=elevations.shape)
        if offline:
            road_index = RoadIndex(elevations.shape, study_transform.a, graph, data["roads"])
    if route_nodes:
        if graph is None:
            raise ValueError("A route comparison needs OpenStreetMap road data.")
        scenarios = [data["frames"], *(value["frames"] for value in comparisons.values())]
        data["routes"] = route_comparison(graph, *route_nodes, scenarios)
    if offline:
        pilot_id = next((key for key, candidate in STUDY_AREAS.items() if candidate == area), "")
        audit = build_pilot_audit(pilot_id, area.name, {"baseline": baseline, **comparisons}, replay_path,
                                  observations_path=observations_path)
        data["offline_validation"] = validation_payload([audit])
        data["offline_advisories"] = {}
        data["offline_drivers"] = {}
        for key, payload, source in (
            ("baseline", baseline, replay_path), ("network", comparisons.get("network"), comparison_path),
            ("blocked", comparisons.get("blocked"), blocked_path),
        ):
            if payload is None:
                continue
            data["offline_advisories"][key] = embedded_advisories(pilot_id, area.name, key, payload["frames"], road_index)
            frames = read_drivers(source, elevations.shape, [frame["time"] for frame in payload["frames"]],
                                  payload["solver_version"])
            if frames:
                data["offline_drivers"][key] = frames
    return data


def render_map_html(
    data: dict, *, pilot_links: dict[str, str] | None = None, current_pilot: str | None = None,
) -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    template = template.replace("__THEME_BOOTSTRAP__", (ASSETS / "theme_bootstrap.js").read_text(encoding="utf-8"), 1)
    template = template.replace("__REPLAY_STYLE__", "@layer legacy {\n" + STYLE.read_text(encoding="utf-8")
                                + "\n}\n" + THEME.read_text(encoding="utf-8"), 1)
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
            subtitle = PILOT_SUBTITLES.get(path.rstrip("/").rsplit("/", 1)[-1])
            detail = f'<span class="pilot-subtitle"> · {escape(subtitle)}</span>' if subtitle and data.get("wgs84_bounds") else ""
            links.append(f'<a href="{escape(path, quote=True)}"{current}>{escape(name)}{detail}</a>')
        nav = '<nav aria-label="Choose a city">' + " ".join(links) + "</nav>"
    template = template.replace("__PILOT_NAV__", nav, 1)
    script = ROUTE_PICKER.read_text(encoding="utf-8") if data.get("live_routes") else ""
    city_id = {"kurla": "mumbai", "pune": "pune", "pcmc": "pcmc"}.get(data.get("pilot_id"))
    if city_id is None and current_pilot:
        city_id = {"kurla": "mumbai", "pune": "pune", "pcmc": "pcmc"}.get(current_pilot.rstrip("/").split("/")[-1])
    if city_id is None:
        city_id = next(({"kurla": "mumbai"}.get(key, key) for key, area in STUDY_AREAS.items()
                        if area.name == data.get("study_area")), None)
    if city_id:
        data = {**data, "official_helplines": official_helplines(city_id)}
    encoded = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    assets = "\n".join(asset.read_text(encoding="utf-8") for asset in VIEWER_ASSETS)
    live_module = '<script type="module">' + (ASSETS / "maplibre_view.js").read_text(encoding="utf-8") + "</script>" if data.get("live_routes") else ""
    return (template.replace("__LIVE_MAP_MODULE__", live_module)
            .replace("__ROUTE_PICKER_JS__", script, 1)
            .replace("__VIEWER_ASSETS__", assets, 1).replace("__REPLAY_DATA__", encoded, 1))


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
    replay_path = args.replay or REPLAYS / f"{args.area}_replay_depth.tif"
    output_kind = "replay_map"
    if args.route:
        output_kind = "route_comparison"
    elif args.roads:
        output_kind = "road_screening"
    elif args.compare_replay:
        output_kind = "drainage_comparison"
    output_path = args.output or REPLAYS / f"{args.area}_{output_kind}.html"
    protected = (elevation_path, replay_path, args.compare_replay, args.blocked_replay, args.roads,
                 args.observations, TEMPLATE, STYLE, THEME, ROUTE_PICKER, *VIEWER_ASSETS)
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

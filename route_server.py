"""Serve route comparisons on localhost for a pilot or a three-pilot forecast."""

from argparse import ArgumentParser
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from rasterio.errors import RasterioError
from rasterio.transform import xy
from rasterio.warp import transform

from rainfall import STEP_MINUTES
from real_terrain import (
    CELL_SIZE_M, CELLS_PER_SIDE, DEFAULT_AREA, DEFAULT_STUDY_AREA, STUDY_AREAS, STUDY_CRS,
    StudyArea, add_area_argument, study_grid_transform,
)
from replay_map import map_data, read_drainage_comparisons, read_replay, render_map_html
from roads import FLAG_THRESHOLD_CM, read_osm
from routing import RoadGraph, Route, build_road_graph, screen_route, shortest_path

MODEL_NOTICE = (
    "Historical simulation. Route screening uses modelled depth for a single replay time. "
    "Passability, turn restrictions, and real closures require independent checks."
)
FORECAST_NOTICE = (
    "Unvalidated forecast scenario. Route screening uses modelled depth for a single forecast time. "
    "Passability, turn restrictions, and real closures require independent checks."
)
ROAD_ATTRIBUTION = {
    "name": "OpenStreetMap contributors",
    "licence": "ODbL",
    "url": "https://www.openstreetmap.org/copyright",
}
DEMO_ROUTES = {
    "kurla": (7380517077, 13394483489),
    "pune": (11302222627, 2558563133),
    "pcmc": (2517121539, 10979982870),
}
CITY_LABELS = {"kurla": "Mumbai", "pune": "Pune", "pcmc": "PCMC"}


class RequestError(Exception):
    def __init__(self, status: HTTPStatus, message: str):
        super().__init__(message)
        self.status = status


def utc_stamp(time: datetime) -> str:
    return time.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass
class RouteReplay:
    graph: RoadGraph
    coordinates: dict[int, tuple[float, float]]
    scenarios: dict[str, dict[datetime, list[float]]]
    study_area: str = DEFAULT_STUDY_AREA.name
    upstream_inflow_source: str | None = None
    downstream_outlet_source: str | None = None
    forecast_issued_at_utc: str | None = None
    rainfall_source: str | None = None
    model_initialized_at_utc: str | None = None
    window_start_utc: datetime | None = None

    @property
    def notice(self) -> str:
        return FORECAST_NOTICE if self.forecast_issued_at_utc else MODEL_NOTICE

    def window_status(self, now: datetime) -> dict:
        frames = self.scenarios["baseline"]
        start = self.window_start_utc or next(iter(frames)) - timedelta(minutes=STEP_MINUTES)
        end = next(reversed(frames))
        state = "historical_replay"
        if self.forecast_issued_at_utc:
            if now >= end:
                state = "archived"
            elif now < start:
                state = "upcoming"
            else:
                state = "in_window"
        return {
            "state": state,
            "checked_at_utc": utc_stamp(now),
            "start_utc": utc_stamp(start),
            "end_utc": utc_stamp(end),
            "forecast_issued_at_utc": self.forecast_issued_at_utc,
            "rainfall_source": self.rainfall_source,
            "street_depth_validation": "pending",
        }

    def metadata(self) -> dict:
        metadata = {
            "study_area": self.study_area,
            "valid_times_utc": [utc_stamp(time) for time in self.scenarios["baseline"]],
            "scenarios": list(self.scenarios),
            "threshold_cm": FLAG_THRESHOLD_CM,
            "notice": self.notice,
            "road_attribution": ROAD_ATTRIBUTION,
            "window": self.window_status(datetime.now(UTC)),
        }
        if self.upstream_inflow_source:
            metadata["upstream_inflow_source"] = self.upstream_inflow_source
        if self.downstream_outlet_source:
            metadata["downstream_outlet_source"] = self.downstream_outlet_source
        if self.forecast_issued_at_utc:
            metadata["forecast_issued_at_utc"] = self.forecast_issued_at_utc
            metadata["rainfall_source"] = self.rainfall_source
        if self.model_initialized_at_utc:
            metadata["model_initialized_at_utc"] = self.model_initialized_at_utc
        return metadata

    def nodes(self) -> dict:
        destinations = {edge.target for edges in self.graph.outgoing.values() for edge in edges}
        return {
            "nodes": [
                {
                    "id": node,
                    "longitude": lon,
                    "latitude": lat,
                    "grid_point": self.graph.positions[node],
                    "street_names": self.graph.street_names.get(node, ()),
                    "can_start": bool(self.graph.outgoing.get(node)),
                    "can_end": node in destinations,
                }
                for node, (lon, lat) in sorted(self.coordinates.items())
            ],
            "road_attribution": ROAD_ATTRIBUTION,
        }

    def compare(self, query: dict[str, list[str]], *, api_prefix: str = "/api/v1") -> dict:
        allowed = {"start", "end", "time", "scenario"}
        if query.keys() - allowed or any(len(values) != 1 for values in query.values()):
            raise RequestError(HTTPStatus.BAD_REQUEST, "Use start, end, time and at most one scenario.")
        try:
            start = int(query["start"][0])
            end = int(query["end"][0])
            time = datetime.fromisoformat(query["time"][0])
        except (KeyError, ValueError) as error:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Supply two integer node IDs and an ISO 8601 time.") from error
        if time.utcoffset() is None:
            raise RequestError(HTTPStatus.BAD_REQUEST, "The time must include a UTC offset or Z.")
        if start == end:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Choose two distinct node IDs.")
        scenario = query.get("scenario", ["baseline"])[0]
        if scenario not in self.scenarios:
            raise RequestError(HTTPStatus.BAD_REQUEST, f"Unknown scenario. See {api_prefix}/replay.")
        times = self.scenarios[scenario]
        if time not in times:
            raise RequestError(HTTPStatus.BAD_REQUEST, f"Choose an available replay time from {api_prefix}/replay.")
        if start not in self.graph.positions or end not in self.graph.positions:
            raise RequestError(HTTPStatus.NOT_FOUND, f"Choose nodes from {api_prefix}/nodes.")
        shortest = shortest_path(self.graph, start, end)
        if shortest is None:
            raise RequestError(HTTPStatus.NOT_FOUND, "No mapped route connects these points inside the study area.")

        screened = screen_route(self.graph, shortest, times[time])
        return {
            "start_node": start,
            "end_node": end,
            "valid_time_utc": utc_stamp(time),
            "scenario": scenario,
            "threshold_cm": FLAG_THRESHOLD_CM,
            "shortest": {
                **self.describe_route(shortest),
                "intersects_flagged_cells": screened.shortest_flagged,
                "includes_unassessed_levels": any(edge.unassessed for edge in shortest.edges),
            },
            "alternative": self.describe_route(screened.alternative) if screened.alternative else None,
            "same_path": shortest == screened.alternative,
            "notice": self.notice,
            "road_attribution": ROAD_ATTRIBUTION,
            "window": self.window_status(datetime.now(UTC)),
        }

    def describe_route(self, route: Route) -> dict:
        return {
            "distance_m": round(route.metres, 2),
            "node_ids": route.nodes,
            "geometry": {
                "type": "LineString",
                "coordinates": [self.coordinates[node] for node in route.nodes],
            },
        }


def load_route_replay(
    roads: Path, baseline: Path, network_replay: Path | None, *, area: StudyArea = DEFAULT_STUDY_AREA,
    blocked_replay: Path | None = None,
) -> RouteReplay:
    grid_transform = study_grid_transform(area)
    shape = (CELLS_PER_SIDE, CELLS_PER_SIDE)
    initial = read_replay(baseline, shape, grid_transform, area=area)
    if initial["inlets"]:
        raise ValueError("The baseline replay must have no drains.")
    comparisons = read_drainage_comparisons(initial, network_replay, blocked_replay, shape, grid_transform, area=area)
    if network_replay is not None and comparisons["network"]["drainage_kind"] != "network":
        raise ValueError("--network-replay needs a replay with a pipe network.")
    datasets = {"baseline": initial, **comparisons}

    with roads.open(encoding="utf-8") as source:
        graph = build_road_graph(
            read_osm(source), crs=STUDY_CRS, grid_transform=grid_transform, shape=shape,
        )
    if not graph.positions:
        raise ValueError("No eligible road nodes intersect the study area.")
    columns, rows = zip(*graph.positions.values())
    xs, ys = xy(grid_transform, rows, columns, offset="ul")
    longitudes, latitudes = transform(STUDY_CRS, "EPSG:4326", xs, ys)
    return RouteReplay(
        study_area=area.name,
        upstream_inflow_source=initial["upstream_inflow_source"],
        downstream_outlet_source=initial["downstream_outlet_source"],
        forecast_issued_at_utc=initial["forecast_issued_at_utc"],
        rainfall_source=initial["rainfall_source"],
        model_initialized_at_utc=initial["model_initialized_at_utc"],
        window_start_utc=datetime.fromisoformat(initial["start"]),
        graph=graph,
        coordinates={
            node: (round(lon, 6), round(lat, 6))
            for node, lon, lat in zip(graph.positions, longitudes, latitudes)
        },
        scenarios={
            scenario: {
                datetime.fromisoformat(frame["time"]): frame["depth_cm"] for frame in data["frames"]
            }
            for scenario, data in datasets.items()
        },
    )


def handle_get(replay: RouteReplay, target: str, *, api_prefix: str = "/api/v1") -> tuple[HTTPStatus, dict]:
    try:
        try:
            url = urlsplit(target)
            query = parse_qs(url.query, keep_blank_values=True, strict_parsing=True, max_num_fields=4)
        except ValueError as error:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Invalid query parameters.") from error
        if url.path == f"{api_prefix}/routes":
            return HTTPStatus.OK, replay.compare(query, api_prefix=api_prefix)
        if url.path in (f"{api_prefix}/replay", f"{api_prefix}/nodes"):
            if query:
                raise RequestError(HTTPStatus.BAD_REQUEST, "This endpoint takes no query parameters.")
            return HTTPStatus.OK, replay.metadata() if url.path.endswith("/replay") else replay.nodes()
        raise RequestError(HTTPStatus.NOT_FOUND, f"Unknown endpoint. See {api_prefix}/replay.")
    except RequestError as error:
        return error.status, {"error": error.status.phrase, "message": str(error)}


def pilot_data_status(replays: dict[str, RouteReplay], now: datetime) -> dict:
    pilots = {}
    for area_id, city in CITY_LABELS.items():
        pilot_path = f"/pilots/{area_id}"
        replay = replays.get(pilot_path)
        if replay is not None:
            pilots[area_id] = {
                "city": city,
                "study_area": replay.study_area,
                "coverage_side_m": CELLS_PER_SIDE * CELL_SIZE_M,
                **replay.window_status(now),
            }
    return {"checked_at_utc": utc_stamp(now), "pilots": pilots}


def serve_response(
    replays: dict[str, RouteReplay], pages: dict[str, bytes], target: str,
) -> tuple[HTTPStatus, bytes, str]:
    if target in pages:
        return HTTPStatus.OK, pages[target], "text/html"
    if target == "/api/v1/status" and "" not in replays:
        data = pilot_data_status(replays, datetime.now(UTC))
        return HTTPStatus.OK, json.dumps(data, allow_nan=False).encode("utf-8"), "application/json"
    prefix = "" if "" in replays else target.partition("?")[0].partition("/api/v1/")[0]
    replay = replays.get(prefix)
    if replay is None:
        status = HTTPStatus.NOT_FOUND
        data = {"error": status.phrase, "message": "Unknown pilot or endpoint. Choose a pilot at /."}
    else:
        status, data = handle_get(replay, target, api_prefix=f"{prefix}/api/v1")
    return status, json.dumps(data, allow_nan=False).encode("utf-8"), "application/json"


def serve_routes(replays: dict[str, RouteReplay], pages: dict[str, bytes], port: int, label: str) -> None:
    class RouteHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            status, body, content_type = serve_response(replays, pages, self.path)
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type + "; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                # Moving the time slider can cancel requests before they finish.
                pass

    with ThreadingHTTPServer(("127.0.0.1", port), RouteHandler) as server:
        path = "/" if "/" in pages else "/api/v1/replay"
        print(f"{label} at http://127.0.0.1:{server.server_port}{path}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def render_route_viewer(
    area_id: str, replay: RouteReplay, roads: Path, depths: Path, network: Path | None = None,
    *, elevation: Path | None = None, pilot_links: dict[str, str] | None = None, blocked: Path | None = None,
) -> bytes:
    area = STUDY_AREAS[area_id]
    data = map_data(elevation or area.elevation_path, depths, network, roads, area=area, blocked_path=blocked)
    data["live_routes"] = True
    data["route_api"] = f"/pilots/{area_id}/api/v1/" if pilot_links else "/api/v1/"
    data["auto_demo_route"] = pilot_links is None
    if pilot_links:
        data["status_url"] = "/api/v1/status"
    demo_route = DEMO_ROUTES.get(area_id)
    if demo_route and all(node in replay.graph.positions for node in demo_route):
        data["route_example"] = demo_route
    return render_map_html(data, pilot_links=pilot_links, current_pilot=f"/pilots/{area_id}/").encode("utf-8")


def load_forecast_site(folder: Path) -> tuple[dict[str, RouteReplay], dict[str, bytes]]:
    pilot_links = {f"/pilots/{area_id}/": CITY_LABELS[area_id] for area_id in STUDY_AREAS}
    networks = {area_id: folder / f"{area_id}_network.tif" for area_id in STUDY_AREAS}
    present = {area_id for area_id, path in networks.items() if path.is_file()}
    if present and present != STUDY_AREAS.keys():
        raise ValueError("A forecast drainage comparison needs a network depth file for every pilot.")
    blocked_paths = {area_id: folder / f"{area_id}_blocked.tif" for area_id in STUDY_AREAS}
    blocked_pilots = {area_id for area_id, path in blocked_paths.items() if path.is_file()}
    if blocked_pilots and (blocked_pilots != STUDY_AREAS.keys() or blocked_pilots != present):
        raise ValueError("A forecast blockage comparison needs open and blocked depth files for every pilot.")
    replays = {}
    pages = {}
    valid_times = None
    for area_id, area in STUDY_AREAS.items():
        roads = Path("data", f"{area_id}_osm_map.json")
        depths = folder / f"{area_id}.tif"
        network = networks[area_id] if area_id in present else None
        blocked = blocked_paths[area_id] if area_id in blocked_pilots else None
        replay = load_route_replay(roads, depths, network, area=area, blocked_replay=blocked)
        if not replay.forecast_issued_at_utc:
            raise ValueError(f"{depths} needs to contain a timed rainfall forecast.")
        times = tuple(replay.scenarios["baseline"])
        if valid_times is not None and times != valid_times:
            raise ValueError("Choose one forecast folder with the same forecast times for every pilot.")
        valid_times = times
        prefix = f"/pilots/{area_id}"
        replays[prefix] = replay
        pages[prefix + "/"] = render_route_viewer(
            area_id, replay, roads, depths, network, pilot_links=pilot_links, blocked=blocked,
        )
    pages["/"] = pages[f"/pilots/{DEFAULT_AREA}/"]
    return replays, pages


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    add_area_argument(parser)
    parser.set_defaults(area=None)
    parser.add_argument("--roads", type=Path, help="Override the OpenStreetMap extract for this pilot")
    parser.add_argument("--replay", type=Path, help="Override the baseline replay for this pilot")
    parser.add_argument("--network-replay", type=Path, help="Optional replay with the pipe network")
    parser.add_argument("--blocked-replay", type=Path, help="Optional replay with the same network outfalls closed")
    parser.add_argument("--viewer", action="store_true", help="Serve the interactive route map at /")
    parser.add_argument("--elevation", type=Path, help="Override the elevation tile for the viewer")
    parser.add_argument("--forecast-run", type=Path, help="Show all pilots from one nowcast.py output folder")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535.")
    if args.forecast_run and any((args.area, args.roads, args.replay, args.network_replay, args.blocked_replay, args.elevation)):
        parser.error("--forecast-run uses the default road and elevation files for every pilot.")
    try:
        if args.forecast_run:
            replays, pages = load_forecast_site(args.forecast_run)
            serve_routes(replays, pages, args.port, "Three-pilot forecast route viewer")
            return

        area_id = args.area or DEFAULT_AREA
        area = STUDY_AREAS[area_id]
        roads_path = args.roads or Path(f"data/{area_id}_osm_map.json")
        replay_path = args.replay or Path(f"outputs/{area_id}_replay_depth.tif")
        replay = load_route_replay(roads_path, replay_path, args.network_replay, area=area,
                                   blocked_replay=args.blocked_replay)
        pages = {}
        if args.viewer:
            pages["/"] = render_route_viewer(
                area_id, replay, roads_path, replay_path, args.network_replay,
                elevation=args.elevation, blocked=args.blocked_replay,
            )
        kind = "forecast scenario" if replay.forecast_issued_at_utc else "replay"
        serve_routes({"": replay}, pages, args.port, f"{area.name} {kind}")
    except (OSError, ValueError, RasterioError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()

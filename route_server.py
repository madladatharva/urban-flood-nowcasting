"""Serve a pilot's route comparison on localhost."""

from argparse import ArgumentParser
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from rasterio.errors import RasterioError
from rasterio.transform import xy
from rasterio.warp import transform

from real_terrain import (
    CELLS_PER_SIDE, DEFAULT_STUDY_AREA, STUDY_AREAS, STUDY_CRS,
    StudyArea, add_area_argument, study_grid_transform,
)
from replay_map import map_data, read_replay, render_map_html, validate_replay_comparison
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

    @property
    def notice(self) -> str:
        return FORECAST_NOTICE if self.forecast_issued_at_utc else MODEL_NOTICE

    def metadata(self) -> dict:
        metadata = {
            "study_area": self.study_area,
            "valid_times_utc": [utc_stamp(time) for time in self.scenarios["baseline"]],
            "scenarios": list(self.scenarios),
            "threshold_cm": FLAG_THRESHOLD_CM,
            "notice": self.notice,
            "road_attribution": ROAD_ATTRIBUTION,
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
        return {
            "nodes": [
                {
                    "id": node,
                    "longitude": lon,
                    "latitude": lat,
                    "grid_point": self.graph.positions[node],
                }
                for node, (lon, lat) in sorted(self.coordinates.items())
            ],
            "road_attribution": ROAD_ATTRIBUTION,
        }

    def compare(self, query: dict[str, list[str]]) -> dict:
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
            raise RequestError(HTTPStatus.BAD_REQUEST, "Unknown scenario. See /api/v1/replay.")
        times = self.scenarios[scenario]
        if time not in times:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Choose an available replay time from /api/v1/replay.")
        if start not in self.graph.positions or end not in self.graph.positions:
            raise RequestError(HTTPStatus.NOT_FOUND, "Choose nodes from /api/v1/nodes.")
        shortest = shortest_path(self.graph, start, end)
        if shortest is None:
            raise RequestError(HTTPStatus.NOT_FOUND, "No mapped route connects these nodes in the study area.")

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
) -> RouteReplay:
    grid_transform = study_grid_transform(area)
    shape = (CELLS_PER_SIDE, CELLS_PER_SIDE)
    initial = read_replay(baseline, shape, grid_transform, area=area)
    if initial["inlets"]:
        raise ValueError("The baseline replay must have no drains.")
    datasets = {"baseline": initial}
    if network_replay is not None:
        network = read_replay(network_replay, shape, grid_transform, area=area)
        validate_replay_comparison(initial, network)
        if network["drainage_kind"] != "network":
            raise ValueError("--network-replay needs a replay with a pipe network.")
        datasets["network"] = network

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


def handle_get(replay: RouteReplay, target: str) -> tuple[HTTPStatus, dict]:
    try:
        try:
            url = urlsplit(target)
            query = parse_qs(url.query, keep_blank_values=True, strict_parsing=True, max_num_fields=4)
        except ValueError as error:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Invalid query parameters.") from error
        if url.path == "/api/v1/routes":
            return HTTPStatus.OK, replay.compare(query)
        if url.path in ("/api/v1/replay", "/api/v1/nodes"):
            if query:
                raise RequestError(HTTPStatus.BAD_REQUEST, "This endpoint takes no query parameters.")
            return HTTPStatus.OK, replay.metadata() if url.path.endswith("/replay") else replay.nodes()
        raise RequestError(HTTPStatus.NOT_FOUND, "Unknown endpoint. See /api/v1/replay.")
    except RequestError as error:
        return error.status, {"error": error.status.phrase, "message": str(error)}


def serve_routes(replay: RouteReplay, port: int, viewer: bytes | None = None) -> None:
    class RouteHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/" and viewer is not None:
                status, body, content_type = HTTPStatus.OK, viewer, "text/html"
            else:
                status, data = handle_get(replay, self.path)
                body, content_type = json.dumps(data, allow_nan=False).encode("utf-8"), "application/json"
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
        path = "/" if viewer is not None else "/api/v1/replay"
        kind = "forecast scenario" if replay.forecast_issued_at_utc else "replay"
        print(f"{replay.study_area} {kind} at http://127.0.0.1:{server.server_port}{path}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    add_area_argument(parser)
    parser.add_argument("--roads", type=Path, help="Override the OpenStreetMap extract for this pilot")
    parser.add_argument("--replay", type=Path, help="Override the baseline replay for this pilot")
    parser.add_argument("--network-replay", type=Path, help="Optional replay with the pipe network")
    parser.add_argument("--viewer", action="store_true", help="Serve the interactive route map at /")
    parser.add_argument("--elevation", type=Path, help="Override the elevation tile for the viewer")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535.")
    area = STUDY_AREAS[args.area]
    roads_path = args.roads or Path(f"data/{args.area}_osm_map.json")
    replay_path = args.replay or Path(f"outputs/{args.area}_replay_depth.tif")
    try:
        replay = load_route_replay(roads_path, replay_path, args.network_replay, area=area)
        viewer = None
        if args.viewer:
            elevation_path = args.elevation or area.elevation_path
            data = map_data(elevation_path, replay_path, args.network_replay, roads_path, area=area)
            data["live_routes"] = True
            demo_route = DEMO_ROUTES.get(args.area)
            if demo_route and all(node in replay.graph.positions for node in demo_route):
                data["route_example"] = demo_route
            viewer = render_map_html(data).encode("utf-8")
        serve_routes(replay, args.port, viewer)
    except (OSError, ValueError, RasterioError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()

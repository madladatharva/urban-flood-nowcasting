"""Serve the historical Kurla route comparison on localhost."""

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

from real_terrain import CELLS_PER_SIDE, STUDY_CRS, study_grid_transform
from replay_map import read_replay, validate_replay_comparison
from roads import FLAG_THRESHOLD_CM, read_osm
from routing import RoadGraph, Route, build_road_graph, screen_route, shortest_path

MODEL_NOTICE = (
    "Historical simulation. Route screening uses modelled depth for a single replay time. "
    "Passability, turn restrictions, and real closures require independent checks."
)
ROAD_ATTRIBUTION = {
    "name": "OpenStreetMap contributors",
    "licence": "ODbL",
    "url": "https://www.openstreetmap.org/copyright",
}


class RequestError(Exception):
    def __init__(self, status: HTTPStatus, message: str):
        super().__init__(message)
        self.status = status


def utc_stamp(time: datetime) -> str:
    return time.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass
class RouteReplay:
    graph: RoadGraph
    coordinates: dict[int, tuple[float, float]]
    scenarios: dict[str, dict[datetime, list[float]]]

    def metadata(self) -> dict:
        return {
            "study_area": "Kurla, Mumbai",
            "valid_times_utc": [utc_stamp(time) for time in self.scenarios["baseline"]],
            "scenarios": list(self.scenarios),
            "threshold_cm": FLAG_THRESHOLD_CM,
            "notice": MODEL_NOTICE,
            "road_attribution": ROAD_ATTRIBUTION,
        }

    def nodes(self) -> dict:
        return {
            "nodes": [
                {"id": node, "longitude": lon, "latitude": lat}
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
            "notice": MODEL_NOTICE,
            "road_attribution": ROAD_ATTRIBUTION,
        }

    def describe_route(self, route: Route) -> dict:
        return {
            "distance_m": round(route.metres, 2),
            "geometry": {
                "type": "LineString",
                "coordinates": [self.coordinates[node] for node in route.nodes],
            },
        }


def load_route_replay(roads: Path, baseline: Path, network_replay: Path | None) -> RouteReplay:
    grid_transform = study_grid_transform()
    shape = (CELLS_PER_SIDE, CELLS_PER_SIDE)
    initial = read_replay(baseline, shape, grid_transform)
    if initial["inlets"]:
        raise ValueError("The baseline replay must have no drains.")
    datasets = {"baseline": initial}
    if network_replay is not None:
        network = read_replay(network_replay, shape, grid_transform)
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


def serve_routes(replay: RouteReplay, port: int) -> None:
    class RouteHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            status, data = handle_get(replay, self.path)
            body = json.dumps(data, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", port), RouteHandler) as server:
        print(f"Kurla replay API at http://127.0.0.1:{server.server_port}/api/v1/replay", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--roads", type=Path, default=Path("data/kurla_osm_map.json"))
    parser.add_argument("--replay", type=Path, default=Path("outputs/kurla_replay_depth.tif"))
    parser.add_argument("--network-replay", type=Path, help="Optional replay with the pipe network")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535.")
    try:
        replay = load_route_replay(args.roads, args.replay, args.network_replay)
        serve_routes(replay, args.port)
    except (OSError, ValueError, RasterioError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()

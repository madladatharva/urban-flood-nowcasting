"""Compare routes and modelled water exposure on the directed road graph."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from heapq import heappop, heappush
from math import inf
from zoneinfo import ZoneInfo

from pravah.mobility.roads import FLAG_THRESHOLD_CM, projected_ways, segment_metres, separate_level, split_across_cells

Point = tuple[float, float]
IST = ZoneInfo("Asia/Kolkata")
SLOW_DEPTH_CM = 2.0


@dataclass(frozen=True)
class TravelProfile:
    name: str | None
    threshold_cm: float
    caution_cm: float
    speed_kmh: float


TRAVEL_PROFILES = {
    "pedestrian": TravelProfile("pedestrian", 10.0, 5.0, 4.5),
    "two_wheeler": TravelProfile("two_wheeler", 15.0, 8.0, 22.0),
    "car": TravelProfile("car", 25.0, 12.0, 26.0),
    "emergency": TravelProfile("emergency", 40.0, 20.0, 36.0),
}
DEFAULT_PROFILE = TravelProfile(None, FLAG_THRESHOLD_CM, 5.0, TRAVEL_PROFILES["car"].speed_kmh)


@dataclass(frozen=True)
class Edge:
    target: int
    metres: float
    cells: tuple[int, ...]
    unassessed: bool = False


@dataclass
class RoadGraph:
    positions: dict[int, Point]
    outgoing: dict[int, list[Edge]]
    street_names: dict[int, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Route:
    nodes: tuple[int, ...]
    edges: tuple[Edge, ...]
    metres: float


@dataclass(frozen=True)
class ScreenedRoute:
    alternative: Route | None
    shortest_flagged: bool


@dataclass
class RoutingOverlays:
    """Verified observations keyed by flattened, row-major pilot cell."""

    cell_depth_overrides: dict[int, float] = field(default_factory=dict)
    blocked_cells: set[int] = field(default_factory=set)


def _motor_direction(tags: dict) -> int | None:
    """Return 1 for forward, -1 for reverse, 0 for both, or None to exclude."""
    rules = ("motorcar", "motor_vehicle", "vehicle", "access")
    directions = ("oneway:motorcar", "oneway:motor_vehicle", "oneway")
    if any(key + ":conditional" in tags for key in (*rules, *directions)):
        return None
    access = next((tags[key] for key in rules if key in tags), "yes")
    if access not in ("yes", "permissive", "designated"):
        return None
    oneway = next((tags[key] for key in directions if key in tags), None)
    if oneway is None:
        return int(tags.get("junction") == "roundabout" or tags["highway"] == "motorway")
    if oneway in ("yes", "1", "true"):
        return 1
    if oneway in ("-1", "reverse"):
        return -1
    if oneway in ("no", "0", "false"):
        return 0
    return None


def build_road_graph(data: dict, *, crs, grid_transform, shape: tuple[int, int], ways=None) -> RoadGraph:
    """Join roads only at a shared OpenStreetMap node and keep edges inside the grid."""
    positions = {}
    outgoing = {}
    street_names: dict[int, set[str]] = {}
    rows, columns = shape
    ways = projected_ways(data, crs=crs, grid_transform=grid_transform) if ways is None else ways
    for way, vertices in ways:
        tags = way["tags"]
        direction = _motor_direction(tags)
        if direction is None:
            continue
        node_ids = way.get("nodes")
        if not isinstance(node_ids, list) or len(node_ids) != len(vertices):
            raise ValueError("Routing needs a map extract with original road node IDs.")
        unassessed = separate_level(tags)
        name = tags.get("name") or tags.get("ref")
        name = name.strip() if isinstance(name, str) else ""
        for first, second, start, end in zip(node_ids, node_ids[1:], vertices, vertices[1:]):
            if not all(0 <= x < columns and 0 <= y < rows for x, y in (start, end)):
                continue
            if first == second or start == end:
                continue
            pieces = split_across_cells(start, end, rows=rows, columns=columns)
            if not pieces:
                continue
            distance = segment_metres(start, end, grid_transform)
            cells = tuple(piece.cell for piece in pieces)
            positions[first], positions[second] = start, end
            if name:
                street_names.setdefault(first, set()).add(name)
                street_names.setdefault(second, set()).add(name)
            if direction >= 0:
                outgoing.setdefault(first, []).append(Edge(second, distance, cells, unassessed))
            if direction <= 0:
                outgoing.setdefault(second, []).append(Edge(first, distance, cells, unassessed))
    return RoadGraph(positions, outgoing, {node: tuple(sorted(names)) for node, names in street_names.items()})


def shortest_path(
    graph: RoadGraph, start: int, end: int, blocked_cells: set[int] | None = None
) -> Route | None:
    """Use Dijkstra. With a depth screen, exclude unassessed and flagged edges."""
    if start not in graph.positions or end not in graph.positions:
        raise ValueError("Both route endpoints must be mapped road nodes inside the study area.")
    return shortest_paths_to(graph, start, {end}, blocked_cells).get(end)


def shortest_paths_to(
    graph: RoadGraph, start: int, destinations: set[int], blocked_cells: set[int] | None = None,
) -> dict[int, Route]:
    """Find the shortest path to each reachable target in one Dijkstra search."""
    if start not in graph.positions:
        raise ValueError("The start must be a mapped road node inside the study area.")
    pending = set(destinations)
    routes = {}
    queue = [(0.0, start)]
    distances = {start: 0.0}
    previous = {}
    while queue and pending:
        distance, node = heappop(queue)
        if distance != distances[node]:
            continue
        if node in pending:
            nodes, edges = [node], []
            parent = node
            while parent != start:
                parent, edge = previous[parent]
                nodes.append(parent)
                edges.append(edge)
            routes[node] = Route(tuple(reversed(nodes)), tuple(reversed(edges)), distance)
            pending.remove(node)
            if not pending:
                break
        for edge in graph.outgoing.get(node, ()):
            if blocked_cells is not None and (
                edge.unassessed or any(cell in blocked_cells for cell in edge.cells)
            ):
                continue
            next_distance = distance + edge.metres
            if next_distance < distances.get(edge.target, inf):
                distances[edge.target] = next_distance
                previous[edge.target] = node, edge
                heappush(queue, (next_distance, edge.target))
    return routes


def effective_depth(cell: int, depths_cm: list[float], verified_overlays: RoutingOverlays | None = None) -> float:
    modelled = depths_cm[cell]
    return max(modelled, verified_overlays.cell_depth_overrides.get(cell, modelled)) if verified_overlays else modelled


def blocked_depth_cells(
    depth_cm: list[float], threshold_cm: float, verified_overlays: RoutingOverlays | None = None,
) -> set[int]:
    blocked = {cell for cell, depth in enumerate(depth_cm) if depth >= threshold_cm}
    if verified_overlays:
        blocked.update(verified_overlays.blocked_cells)
        blocked.update(cell for cell, depth in verified_overlays.cell_depth_overrides.items() if depth >= threshold_cm)
    return blocked


def screen_route(
    graph: RoadGraph, reference: Route, depth_cm: list[float], threshold_cm: float = FLAG_THRESHOLD_CM,
    *, verified_overlays: RoutingOverlays | None = None,
) -> ScreenedRoute:
    blocked = blocked_depth_cells(depth_cm, threshold_cm, verified_overlays)
    closure_cells = verified_overlays.blocked_cells if verified_overlays else set()
    return ScreenedRoute(
        shortest_path(graph, reference.nodes[0], reference.nodes[-1], blocked),
        any((closure_cells if edge.unassessed else blocked).intersection(edge.cells) for edge in reference.edges),
    )


def route_cells(route: Route, stationary_cell: int | None = None) -> set[int]:
    cells = {cell for edge in route.edges for cell in edge.cells}
    if stationary_cell is not None:
        cells.add(stationary_cell)
    return cells


def unverified_cautions(
    route: Route, unverified_cells: dict[int, list[dict]], stationary_cell: int | None = None,
) -> list[dict]:
    cautions = [report for cell in route_cells(route, stationary_cell) for report in unverified_cells.get(cell, ())]
    return sorted(cautions, key=lambda report: report["id"], reverse=True)


def edge_depth(edge: Edge, depths_cm: list[float], verified_overlays: RoutingOverlays | None = None) -> float:
    return max((effective_depth(cell, depths_cm, verified_overlays) for cell in edge.cells), default=0.0)


def route_metrics(
    route: Route, depths_cm: list[float], profile: TravelProfile, *, stationary_cell: int | None = None,
    verified_overlays: RoutingOverlays | None = None,
) -> dict:
    peak = effective_depth(stationary_cell, depths_cm, verified_overlays) if stationary_cell is not None else 0.0
    minutes = 0.0
    for edge in route.edges:
        depth = edge_depth(edge, depths_cm, verified_overlays)
        peak = max(peak, depth)
        speed_fraction = 0.45 if depth >= profile.caution_cm else 0.70 if depth >= SLOW_DEPTH_CM else 1.0
        minutes += 0.06 * edge.metres / (profile.speed_kmh * speed_fraction)
    closure = bool(verified_overlays and verified_overlays.blocked_cells & route_cells(route, stationary_cell))
    risk = "unsafe" if closure or peak >= profile.threshold_cm else "caution" if peak >= profile.caution_cm else "safe"
    return {
        "vehicle": profile.name,
        "max_depth_cm": round(peak, 2),
        "risk_level": risk,
        "estimated_minutes": round(minutes, 1),
        **({"intersects_verified_closure": True} if closure else {}),
    }


def utc_stamp(time: datetime) -> str:
    return time.astimezone(UTC).isoformat().replace("+00:00", "Z")


def temporal_advisory(
    route: Route, scenario_frames: dict[datetime, list[float]], selected_time: datetime,
    profile: TravelProfile, *, stationary_cell: int | None = None,
    verified_overlays: dict[datetime, RoutingOverlays] | None = None,
    unassessed: bool = False,
) -> dict:
    """Compare the drawn path across the full run and report its lookahead from the selected frame."""
    cells = route_cells(route, stationary_cell)
    unknown = unassessed or any(edge.unassessed for edge in route.edges)
    timeline = []
    for time, depths in sorted(scenario_frames.items()):
        overlays = (verified_overlays or {}).get(time)
        model_peak = max((depths[cell] for cell in cells), default=0.0)
        reported_peak = (max((overlays.cell_depth_overrides.get(cell, 0.0) for cell in cells), default=0.0)
                         if overlays else 0.0)
        closure = bool(overlays and overlays.blocked_cells & cells)
        timeline.append((time, max(model_peak, reported_peak), closure, reported_peak > model_peak, model_peak))
    frames = [item for item in timeline if item[0] >= selected_time]
    _, peak_now, closed_now, reported_now, _ = frames[0]
    safe_now = peak_now < profile.threshold_cm and not unknown and not closed_now
    first_unsafe = next((item for item in frames[1:] if item[1] >= profile.threshold_cm or item[2]), None)
    if not safe_now:
        status = "unsafe_now"
        if closed_now:
            message = "A verified report marks part of this route impassable at the selected time."
        elif reported_now and peak_now >= profile.threshold_cm:
            message = "A verified depth report reaches the travel-mode limit at the selected time."
        else:
            message = ("The route crosses a road level with unknown flood depth."
                       if unknown else "Modelled depths reach the travel-mode limit at the selected time.")
    elif first_unsafe:
        status = "deteriorating"
        time, depth, closure, reported, _ = first_unsafe
        local = time.astimezone(IST).strftime("%H:%M IST")
        if closure:
            message = f"A verified report marks part of this route impassable at {local}."
        elif reported:
            message = f"A verified depth report reaches {depth:.1f} cm along this route at {local}."
        else:
            message = f"Below the mode limit at the selected time. The model reaches {depth:.1f} cm by {local}."
    else:
        status = "clear_window"
        message = "Modelled depths stay below the travel-mode limit through the remaining window."
    departures = []
    available = []
    for time, depth, closure, reported, model_peak in timeline:
        risk = ("avoid" if closure or depth >= profile.threshold_cm else "unknown" if unknown else
                "caution" if depth >= min(SLOW_DEPTH_CM, profile.caution_cm) else "clear")
        stamp = utc_stamp(time)
        departures.append({"time_utc": stamp, "modelled_peak_cm": round(model_peak, 2),
                           "effective_peak_cm": round(depth, 2), "risk": risk,
                           "verified_closure": closure, "verified_depth_override": reported})
        if risk in {"clear", "caution"}:
            available.append((depth, time, stamp))
    best = min(available, default=None)
    return {
        "status": status,
        "departure_window": {"frames": departures, "recommended_time_utc": best[2] if best else None,
                             "clearance_cm": profile.threshold_cm},
        "safe_now": safe_now,
        "first_unsafe_time_utc": utc_stamp(first_unsafe[0]) if first_unsafe else None,
        "peak_future_depth_cm": round(max(depth for _, depth, _, _, _ in frames), 2),
        "frame_depths": [
            {"time_utc": utc_stamp(time), "max_depth_cm": round(depth, 2),
             "safe": depth < profile.threshold_cm and not unknown and not closure}
            for time, depth, closure, _, _ in frames
        ],
        "message": message,
    }


def route_comparison(graph: RoadGraph, start: int, end: int, scenarios: list[list[dict]]) -> dict:
    if start == end:
        raise ValueError("Choose two distinct route endpoints.")
    reference = shortest_path(graph, start, end)
    if reference is None:
        raise ValueError("There is no mapped route between these endpoints inside the study area.")

    def display(route: Route) -> dict:
        return {
            "metres": round(route.metres, 2),
            "points": [[round(x, 3), round(y, 3)] for x, y in (graph.positions[node] for node in route.nodes)],
        }

    def compare(frame: dict) -> dict:
        screened = screen_route(graph, reference, frame["depth_cm"])
        alternative = screened.alternative
        return {
            "alternative": display(alternative) if alternative is not None else None,
            "same_path": alternative == reference,
            "shortest_flagged": screened.shortest_flagged,
        }

    return {
        "shortest": display(reference),
        "shortest_unassessed": any(edge.unassessed for edge in reference.edges),
        "scenarios": [[compare(frame) for frame in frames] for frames in scenarios],
    }

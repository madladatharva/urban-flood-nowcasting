"""Compare routes on the mapped road graph and one simulated depth layer."""

from dataclasses import dataclass, field
from heapq import heappop, heappush
from math import inf

from roads import FLAG_THRESHOLD_CM, projected_ways, segment_metres, separate_level, split_across_cells

Point = tuple[float, float]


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


def build_road_graph(data: dict, *, crs, grid_transform, shape: tuple[int, int]) -> RoadGraph:
    """Join roads only at a shared OpenStreetMap node and keep edges inside the grid."""
    positions = {}
    outgoing = {}
    street_names: dict[int, set[str]] = {}
    rows, columns = shape
    for way, vertices in projected_ways(data, crs=crs, grid_transform=grid_transform):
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
    queue = [(0.0, start)]
    distances = {start: 0.0}
    previous = {}
    while queue:
        distance, node = heappop(queue)
        if distance != distances[node]:
            continue
        if node == end:
            nodes, edges = [end], []
            while node != start:
                node, edge = previous[node]
                nodes.append(node)
                edges.append(edge)
            return Route(tuple(reversed(nodes)), tuple(reversed(edges)), distance)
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
    return None


def screen_route(graph: RoadGraph, reference: Route, depth_cm: list[float]) -> ScreenedRoute:
    blocked = {cell for cell, depth in enumerate(depth_cm) if depth >= FLAG_THRESHOLD_CM}
    return ScreenedRoute(
        shortest_path(graph, reference.nodes[0], reference.nodes[-1], blocked),
        any(not edge.unassessed and blocked.intersection(edge.cells) for edge in reference.edges),
    )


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

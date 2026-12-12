"""Find mapped facilities and modelled high-ground candidates inside a pilot."""

from dataclasses import asdict, dataclass
from math import floor, fsum, isfinite
from typing import Iterable

from rasterio.transform import rowcol, xy
from rasterio.warp import transform

from pravah.mobility.roads import segment_metres
from pravah.mobility.routing import RoadGraph, RoutingOverlays, effective_depth

DRY_DEPTH_CM = 5.0
HIGH_GROUND_DRY_CM = 2.0
FACILITY_NOTICE = "Modelled refuge candidates. Facility opening, capacity, access and official designation are unverified."
MEDICAL = {"hospital", "clinic", "doctors", "pharmacy"}
REFUGES = {"school", "college", "university", "community_centre", "place_of_worship",
           "police", "fire_station", "shelter", "townhall"}
EVACUATION_CATEGORIES = {"any", "medical", "shelter", "high_ground"}


@dataclass(frozen=True)
class Facility:
    id: str
    name: str
    category: str
    osm_type: str
    lat: float
    lon: float
    row: int
    col: int
    elevation_m: float
    node_id: int
    grid_point: tuple[float, float]
    road_offset_m: float
    assembly_basis: str | None = None

    def at_depth(
        self, depths_cm: list[float], columns: int, threshold_cm: float,
        *, verified_overlays: RoutingOverlays | None = None,
    ) -> dict:
        cell = self.row * columns + self.col
        depth = effective_depth(cell, depths_cm, verified_overlays)
        closure = bool(verified_overlays and cell in verified_overlays.blocked_cells)
        return {
            **asdict(self), "depth_cm": round(depth, 2),
            "is_dry": depth < DRY_DEPTH_CM, "accessible": depth < threshold_cm and not closure,
            **({"verified_road_blocked": True} if closure else {}),
        }


def _facility_type(tags):
    amenity = tags.get("amenity")
    healthcare = tags.get("healthcare")
    if amenity in MEDICAL or healthcare not in (None, "", "no"):
        return "medical", amenity if amenity in MEDICAL else ("healthcare" if healthcare == "yes" else healthcare)
    if amenity in REFUGES:
        return "shelter", amenity
    if tags.get("railway") == "station":
        return "transit", "railway_station"
    if amenity == "bus_station" or tags.get("highway") == "bus_stop":
        return "transit", "bus_station" if amenity == "bus_station" else "bus_stop"
    return None


def _centroid(points, grid_transform):
    if len(points) < 2:
        return None
    origin_x, origin_y = points[0]
    if len(points) >= 4 and points[0] == points[-1]:
        local = [(x - origin_x, y - origin_y) for x, y in points]
        sides = [(a, b, c, d, a * d - c * b) for (a, b), (c, d) in zip(local, local[1:])]
        twice_area = fsum(cross for _, _, _, _, cross in sides)
        if abs(twice_area) > 1e-12:
            return (
                origin_x + fsum((a + c) * cross for a, _, c, _, cross in sides) / (3 * twice_area),
                origin_y + fsum((b + d) * cross for _, b, _, d, cross in sides) / (3 * twice_area),
            )
    edges = [(a, b, segment_metres(a, b, grid_transform)) for a, b in zip(points, points[1:])]
    length = fsum(weight for _, _, weight in edges)
    if length == 0:
        return points[0]
    return tuple(fsum((a[i] + b[i]) * weight for a, b, weight in edges) / (2 * length) for i in (0, 1))


def _destination_nodes(graph, shape):
    rows, columns = shape
    targets = {edge.target for edges in graph.outgoing.values() for edge in edges}
    return {node: point for node, point in graph.positions.items() if node in targets
            and 0 <= point[0] < columns and 0 <= point[1] < rows}


def _street(graph, node):
    return next(iter(graph.street_names.get(node, ())), "")


def _make_facility(id_, name, category, osm_type, point, distance, node, elevations, crs, grid_transform,
                   assembly_basis=None):
    column, row = point
    r, c = floor(row), floor(column)
    x, y = xy(grid_transform, row, column, offset="ul")
    longitude, latitude = transform(crs, "EPSG:4326", [x], [y])
    return Facility(id_, name, category, osm_type, round(latitude[0], 6), round(longitude[0], 6), r, c,
                    round(float(elevations[r][c]), 2), node, point, round(distance, 2), assembly_basis)


def _localized_name(tags):
    for key in ("name", "name:en", "name:mr", "official_name"):
        if isinstance(name := tags.get(key), str) and name.strip():
            return name.strip()
    return ""


def extract_facilities(osm: dict, elevations, graph: RoadGraph, *, crs, grid_transform) -> list[Facility]:
    """Extract useful OSM nodes and ways and attach each to an eligible road node."""
    rows, columns = shape = len(elevations), len(elevations[0])
    destinations = _destination_nodes(graph, shape)
    if not destinations:
        return []
    elements = osm["elements"]
    nodes = [element for element in elements if element.get("type") == "node"
             and all(isinstance(element.get(key), (int, float)) and isfinite(element[key])
                     for key in ("lon", "lat"))]
    points = {}
    if nodes:
        xs, ys = transform("EPSG:4326", crs, [node["lon"] for node in nodes], [node["lat"] for node in nodes])
        pixel_rows, pixel_cols = rowcol(grid_transform, xs, ys, op=lambda value: value)
        points = {node["id"]: (col, row) for node, col, row in zip(nodes, pixel_cols, pixel_rows)}

    candidates = []
    for element in elements:
        osm_type = element.get("type")
        tags = element.get("tags", {})
        facility_type = _facility_type(tags)
        if facility_type is None or osm_type not in {"node", "way"}:
            continue
        if osm_type == "node":
            point = points.get(element["id"])
        else:
            refs = element.get("nodes", ())
            point = (_centroid([points[ref] for ref in refs], grid_transform)
                     if all(ref in points for ref in refs) else None)
        if point is None or not (0 <= point[0] < columns and 0 <= point[1] < rows):
            continue
        distance, node = min((segment_metres(point, target, grid_transform), node)
                             for node, target in destinations.items())
        if distance <= 120:
            category, kind = facility_type
            candidates.append((_localized_name(tags), category, kind, osm_type, element["id"], point, distance, node))

    result = []
    unique = []
    for name, category, kind, osm_type, osm_id, point, distance, node in sorted(
        candidates, key=lambda item: (not item[0], item[3] != "node", item[4]),
    ):
        normalized = " ".join(name.casefold().split())
        for other_name, other_category, other_kind, other_point in unique:
            if category != other_category:
                continue
            near = segment_metres(point, other_point, grid_transform)
            if (normalized and normalized == other_name and near <= 60) or (
                not (normalized and other_name) and kind == other_kind and near <= 25
            ):
                break
        else:
            unique.append((normalized, category, kind, point))
            street = _street(graph, node)
            label = kind.replace("_", " ").capitalize()
            fallback = f"{label} near {street}" if street else f"Mapped {label.lower()}"
            result.append(_make_facility(f"{osm_type}/{osm_id}", name or fallback, category, osm_type, point,
                                         distance, node, elevations, crs, grid_transform))
    return sorted(result, key=lambda site: (site.category, site.name.casefold(), site.id))


def high_ground_points(
    elevations, graph: RoadGraph, frames: Iterable[list[float]], *, crs, grid_transform,
) -> list[Facility]:
    """Greedily choose up to three spaced road destinations from elevation and peak depth."""
    shape = len(elevations), len(elevations[0])
    _, columns = shape
    frame_depths = tuple(frames)
    if not frame_depths:
        return []
    candidates = []
    for node, point in _destination_nodes(graph, shape).items():
        column, row = map(floor, point)
        elevation = float(elevations[row][column])
        peak = max(frame[row * columns + column] for frame in frame_depths)
        candidates.append((peak, -elevation, node, point))

    dry = [candidate for candidate in candidates if candidate[0] < HIGH_GROUND_DRY_CM]
    ranked = sorted(dry, key=lambda item: (item[1], item[0], item[2])) if dry else sorted(candidates)
    basis = "dry_across_window" if dry else "lowest_peak_fallback"
    selected = []
    for _, _, node, point in ranked:
        if any(segment_metres(point, site.grid_point, grid_transform) < 150 for site in selected):
            continue
        name = f"High Ground #{len(selected) + 1}"
        if street := _street(graph, node):
            name += f" ({street})"
        selected.append(_make_facility(f"high_ground/{node}", name, "high_ground", "derived", point,
                                       0, node, elevations, crs, grid_transform, basis))
        if len(selected) == 3:
            break
    return selected

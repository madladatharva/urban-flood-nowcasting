"""Clip OpenStreetMap road lines to the cells of the terrain grid."""

from dataclasses import dataclass
import json
from math import ceil, floor, hypot, isfinite
from typing import TextIO

from rasterio.transform import rowcol
from rasterio.warp import transform

ROAD_CLASSES = {
    "motorway", "trunk", "primary", "secondary", "tertiary", "unclassified",
    "residential", "living_street", "service", "motorway_link", "trunk_link",
    "primary_link", "secondary_link", "tertiary_link",
}
FLAG_THRESHOLD_CM = 10


@dataclass(frozen=True)
class RoadPiece:
    start: tuple[float, float]
    end: tuple[float, float]
    cell: int


def split_across_cells(start, end, *, rows: int, columns: int) -> list[RoadPiece]:
    """Split a line at every crossed cell edge in fractional column/row coordinates."""
    x, y = start
    dx, dy = end[0] - x, end[1] - y
    if dx == 0 and dy == 0:
        return []
    cuts = [0.0, 1.0]
    for origin, change, limit in ((x, dx, columns), (y, dy, rows)):
        if change:
            last = origin + change
            begin = max(0, floor(min(origin, last)) + 1)
            end = min(limit, ceil(max(origin, last)) - 1)
            for edge in range(begin, end + 1):
                fraction = (edge - origin) / change
                if 0 < fraction < 1:
                    cuts.append(fraction)
    cuts.sort()

    pieces = []
    for first, last in zip(cuts, cuts[1:]):
        if last - first <= 1e-10:
            continue
        middle = (first + last) / 2
        column, row = floor(x + dx * middle), floor(y + dy * middle)
        if 0 <= row < rows and 0 <= column < columns:
            pieces.append(RoadPiece(
                (x + dx * first, y + dy * first),
                (x + dx * last, y + dy * last),
                row * columns + column,
            ))
    return pieces


def separate_level(tags: dict) -> bool:
    return (
        any(tags.get(key, "no") not in ("", "no") for key in ("bridge", "tunnel", "covered"))
        or tags.get("layer", "0") not in ("", "0")
        or tags.get("location") == "underground"
    )


def read_osm(source: TextIO) -> dict:
    data = json.load(source)
    if not isinstance(data, dict) or data.get("remark") or not isinstance(data.get("elements"), list):
        raise ValueError("Expected a complete OpenStreetMap JSON extract.")
    return data


def projected_ways(data: dict, *, crs, grid_transform):
    nodes = {item["id"]: item for item in data["elements"] if item.get("type") == "node"}
    coordinate_index = {}
    roads = []
    for way in data["elements"]:
        tags = way.get("tags", {})
        if way.get("type") != "way" or tags.get("highway") not in ROAD_CLASSES or tags.get("area") == "yes":
            continue
        try:
            geometry = way.get("geometry")
            if geometry is None:
                geometry = [nodes[ref] for ref in way["nodes"]]
            coordinates = [(float(point["lon"]), float(point["lat"])) for point in geometry]
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"Road {way.get('id')} has invalid geometry.") from error
        if len(geometry) < 2:
            continue
        if any(not isfinite(value) for pair in coordinates for value in pair):
            raise ValueError(f"Road {way.get('id')} has non-finite coordinates.")
        indexes = [coordinate_index.setdefault(point, len(coordinate_index)) for point in coordinates]
        roads.append((way, indexes))
    if not coordinate_index:
        return
    longitudes, latitudes = zip(*coordinate_index)
    xs, ys = transform("EPSG:4326", crs, longitudes, latitudes)
    pixel_rows, pixel_columns = rowcol(grid_transform, xs, ys, op=lambda value: value)
    positions = list(zip(pixel_columns, pixel_rows))
    for way, indexes in roads:
        yield way, [positions[index] for index in indexes]


def segment_metres(start, end, grid_transform) -> float:
    return hypot((end[0] - start[0]) * grid_transform.a, (end[1] - start[1]) * grid_transform.e)


def road_layer(source: TextIO, *, crs, grid_transform, shape: tuple[int, int]) -> dict:
    return project_road_layer(read_osm(source), crs=crs, grid_transform=grid_transform, shape=shape)


def project_road_layer(data: dict, *, crs, grid_transform, shape: tuple[int, int], ways=None) -> dict:
    rows, columns = shape
    names = []
    pieces = []
    ways = projected_ways(data, crs=crs, grid_transform=grid_transform) if ways is None else ways
    for way, vertices in ways:
        tags = way["tags"]
        first_piece = len(pieces)
        unassessed = separate_level(tags)
        for start, end in zip(vertices, vertices[1:]):
            for piece in split_across_cells(start, end, rows=rows, columns=columns):
                x0, y0 = piece.start
                x1, y1 = piece.end
                pieces.append({
                    "from": [round(x0, 3), round(y0, 3)],
                    "to": [round(x1, 3), round(y1, 3)],
                    "cell": piece.cell,
                    "road": len(names),
                    "length_m": round(segment_metres(piece.start, piece.end, grid_transform), 3),
                    "unassessed": unassessed,
                })
        if len(pieces) > first_piece:
            label = tags.get("name") or tags.get("ref") or "Unnamed " + tags["highway"].replace("_", " ")
            names.append(str(label))
    if not pieces:
        raise ValueError("No road centre lines intersect the study grid.")
    return {
        "snapshot": data.get("osm3s", {}).get("timestamp_osm_base"),
        "flag_threshold_cm": FLAG_THRESHOLD_CM,
        "names": names,
        "pieces": pieces,
    }

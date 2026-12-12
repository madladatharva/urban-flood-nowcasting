"""Estimate fractional land cover from a local OpenStreetMap extract."""

from collections import defaultdict
from dataclasses import dataclass
from math import ceil, floor, isfinite
from typing import TextIO

import numpy as np
from rasterio.features import rasterize
from rasterio.transform import Affine, rowcol
from rasterio.warp import transform

from pravah.mobility.roads import read_osm, separate_level

SAMPLES_PER_CELL = 6
# Impervious fraction, Manning roughness, potential infiltration in mm/hour.
URBAN = (0.75, 0.035, 8.0)
PAVED = (0.90, 0.025, 4.0)
GREEN = (0.35, 0.060, 14.0)
GREEN_LANDUSE = {"grass", "farmland", "farmyard", "forest", "meadow", "orchard", "allotments", "village_green"}
PAVED_LANDUSE = {"commercial", "industrial", "retail", "railway"}
ROAD_WIDTHS_M = {"motorway": 18, "trunk": 14, "primary": 12, "secondary": 10, "tertiary": 8}


@dataclass(frozen=True)
class LandCover:
    impervious_fraction: np.ndarray
    manning_n: np.ndarray
    infiltration_rate_mm_per_hr: np.ndarray


def _area_cover(tags):
    if (
        tags.get("building") not in (None, "", "no")
        or tags.get("amenity") in {"parking", "parking_space"}
        or tags.get("landuse") in PAVED_LANDUSE
        or (tags.get("area") == "yes" and tags.get("highway", "").removesuffix("_link") in ROAD_WIDTHS_M)
    ):
        return "paved"
    if (
        tags.get("landuse") in GREEN_LANDUSE
        or tags.get("leisure") in {"park", "garden", "nature_reserve"}
        or tags.get("natural") in {"wood", "grassland", "scrub"}
    ):
        return "green"
    return None


def _line_width(tags):
    if separate_level(tags):
        return None
    highway = tags.get("highway", "")
    default = ROAD_WIDTHS_M.get(highway.removesuffix("_link"))
    if default is None and tags.get("railway") in {"rail", "light_rail", "tram", "narrow_gauge"}:
        default = 5
    if default is None:
        return None
    try:
        width = float(tags.get("width", default))
    except (TypeError, ValueError):
        return default
    return width if isfinite(width) and width > 0 else default


def _rings(paths):
    """Join member ways using their shared endpoint IDs."""
    pending = [list(path) for path in paths if len(path) > 1]
    rings = []
    while pending:
        ring = pending.pop()
        while ring[0] != ring[-1]:
            for index, path in enumerate(pending):
                if ring[-1] == path[0]:
                    ring.extend(path[1:])
                elif ring[-1] == path[-1]:
                    ring.extend(reversed(path[:-1]))
                else:
                    continue
                pending.pop(index)
                break
            else:
                break
        if len(ring) >= 4 and ring[0] == ring[-1]:
            rings.append(ring)
    return rings


def _inside(point, ring):
    x, y = point
    inside = False
    for (x0, y0), (x1, y1) in zip(ring, ring[1:]):
        if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
            inside = not inside
    return inside


def _paint_line(mask, vertices, radius):
    """Mark sample centres within the buffered line in fine raster coordinates."""
    for (x0, y0), (x1, y1) in zip(vertices, vertices[1:]):
        left = max(0, floor(min(x0, x1) - radius))
        right = min(mask.shape[1], ceil(max(x0, x1) + radius))
        top = max(0, floor(min(y0, y1) - radius))
        bottom = min(mask.shape[0], ceil(max(y0, y1) + radius))
        if left >= right or top >= bottom:
            continue
        y, x = np.ogrid[top:bottom, left:right]
        x = x + 0.5 - x0
        y = y + 0.5 - y0
        dx, dy = x1 - x0, y1 - y0
        length_squared = dx * dx + dy * dy
        if length_squared:
            t = np.clip((x * dx + y * dy) / length_squared, 0, 1)
            x, y = x - t * dx, y - t * dy
        mask[top:bottom, left:right] |= x * x + y * y <= radius * radius


def read_landcover(source: TextIO, *, crs, grid_transform, shape: tuple[int, int]) -> LandCover:
    """Rasterize footprints and buffered centrelines, then area-weight each cell."""
    elements = read_osm(source)["elements"]
    nodes = [node for node in elements if node.get("type") == "node"]
    ways = {way["id"]: way for way in elements if way.get("type") == "way"}
    a, b, c, d, e, f = tuple(grid_transform)[:6]
    fine = Affine(a / SAMPLES_PER_CELL, b / SAMPLES_PER_CELL, c, d / SAMPLES_PER_CELL, e / SAMPLES_PER_CELL, f)
    fine_shape = tuple(size * SAMPLES_PER_CELL for size in shape)
    vertices = {}
    if nodes:
        xs, ys = transform("EPSG:4326", crs, [node["lon"] for node in nodes], [node["lat"] for node in nodes])
        rows, columns = rowcol(fine, xs, ys, op=lambda value: value)
        vertices = {node["id"]: (column, row) for node, column, row in zip(nodes, columns, rows)}
    polygons = defaultdict(list)
    represented = set()
    for relation in elements:
        tags = relation.get("tags", {})
        cover = _area_cover(tags)
        if relation.get("type") != "relation" or tags.get("type") != "multipolygon" or cover is None:
            continue
        groups = defaultdict(list)
        members = []
        for member in relation.get("members", []):
            way = ways.get(member.get("ref")) if member.get("type") == "way" else None
            if way:
                members.append(way)
                groups[member.get("role") or "outer"].append(way.get("nodes", ()))
        outer = [[vertices[ref] for ref in ring] for ring in _rings(groups["outer"])
                 if all(ref in vertices for ref in ring)]
        inner = [[vertices[ref] for ref in ring] for ring in _rings(groups["inner"])
                 if all(ref in vertices for ref in ring)]
        for shell in outer:
            holes = [hole for hole in inner if _inside(hole[0], shell)]
            polygons[cover].append({"type": "Polygon", "coordinates": [shell, *holes]})
        if outer:
            represented.update(way["id"] for way in members if _area_cover(way.get("tags", {})) == cover)

    lines = []
    for way in ways.values():
        tags = way.get("tags", {})
        refs = way.get("nodes", ())
        if len(refs) < 2 or any(ref not in vertices for ref in refs):
            continue
        points = [vertices[ref] for ref in refs]
        cover = _area_cover(tags)
        if cover and len(refs) >= 4 and refs[0] == refs[-1] and way["id"] not in represented:
            polygons[cover].append({"type": "Polygon", "coordinates": [points]})
        width = _line_width(tags)
        if width and tags.get("area") != "yes":
            lines.append((points, width / (2 * abs(fine.a))))

    paved, green = (
        rasterize(polygons[cover], out_shape=fine_shape, dtype="uint8").astype(bool)
        if polygons[cover] else np.zeros(fine_shape, dtype=bool)
        for cover in ("paved", "green")
    )
    for points, radius in lines:
        _paint_line(paved, points, radius)
    green &= ~paved
    blocks = (shape[0], SAMPLES_PER_CELL, shape[1], SAMPLES_PER_CELL)
    paved_fraction = paved.reshape(blocks).mean(axis=(1, 3))
    green_fraction = green.reshape(blocks).mean(axis=(1, 3))
    background = 1 - paved_fraction - green_fraction
    return LandCover(*(background * urban + paved_fraction * hard + green_fraction * soft
                       for urban, hard, soft in zip(URBAN, PAVED, GREEN)))

"""Build an on-demand 30 m surface replay from local city data."""

from dataclasses import asdict, replace
from math import floor, fsum, hypot
from time import perf_counter
from uuid import uuid4

import numpy as np
from rasterio.transform import from_origin
from rasterio.warp import transform

from pravah.cities.city_areas import CITY_CRS, WGS84, load_city_terrain
from pravah.model.grid_numpy import simulate_surface
from pravah.model.pump_optimizer import ALGORITHM, greedy_pumps, located_pumps, optimizer_options, search_impact
from pravah.operations.report_api import expect_fields
from pravah.operations.reports_db import number
from pravah.mobility.routing import utc_stamp
from pravah.mobility.roads import split_across_cells

CELL_SIZE = 30
CELLS = 30
HALF_WIDTH = CELL_SIZE * CELLS / 2
METHOD = ("30 m surface-runoff model using local Copernicus DEM. Non-coastal edges of the zoom are closed. "
          "Pipes, tides, and runoff entering from outside the square are outside the model. "
          "Differences from the containing macro cell reflect both local terrain and model boundaries. "
          "Fixed pilot labs can compare illustrative drainage scenarios. Street depths lack field validation.")


def _clip_segment(first, last):
    """Liang–Barsky clipping in the 30 × 30 canvas coordinate space."""
    x, y = first
    dx, dy = last[0] - x, last[1] - y
    start, end = 0.0, 1.0
    for p, q in ((-dx, x), (dx, CELLS - x), (-dy, y), (dy, CELLS - y)):
        if p == 0:
            if q < 0:
                return None
        elif p < 0:
            start = max(start, q / p)
        else:
            end = min(end, q / p)
        if end <= start:
            return None
    return ((x + start * dx, y + start * dy), (x + end * dx, y + end * dy))


def _roads_and_facilities(city, grid):
    macro = city.terrain
    inverse = ~grid

    def pixel(point):
        return inverse @ (macro.affine @ point)

    def rounded(point):
        return [round(float(value), 3) for value in point]

    # Translate the zoom extent into the already projected macro geometry.
    origin = (~macro.affine) @ (grid.c, grid.f)
    side = CELLS * CELL_SIZE / macro.area.cell_size_m
    left, top = origin
    right, bottom = left + side, top + side
    roads = []
    for osm_id, name, highway, unassessed, vertices in city.routing.mapped_roads:
        xmin, xmax = min(p[0] for p in vertices), max(p[0] for p in vertices)
        ymin, ymax = min(p[1] for p in vertices), max(p[1] for p in vertices)
        if xmax < left or xmin > right or ymax < top or ymin > bottom:
            continue
        points = [pixel(point) for point in vertices]
        lines, current = [], []
        for first, last in zip(points, points[1:]):
            segment = _clip_segment(first, last)
            if segment is None:
                current = []
                continue
            first, last = map(rounded, segment)
            if first == last:
                continue
            if current and current[-1] == first:
                current.append(last)
            else:
                current = [first, last]
                lines.append(current)
        if lines:
            roads.append({"id": f"way/{osm_id}", "name": name, "highway": highway,
                          "unassessed_level": unassessed, "polylines": lines})
    facilities = []
    for site in city.routing.mapped_facilities:
        if site.kind not in {"hospital", "clinic", "station", "fire_station", "police", "shelter"}:
            continue
        x, y = pixel(site.point)
        if 0 <= x < CELLS and 0 <= y < CELLS:
            facilities.append({"id": site.id, "name": site.name, "category": site.kind,
                               "lat": site.lat, "lon": site.lon, "grid_point": rounded((x, y))})
    return roads, facilities


def _bounds(grid):
    projected = [grid @ point for point in ((0, 0), (CELLS, 0), (CELLS, CELLS), (0, CELLS))]
    lon, lat = transform(CITY_CRS, WGS84, *zip(*projected))
    return {"west": min(lon), "south": min(lat), "east": max(lon), "north": max(lat),
            "corners": {key: [x, y] for key, x, y in zip(("nw", "ne", "se", "sw"), lon, lat)}}


def micro_zoom(city, body):
    expect_fields(body, {"lat", "lon", "locality_id", "sim_id", "rainfall_multiplier", "pumps", "auto_optimize_pumps"})
    locality_id = body.get("locality_id")
    if "locality_id" in body:
        if not isinstance(locality_id, str) or not locality_id or {"lat", "lon"} & body.keys():
            raise ValueError("Choose a locality ID or one latitude/longitude pair.")
        locality = city.localities.get(locality_id)
        if locality is None:
            raise LookupError("Unknown city locality.")
        lat, lon = locality.lat, locality.lon
        label = locality.name
    else:
        lat = number(body.get("lat"), "Latitude", low=-90, high=90)
        lon = number(body.get("lon"), "Longitude", low=-180, high=180)
        label = None

    area = city.terrain.area
    west, south, east, north = area.bounds
    if not (south <= lat <= north and west <= lon <= east):
        raise ValueError("The zoom centre falls outside this city's bounds.")
    point = city.terrain.point(lat, lon)
    macro_cell = city.routing.cell(point)
    if macro_cell is None:
        raise ValueError("The zoom centre is outside the model grid.")

    sim_id = body.get("sim_id")
    if "sim_id" in body and (not isinstance(sim_id, str) or not sim_id):
        raise ValueError("sim_id must be a nonempty string.")
    sim, _ = city.select({"sim_id": sim_id})
    multiplier = number(body.get("rainfall_multiplier", 1.0), "Rainfall multiplier", low=0.25, high=3)
    requested_pumps = body.get("pumps", [])
    if not isinstance(requested_pumps, list) or len(requested_pumps) > 4:
        raise ValueError("Supply a list of up to four virtual pumps.")
    pumps = []
    for pump in requested_pumps:
        expect_fields(pump, {"row", "col", "capacity_l_per_s"})
        if any(type(pump.get(key)) is not int or not 0 <= pump[key] < CELLS for key in ("row", "col")):
            raise ValueError("Each pump needs integer row and col in the 30 m zoom grid.")
        rate = number(pump.get("capacity_l_per_s"), "Pump capacity in L/s", low=0.01, high=5000)
        pumps.append((pump["row"], pump["col"], rate))

    count = None
    if "auto_optimize_pumps" in body:
        if pumps:
            raise ValueError("Choose automatic placement or manually placed pumps.")
        count, capacity, objective = optimizer_options(body["auto_optimize_pumps"], 300, "balanced")

    x, y = city.terrain.affine @ point
    affine = from_origin(x - HALF_WIDTH, y + HALF_WIDTH, CELL_SIZE, CELL_SIZE)
    terrain = load_city_terrain(replace(area, cell_size_m=CELL_SIZE), city.data_dir,
                                grid=((CELLS, CELLS), affine))
    land = terrain.land
    if not land.any() or int(terrain.sea.sum()) > 0.9 * CELLS ** 2:
        raise ValueError("The zoom is predominantly open water or has no modelled land.")
    macro_row, macro_col = divmod(macro_cell, city.terrain.elevation.shape[1])
    if not city.terrain.valid[macro_row, macro_col]:
        raise ValueError("The city DEM does not cover the zoom centre.")
    rain = sim.rainfall[:, macro_row, macro_col] * multiplier
    surface = city.metadata.get("surface_parameters", {})
    start = perf_counter()
    def solve(placements):
        return simulate_surface(
            terrain.elevation, rain, cell_size_m=CELL_SIZE, substep_seconds=60,
            active_mask=terrain.valid, sea_mask=terrain.sea, pumps=placements,
            impervious_fraction=np.full(land.shape, surface.get("impervious_fraction", .75)),
            infiltration_rate_mm_per_hr=np.full(land.shape, surface.get("infiltration_mm_per_hr", 8.0)),
            manning_n=np.full(land.shape, surface.get("manning_n", .035)),
        )
    clipped, facilities = _roads_and_facilities(city, affine)
    optimal = {}
    if count is None:
        run = solve(pumps)
    else:
        lengths = np.zeros(land.shape)
        streets = {}
        for road in clipped:
            if road["unassessed_level"]:
                continue
            for line in road["polylines"]:
                for first, last in zip(line, line[1:]):
                    for piece in split_across_cells(first, last, rows=CELLS, columns=CELLS):
                        row, col = divmod(piece.cell, CELLS)
                        lengths[row, col] += hypot(piece.end[0] - piece.start[0], piece.end[1] - piece.start[1]) * CELL_SIZE
                        streets.setdefault((row, col), road["name"])
        targets = [(floor(site["grid_point"][1]), floor(site["grid_point"][0]))
                   for site in facilities if site["category"] in {"hospital", "clinic", "shelter"}]
        search = greedy_pumps(solve, lambda trial: trial.depth_cm, lengths, targets, count, capacity, objective)
        run = search.result
        optimal = {
            "algorithm": ALGORITHM, "evaluations_run": search.evaluations, "requested_pump_count": count,
            "recommended_pumps": located_pumps(search, CITY_CRS, affine, lambda r, c: streets.get((r, c))),
            "impact": search_impact(search, lengths,
                                    pumped=fsum(item.pump_discharge_litres for item in run.balances),
                                    error=max(abs(item.balance_error_litres) for item in run.balances)),
        }
    elapsed = (perf_counter() - start) * 1000
    frames = []
    for time, amount, depth, balance in zip(city.times, rain, run.depth_cm, run.balances):
        frames.append({"time_utc": utc_stamp(time), "rainfall_mm": float(amount),
                       "depth_cm_row_major": [float(d) if active else None for d, active in
                                              zip(np.round(depth.ravel(), 2), terrain.valid.ravel())],
                       "peak_depth_cm": round(float(depth[land].max()), 2),
                       "cells_ge_15cm": int(((depth >= 15) & land).sum()),
                       "cells_ge_25cm": int(((depth >= 25) & land).sum()),
                       "water_balance": asdict(balance)})

    if label is None:
        nearest = min(city.localities.values(),
                      key=lambda site: hypot(site.lat - lat, (site.lon - lon) * .95), default=None)
        label = f"Near {nearest.name} ({lat:.5f}, {lon:.5f})" if nearest else f"{lat:.5f}, {lon:.5f}"
    macro_is_land = bool(city.terrain.land[macro_row, macro_col])
    macro_depth = float(sim.run.depth_cm[-1, macro_row, macro_col]) if macro_is_land else None
    for index, frame in enumerate(frames):
        frame["macro_cell_depth_cm"] = round(float(sim.run.depth_cm[index, macro_row, macro_col]), 2) if macro_is_land else None
    peak = float(run.depth_cm[-1, land].max())
    return {
        **optimal,
        "zoom_id": uuid4().hex, "city_id": area.key, "label": label, "sim_id": sim_id,
        "center_lat": lat, "center_lon": lon, "wgs84_bounds": _bounds(affine), "cell_size_m": CELL_SIZE,
        "rows": CELLS, "cols": CELLS, "crs": CITY_CRS, "transform": list(affine)[:6],
        "compute_ms": round(elapsed, 3),
        "elevation_m": [round(float(e), 2) if valid else None for e, valid in
                        zip(terrain.elevation.ravel(), terrain.valid.ravel())],
        "sea_mask": terrain.sea.ravel().tolist() if terrain.sea.any() else None,
        "frames": frames, "clipped_roads": clipped, "nearby_facilities": facilities, "methodology": METHOD,
        "warnings": list(terrain.warnings),
        "comparison_to_macro": {
            "valid_time_utc": utc_stamp(city.times[-1]), "micro_peak_depth_cm": round(peak, 2),
            "macro_cell_depth_cm": None if macro_depth is None else round(macro_depth, 2),
            "difference_cm": None if macro_depth is None else round(peak - macro_depth, 2),
            "macro_row": macro_row, "macro_col": macro_col, "macro_cell_size_m": area.cell_size_m,
            "additional_micro_rainfall_multiplier": multiplier,
            "same_rainfall_forcing": multiplier == 1,
        },
    }

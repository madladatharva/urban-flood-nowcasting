"""Build offline city runs and serve their baseline/what-if results from memory."""

from argparse import ArgumentParser
from collections import OrderedDict
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
import json
from math import floor
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Lock
from time import perf_counter
from uuid import uuid4

import numpy as np
import rasterio
from rasterio.errors import RasterioError
from rasterio.transform import Affine, rowcol
from rasterio.windows import Window

from pravah.operations.advisories import build_city_advisory, depth_level
from pravah.cities.city_areas import CITY_AREAS, CITY_CRS, CityTerrain, city_grid, load_city_terrain, load_localities
from pravah.mobility.city_routing import CityRouting
from pravah.operations.city_triage import summarize_city, watchlist
from pravah.model.forcing import FIELDS, city_inflow_cells, parse_forcing
from pravah.operations.gis_export import city_geojson, city_sitrep
from pravah.forecast.gfs_forecast import accumulation_bands, run_name, utc_hour
from pravah.forecast.monsoon_benchmark import PACK_ID, SOURCE as IMERG_SOURCE, frame_times as imerg_frame_times
from pravah.model.grid_numpy import SurfaceBalance, SurfaceRun, simulate_surface
from pravah.cities.micro_zoom import micro_zoom
from pravah.forecast.nowcast import lock_build_directory, publish_maps
from pravah.forecast.rainfall import read_imerg_replay
from pravah.operations.report_api import expect_fields
from pravah.operations.reports_db import number
from pravah.mobility.roads import read_osm
from pravah.mobility.routing import TRAVEL_PROFILES, utc_stamp
from pravah.paths import CITY_RUNS, dataset_path

DEFAULT_OUTPUT = CITY_RUNS
DEFAULT_GFS = Path("data", "gfs", "archive", "20240724T18Z_20240724T22Z")
DEFAULT_CYCLE = datetime.fromisoformat("2024-07-24T18:00:00+00:00")
DEFAULT_START = datetime.fromisoformat("2024-07-24T22:00:00+00:00")
DEFAULT_CITY_RUN = DEFAULT_OUTPUT / run_name(DEFAULT_CYCLE, DEFAULT_START)
SOLVER_OPTIONS = {"impervious_fraction": 0.75, "infiltration_mm_per_hr": 8.0, "manning_n": 0.035}
STEP_MINUTES = 30
STEPS = 6
SOLVER_VERSION = "city-manning-1"


def city_assets(key, folder):
    return (folder / f"{key}_depth.tif", folder / f"{key}_inputs.npz", folder / f"{key}.json")


def read_city_gfs(terrains, folder, cycle, start):
    """Difference four cycle-total GRIB messages and sample each macro-cell centre."""
    first, remainder = divmod(start - cycle, timedelta(hours=1))
    if remainder or first < 1:
        raise ValueError("The GFS window must begin at an hourly forecast lead after the cycle.")
    positions = {key: t.lonlat() for key, t in terrains.items()}
    accumulations = {key: [] for key in terrains}
    source_cells = {}
    for offset, lead in enumerate(range(first, first + 4)):
        path = folder / f"gfs.t{cycle:%H}z.pgrb2.0p25.f{lead:03}.grib2"
        with rasterio.open(path) as grid:
            bands = accumulation_bands(grid, cycle, start + timedelta(hours=offset))
            for key, (lon, lat) in positions.items():
                raw_rows, raw_cols = rowcol(grid.transform, lon.ravel(), lat.ravel())
                rows, cols = np.array(raw_rows), np.array(raw_cols)
                r0, c0 = rows.min(), cols.min()
                r1, c1 = rows.max(), cols.max()
                if r0 < 0 or c0 < 0 or r1 >= grid.height or c1 >= grid.width:
                    raise ValueError(f"The GFS subset does not cover {key}.")
                values = grid.read(bands, masked=True, window=Window(c0, r0, c1-c0+1, r1-r0+1))
                if np.ma.getmaskarray(values).any() or not np.isfinite(values).all() or (values < 0).any():
                    raise ValueError(f"Missing or invalid GFS precipitation for {key}.")
                if np.any(values != values[0]):
                    raise ValueError("Duplicate GFS accumulation messages disagree.")
                accumulations[key].append(np.asarray(values[0, rows-r0, cols-c0]).reshape(lon.shape))
                if offset == 0:
                    active = terrains[key].land.ravel()
                    selected = sorted(set(zip(rows[active], cols[active])))
                    source_cells[key] = [{"lon": x, "lat": y} for x, y in (grid.xy(r, c) for r, c in selected)]
    result = {}
    for key, layers in accumulations.items():
        hourly = np.diff(layers, axis=0)
        if (hourly < 0).any():
            raise ValueError(f"NOAA GFS cycle accumulation decreased in {key}.")
        rain = np.repeat(hourly / 2, 2, axis=0)
        result[key] = (rain, {"name": "NOAA GFS 0.25° spatial grid", "cells": source_cells[key],
                              "cycle_utc": utc_stamp(cycle), "resolution_degrees": 0.25,
                              "method": "Macro-cell centres inherit GFS precipitation from their source cell. Each hourly amount is halved."})
    return result


def solve(terrain, rainfall, pumps=(), *, inflows=(), locked_coast=None):
    shape = terrain.land.shape
    options = SOLVER_OPTIONS
    begin = perf_counter()
    result = simulate_surface(
        terrain.elevation, rainfall, cell_size_m=terrain.area.cell_size_m, sea_mask=terrain.sea,
        active_mask=terrain.valid, pumps=pumps, floodplain_inflows=inflows, locked_coast=locked_coast,
        impervious_fraction=np.full(shape, options["impervious_fraction"]),
        infiltration_rate_mm_per_hr=np.full(shape, options["infiltration_mm_per_hr"]),
        manning_n=np.full(shape, options["manning_n"]),
    )
    return result, (perf_counter() - begin) * 1000


def locality_cells(terrain, catalog):
    rows, cols = terrain.elevation.shape
    points = []
    for locality in catalog:
        x, y = terrain.point(locality.lat, locality.lon)
        row, col = floor(y), floor(x)
        active = 0 <= row < rows and 0 <= col < cols and terrain.land[row, col]
        points.append((locality, (row, col) if active else None))
    return points


def locality_risks(catalog, depth, times, index):
    result = []
    for locality, cell in catalog:
        item = asdict(locality)
        if cell is None:
            result.append({**item, "status": "UNAVAILABLE", "depth_cm": None, "peak_depth_cm": None, "timeline": []})
            continue
        series = depth[:, *cell]
        current = float(series[index])
        remaining = series[index:]
        status = lambda amount: "FLOODED" if amount >= 15 else "CAUTION" if amount >= 5 else "OPEN"
        result.append({
            **item, "row": cell[0], "col": cell[1], "depth_cm": round(current, 3),
            "peak_depth_cm": round(float(remaining.max()), 3), "status": status(current),
            "first_crosses_15cm_utc": next((utc_stamp(t) for t, d in zip(times, series) if d >= 15), None),
            "first_crosses_25cm_utc": next((utc_stamp(t) for t, d in zip(times, series) if d >= 25), None),
            "timeline": [{"time": utc_stamp(t), "depth_cm": round(float(d), 3), "status": status(d)}
                         for t, d in zip(times, series)],
        })
    return result


def write_city(folder, terrain, forcing, times):
    rain, source = forcing
    depth_path, inputs_path, info_path = city_assets(terrain.area.key, folder)
    result, elapsed = solve(terrain, rain)
    shape = terrain.land.shape
    mask = terrain.land
    with rasterio.open(depth_path, "w", driver="GTiff", width=shape[1], height=shape[0], count=STEPS,
                       dtype="float32", transform=terrain.affine, crs=CITY_CRS, compress="deflate",
                       nodata=-9999) as output:
        output.update_tags(solver_version=SOLVER_VERSION, replay_start_utc=utc_stamp(times[0] - timedelta(minutes=30)),
                           rainfall_source=source["name"], interval_minutes=STEP_MINUTES)
        for band, (frame, time, budget) in enumerate(zip(result.depth_cm, times, result.balances), 1):
            output.write(np.where(mask, frame, -9999).astype(np.float32), band)
            output.set_band_unit(band, "cm")
            output.update_tags(band, valid_time_utc=utc_stamp(time), **asdict(budget))
    np.savez_compressed(inputs_path, elevation=terrain.elevation, valid=terrain.valid, sea=terrain.sea, rain=rain)
    catalog = locality_cells(terrain, load_localities(terrain.area))
    info = {
        "city_id": terrain.area.key, "area_id": terrain.area.id, "label": terrain.area.label,
        "bounds_wgs84": terrain.area.bounds, "rows": shape[0], "cols": shape[1],
        "cell_size_m": terrain.area.cell_size_m, "crs": CITY_CRS, "transform": list(terrain.affine)[:6],
        "pilot_id": terrain.area.pilot, "valid_times_utc": [utc_stamp(t) for t in times],
        "active_land_cells": int(mask.sum()), "sea_cells": int(terrain.sea.sum()),
        "no_data_cells": int((~terrain.valid).sum()), "warnings": terrain.warnings,
        "compute_ms": round(elapsed, 3), "rainfall_source": source, "solver_version": SOLVER_VERSION,
        "surface_parameters": SOLVER_OPTIONS, "balances": [asdict(item) for item in result.balances],
        "localities": locality_risks(catalog, result.depth_cm, times, 0),
    }
    info_path.write_text(json.dumps(info, ensure_ascii=False, allow_nan=False, separators=(",", ":")), encoding="utf-8")
    return info


def build_cities(output, *, data_dir, gfs_dir, cycle, start, imerg_dir=None, force=False):
    output.parent.mkdir(parents=True, exist_ok=True)
    with lock_build_directory(output.parent), TemporaryDirectory(dir=output.parent) as scratch:
        if output.is_symlink() or (output.exists() and not output.is_dir()):
            raise ValueError("The city run output must be an ordinary generated directory.")
        if not force and (output / "run.json").is_file() and all(
            path.is_file() for key in CITY_AREAS for path in city_assets(key, output)
        ):
            return output
        staging = Path(scratch) / "products"
        staging.mkdir()
        terrains = {key: load_city_terrain(area, data_dir) for key, area in CITY_AREAS.items()}
        imerg = {}
        if imerg_dir:
            date = (start + timedelta(hours=5, minutes=30)).date()
            for key, terrain in terrains.items():
                path = imerg_dir / f"{terrain.area.pilot}_imerg_{date}.csv"
                if not path.is_file():
                    continue
                west, south, east, north = terrain.area.bounds
                with path.open(newline="", encoding="utf-8") as file:
                    sample = read_imerg_replay(file, start)
                if not south <= sample.latitude <= north or not west <= sample.longitude <= east:
                    raise ValueError(f"{path.name} is outside {terrain.area.label}.")
                rainfall = np.broadcast_to(np.asarray(sample.depths_mm)[:, None, None], (STEPS, *terrain.land.shape))
                imerg[key] = (rainfall, {"name": "NASA GPM IMERG V07 (single-cell archive)",
                                        "file": path.name, "cells": [{"lat": sample.latitude, "lon": sample.longitude}],
                                        "method": "One local archived rate series uniformly applied within this city."})
        gfs = {key: terrain for key, terrain in terrains.items() if key not in imerg}
        forcing = {**(read_city_gfs(gfs, gfs_dir, cycle, start) if gfs else {}), **imerg}
        times = tuple(start + timedelta(minutes=STEP_MINUTES * index) for index in range(1, STEPS + 1))
        for key, terrain in terrains.items():
            info = write_city(staging, terrain, forcing[key], times)
            for warning in terrain.warnings:
                print(f"{terrain.area.label}: {warning}", file=sys.stderr, flush=True)
            print(f"{terrain.area.label}: {info['rows']} × {info['cols']}, "
                  f"{info['active_land_cells']} land cells, {info['compute_ms']} ms solver", flush=True)
        manifest = {"run_id": output.name, "cities": list(terrains), "solver_version": SOLVER_VERSION}
        (staging / "run.json").write_text(json.dumps(manifest) + "\n", encoding="utf-8")
        publish_maps(staging, output, Path(scratch) / "previous")
    return output


@dataclass(frozen=True)
class CitySimulation:
    run: SurfaceRun
    rainfall: np.ndarray
    compute_ms: float
    rainfall_multiplier: float | None = None
    boundary_forcing: dict | None = None


class CityRun:
    def __init__(self, terrain, metadata, baseline, rainfall, routing, catalog, *, data_dir=Path("data")):
        self.terrain = terrain
        self.metadata = metadata
        self.times = tuple(datetime.fromisoformat(time) for time in metadata["valid_times_utc"])
        self.routing = routing
        self.data_dir = data_dir
        self.catalog = locality_cells(terrain, catalog)
        self.localities = {locality.id: locality for locality in catalog}
        self.baseline = CitySimulation(baseline, rainfall, metadata["compute_ms"])
        self._cache = OrderedDict()
        self._lock = Lock()

    def stats(self, sim, index):
        land = self.terrain.land
        time = self.times[index]
        depths = sim.run.depth_cm
        frame = depths[index]
        risk = locality_risks(self.catalog, depths, self.times, index)
        ranked = sorted((site for site in risk if site["status"] in ("CAUTION", "FLOODED")),
                        key=lambda site: (-site["depth_cm"], site["id"]))
        max_depth = float(depths[index:, land].max())
        return {
            "city_id": self.terrain.area.key, "label": self.terrain.area.label, "pilot_id": self.terrain.area.pilot,
            "bounds_wgs84": self.terrain.area.bounds, "valid_time_utc": utc_stamp(time),
            "alert_level": depth_level(max_depth),
            "total_rain_mm": round(float(sim.rainfall[:, land].sum(axis=0).mean()), 4),
            "peak_depth_cm": round(max_depth, 3), "current_peak_depth_cm": round(float(frame[land].max()), 3),
            "flooded_land_km2": round(float(((frame >= 10) & land).sum()) * self.terrain.area.cell_size_m**2 / 1e6, 5),
            "flagged_arterial_road_km": round(self.routing.flagged_km(frame), 5),
            "top_affected_localities": [{key: item[key] for key in ("id", "name", "depth_cm", "status")} for item in ranked[:5]],
            "active_land_cells": int(land.sum()), "arterial_nodes": len(self.routing.graph.positions),
            "arterial_edges": self.routing.edge_count, "warnings": self.metadata["warnings"],
        }

    def overview(self, sim, index, sim_id=None):
        frame = sim.run.depth_cm[index].ravel()
        covered = self.terrain.land.ravel()
        risks = locality_risks(self.catalog, sim.run.depth_cm, self.times, index)
        return {
            **self.stats(sim, index), "sim_id": sim_id, "depth_cm_row_major": [
                float(d) if land else None for d, land in zip(np.round(frame, 3), covered)
            ],
            "grid": {key: self.metadata[key] for key in ("rows", "cols", "crs", "transform", "cell_size_m",
                                                         "sea_cells", "no_data_cells")},
            "valid_times_utc": self.metadata["valid_times_utc"], "compute_ms": round(sim.compute_ms, 3),
            "rainfall_multiplier": sim.rainfall_multiplier,
            **({"boundary_forcing": sim.boundary_forcing} if sim.boundary_forcing else {}),
            "rainfall_source": self.metadata["rainfall_source"], "localities": risks,
            "chokepoint_watchlist": [site for site in risks if site["kind"] == "chokepoint"],
        }

    def frames(self, sim):
        return {time: frame.ravel().tolist() for time, frame in zip(self.times, sim.run.depth_cm)}

    def select(self, query):
        try:
            parsed = datetime.fromisoformat(query["time"]) if "time" in query else self.times[-1]
            index = self.times.index(parsed)
        except ValueError as error:
            raise ValueError("Choose an exact timezone-aware frame from valid_times_utc.") from error
        sim_id = query.get("sim_id")
        if sim_id is None:
            return self.baseline, index
        with self._lock:
            record = self._cache.get(sim_id)
            if record is None:
                raise LookupError("Unknown or expired city simulation.")
            self._cache.move_to_end(sim_id)
            return record, index

    def endpoints(self, query):
        fields = set(query) - {"time", "vehicle", "sim_id"}
        if fields == {"start_locality", "end_locality"}:
            try:
                origin, destination = (self.localities[query[f"{name}_locality"]] for name in ("start", "end"))
            except KeyError as error:
                raise LookupError("Unknown locality ID. See the overview locality list.") from error
            coordinates = ((origin.lat, origin.lon), (destination.lat, destination.lon))
        elif fields == {"start_lat", "start_lon", "end_lat", "end_lon"}:
            coordinates = tuple((float(query[f"{part}_lat"]), float(query[f"{part}_lon"]))
                                for part in ("start", "end"))
        elif fields == {"start", "end"}:
            return int(query["start"]), int(query["end"]), {"start_snap_distance_m": 0, "end_snap_distance_m": 0}
        else:
            raise ValueError("Use one complete endpoint pair: locality IDs, coordinates or arterial node IDs.")
        start, start_distance = self.routing.snap(*coordinates[0])
        end, end_distance = self.routing.snap(*coordinates[1], destination=True)
        return start, end, {"start_snap_distance_m": start_distance, "end_snap_distance_m": end_distance}

    def simulate(self, body):
        expect_fields(body, {"rainfall_multiplier", "rainfall_mm", "pumps"} | FIELDS)
        terrain = self.terrain
        forcing = parse_forcing(terrain.area.key, body, city=True)
        if "rainfall_mm" in body:
            if "rainfall_multiplier" in body:
                raise ValueError("Choose either a multiplier or six uniform rainfall amounts.")
            values = body["rainfall_mm"]
            if not isinstance(values, list) or len(values) != STEPS:
                raise ValueError("Supply six rainfall amounts in mm.")
            amounts = [number(value, "Rainfall", low=0, high=200) for value in values]
            rain = np.broadcast_to(np.asarray(amounts)[:, None, None], self.baseline.rainfall.shape)
            multiplier = None
        else:
            multiplier = number(body.get("rainfall_multiplier", 1), "Rainfall multiplier", low=0.25, high=3)
            rain = self.baseline.rainfall * multiplier
        pumps = body.get("pumps", [])
        if not isinstance(pumps, list) or len(pumps) > 12:
            raise ValueError("Supply at most 12 virtual pumps.")
        locations = []
        for pump in pumps:
            expect_fields(pump, {"row", "col", "lat", "lon", "capacity_l_per_s"})
            rate = number(pump.get("capacity_l_per_s"), "Pump capacity in L/s", low=0.01, high=5000)
            if set(pump) == {"lat", "lon", "capacity_l_per_s"}:
                lat = number(pump["lat"], "Latitude", low=-90, high=90)
                lon = number(pump["lon"], "Longitude", low=-180, high=180)
                cell, _ = self.routing.to_cell(lat, lon)
                row, col = divmod(cell, self.terrain.land.shape[1])
            elif set(pump) == {"row", "col", "capacity_l_per_s"}:
                row, col = pump["row"], pump["col"]
            else:
                raise ValueError("Each pump needs row/col or lat/lon and capacity_l_per_s.")
            locations.append((row, col, rate))
        cells = ()
        if forcing.overbank_spill_m3s:
            cells = city_inflow_cells(forcing.area, terrain.elevation, terrain.land, terrain.affine, CITY_CRS)
            if not cells:
                raise ValueError("No covered land cells intersect this city's planning inflow corridor.")
        closed = forcing.locked_coast(terrain.elevation, terrain.land, terrain.sea)
        boundary = forcing.metadata(inlets=cells, locked_cells=int(closed.sum()))
        result, elapsed = solve(terrain, rain, locations, inflows=forcing.inflows(cells, STEPS), locked_coast=closed)
        sim_id = uuid4().hex
        sim = CitySimulation(result, rain, elapsed, multiplier, boundary)
        with self._lock:
            self._cache[sim_id] = sim
            while len(self._cache) > 12:
                self._cache.popitem(last=False)
        corridor_impact = {}
        if cells:
            rows, cols = zip(*cells)
            corridor_impact = {
                "baseline_peak_receiving_cell_depth_cm": round(float(self.baseline.run.depth_cm[:, rows, cols].max()), 3),
                "peak_receiving_cell_depth_cm": round(float(result.depth_cm[:, rows, cols].max()), 3),
            }
        extent = ((result.depth_cm >= 10) & terrain.land).sum(axis=(1, 2)) * terrain.area.cell_size_m ** 2 / 1e6
        return {"sim_id": sim_id, "compute_ms": round(elapsed, 3), "rainfall_multiplier": multiplier,
                **({"boundary_forcing": boundary, "cell_drivers": [
                    {"time": utc_stamp(time), "inflow_cells": [
                        {"row": cell // terrain.land.shape[1], "col": cell % terrain.land.shape[1], "litres": amount}
                        for cell, amount in sources]}
                    for time, sources in zip(self.times, result.upstream_cell_litres or ((),) * STEPS, strict=True)
                ]} if boundary else {}),
                "impact": {**corridor_impact, "baseline_peak_depth_cm": round(float(self.baseline.run.depth_cm.max()), 3),
                           "peak_depth_cm": round(float(result.depth_cm.max()), 3),
                           "max_flooded_land_km2_ge_10cm": round(float(extent.max()), 5),
                           "total_pumped_litres": sum(b.pump_discharge_litres for b in result.balances),
                           "max_absolute_water_balance_error_l": max(abs(b.balance_error_litres) for b in result.balances)},
                "valid_times_utc": self.metadata["valid_times_utc"], "balances": [asdict(b) for b in result.balances]}


def load_city_runs(folder, data_dir=Path("data")):
    result = {}
    with lock_build_directory(folder.parent, shared=True):
        with (folder / "run.json").open(encoding="utf-8") as file:
            manifest = json.load(file)
        if manifest.get("solver_version") != SOLVER_VERSION or set(manifest.get("cities", ())) != CITY_AREAS.keys():
            raise ValueError("Select a complete build from city_nowcast.py.")
        for key, area in CITY_AREAS.items():
            depth_path, inputs_path, info_path = city_assets(key, folder)
            with info_path.open(encoding="utf-8") as file:
                meta = json.load(file)
            with np.load(inputs_path) as inputs, rasterio.open(depth_path) as depth:
                shape, affine = city_grid(area)
                if depth.count != STEPS or depth.shape != shape or depth.transform != affine or depth.crs != CITY_CRS:
                    raise ValueError(f"The cached {area.label} raster does not match the city grid.")
                terrain = CityTerrain(area, inputs["elevation"], inputs["valid"], inputs["sea"],
                                      Affine(*meta["transform"]), tuple(meta["warnings"]))
                rainfall = inputs["rain"]
                values = depth.read(masked=True).filled(0).astype(float)
            baseline = SurfaceRun(values, tuple(SurfaceBalance(**item) for item in meta["balances"]))
            with dataset_path(data_dir, "roads", f"city_{key}_roads.json").open(encoding="utf-8") as file:
                routing = CityRouting(terrain, read_osm(file))
            result[key] = CityRun(terrain, meta, baseline, rainfall, routing, load_localities(area), data_dir=data_dir)
    return result


class CityRunSelection:
    """Pair the city screens and APIs with the same saved GFS window as the Street Labs."""

    def __init__(self, archive):
        self.archive = archive
        self._lock = Lock()
        self._cache = OrderedDict()

    def select(self, snapshot):
        if snapshot is not None and snapshot.id == PACK_ID:
            revision = snapshot.summary["token"]
            with self._lock:
                if revision not in self._cache:
                    try:
                        data_dir = next(iter(self.archive.values())).data_dir if self.archive else Path("data")
                        cities = load_city_runs(snapshot.folder, data_dir)
                        if any(city.times != imerg_frame_times(city.terrain.area.pilot)
                               or city.metadata["rainfall_source"]["name"] != IMERG_SOURCE for city in cities.values()):
                            raise ValueError("The Whole-City pack does not match the IMERG windows.")
                        self._cache[revision] = cities, ""
                    except (OSError, ValueError, RasterioError):
                        self._cache[revision] = {}, "The IMERG Whole-City cache is missing or invalid."
                result = self._cache[revision]
                self._cache.move_to_end(revision)
                if len(self._cache) > 3:
                    self._cache.popitem(last=False)
                return result
        if snapshot is None or not self.archive:
            return self.archive, ""
        start = datetime.fromisoformat(snapshot.summary["window_start_utc"])
        reference = next(iter(snapshot.replays.values()))
        cycle_text = reference.model_initialized_at_utc
        if (cycle_text and all(city.times[0] == start + timedelta(minutes=STEP_MINUTES)
                              and city.metadata["rainfall_source"].get("cycle_utc") == utc_stamp(datetime.fromisoformat(cycle_text))
                              for city in self.archive.values())):
            return self.archive, ""
        revision = snapshot.summary["token"]
        with self._lock:
            if revision in self._cache:
                self._cache.move_to_end(revision)
                return self._cache[revision]
            try:
                if not cycle_text:
                    raise ValueError("No saved GFS cycle.")
                cycle = datetime.fromisoformat(cycle_text)
                times = [utc_stamp(start + timedelta(minutes=STEP_MINUTES * step)) for step in range(1, STEPS + 1)]
                data_dir = next(iter(self.archive.values())).data_dir
                directory = data_dir / "gfs"
                name = run_name(cycle, start)
                folder = directory / name
                if not folder.is_dir():
                    folder = directory / "archive" / name
                forcing = read_city_gfs({key: city.terrain for key, city in self.archive.items()}, folder, cycle, start)
                cities = {}
                for key, previous in self.archive.items():
                    rain, source = forcing[key]
                    run, elapsed = solve(previous.terrain, rain)
                    metadata = {**previous.metadata, "rainfall_source": source, "valid_times_utc": times,
                                "compute_ms": elapsed, "balances": [asdict(item) for item in run.balances]}
                    cities[key] = CityRun(previous.terrain, metadata, run, rain, previous.routing,
                                          previous.localities.values(), data_dir=previous.data_dir)
                selection = cities, ""
            except (OSError, ValueError, RasterioError):
                selection = self.archive, ("The selected Street Lab run has no usable city-wide GFS inputs. "
                                           "The city maps show the saved city archive identified below.")
            self._cache[revision] = selection
            if len(self._cache) > 3:
                self._cache.popitem(last=False)
            return selection


def city_api(cities, path, query, *, body=None):
    if path == "/api/v1/cities" and body is None:
        if query:
            raise ValueError("The city summary takes no query parameters.")
        return HTTPStatus.OK, {"cities": {
                                   key: {**city.stats(city.baseline, -1), "cell_size_m": city.terrain.area.cell_size_m,
                                         "coverage_km2": round(city.terrain.land.sum().item() * city.terrain.area.cell_size_m**2 / 1e6, 4)}
                                   for key, city in cities.items()},
                               "road_attribution": {"name": "OpenStreetMap contributors", "license": "ODbL",
                                                    "url": "https://www.openstreetmap.org/copyright"}}
    pieces = path.strip("/").split("/")
    if len(pieces) != 5 or pieces[0] != "cities" or pieces[2:4] != ["api", "v1"]:
        raise LookupError("Unknown city endpoint.")
    city = cities.get(pieces[1].removesuffix("_city"))
    if city is None:
        raise LookupError("City data is not loaded. Build a city run first.")
    operation = pieces[-1]
    if body is not None:
        if query:
            raise ValueError("City write endpoints take a JSON body without query parameters.")
        if operation == "simulate":
            return HTTPStatus.OK, city.simulate(body)
        if operation == "micro-zoom":
            return HTTPStatus.OK, micro_zoom(city, body)
        raise LookupError("Unknown city write endpoint.")
    if any(len(items) != 1 for items in query.values()):
        raise ValueError("Supply each query parameter once.")
    fields = {key: value[0] for key, value in query.items()}
    if operation == "overview":
        if fields.keys() - {"sim_id", "time"}:
            raise ValueError("Overview takes time and optional sim_id.")
        sim, index = city.select(fields)
        return HTTPStatus.OK, city.overview(sim, index, fields.get("sim_id"))
    reports = {
        "chokepoints": set(), "triage": set(), "export.geojson": {"min_depth_cm"},
        "sitrep": {"format"}, "advisory": {"lang", "locality_id"},
    }
    if operation in reports:
        if fields.keys() - (reports[operation] | {"time", "sim_id"}):
            raise ValueError("Invalid query parameters for this city endpoint.")
        sim, index = city.select(fields)
        sim_id = fields.get("sim_id")
        if operation == "export.geojson":
            return HTTPStatus.OK, city_geojson(city, sim, index, min_depth_cm=fields.get("min_depth_cm", 10),
                                               sim_id=sim_id)
        if operation == "sitrep":
            return HTTPStatus.OK, city_sitrep(city, sim, index, output_format=fields.get("format", "json"),
                                               sim_id=sim_id)
        locations = watchlist(city, sim, index)
        if operation == "chokepoints":
            return HTTPStatus.OK, {"city_id": city.terrain.area.key, "sim_id": sim_id,
                                   "valid_time_utc": utc_stamp(city.times[index]),
                                   "localities": locations,
                                   "chokepoints": [site for site in locations if site["category"] != "locality"]}
        summary = summarize_city(city, sim, index, locations)
        if operation == "triage":
            return HTTPStatus.OK, {**summary, "sim_id": sim_id}
        locality_id = fields.get("locality_id")
        locality = next((site for site in locations if site["id"] == locality_id), None)
        if locality_id is not None and locality is None:
            raise LookupError("Unknown locality ID. See the city chokepoint watchlist.")
        return HTTPStatus.OK, build_city_advisory(
            summary, city.times[index], fields.get("lang", "en"), locality=locality, sim_id=sim_id,
            archived=city.times[-1] <= datetime.now(UTC),
        )
    if operation not in {"routes", "evacuate"}:
        raise LookupError("Unknown city read endpoint.")
    profile = TRAVEL_PROFILES.get(fields.get("vehicle", "car"))
    if profile is None:
        raise ValueError("Choose pedestrian, two_wheeler, car or emergency.")
    sim, index = city.select(fields)
    frames, time = city.frames(sim), city.times[index]
    if operation == "routes":
        start, end, offsets = city.endpoints(fields)
        response = {**city.routing.compare(start, end, frames, time, profile), **offsets}
    else:
        if fields.keys() - {"lat", "lon", "time", "vehicle", "sim_id"} or not {"lat", "lon"} <= fields.keys():
            raise ValueError("Evacuation takes lat, lon, time, optional vehicle and sim_id.")
        response = city.routing.evacuate(float(fields["lat"]), float(fields["lon"]), frames, time, profile)
    return HTTPStatus.OK, {**response, "city_id": city.terrain.area.key, "valid_time_utc": utc_stamp(time),
                           "sim_id": fields.get("sim_id")}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--gfs-dir", type=Path, default=DEFAULT_GFS, help="Local NOAA accumulation GRIBs, including live cycles.")
    parser.add_argument("--cycle-utc", type=utc_hour, default=DEFAULT_CYCLE)
    parser.add_argument("--start-utc", type=utc_hour, default=DEFAULT_START)
    parser.add_argument("--imerg-dir", type=Path, help="Use matching archived pilot IMERG CSVs where available.")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    name = run_name(args.cycle_utc, args.start_utc) + ("_imerg" if args.imerg_dir else "")
    try:
        output = build_cities(args.output_root / name, data_dir=args.data_dir, gfs_dir=args.gfs_dir,
                              cycle=args.cycle_utc, start=args.start_utc, imerg_dir=args.imerg_dir, force=args.force)
    except (OSError, ValueError, RasterioError) as error:
        parser.error(str(error))
    print(f"City caches ready: {output}")


if __name__ == "__main__":
    main()

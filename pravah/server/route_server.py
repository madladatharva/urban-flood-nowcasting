"""Serve route comparisons on localhost for a pilot or a three-pilot forecast."""

from argparse import ArgumentParser
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from math import floor
from pathlib import Path
import sqlite3
from urllib.parse import parse_qs, quote, urlsplit

from rasterio.errors import RasterioError
from rasterio.transform import xy
from rasterio.warp import transform
from pravah.paths import DATA, REPLAYS, REPORTS, dataset_path
from pravah.operations.advisories import LANGUAGES, AdvisoryContext, build_advisory, depth_level, top_road_names
from pravah.model.cell_drivers import CELL_FIELDS, read_drivers
from pravah.cities.city_areas import CITY_AREAS
from pravah.server.city_map_page import navigation, render_city_map
from pravah.cities.city_nowcast import CityRunSelection, city_api, load_city_runs
from pravah.server.city_overview_page import render_city_overview
from pravah.operations.gis_export import GeoJSONBody, GeoJSONExport, pilot_geojson
from pravah.forecast.monsoon_benchmark import SOURCE as IMERG_SOURCE, frame_times as imerg_frame_times, read_pack
from pravah.model.network_import import MAX_SIMULATION_BYTES, NetworkDownload, network_template
from pravah.model.landcover import read_landcover
from pravah.forecast.rainfall import STEP_MINUTES
from pravah.model.real_terrain import (
    CELL_SIZE_M, CELLS_PER_SIDE, DEFAULT_AREA, DEFAULT_STUDY_AREA, STUDY_AREAS, STUDY_CRS,
    StudyArea, add_area_argument, load_study_elevations, study_grid_transform,
)
from pravah.server.replay_map import map_data, read_drainage_comparisons, read_replay, render_map_html
from pravah.operations.report_api import (MAX_POST_BYTES,
    REPORT_ACTION, ReportSnapshot, RequestError, change_report, create_report, expect_fields, read_post_body,
    summarize_reports,
)
from pravah.operations.reports_db import ReportInactive, ReportNotFound, ReportsDB, SEVERITIES
from pravah.mobility.roads import FLAG_THRESHOLD_CM, project_road_layer, read_osm
from pravah.mobility.routing import (
    DEFAULT_PROFILE, TRAVEL_PROFILES, RoadGraph, Route, TravelProfile, blocked_depth_cells, build_road_graph,
    effective_depth, route_metrics, screen_route, shortest_path, shortest_paths_to, temporal_advisory, utc_stamp,
)
from pravah.forecast.run_manager import RunManager
from pravah.mobility.shelters import (
    DRY_DEPTH_CM, EVACUATION_CATEGORIES, FACILITY_NOTICE, Facility, extract_facilities, high_ground_points,
)
from pravah.model.pump_optimizer import optimize_pumps
from pravah.operations.triage import TriageInputs, build_triage, format_dispatch, medical_road_is_closed
from pravah.operations.validation_report import build_pilot_audit, engineering_metrics, run_validation
from pravah.model.whatif import RoadIndex, SimulationCache, SimulationInputs, load_simulation_inputs, run_whatif_simulation

MODEL_NOTICE = (
    "Historical simulation. Travel modes use modelled depth limits. Follow local directions and avoid floodwater."
)
FORECAST_NOTICE = (
    "Unvalidated forecast. Travel modes use modelled depth limits. Follow local directions and avoid floodwater."
)
ROAD_ATTRIBUTION = {
    "name": "OpenStreetMap contributors",
    "licence": "ODbL",
    "url": "https://www.openstreetmap.org/copyright",
}
DEMO_ROUTES = {
    "kurla": (7380517077, 13394483489),
    "pune": (11302222627, 3696668460),
    "pcmc": (2517121539, 10979982870),
}
CITY_LABELS = {"kurla": "Mumbai", "pune": "Pune", "pcmc": "PCMC"}


def _validate_query(query, allowed, message):
    if query.keys() - allowed or any(len(values) != 1 for values in query.values()):
        raise RequestError(HTTPStatus.BAD_REQUEST, message)


def _travel_profile(query) -> TravelProfile:
    if "vehicle" not in query:
        return DEFAULT_PROFILE
    profile = TRAVEL_PROFILES.get(query["vehicle"][0])
    if profile is None:
        raise RequestError(HTTPStatus.BAD_REQUEST, "Choose vehicle pedestrian, two_wheeler, car or emergency.")
    return profile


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
    solver_version: str | None = None
    cell_drivers: dict[str, dict[datetime, dict]] | None = None
    shape: tuple[int, int] = (CELLS_PER_SIDE, CELLS_PER_SIDE)
    facilities: list[Facility] = field(default_factory=list)
    high_ground: dict[str, list[Facility]] = field(default_factory=dict)
    pilot_id: str = DEFAULT_AREA
    reports_db: ReportsDB | None = None
    simulation_inputs: SimulationInputs | None = None
    simulation_cache: SimulationCache = field(default_factory=SimulationCache)
    pilot_audit: dict | None = None
    junction_locations: dict[str, list] = field(default_factory=dict)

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
        if self.solver_version:
            metadata["solver_version"] = self.solver_version
        metadata["cell_driver_scenarios"] = list(self.cell_drivers or {})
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

    def _simulation(self, sim_id):
        record = self.simulation_cache.get(sim_id, self.pilot_id)
        if record is None:
            raise RequestError(HTTPStatus.NOT_FOUND, "Unknown or expired simulation ID for this pilot.")
        return record

    def simulate(self, body: dict, *, optimize=False) -> dict:
        if self.simulation_inputs is None:
            raise RequestError(HTTPStatus.NOT_FOUND, "What-if simulation inputs are unavailable for this pilot.")
        record = (optimize_pumps(self.simulation_inputs, body, facilities=self.facilities) if optimize
                  else run_whatif_simulation(self.simulation_inputs, body))
        self.simulation_cache.put(record)
        return record.response

    def _selection(self, query, api_prefix):
        record = self._simulation(query["sim_id"][0]) if "sim_id" in query else None
        try:
            time = datetime.fromisoformat(query["time"][0])
        except (KeyError, ValueError) as error:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Supply an ISO 8601 time.") from error
        if time.utcoffset() is None:
            raise RequestError(HTTPStatus.BAD_REQUEST, "The time must include a UTC offset or Z.")
        scenario = record.scenario if record else query.get("scenario", ["baseline"])[0]
        frames = record.depths if record else self.scenarios.get(scenario)
        if frames is None:
            raise RequestError(HTTPStatus.BAD_REQUEST, f"Unknown scenario. See {api_prefix}/replay.")
        if time not in frames:
            raise RequestError(HTTPStatus.BAD_REQUEST, f"Choose an available replay time from {api_prefix}/replay.")
        return scenario, time, frames, record

    def cell(self, query: dict[str, list[str]], *, api_prefix: str = "/api/v1") -> dict:
        allowed = {"row", "column", "time", "scenario", "sim_id"}
        if query.keys() - allowed or any(len(values) != 1 for values in query.values()):
            raise RequestError(HTTPStatus.BAD_REQUEST, "Use row, column, time, and an optional scenario or sim_id.")
        try:
            row, column = int(query["row"][0]), int(query["column"][0])
        except (KeyError, ValueError) as error:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Supply integer row and column indices.") from error
        rows, columns = self.shape
        if not (0 <= row < rows and 0 <= column < columns):
            raise RequestError(HTTPStatus.BAD_REQUEST, "Cell indices must be inside the grid.")
        scenario, time, frames, record = self._selection(query, api_prefix)
        drivers = record.drivers if record else (self.cell_drivers or {}).get(scenario, {})
        if time not in drivers:
            raise RequestError(HTTPStatus.NOT_FOUND, "Driver data is unavailable for this scenario.")
        frame = drivers[time]
        index = row * columns + column
        return {
            "row": row, "column": column, "scenario": scenario, "valid_time_utc": utc_stamp(time),
            "rain_mm": frame["rain_mm"], **{key: frame[key][index] for key in CELL_FIELDS if key in frame},
            **({"sim_id": record.sim_id, "depth_cm": round(frames[time][index], 4)} if record else {}),
        }

    def _report_store(self) -> ReportsDB:
        if self.reports_db is None:
            raise RequestError(HTTPStatus.NOT_FOUND, "Citizen reports are unavailable for this pilot.")
        return self.reports_db

    def export_geojson(self, query, api_prefix):
        _validate_query(query, {"time", "scenario", "sim_id", "min_depth_cm"},
                        "Use time, optional scenario or sim_id, and min_depth_cm.")
        scenario, time, frames, record = self._selection(query, api_prefix)
        inputs = self.simulation_inputs
        driver_frames = record.drivers if record else (self.cell_drivers or {}).get(scenario, {})
        reports = self.reports_db.list_reports(self.pilot_id, status="verified") if self.reports_db else ()
        if record:
            junctions = record.junctions
        elif inputs is not None and scenario in inputs.scenarios:
            junctions = inputs.junction_telemetry(scenario)
        else:
            junctions = self.junction_locations.get(scenario, ())
        return pilot_geojson(
            self.pilot_id, time, frames[time], self.shape, study_grid_transform(STUDY_AREAS[self.pilot_id]), STUDY_CRS,
            min_depth_cm=query.get("min_depth_cm", [5])[0], scenario=scenario, sim_id=record.sim_id if record else None,
            elevation=inputs.elevations if inputs else None, drivers=driver_frames.get(time), junctions=junctions,
            reports=reports,
        )

    def _report_snapshot(self, query, frames, selected_time, *, include_earlier=False):
        include = query.get("include_reports", ["true"])[0]
        if include not in ("true", "false"):
            raise RequestError(HTTPStatus.BAD_REQUEST, "include_reports must be true or false.")
        reports = (self.reports_db.list_reports(self.pilot_id)
                   if include == "true" and self.reports_db is not None else [])
        snapshot = ReportSnapshot(reports, self.shape[1])
        if reports:
            for time in frames:
                if include_earlier or time >= selected_time:
                    snapshot.for_frame(time)
        return snapshot

    def list_reports(self, query) -> dict:
        _validate_query(query, {"status", "time"}, "Use optional status and time.")
        status = query.get("status", ["all"])[0]
        time = query.get("time", [None])[0]
        reports = self._report_store().list_reports(self.pilot_id, status, time)
        return {"pilot_id": self.pilot_id, "reports": reports}

    def report_summary(self, query, api_prefix) -> dict:
        _validate_query(query, {"time", "scenario"}, "Use time and optional scenario.")
        scenario, time, frames, _ = self._selection(query, api_prefix)
        stamp = utc_stamp(time)
        reports = self._report_store().list_reports(self.pilot_id, frame_time_utc=stamp)
        return {
            "pilot_id": self.pilot_id, "valid_time_utc": stamp, "scenario": scenario,
            **summarize_reports(reports, frames[time], self.shape[1]),
        }

    def triage(self, query, *, api_prefix: str, dispatch=False):
        allowed = {"time", "scenario", "sim_id", "include_reports"}
        _validate_query(query, allowed | ({"format"} if dispatch else set()),
                        "Use time, optional scenario or sim_id, and include_reports.")
        output_format = query.get("format", ["json"])[0]
        if output_format not in ("json", "text"):
            raise RequestError(HTTPStatus.BAD_REQUEST, "Choose dispatch format json or text.")
        scenario, time, frames, record = self._selection(query, api_prefix)
        inputs = self.simulation_inputs
        if inputs is None:
            raise RequestError(HTTPStatus.NOT_FOUND, "Triage inputs are unavailable for this pilot.")
        snapshot = self._report_snapshot(query, frames, time)
        rainfall_source = inputs.rainfall_source
        if record:
            multiplier = record.response["parameters"]["rainfall_multiplier"]
            rainfall_source = ("Custom six-interval what-if rainfall." if multiplier is None else
                               f"What-if rainfall at {multiplier:g}× the loaded schedule. {rainfall_source or ''}".strip())
        analysis = build_triage(TriageInputs(
            self.pilot_id, self.study_area, scenario, time, frames, inputs.roads, self.facilities,
            record.drivers if record else (self.cell_drivers or {}).get(scenario, {}),
            snapshot.overlays, snapshot.reports,
            record.junctions if record else inputs.junction_telemetry(scenario),
            record.sim_id if record else None, rainfall_source,
            record.response.get("boundary_forcing") if record else None,
        ))
        return format_dispatch(analysis, as_text=output_format == "text") if dispatch else analysis

    def advisory(self, query, *, api_prefix: str):
        _validate_query(query, {"time", "scenario", "sim_id", "lang", "row", "col", "include_reports"},
                        "Use time and optional scenario, sim_id, lang, row and col, and include_reports.")
        lang = query.get("lang", ["en"])[0]
        if lang not in (*LANGUAGES, "all"):
            raise RequestError(HTTPStatus.BAD_REQUEST, "Choose language en, mr, hi or all.")
        selected = None
        if "row" in query or "col" in query:
            try:
                row, col = int(query["row"][0]), int(query["col"][0])
            except (KeyError, ValueError) as error:
                raise RequestError(HTTPStatus.BAD_REQUEST, "Supply both row and col as integers.") from error
            if not (0 <= row < self.shape[0] and 0 <= col < self.shape[1]):
                raise RequestError(HTTPStatus.BAD_REQUEST, "Cell indices must be inside the grid.")
            selected = row * self.shape[1] + col
        scenario, time, frames, record = self._selection(query, api_prefix)
        snapshot = self._report_snapshot(query, frames, time)
        current = frames[time]
        effective = {stamp: [
            effective_depth(cell, depths, snapshot.overlays.get(stamp)) for cell in range(len(depths))
        ] for stamp, depths in frames.items() if stamp >= time}
        peaks = list(map(max, zip(*effective.values())))
        peak = max(peaks)
        roads = self.simulation_inputs.roads if self.simulation_inputs else None
        street_names = top_road_names(roads, peaks) if roads else []
        closures = []
        for report in snapshot.reports:
            if (report["status"], report["severity"]) != ("verified", "road_blocked"):
                continue
            if report["frame_time_utc"] not in (None, utc_stamp(time)):
                continue
            index = report["row"] * self.shape[1] + report["col"]
            street = report["street_name"] or (roads.street(index) if roads else None)
            if street and street not in closures:
                closures.append(street)
        closed_now = snapshot.overlays.get(time)
        blocked = closed_now.blocked_cells if closed_now else set()
        all_sites = [*self.facilities, *(record.high_ground if record else self.high_ground.get(scenario, ()))]
        closure_cells = set().union(*(overlay.blocked_cells for overlay in snapshot.overlays.values()))
        critical = roads and any(medical_road_is_closed(site, roads, closure_cells) for site in all_sites)
        selected_cell = None
        if selected is not None:
            candidates = []
            for site in all_sites:
                if site.category not in ("shelter", "high_ground") or site.node_id not in self.graph.positions:
                    continue
                x, y = self.graph.positions[site.node_id]
                access_cell = floor(y) * self.shape[1] + floor(x)
                site_cell = site.row * self.shape[1] + site.col
                if effective[time][site_cell] < DRY_DEPTH_CM and site_cell not in blocked and access_cell not in blocked:
                    candidates.append(site)
            refuge = min(candidates, key=lambda site: ((site.row - row) ** 2 + (site.col - col) ** 2, site.id),
                         default=None)
            selected_cell = {
                "row": row, "col": col, "street_name": roads.street(selected) if roads else None,
                "depth_cm": round(effective[time][selected], 2), "model_depth_cm": round(current[selected], 2),
                "peak_remaining_depth_cm": round(peaks[selected], 2),
                "nearest_dry_refuge": refuge.name if refuge else None,
                "road_blocked": selected in blocked,
            }
        context = AdvisoryContext(self.pilot_id, self.study_area, time, scenario,
                                  "RED" if critical else depth_level(peak), peak, street_names, closures, selected_cell,
                                  record.sim_id if record else None,
                                  self.window_status(datetime.now(UTC))["state"] in ("archived", "historical_replay"),
                                  record.response.get("boundary_forcing") if record else None)
        return build_advisory(context, lang)

    def compare(self, query: dict[str, list[str]], *, api_prefix: str = "/api/v1") -> dict:
        _validate_query(query, {"start", "end", "time", "scenario", "vehicle", "include_reports", "sim_id"},
                        "Use start, end, time and optional scenario, sim_id, vehicle and include_reports.")
        profile = _travel_profile(query)
        try:
            start = int(query["start"][0])
            end = int(query["end"][0])
        except (KeyError, ValueError) as error:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Supply two integer node IDs.") from error
        if start == end:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Choose two distinct node IDs.")
        scenario, time, frames, record = self._selection(query, api_prefix)
        if start not in self.graph.positions or end not in self.graph.positions:
            raise RequestError(HTTPStatus.NOT_FOUND, f"Choose nodes from {api_prefix}/nodes.")
        shortest = shortest_path(self.graph, start, end)
        if shortest is None:
            raise RequestError(HTTPStatus.NOT_FOUND, "No mapped route connects these points inside the study area.")

        depths = frames[time]
        snapshot = self._report_snapshot(query, frames, time, include_earlier=True)
        overlays = snapshot.overlays.get(time)
        screened = screen_route(self.graph, shortest, depths, profile.threshold_cm, verified_overlays=overlays)
        alternative = screened.alternative
        recommended = alternative or shortest
        return {
            "start_node": start,
            "end_node": end,
            "valid_time_utc": utc_stamp(time),
            "scenario": scenario,
            "threshold_cm": profile.threshold_cm,
            "shortest": {
                **self.describe_route(shortest),
                **route_metrics(shortest, depths, profile, verified_overlays=overlays),
                "intersects_flagged_cells": screened.shortest_flagged,
                "includes_unassessed_levels": any(edge.unassessed for edge in shortest.edges),
            },
            "alternative": {**self.describe_route(alternative),
                            **route_metrics(alternative, depths, profile, verified_overlays=overlays)}
            if alternative else None,
            "same_path": shortest == alternative,
            "temporal_advisory": temporal_advisory(recommended, frames, time, profile,
                                                  verified_overlays=snapshot.overlays),
            "notice": self.notice,
            "road_attribution": ROAD_ATTRIBUTION,
            "window": self.window_status(datetime.now(UTC)),
            **({"sim_id": record.sim_id} if record else {}),
            **snapshot.annotations(time, recommended),
        }

    def describe_route(self, route: Route) -> dict:
        coordinates = [self.coordinates[node] for node in route.nodes]
        if len(coordinates) == 1:
            coordinates *= 2
        return {
            "distance_m": round(route.metres, 2),
            "node_ids": route.nodes,
            "geometry": {
                "type": "LineString",
                "coordinates": coordinates,
            },
        }

    def list_shelters(self, query: dict[str, list[str]], *, api_prefix: str) -> dict:
        _validate_query(query, {"time", "scenario", "vehicle", "include_reports", "sim_id"},
                        "Use time and optional scenario, sim_id, vehicle and include_reports.")
        scenario, time, frames, record = self._selection(query, api_prefix)
        profile = _travel_profile(query)
        depths = frames[time]
        snapshot = self._report_snapshot(query, (time,), time)
        overlays = snapshot.overlays.get(time)
        sites = [*self.facilities, *(record.high_ground if record else self.high_ground.get(scenario, ()))]
        return {
            "scenario": scenario, "valid_time_utc": utc_stamp(time), "vehicle": profile.name,
            "threshold_cm": profile.threshold_cm, "dry_threshold_cm": DRY_DEPTH_CM, "notice": FACILITY_NOTICE,
            "facilities": [site.at_depth(depths, self.shape[1], profile.threshold_cm, verified_overlays=overlays)
                           for site in sites],
            "road_attribution": ROAD_ATTRIBUTION,
            **({"sim_id": record.sim_id} if record else {}),
        }

    def evacuate(self, query: dict[str, list[str]], *, api_prefix: str) -> dict:
        _validate_query(query, {"start", "time", "scenario", "vehicle", "category", "include_reports", "sim_id"},
                        "Use start, time and optional scenario, sim_id, vehicle, category and include_reports.")
        try:
            start = int(query["start"][0])
        except (KeyError, ValueError) as error:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Supply an integer start node ID.") from error
        category = query.get("category", ["any"])[0]
        if category not in EVACUATION_CATEGORIES:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Choose category any, medical, shelter or high_ground.")
        scenario, time, frames, record = self._selection(query, api_prefix)
        profile = _travel_profile(query)
        if start not in self.graph.positions:
            raise RequestError(HTTPStatus.NOT_FOUND, f"Choose a start node from {api_prefix}/nodes.")

        columns = self.shape[1]
        depths = frames[time]
        snapshot = self._report_snapshot(query, frames, time)
        overlays = snapshot.overlays.get(time)
        blocked_cells = blocked_depth_cells(depths, profile.threshold_cm, overlays)
        sites = [*self.facilities, *(record.high_ground if record else self.high_ground.get(scenario, ()))]

        def node_cell(node):
            x, y = self.graph.positions[node]
            return floor(y) * columns + floor(x)

        candidates = {}
        for site in sites:
            if (site.category == "transit" if category == "any" else site.category != category):
                continue
            if node_cell(site.node_id) in blocked_cells:
                continue
            destination = site.at_depth(depths, columns, profile.threshold_cm, verified_overlays=overlays)
            if destination["is_dry"] and destination["accessible"]:
                candidates[site] = destination
        routes = shortest_paths_to(self.graph, start, {site.node_id for site in candidates}, blocked_cells)
        ranked = sorted((site for site in candidates if site.node_id in routes),
                        key=lambda site: (routes[site.node_id].metres, site.road_offset_m, site.id))
        results = []
        for site in ranked[:4]:
            route = routes[site.node_id]
            stationary_cell = node_cell(start) if not route.edges else None
            results.append({
                **self.describe_route(route),
                **route_metrics(route, depths, profile, stationary_cell=stationary_cell, verified_overlays=overlays),
                "temporal_advisory": temporal_advisory(route, frames, time, profile, stationary_cell=stationary_cell,
                                                      verified_overlays=snapshot.overlays),
                "destination": candidates[site],
            })
        recommended = routes[ranked[0].node_id] if ranked else None
        stationary_cell = node_cell(start) if recommended and not recommended.edges else None
        return {
            "start_node": start, "scenario": scenario, "valid_time_utc": utc_stamp(time),
            "vehicle": profile.name, "threshold_cm": profile.threshold_cm, "category": category,
            "best": results[0] if results else None, "alternatives": results[1:],
            "message": ("Nearest reachable candidate in the selected model frame."
                        if results else "No dry refuge is reachable in this pilot at the selected time and mode."),
            "notice": FACILITY_NOTICE, "road_attribution": ROAD_ATTRIBUTION,
            **({"sim_id": record.sim_id} if record else {}),
            **snapshot.annotations(time, recommended, stationary_cell),
        }


def load_route_replay(
    roads: Path, baseline: Path, network_replay: Path | None, *, area: StudyArea = DEFAULT_STUDY_AREA,
    blocked_replay: Path | None = None, elevation: Path | None = None, pilot_id: str = DEFAULT_AREA,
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
    drivers = {}
    for scenario, path in (("baseline", baseline), ("network", network_replay), ("blocked", blocked_replay)):
        if path is None:
            continue
        data = datasets[scenario]
        times = [frame["time"] for frame in data["frames"]]
        frames = read_drivers(path, shape, times, data["solver_version"])
        if frames is not None:
            drivers[scenario] = {datetime.fromisoformat(time): frame for time, frame in zip(times, frames)}

    with roads.open(encoding="utf-8") as source:
        osm = read_osm(source)
    graph = build_road_graph(osm, crs=STUDY_CRS, grid_transform=grid_transform, shape=shape)
    if not graph.positions:
        raise ValueError("No eligible road nodes intersect the study area.")
    columns, rows = zip(*graph.positions.values())
    xs, ys = xy(grid_transform, rows, columns, offset="ul")
    longitudes, latitudes = transform(STUDY_CRS, "EPSG:4326", xs, ys)
    scenarios = {
        scenario: {datetime.fromisoformat(frame["time"]): frame["depth_cm"] for frame in data["frames"]}
        for scenario, data in datasets.items()
    }
    shelter_inputs = {}
    elevation_path = elevation or area.elevation_path
    if elevation is not None or elevation_path.is_file():
        elevations, _ = load_study_elevations(elevation_path, area)
        spatial = {"crs": STUDY_CRS, "grid_transform": grid_transform}
        surface = {}
        if initial["landcover_source"] and initial["landcover_source"].startswith("OpenStreetMap"):
            with roads.open(encoding="utf-8") as source:
                surface = vars(read_landcover(source, shape=shape, **spatial))
        road_index = RoadIndex(shape, CELL_SIZE_M, graph, project_road_layer(osm, shape=shape, **spatial))
        shelter_inputs = {
            "facilities": extract_facilities(osm, elevations, graph, **spatial),
            "high_ground": {
                scenario: high_ground_points(elevations, graph, frames.values(), **spatial)
                for scenario, frames in scenarios.items()
            },
            "simulation_inputs": load_simulation_inputs(
                pilot_id, datasets, elevations, road_index, surface_parameters=surface, **spatial,
            ),
        }
    return RouteReplay(
        study_area=area.name,
        pilot_id=pilot_id,
        upstream_inflow_source=initial["upstream_inflow_source"],
        downstream_outlet_source=initial["downstream_outlet_source"],
        forecast_issued_at_utc=initial["forecast_issued_at_utc"],
        rainfall_source=initial["rainfall_source"],
        model_initialized_at_utc=initial["model_initialized_at_utc"],
        window_start_utc=datetime.fromisoformat(initial["start"]),
        solver_version=initial["solver_version"],
        cell_drivers=drivers,
        pilot_audit=build_pilot_audit(pilot_id, area.name, datasets, baseline),
        junction_locations={
            name: [{"junction_id": site.get("name"), "row": site["row"], "col": site["column"]}
                   for site in data["inlets"] if data["drainage_kind"] == "network"]
            for name, data in datasets.items()
        },
        shape=shape,
        graph=graph,
        coordinates={
            node: (round(lon, 6), round(lat, 6))
            for node, lon, lat in zip(graph.positions, longitudes, latitudes)
        },
        scenarios=scenarios,
        **shelter_inputs,
    )


def handle_get(replay: RouteReplay, target: str, *, api_prefix: str = "/api/v1") -> tuple[HTTPStatus, dict | str | GeoJSONExport | NetworkDownload]:
    try:
        try:
            url = urlsplit(target)
            query = parse_qs(url.query, keep_blank_values=True, strict_parsing=True, max_num_fields=7)
        except ValueError as error:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Invalid query parameters.") from error
        if url.path == f"{api_prefix}/routes":
            return HTTPStatus.OK, replay.compare(query, api_prefix=api_prefix)
        if url.path == f"{api_prefix}/cell":
            return HTTPStatus.OK, replay.cell(query, api_prefix=api_prefix)
        if url.path == f"{api_prefix}/shelters":
            return HTTPStatus.OK, replay.list_shelters(query, api_prefix=api_prefix)
        if url.path == f"{api_prefix}/evacuate":
            return HTTPStatus.OK, replay.evacuate(query, api_prefix=api_prefix)
        if url.path == f"{api_prefix}/reports":
            return HTTPStatus.OK, replay.list_reports(query)
        if url.path == f"{api_prefix}/reports/summary":
            return HTTPStatus.OK, replay.report_summary(query, api_prefix)
        if url.path in (f"{api_prefix}/triage", f"{api_prefix}/dispatch"):
            return HTTPStatus.OK, replay.triage(query, api_prefix=api_prefix, dispatch=url.path.endswith("/dispatch"))
        if url.path == f"{api_prefix}/advisory":
            return HTTPStatus.OK, replay.advisory(query, api_prefix=api_prefix)
        if url.path == f"{api_prefix}/export.geojson":
            return HTTPStatus.OK, replay.export_geojson(query, api_prefix)
        if url.path == f"{api_prefix}/validation":
            _validate_query(query, set(), "The validation endpoint takes no query parameters.")
            return HTTPStatus.OK, run_validation([replay])
        if url.path == f"{api_prefix}/network-template":
            _validate_query(query, {"format"}, "Use format=json or format=geojson.")
            formats = query.get("format", ["geojson"])
            if len(formats) != 1 or formats[0] not in {"json", "geojson"}:
                raise ValueError("Use format=json or format=geojson.")
            template = network_template(replay.simulation_inputs, replay.pilot_id, formats[0])
            if not template:
                raise RequestError(HTTPStatus.NOT_FOUND, "This replay has no illustrative storm network to download.")
            return HTTPStatus.OK, template
        if url.path == f"{api_prefix}/simulate":
            _validate_query(query, {"sim_id"}, "Use a sim_id to retrieve a cached simulation.")
            if "sim_id" not in query:
                raise RequestError(HTTPStatus.BAD_REQUEST, "Supply a sim_id.")
            return HTTPStatus.OK, replay._simulation(query["sim_id"][0]).response
        if url.path in (f"{api_prefix}/replay", f"{api_prefix}/nodes"):
            if query:
                raise RequestError(HTTPStatus.BAD_REQUEST, "This endpoint takes no query parameters.")
            return HTTPStatus.OK, replay.metadata() if url.path.endswith("/replay") else replay.nodes()
        raise RequestError(HTTPStatus.NOT_FOUND, f"Unknown endpoint. See {api_prefix}/replay.")
    except RequestError as error:
        return error_response(error.status, str(error))
    except ValueError as error:
        return error_response(HTTPStatus.BAD_REQUEST, str(error))
    except sqlite3.Error:
        return error_response(HTTPStatus.SERVICE_UNAVAILABLE, "The reports store is temporarily unavailable.")


def error_response(status, message):
    return status, {"error": status.phrase, "message": message}


def city_response(cities, url, body=None):
    try:
        query = parse_qs(url.query, keep_blank_values=True, strict_parsing=True, max_num_fields=8)
        return city_api(cities or {}, url.path, query, body=body)
    except (ValueError, OverflowError) as error:
        return error_response(HTTPStatus.BAD_REQUEST, str(error))
    except LookupError as error:
        return error_response(HTTPStatus.NOT_FOUND, str(error))
    except (OSError, RasterioError):
        return error_response(HTTPStatus.SERVICE_UNAVAILABLE, "The local city terrain data could not be read.")


def encode_response(status, data):
    if isinstance(data, NetworkDownload):
        body = GeoJSONBody(json.dumps(data.document, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8"))
        body.filename = data.filename
        return status, body, data.content_type
    if isinstance(data, GeoJSONExport):
        return status, data.encode(), "application/geo+json"
    if isinstance(data, str):
        return status, data.encode("utf-8"), "text/plain"
    return status, json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"), "application/json"


class RedirectBody(bytes):
    def __new__(cls, location):
        body = super().__new__(cls, b"")
        body.location = location
        return body


def selected_cities(cities, active):
    return cities.select(active) if isinstance(cities, CityRunSelection) else (cities or {}, "")


def city_get(cities, url, replays):
    status, data = city_response(cities, url)
    if status == HTTPStatus.OK and url.path == "/api/v1/cities":
        for summary in data["cities"].values():
            pilot = summary["pilot_id"]
            replay = replays.get(f"/pilots/{pilot}")
            try:
                summary["verified_incidents"] = len(replay.reports_db.list_reports(
                    pilot, "verified", summary["valid_time_utc"],
                )) if replay and replay.reports_db else None
            except sqlite3.Error:
                summary["verified_incidents"] = None
    return encode_response(status, data)


def handle_post(
    replay: RouteReplay, target: str, body: dict, *, api_prefix: str = "/api/v1",
    admin_token: str | None = None, supplied_token: str | None = None,
) -> tuple[HTTPStatus, dict]:
    try:
        url = urlsplit(target)
        if url.query:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Report writes do not take query parameters.")
        suffix = url.path.removeprefix(api_prefix + "/") if url.path.startswith(api_prefix + "/") else ""
        if suffix in {"simulate", "optimize-pumps"}:
            return HTTPStatus.OK, replay.simulate(body, optimize=suffix == "optimize-pumps")
        if suffix == "reports":
            result = create_report(
                replay._report_store(), replay.pilot_id, body, shape=replay.shape, crs=STUDY_CRS,
                grid_transform=study_grid_transform(STUDY_AREAS[replay.pilot_id]), graph=replay.graph,
            )
            return HTTPStatus.CREATED, result
        if action := REPORT_ACTION.fullmatch(suffix):
            report_id, operation = action.groups()
            result = change_report(
                replay._report_store(), replay.pilot_id, int(report_id), operation, body,
                admin_token=admin_token, supplied_token=supplied_token,
            )
            return HTTPStatus.OK, result
        raise RequestError(HTTPStatus.NOT_FOUND, "Unknown report endpoint.")
    except RequestError as error:
        return error_response(error.status, str(error))
    except ReportNotFound as error:
        return error_response(HTTPStatus.NOT_FOUND, str(error))
    except ReportInactive as error:
        return error_response(HTTPStatus.CONFLICT, str(error))
    except (ValueError, RasterioError) as error:
        return error_response(HTTPStatus.BAD_REQUEST, str(error))
    except sqlite3.Error:
        return error_response(HTTPStatus.SERVICE_UNAVAILABLE, "The reports store is temporarily unavailable.")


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
    replays: dict[str, RouteReplay], pages: dict[str, bytes], target: str, *, manager: RunManager | None = None,
    cities=None,
) -> tuple[HTTPStatus, bytes, str]:
    try:
        url = urlsplit(target)
    except ValueError:
        error = {"error": "Bad Request", "message": "Invalid request URL."}
        return HTTPStatus.BAD_REQUEST, json.dumps(error).encode("utf-8"), "application/json"
    active = manager.snapshot() if manager is not None else None
    if active is not None:
        replays, pages = active.replays, active.pages
    grouped = bool(pages.get("/pilots/kurla/")) or active is not None
    token = active.summary["token"] if active is not None else "__ACTIVE_RUN_TOKEN__"
    city_id = url.path.removeprefix("/cities/").removesuffix("/") if url.path.startswith("/cities/") else ""
    city_request = url.path in ("/", "/overview/", "/overview", "/api/v1/cities", "/api/v1/validation") or url.path.startswith("/cities/")
    loaded, fallback = selected_cities(cities, active) if city_request else ({}, "")
    if url.path in ("/overview", "/overview/") or (url.path == "/" and grouped and loaded):
        return HTTPStatus.OK, render_city_overview(loaded, token=token, grouped=grouped, fallback=fallback), "text/html"
    if city_id in CITY_AREAS:
        if not url.path.endswith("/"):
            # Redirect only fixed city IDs, with the original percent-encoded query as opaque data.
            query = quote(url.query, safe="!$&'()*+,-./:;=?@_%~[]")
            location = f"/cities/{city_id}/" + (f"?{query}" if query else "")
            return HTTPStatus.PERMANENT_REDIRECT, RedirectBody(location), "text/plain"
        if city_id in loaded:
            return HTTPStatus.OK, render_city_map(loaded[city_id], loaded, token=token,
                                                  grouped=grouped, fallback=fallback), "text/html"
    if url.path == "/api/v1/cities" or url.path.startswith("/cities/"):
        return city_get(loaded, url, replays)
    page_path = url.path if url.path.endswith("/") else url.path + "/"
    if page_path in pages:
        page = pages[page_path]
        if cities and page_path.startswith("/pilots/"):
            pilot = page_path.strip("/").split("/")[-1]
            available = cities.archive if isinstance(cities, CityRunSelection) else cities
            key = next((key for key, area in CITY_AREAS.items() if area.pilot == pilot and key in available), None)
            if key:
                start = page.find(b'<nav aria-label="Choose a city">')
                if start != -1:
                    end = page.index(b"</nav>", start) + len(b"</nav>")
                    nav = navigation(current="pilot", city_id=key, available=available).encode("utf-8")
                    page = page[:start] + nav + page[end:]
        if active is not None:
            page = page.replace(b'content="__ACTIVE_RUN_TOKEN__"',
                                ('content="' + active.summary["token"] + '"').encode("ascii"), 1)
        return HTTPStatus.OK, page, "text/html"
    if url.path in ("/api/v1/runs", "/api/v1/validation") and (active is not None or "" not in replays):
        status = HTTPStatus.OK
        if url.query:
            status, data = error_response(HTTPStatus.BAD_REQUEST, "This endpoint takes no query parameters.")
        elif url.path.endswith("/runs"):
            if manager is None:
                status, data = error_response(HTTPStatus.NOT_FOUND, "Run switching is unavailable.")
            else:
                data = manager.status()
        else:
            try:
                latest = manager.latest_live_ensemble() if manager is not None else None
                data = run_validation(replays.values(), run=active.summary if active is not None else None,
                                      latest_ensemble=latest)
                if loaded:
                    data["city_surfaces"] = {
                        key: {"label": city.terrain.area.label, "rainfall": city.metadata["rainfall_source"]["name"],
                              "first_frame": city.metadata["valid_times_utc"][0],
                              "last_frame": city.metadata["valid_times_utc"][-1],
                              "frame_count": len(city.times), "solve_ms": city.metadata.get("compute_ms"),
                              "road_nodes": len(city.routing.graph.positions), "road_edges": city.routing.edge_count,
                              "residual_l": max(abs(frame.balance_error_litres) for frame in city.baseline.run.balances)}
                        for key, city in loaded.items()
                    }
                    data["city_run_note"] = fallback
                    data["engineering"] = engineering_metrics(data, data["city_surfaces"])
            except sqlite3.Error:
                status, data = error_response(HTTPStatus.SERVICE_UNAVAILABLE, "The reports store is temporarily unavailable.")
        return status, json.dumps(data, allow_nan=False).encode("utf-8"), "application/json"
    if url.path == "/api/v1/status" and not url.query and "" not in replays:
        data = pilot_data_status(replays, datetime.now(UTC))
        return HTTPStatus.OK, json.dumps(data, allow_nan=False).encode("utf-8"), "application/json"
    prefix = "" if "" in replays else url.path.partition("/api/v1/")[0]
    replay = replays.get(prefix)
    if replay is None:
        status = HTTPStatus.NOT_FOUND
        data = {"error": status.phrase, "message": "Unknown pilot or endpoint. Choose a pilot at /."}
    else:
        status, data = handle_get(replay, target, api_prefix=f"{prefix}/api/v1")
    return encode_response(status, data)


def serve_post(replays, target, body, *, manager=None, cities=None, admin_token=None, supplied_token=None):
    url = urlsplit(target)
    if url.path.startswith("/cities/"):
        loaded, _ = selected_cities(cities, manager.snapshot() if manager is not None else None)
        return city_response(loaded, url, body)
    if manager is not None and url.path in ("/api/v1/runs/activate", "/api/v1/runs/fetch-live"):
        try:
            if url.query:
                raise ValueError("Run actions take a JSON body without query parameters.")
            if url.path.endswith("/activate"):
                expect_fields(body, {"run_id"})
                run_id = body.get("run_id")
                if not isinstance(run_id, str) or not run_id.strip():
                    raise ValueError("Supply a run_id.")
                return HTTPStatus.OK, manager.activate(run_id)
            expect_fields(body, {"force"})
            force = body.get("force", False)
            if type(force) is not bool:
                raise ValueError("force must be true or false.")
            return HTTPStatus.ACCEPTED, {"live_fetch": manager.start_live_fetch(force)}
        except ValueError as error:
            return error_response(HTTPStatus.BAD_REQUEST, str(error))
        except KeyError:
            return error_response(HTTPStatus.NOT_FOUND, "Unknown run. Choose an ID from /api/v1/runs.")
    if manager is not None:
        replays = manager.snapshot().replays
    prefix = "" if "" in replays else url.path.partition("/api/v1/")[0]
    if prefix not in replays:
        return error_response(HTTPStatus.NOT_FOUND, "Unknown pilot or report endpoint.")
    return handle_post(replays[prefix], target, body, api_prefix=f"{prefix}/api/v1",
                       admin_token=admin_token, supplied_token=supplied_token)


def serve_routes(
    replays: dict[str, RouteReplay], pages: dict[str, bytes], port: int, label: str,
    *, admin_token: str | None = None, manager: RunManager | None = None, on_listening=None, cities=None,
) -> None:
    cities = CityRunSelection(cities or {}) if manager is not None else cities

    class RouteHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self._send(*serve_response(replays, pages, self.path, manager=manager, cities=cities))

        def do_POST(self) -> None:
            self.close_connection = True
            try:
                self.connection.settimeout(10)
                origin = self.headers.get("Origin")
                if origin is not None and origin != f'http://{self.headers.get("Host")}':
                    raise RequestError(HTTPStatus.FORBIDDEN, "Writes must come from this viewer.")
                path = urlsplit(self.path).path
                simulation = path == "/api/v1/simulate" or path in {
                    f"/pilots/{pilot}/api/v1/simulate" for pilot in STUDY_AREAS}
                simulation = simulation or path == "/api/v1/optimize-pumps" or path in {
                    f"/pilots/{pilot}/api/v1/optimize-pumps" for pilot in STUDY_AREAS}
                body = read_post_body(self.rfile, self.headers.get_all("Content-Length", []),
                                      transfer_encoding=self.headers.get("Transfer-Encoding"),
                                      max_bytes=MAX_SIMULATION_BYTES if simulation else MAX_POST_BYTES)
                content = self.headers.get("Content-Type")
                if content is not None and self.headers.get_content_type() != "application/json":
                    raise RequestError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Send writes as application/json.")
                status, data = serve_post(
                    replays, self.path, body, manager=manager, cities=cities,
                    admin_token=admin_token, supplied_token=self.headers.get("X-Admin-Token"),
                )
            except RequestError as error:
                status, data = error_response(error.status, str(error))
            except (TimeoutError, ValueError):
                status, data = error_response(HTTPStatus.BAD_REQUEST, "Invalid URL or incomplete JSON request.")
            self._send(status, json.dumps(data, allow_nan=False).encode("utf-8"), "application/json")

        def _send(self, status, body, content_type):
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type + "; charset=utf-8")
                if filename := getattr(body, "filename", None):
                    self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                if location := getattr(body, "location", None):
                    self.send_header("Location", location)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                # Moving the time slider can cancel requests before they finish.
                pass

    with ThreadingHTTPServer(("127.0.0.1", port), RouteHandler) as server:
        path = "/" if "/" in pages else "/api/v1/replay"
        url = f"http://127.0.0.1:{server.server_port}{path}"
        if on_listening is None:
            print(f"{label} at {url}", flush=True)
        else:
            on_listening(url, manager.snapshot().summary if manager else None)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def render_route_viewer(
    area_id: str, replay: RouteReplay, roads: Path, depths: Path, network: Path | None = None,
    *, elevation: Path | None = None, pilot_links: dict[str, str] | None = None, blocked: Path | None = None,
    reports_require_token: bool = False,
) -> bytes:
    area = STUDY_AREAS[area_id]
    data = map_data(elevation or area.elevation_path, depths, network, roads, area=area, blocked_path=blocked,
                    offline=False, facilities=replay.facilities)
    data["live_routes"] = True
    data["pilot_id"] = area_id
    data["validation_url"] = "/api/v1/validation"
    data["route_api"] = f"/pilots/{area_id}/api/v1/" if pilot_links else "/api/v1/"
    data["travel_thresholds"] = {name: profile.threshold_cm for name, profile in TRAVEL_PROFILES.items()}
    data["report_severities"] = {key: label for key, (_, label) in SEVERITIES.items()}
    data["reports_require_token"] = reports_require_token
    data["live_whatif"] = replay.simulation_inputs is not None
    data["auto_demo_route"] = pilot_links is None
    if pilot_links:
        data["status_url"] = "/api/v1/status"
        data["runs_url"] = "/api/v1/runs"
    demo_route = DEMO_ROUTES.get(area_id)
    if demo_route and all(node in replay.graph.positions for node in demo_route):
        data["route_example"] = demo_route
    return render_map_html(data, pilot_links=pilot_links, current_pilot=f"/pilots/{area_id}/").encode("utf-8")


def load_forecast_site(folder: Path, *, reports_require_token=False) -> tuple[dict[str, RouteReplay], dict[str, bytes]]:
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
    imerg_pack = read_pack(folder)
    if imerg_pack and blocked_pilots != STUDY_AREAS.keys():
        raise ValueError("The IMERG benchmark needs baseline, open and blocked rasters for each pilot.")
    simulation_cache = SimulationCache()
    for area_id, area in STUDY_AREAS.items():
        roads = dataset_path(DATA, "roads", f"{area_id}_osm_map.json")
        depths = folder / f"{area_id}.tif"
        network = networks[area_id] if area_id in present else None
        blocked = blocked_paths[area_id] if area_id in blocked_pilots else None
        replay = load_route_replay(roads, depths, network, area=area, blocked_replay=blocked, pilot_id=area_id)
        replay.simulation_cache = simulation_cache
        times = tuple(replay.scenarios["baseline"])
        if imerg_pack:
            if (replay.forecast_issued_at_utc or replay.rainfall_source != IMERG_SOURCE
                    or times != imerg_frame_times(area_id)):
                raise ValueError(f"{depths} does not match the IMERG benchmark rainfall window.")
        else:
            if not replay.forecast_issued_at_utc:
                raise ValueError(f"{depths} needs to contain a timed rainfall forecast.")
            if valid_times is not None and times != valid_times:
                raise ValueError("Choose one forecast folder with the same forecast times for every pilot.")
        valid_times = times
        prefix = f"/pilots/{area_id}"
        replays[prefix] = replay
        pages[prefix + "/"] = render_route_viewer(
            area_id, replay, roads, depths, network, pilot_links=pilot_links, blocked=blocked,
            reports_require_token=reports_require_token,
        )
    pages["/"] = pages[f"/pilots/{DEFAULT_AREA}/"]
    return replays, pages


def serve_forecast(folder, port, reports_db, *, runs_root=None, admin_token=None, on_listening=None, cities=None,
                   benchmark_path=None, default_run=None):
    if not (folder / "kurla.tif").is_file():
        raise FileNotFoundError(f"Missing Kurla forecast GeoTIFF in {folder}.")
    store = ReportsDB(reports_db)
    try:
        def loader(path):
            return load_forecast_site(path, reports_require_token=admin_token is not None)

        manager = RunManager(folder, loader, store, runs_root=runs_root, benchmark_path=benchmark_path,
                             default_run=default_run)
        try:
            startup = manager.snapshot()
            serve_routes(startup.replays, startup.pages, port, "Three-pilot forecast route viewer",
                         admin_token=admin_token, manager=manager, on_listening=on_listening, cities=cities)
        finally:
            manager.close()
    finally:
        store.close()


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
    parser.add_argument("--city-run", type=Path, help="City cache folder built by pravah.cities.city_nowcast")
    parser.add_argument("--city-data-dir", type=Path, default=Path("data"), help="Directory containing city arterial caches")
    parser.add_argument("--runs-root", type=Path, help="Discover extra forecast runs in a directory")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reports-db", help="SQLite reports path or :memory:")
    parser.add_argument("--admin-token", help="If set, require X-Admin-Token when moderating reports")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535.")
    if args.forecast_run and any((args.area, args.roads, args.replay, args.network_replay, args.blocked_replay, args.elevation)):
        parser.error("--forecast-run uses the default road and elevation files for every pilot.")
    if args.runs_root and not args.forecast_run:
        parser.error("--runs-root requires --forecast-run.")
    try:
        protected = args.admin_token is not None
        cities = load_city_runs(args.city_run, args.city_data_dir) if args.city_run else None
        if args.forecast_run:
            default_db = args.forecast_run / "reports.sqlite3"
            serve_forecast(args.forecast_run, args.port, args.reports_db or default_db,
                           runs_root=args.runs_root, admin_token=args.admin_token, cities=cities)
            return
        area_id = args.area or DEFAULT_AREA
        area = STUDY_AREAS[area_id]
        roads_path = args.roads or dataset_path(DATA, "roads", f"{area_id}_osm_map.json")
        replay_path = args.replay or REPLAYS / f"{area_id}_replay_depth.tif"
        replay = load_route_replay(roads_path, replay_path, args.network_replay, area=area,
                                   blocked_replay=args.blocked_replay, elevation=args.elevation, pilot_id=area_id)
        replays, pages = {"": replay}, {}
        if args.viewer:
            pages["/"] = render_route_viewer(
                area_id, replay, roads_path, replay_path, args.network_replay,
                elevation=args.elevation, blocked=args.blocked_replay,
                reports_require_token=protected,
            )
        kind = "forecast scenario" if replay.forecast_issued_at_utc else "replay"
        label = f"{area.name} {kind}"
        default_db = REPORTS / "street_lab.sqlite3"
        store = ReportsDB(args.reports_db or default_db)
        try:
            for replay in replays.values():
                replay.reports_db = store
            serve_routes(replays, pages, args.port, label, admin_token=args.admin_token, cities=cities)
        finally:
            store.close()
    except (OSError, ValueError, RasterioError, sqlite3.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()

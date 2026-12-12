"""Run and cache local intervention experiments with the production flood solver."""

from collections import OrderedDict, defaultdict
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
import json
from math import fsum, hypot, isfinite
from threading import Lock
from time import perf_counter
from uuid import uuid4

import numpy as np

from pravah.model.cell_drivers import frame_drivers
from pravah.model.forcing import FIELDS, BoundaryForcing, merge_inflows, parse_forcing, pilot_inflow_cells
from pravah.model.grid import DEFAULT_SUBSTEP_SECONDS, BoundaryInflow, BoundaryOutlet, simulate_grid
from pravah.model.network_import import NetworkImport, parse_network
from pravah.forecast.rainfall import REPLAY_STEPS, STEP_MINUTES
from pravah.mobility.routing import utc_stamp
from pravah.mobility.shelters import high_ground_points
from pravah.model.storm_network import DrainageNetwork, Junction, Pipe


@dataclass
class RoadIndex:
    """Projected ground-level OSM road lengths and names by raster cell."""

    shape: tuple[int, int]
    cell_size: float
    graph: object
    layer: dict
    by_cell: dict = field(init=False)

    def __post_init__(self):
        segments = defaultdict(lambda: defaultdict(float))
        for piece in self.layer["pieces"]:
            if not piece["unassessed"]:
                segments[piece["cell"]][self.layer["names"][piece["road"]]] += piece["length_m"]
        self.by_cell = {cell: dict(lengths) for cell, lengths in sorted(segments.items())}

    def street(self, cell: int) -> str | None:
        names = self.by_cell.get(cell)
        if names:
            return min(names, key=lambda name: (name.startswith("Unnamed "), -names[name], name))
        row, col = divmod(cell, self.shape[1])
        nearest = min(((hypot(col + 0.5 - point[0], row + 0.5 - point[1]), node, names[0])
                       for node, point in self.graph.positions.items()
                       if (names := self.graph.street_names.get(node))), default=None)
        return nearest[2] if nearest else None

    def flagged_metres(self, depths, threshold: float, *, cells=None, blocked=()) -> float:
        cells = self.by_cell if cells is None else cells
        return fsum(length for cell in cells if depths[cell] >= threshold or cell in blocked
                    for length in self.by_cell.get(cell, {}).values())


@dataclass(frozen=True)
class LoadedScenario:
    frames: dict[datetime, list[float]]
    rainfall_mm: tuple[float, ...]
    network: DrainageNetwork | None = None


@dataclass
class SimulationInputs:
    pilot_id: str
    elevations: np.ndarray
    scenarios: dict[str, LoadedScenario]
    roads: RoadIndex
    crs: str
    grid_transform: object
    surface_parameters: dict = field(default_factory=dict)
    boundary_inflows: tuple[BoundaryInflow, ...] = ()
    boundary_outlets: tuple[BoundaryOutlet, ...] = ()
    substep_seconds: float = DEFAULT_SUBSTEP_SECONDS
    rainfall_source: str | None = None
    reference_telemetry: dict = field(default_factory=dict, init=False)
    _lock: Lock = field(default_factory=Lock, init=False)

    def solve(self, rainfall, network, pumps=(), *, inflows=None):
        return simulate_grid(
            self.elevations, rainfall, cell_area_m2=self.roads.cell_size ** 2, step_minutes=STEP_MINUTES,
            network=network, pumps=pumps, boundary_inflows=self.boundary_inflows if inflows is None else inflows,
            boundary_outlets=self.boundary_outlets, substep_seconds=self.substep_seconds, **self.surface_parameters,
        )

    def junction_telemetry(self, scenario: str) -> list[dict]:
        loaded = self.scenarios[scenario]
        if loaded.network is None:
            return []
        with self._lock:
            if scenario not in self.reference_telemetry:
                self.reference_telemetry[scenario] = junction_telemetry(
                    loaded.network, self.solve(loaded.rainfall_mm, loaded.network),
                    min(loaded.frames) - timedelta(minutes=STEP_MINUTES),
                )
            return self.reference_telemetry[scenario]


def load_simulation_inputs(pilot_id, datasets, elevations, roads, *, crs, grid_transform, surface_parameters):
    baseline = datasets["baseline"]
    scenarios = {}
    for label, data in datasets.items():
        network = None
        if data["drainage_kind"] == "network":
            network = DrainageNetwork(tuple(Junction(**node) for node in data["inlets"]),
                                      tuple(Pipe(**pipe) for pipe in data["pipes"]))
            network.validate(*elevations.shape)
        scenarios[label] = LoadedScenario(
            {datetime.fromisoformat(frame["time"]): frame["depth_cm"] for frame in data["frames"]},
            tuple(frame["rain_mm"] for frame in data["frames"]), network,
        )
    return SimulationInputs(
        pilot_id, elevations, scenarios, roads, crs, grid_transform, surface_parameters,
        tuple(BoundaryInflow(**item) for item in json.loads(baseline["upstream_inflow_entries"])),
        tuple(BoundaryOutlet(**item) for item in json.loads(baseline["downstream_outlets"])),
        float(baseline["substep_seconds"] or DEFAULT_SUBSTEP_SECONDS), baseline["rainfall_source"],
    )


@dataclass(frozen=True)
class Experiment:
    base_scenario: str
    rainfall_multiplier: float | None
    rainfall_mm: tuple[float, ...]
    global_clog_pct: float
    junction_clogs: dict[str, float]
    pumps: tuple[dict, ...]
    boundary: BoundaryForcing
    custom_network: NetworkImport | None = None


def _number(value, label, lower, upper):
    try:
        if type(value) in (int, float) and isfinite(value) and lower <= value <= upper:
            return float(value)
    except OverflowError:
        pass
    raise ValueError(f"{label} must be a finite number from {lower:g} to {upper:g}.")


def _junction_clogs(raw, network):
    if isinstance(raw, dict):
        raw = [{"junction_id": key, "clog_pct": value} for key, value in raw.items()]
    if not isinstance(raw, list):
        raise ValueError("junction_clogs must be an object or a list of junction overrides.")
    names = [node.name for node in network.junctions] if network else []
    selected = {}
    for item in raw:
        if not isinstance(item, dict) or item.keys() != {"junction_id", "clog_pct"}:
            raise ValueError("Each junction override needs junction_id and clog_pct.")
        name = item["junction_id"]
        if type(name) is int or (isinstance(name, str) and name not in names and name.isascii()
                                 and name.isdigit() and len(name) <= 6):
            index = int(name)
            name = names[index] if 0 <= index < len(names) else None
        if not isinstance(name, str) or name not in names or name in selected:
            raise ValueError("Use each known junction ID or name at most once.")
        selected[name] = _number(item["clog_pct"], "Junction clog percentage", 0, 100)
    return selected


def validate_experiment(inputs: SimulationInputs, body: dict) -> Experiment:
    allowed = {"base_scenario", "rainfall_multiplier", "rainfall_mm", "global_clog_pct", "junction_clogs", "pumps",
               "custom_network"} | FIELDS
    if not isinstance(body, dict) or body.keys() - allowed:
        raise ValueError("The simulation request contains unexpected fields.")
    default = "network" if "network" in inputs.scenarios else "baseline"
    scenario = body.get("base_scenario", default)
    if not isinstance(scenario, str) or scenario not in inputs.scenarios:
        raise ValueError("Choose a loaded base scenario: baseline, network or blocked.")
    loaded = inputs.scenarios[scenario]
    if "rainfall_mm" in body:
        if "rainfall_multiplier" in body:
            raise ValueError("Choose either rainfall_multiplier or rainfall_mm.")
        amounts = body["rainfall_mm"]
        if not isinstance(amounts, list) or len(amounts) != REPLAY_STEPS:
            raise ValueError("rainfall_mm must have six interval amounts.")
        rainfall = tuple(_number(value, "Rainfall", 0, 250) for value in amounts)
        multiplier = None
    else:
        multiplier = _number(body.get("rainfall_multiplier", 1), "Rainfall multiplier", 0.25, 3)
        rainfall = tuple(amount * multiplier for amount in loaded.rainfall_mm)
    clog = _number(body.get("global_clog_pct", 0), "Global clog percentage", 0, 100)
    custom = (parse_network(body["custom_network"], crs=inputs.crs, grid_transform=inputs.grid_transform,
                            shape=inputs.elevations.shape) if "custom_network" in body else None)
    overrides = _junction_clogs(body.get("junction_clogs", {}), custom.network if custom else loaded.network)
    raw_pumps = body.get("pumps", [])
    if not isinstance(raw_pumps, list) or len(raw_pumps) > 6:
        raise ValueError("Place at most six pumps.")
    rows, cols = inputs.elevations.shape
    pumps = []
    for item in raw_pumps:
        fields = {"row", "col", "capacity_l_per_s"}
        if not isinstance(item, dict) or not fields <= item.keys() or item.keys() - (fields | {"label"}):
            raise ValueError("Each pump needs row, col and capacity_l_per_s, and may have a label.")
        row, col = item["row"], item["col"]
        if type(row) is not int or type(col) is not int or not (0 <= row < rows and 0 <= col < cols):
            raise ValueError("Pump coordinates must be inside the pilot grid.")
        capacity = _number(item["capacity_l_per_s"], "Pump capacity", 0, 1500)
        if capacity == 0:
            raise ValueError("Pump capacity must be greater than zero.")
        label = item.get("label")
        if "label" in item and (not isinstance(label, str) or len(label.strip()) > 60
                                or any(not char.isprintable() for char in label)):
            raise ValueError("A pump label must be printable text up to 60 characters.")
        pump = {"row": row, "col": col, "capacity_l_per_s": capacity}
        if label and label.strip():
            pump["label"] = label.strip()
        pumps.append(pump)
    return Experiment(scenario, multiplier, rainfall, clog, overrides, tuple(pumps),
                      parse_forcing(inputs.pilot_id, body), custom)


def clog_network(network, global_clog_pct, junction_clogs):
    if network is None:
        return None
    factors = [1 - junction_clogs.get(node.name, global_clog_pct) / 100 for node in network.junctions]
    return DrainageNetwork(
        tuple(replace(node, inlet_lps=node.inlet_lps * factor) for node, factor in zip(network.junctions, factors)),
        tuple(replace(pipe, capacity_lps=pipe.capacity_lps * factors[pipe.source]) for pipe in network.pipes),
    )


def junction_telemetry(network, steps, start):
    if network is None:
        return []
    telemetry = []
    for index, node in enumerate(network.junctions):
        overflow = fsum(step.junction_overflow_litres[index] for step in steps)
        stored = max(step.junction_peak_storage_litres[index] for step in steps)
        fill = stored / node.storage_l * 100 if node.storage_l else (100.0 if overflow else 0.0)
        first = next((value for step in steps if (value := step.junction_first_overflow_seconds[index]) is not None), None)
        telemetry.append({
            "junction_id": node.name, "row": node.row, "col": node.column,
            "peak_storage_pct": round(fill, 2), "total_overflow_litres": round(overflow, 3),
            "first_overflow_time_utc": utc_stamp(start + timedelta(seconds=first)) if first is not None else None,
            "status": "surcharging" if overflow > 0 else "near_capacity" if fill >= 80 else "normal",
        })
    return sorted(telemetry, key=lambda item: (-item["total_overflow_litres"], -item["peak_storage_pct"],
                                                item["first_overflow_time_utc"] or "", item["junction_id"]))


def compare_impact(before, after, roads, pumped):
    before_peak = np.max(before, axis=0)
    after_peak = np.max(after, axis=0)
    change = after_peak - before_peak

    def changed(sign):
        indexes = sorted(range(change.size), key=lambda idx: (-sign * change[idx], idx))
        cells = []
        for cell in indexes[:5]:
            if sign * change[cell] < 0.005:
                break
            row, col = divmod(cell, roads.shape[1])
            cells.append({"row": row, "col": col, "street_name": roads.street(cell),
                          "before_cm": round(float(before_peak[cell]), 2),
                          "after_cm": round(float(after_peak[cell]), 2), "delta_cm": round(float(change[cell]), 2)})
        return cells

    output = {
        "peak_depth_before_cm": round(float(max(before_peak)), 2),
        "peak_depth_after_cm": round(float(max(after_peak)), 2),
        "peak_depth_delta_cm": round(float(max(after_peak) - max(before_peak)), 2),
        "flagged_road_metres_before": round(roads.flagged_metres(before[-1], 10), 2),
        "flagged_road_metres_after": round(roads.flagged_metres(after[-1], 10), 2),
        "flagged_road_threshold_cm": 10, "flagged_road_frame": "final",
        "hazard_cell_basis": "cells reaching the threshold at any frame",
        "total_pumped_litres": round(pumped, 3),
        "top_improved_cells": changed(-1), "top_worsened_cells": changed(1),
    }
    for threshold in (15, 25):
        output[f"cells_ge_{threshold}cm_before"] = int(np.count_nonzero(before_peak >= threshold))
        output[f"cells_ge_{threshold}cm_after"] = int(np.count_nonzero(after_peak >= threshold))
    return output


@dataclass(frozen=True)
class SimulationRecord:
    pilot_id: str
    sim_id: str
    scenario: str
    depths: dict
    drivers: dict
    junctions: list
    high_ground: list
    response: dict


def prepare_experiment(inputs, options):
    loaded = inputs.scenarios[options.base_scenario]
    boundary = options.boundary
    network = options.custom_network.network if options.custom_network else loaded.network
    if options.custom_network and options.base_scenario == "blocked":
        network = replace(network, pipes=tuple(replace(pipe, capacity_lps=0) if pipe.target is None else pipe
                                               for pipe in network.pipes))
    network = boundary.throttle(clog_network(network, options.global_clog_pct, options.junction_clogs))
    cells = ()
    if boundary.overbank_spill_m3s:
        cells = pilot_inflow_cells(boundary.area, inputs.elevations.shape, inputs.crs,
                                   inputs.grid_transform, inputs.boundary_inflows)
    inflows = merge_inflows(inputs.boundary_inflows, boundary.inflows(cells, len(options.rainfall_mm)))
    return network, inflows, boundary.metadata(inlets=cells)


def run_whatif_simulation(inputs: SimulationInputs, body: dict) -> SimulationRecord:
    begin = perf_counter()
    options = validate_experiment(inputs, body)
    network, inflows, boundary = prepare_experiment(inputs, options)
    pumps = tuple((pump["row"], pump["col"], pump["capacity_l_per_s"]) for pump in options.pumps)
    steps = inputs.solve(options.rainfall_mm, network, pumps, inflows=inflows)
    return simulation_record(inputs, options, network, steps, boundary, begin)


def simulation_record(inputs, options, network, steps, boundary, begin, *, reference_depths=None):
    loaded = inputs.scenarios[options.base_scenario]
    times = sorted(loaded.frames)
    depths = {time: [depth for row in step.depth_cm for depth in row] for time, step in zip(times, steps, strict=True)}
    drivers = {time: frame_drivers(step) for time, step in zip(times, steps, strict=True)}
    if boundary:
        for time, step in zip(times, steps):
            received = dict(step.upstream_cell_litres)
            drivers[time]["upstream_inflow_litres"] = [received.get(cell, 0.0) for cell in range(inputs.elevations.size)]
            # net_runoff_mm already includes this inflow, for legacy consumers.
    junctions = junction_telemetry(network, steps, times[0] - timedelta(minutes=STEP_MINUTES))
    high_ground = high_ground_points(inputs.elevations, inputs.roads.graph, depths.values(),
                                     crs=inputs.crs, grid_transform=inputs.grid_transform)
    balance = [{
        "time": utc_stamp(time), "rain_litres": step.rain_l, "inflow_litres": step.upstream_l,
        "surface_storage_litres": step.stored_l, "junction_storage_litres": step.network_stored_l,
        "infiltrated_litres": step.infiltrated_litres, "surface_discharge_litres": step.downstream_l,
        "drain_discharge_litres": step.drained_l, "pump_discharge_litres": step.pump_discharge_litres,
        "balance_error_litres": step.balance_error_l,
    } for time, step in zip(times, steps)]
    pumped = fsum(step.pump_discharge_litres for step in steps)
    if reference_depths is None:
        reference_depths = [loaded.frames[time] for time in times]
    impact = compare_impact(reference_depths, list(depths.values()), inputs.roads, pumped)
    frames = [{
        "time": utc_stamp(time), "depth_cm": [round(value, 2) for value in depths[time]], "drivers": drivers[time],
        "rain_mm": step.drivers.rain_mm, "upstream_l": step.upstream_l, "downstream_l": step.downstream_l,
        "drained_l": step.drained_l, "network_stored_l": step.network_stored_l, "overflow_l": step.overflow_l,
        "pump_discharge_litres": step.pump_discharge_litres, "balance_error_litres": step.balance_error_l,
    } for time, step in zip(times, steps)]
    sim_id = uuid4().hex[:12]
    params = asdict(replace(options, custom_network=None))
    params.pop("boundary")
    params.pop("custom_network")
    if boundary:
        params.update({name: getattr(options.boundary, name) for name in sorted(FIELDS)})
        impact["boundary_forcing"] = boundary
    response = {
        "sim_id": sim_id, "created_at_utc": utc_stamp(datetime.now(UTC)),
        "compute_ms": round((perf_counter() - begin) * 1000, 2), "parameters": params,
        "impact": impact, "frames": frames, "junction_telemetry": junctions,
        "water_balance": {
            "frames": balance, "balance_error_litres": fsum(step.balance_error_l for step in steps),
            "max_abs_frame_error_litres": max(abs(step.balance_error_l) for step in steps),
        },
    }
    if options.custom_network:
        response["custom_network_summary"] = options.custom_network.summary()
        response["custom_network_overlay"] = options.custom_network.overlay(network)
    if boundary:
        response["boundary_forcing"] = boundary
    return SimulationRecord(inputs.pilot_id, sim_id, options.base_scenario, depths, drivers, junctions,
                            high_ground, response)


class SimulationCache:
    def __init__(self, limit=24):
        if type(limit) is not int or limit < 1:
            raise ValueError("Simulation cache capacity must be a positive integer.")
        self._limit = limit
        self._records = OrderedDict()
        self._lock = Lock()

    def put(self, record: SimulationRecord):
        with self._lock:
            self._records[record.sim_id] = record
            self._records.move_to_end(record.sim_id)
            while len(self._records) > self._limit:
                self._records.popitem(last=False)

    def get(self, sim_id: str, pilot_id: str) -> SimulationRecord | None:
        with self._lock:
            record = self._records.get(sim_id)
            if record is None or record.pilot_id != pilot_id:
                return None
            self._records.move_to_end(sim_id)
            return record

"""Route surface water with sub-stepped Manning flow and a water balance."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from math import ceil, fsum, isfinite, sqrt

import numpy as np

from pravah.model.storm_network import DrainageNetwork

SOLVER_VERSION = "manning-1"
DEFAULT_SUBSTEP_SECONDS = 60


@dataclass(frozen=True)
class CellDrivers:
    """Interval totals in millimetres, flattened in row-major grid order."""

    rain_mm: float
    infiltrated_mm: tuple[float, ...]
    net_runoff_mm: tuple[float, ...]
    drain_intake_mm: tuple[float, ...]
    drain_overflow_mm: tuple[float, ...]
    pump_removed_mm: tuple[float, ...] = ()


@dataclass(frozen=True)
class GridStep:
    """Water account for one step. Stored water is split between surface and junctions."""

    elapsed_minutes: float
    rain_l: float
    drained_l: float
    stored_l: float
    depth_cm: tuple[tuple[float, ...], ...]
    network_stored_l: float = 0.0
    overflow_l: float = 0.0
    upstream_l: float = 0.0
    downstream_l: float = 0.0
    infiltrated_litres: float = 0.0
    balance_error_l: float = 0.0
    drivers: CellDrivers | None = None
    pump_discharge_litres: float = 0.0
    junction_peak_storage_litres: tuple[float, ...] = ()
    junction_overflow_litres: tuple[float, ...] = ()
    junction_first_overflow_seconds: tuple[float | None, ...] = ()
    upstream_cell_litres: tuple[tuple[int, float], ...] = ()


@dataclass(frozen=True)
class BoundaryInflow:
    """One average flow rate in cubic metres per second for each step at an edge cell."""

    row: int
    column: int
    flow_m3s: tuple[float, ...]


@dataclass(frozen=True)
class BoundaryOutlet:
    """A surface exit above a local depth threshold, limited by a flow rate."""

    row: int
    column: int
    crest_depth_cm: float
    max_flow_m3s: float


def _edge_index(row: int, column: int, rows: int, columns: int, label: str) -> int:
    if not (0 <= row < rows and 0 <= column < columns) or (
        row not in (0, rows - 1) and column not in (0, columns - 1)
    ):
        raise ValueError(f"{label} cell ({row}, {column}) must be on the grid edge.")
    return row * columns + column


def _boundary_volumes(
    inflows: Sequence[BoundaryInflow], rows: int, columns: int, steps: int, step_minutes: float, *, interior=False,
) -> dict[int, tuple[float, ...]]:
    volumes_by_cell = {}
    litres_per_rate = step_minutes * 60 * 1000
    for entry in inflows:
        row, column = entry.row, entry.column
        if interior:
            if not (0 <= row < rows and 0 <= column < columns):
                raise ValueError("Floodplain inflow must be inside the grid.")
            cell = row * columns + column
        else:
            cell = _edge_index(row, column, rows, columns, "Upstream inflow")
        if cell in volumes_by_cell:
            raise ValueError(f"Upstream inflow cell ({row}, {column}) is listed more than once.")
        if len(entry.flow_m3s) != steps:
            raise ValueError(f"Upstream inflow cell ({row}, {column}) needs one rate per step.")
        volumes = tuple(rate * litres_per_rate for rate in entry.flow_m3s)
        if any(not isfinite(volume) or volume < 0 for volume in volumes):
            raise ValueError("Upstream flow rates and volumes must be finite and nonnegative.")
        volumes_by_cell[cell] = volumes
    return volumes_by_cell


def _outlet_limits(
    outlets: Sequence[BoundaryOutlet], rows: int, columns: int, cell_area_m2: float,
) -> dict[int, tuple[float, float]]:
    limits = {}
    for outlet in outlets:
        row, column = outlet.row, outlet.column
        cell = _edge_index(row, column, rows, columns, "Downstream outlet")
        if cell in limits:
            raise ValueError(f"Downstream outlet cell ({row}, {column}) is listed more than once.")
        crest_volume_l = outlet.crest_depth_cm * cell_area_m2 * 10
        capacity_lps = outlet.max_flow_m3s * 1000
        if any(not isfinite(volume) or volume < 0 for volume in (crest_volume_l, capacity_lps)):
            raise ValueError("Downstream outlet depths, rates and volumes must be finite and nonnegative.")
        limits[cell] = (crest_volume_l, capacity_lps)
    return limits


def _route_water(
    available_l: np.ndarray, ground_m: np.ndarray, first: np.ndarray, second: np.ndarray,
    width_over_roughness: np.ndarray, cell_area_m2: float, seconds: float,
) -> np.ndarray:
    cell_size_m = sqrt(cell_area_m2)
    litres_per_metre = 1000 * cell_area_m2
    depth = available_l / litres_per_metre
    head_difference = (ground_m[first] - ground_m[second]) + (depth[first] - depth[second])
    source = np.where(head_difference > 0, first, second)
    target = np.where(head_difference > 0, second, first)
    gap = np.abs(head_difference)
    flow_depth = np.where(depth[source] > 1e-4, depth[source], 0.0)
    discharge = width_over_roughness * flow_depth ** (5 / 3) * np.sqrt(gap / cell_size_m)
    requested = np.minimum(discharge * seconds * 1000, gap * litres_per_metre / 8)

    # Cap each source once, then distribute that volume proportionally.
    demand = np.bincount(source, weights=requested, minlength=available_l.size)
    outgoing = np.minimum(available_l, demand)
    share = np.divide(requested, demand[source], out=np.zeros_like(requested), where=demand[source] > 0)
    incoming = np.bincount(target, weights=share * outgoing[source], minlength=available_l.size)
    return available_l - outgoing + incoming


def _cell_parameters(values, shape, default, name, *, minimum=0, maximum=np.inf, positive=False):
    grid = np.full(shape, default, dtype=float) if values is None else np.asarray(values, dtype=float)
    if grid.shape != shape:
        raise ValueError(f"{name} must have the same shape as elevations_m")
    if not np.isfinite(grid).all() or (grid < minimum).any() or (grid > maximum).any():
        raise ValueError(f"{name} contains invalid values")
    if positive and (grid == 0).any():
        raise ValueError(f"{name} must be greater than zero")
    return grid.ravel()


def simulate_grid(
    elevations_m: Sequence[Sequence[float]] | np.ndarray,
    rainfall_mm_per_step: Iterable[float],
    *,
    cell_area_m2: float,
    step_minutes: float,
    drain_capacity_lph: Sequence[Sequence[float]] | None = None,
    network: DrainageNetwork | None = None,
    boundary_inflows: Sequence[BoundaryInflow] = (),
    boundary_outlets: Sequence[BoundaryOutlet] = (),
    substep_seconds: float = DEFAULT_SUBSTEP_SECONDS,
    impervious_fraction: Sequence[Sequence[float]] | np.ndarray | None = None,
    infiltration_rate_mm_per_hr: Sequence[Sequence[float]] | np.ndarray | None = None,
    manning_n: Sequence[Sequence[float]] | np.ndarray | None = None,
    pumps: Sequence[tuple[int, int, float]] = (),
) -> list[GridStep]:
    """Start dry and report one water balance per supplied rainfall amount."""
    terrain = np.asarray(elevations_m, dtype=float)
    if terrain.ndim != 2 or not terrain.size:
        raise ValueError("elevations_m must be a nonempty rectangular grid")
    rows, columns = shape = terrain.shape
    ground_m = terrain.ravel()
    if not np.isfinite(ground_m).all():
        raise ValueError("elevations must be finite")
    if not isfinite(cell_area_m2) or cell_area_m2 <= 0:
        raise ValueError("cell_area_m2 must be finite and greater than zero")
    if not isfinite(step_minutes) or step_minutes <= 0:
        raise ValueError("step_minutes must be finite and greater than zero")
    if not isfinite(substep_seconds) or substep_seconds <= 0:
        raise ValueError("substep_seconds must be finite and greater than zero")
    interval_seconds = step_minutes * 60
    if not isfinite(interval_seconds):
        raise ValueError("The rainfall interval is too large.")
    substeps = ceil(interval_seconds / substep_seconds)
    impervious = _cell_parameters(impervious_fraction, shape, 1, "impervious_fraction", maximum=1)
    infiltration = _cell_parameters(infiltration_rate_mm_per_hr, shape, 0, "infiltration_rate_mm_per_hr")
    infiltration_lps = (1 - impervious) * infiltration * cell_area_m2 / 3600
    roughness = _cell_parameters(manning_n, shape, 0.025, "manning_n", positive=True)
    if network is not None:
        if drain_capacity_lph is not None:
            raise ValueError("Choose either a drainage network or independent inlet sinks.")
        network.validate(rows, columns)
    drain_lps = _cell_parameters(drain_capacity_lph, shape, 0, "drain_capacity_lph") / 3600

    boundary_volumes = {}
    if boundary_inflows:
        rainfall_mm_per_step = tuple(rainfall_mm_per_step)
        boundary_volumes = _boundary_volumes(
            boundary_inflows, rows, columns, len(rainfall_mm_per_step), step_minutes,
        )
    outlet_limits = _outlet_limits(boundary_outlets, rows, columns, cell_area_m2)
    pump_rates = {}
    for row, col, rate in pumps:
        if type(row) is not int or type(col) is not int or not (0 <= row < rows and 0 <= col < columns):
            raise ValueError("Pump coordinates must be inside the grid.")
        if isinstance(rate, bool) or not isfinite(rate) or rate <= 0:
            raise ValueError("Pump capacity must be positive and finite.")
        cell = row * columns + col
        pump_rates[cell] = pump_rates.get(cell, 0.0) + rate
    indexes = np.arange(ground_m.size).reshape(shape)
    first = np.concatenate((indexes[:, :-1].ravel(), indexes[:-1, :].ravel()))
    second = np.concatenate((indexes[:, 1:].ravel(), indexes[1:, :].ravel()))
    width_over_roughness = sqrt(cell_area_m2) / ((roughness[first] + roughness[second]) / 2)
    stored_l = np.zeros(ground_m.size)
    junction_cells = [node.row * columns + node.column for node in network.junctions] if network else []
    junctions_l = [0.0] * len(junction_cells)
    steps = []
    for step, rain_mm in enumerate(rainfall_mm_per_step):
        if not isfinite(rain_mm) or rain_mm < 0:
            raise ValueError(f"rainfall at step {step + 1} must be finite and nonnegative")
        rain_per_cell_l = rain_mm * cell_area_m2
        inflows = {cell: volumes[step] for cell, volumes in boundary_volumes.items()}
        previous_storage = fsum(stored_l) + fsum(junctions_l)
        infiltrated = np.zeros_like(stored_l)
        net_runoff = np.zeros_like(stored_l)
        drain_intake = np.zeros_like(stored_l)
        drain_overflow = np.zeros_like(stored_l)
        pump_removed = np.zeros_like(stored_l)
        junction_peak_l = junctions_l.copy()
        junction_overflow_l = [0.0] * len(junction_cells)
        first_overflow_seconds = [None] * len(junction_cells)
        downstream_l = outflow_l = 0.0
        for index in range(substeps):
            seconds = min(substep_seconds, interval_seconds - index * substep_seconds)
            fraction = seconds / interval_seconds
            available = stored_l + rain_per_cell_l * fraction
            for cell, volume in inflows.items():
                available[cell] += volume * fraction
                net_runoff[cell] += volume * fraction

            absorbed = np.minimum(available, infiltration_lps * seconds)
            available -= absorbed
            infiltrated += absorbed
            routed = _route_water(available, ground_m, first, second, width_over_roughness, cell_area_m2, seconds)
            net_runoff += routed - available
            for cell, (crest, rate_lps) in outlet_limits.items():
                released = min(max(0.0, routed[cell] - crest), rate_lps * seconds)
                routed[cell] -= released
                net_runoff[cell] -= released
                downstream_l += released

            if network is not None:
                drainage = network.step(routed.tolist(), junctions_l, columns=columns, step_minutes=seconds / 60)
                stored_l = np.asarray(drainage.surface_l)
                junctions_l = drainage.junctions_l
                outflow_l += drainage.outfall_l
                drain_intake[junction_cells] += drainage.intake_by_junction_l
                drain_overflow[junction_cells] += drainage.overflow_by_junction_l
                for node, overflow in enumerate(drainage.overflow_by_junction_l):
                    junction_peak_l[node] = max(junction_peak_l[node], junctions_l[node])
                    junction_overflow_l[node] += overflow
                    if overflow > 0 and first_overflow_seconds[node] is None:
                        first_overflow_seconds[node] = step * interval_seconds + index * substep_seconds + seconds
            else:
                captured = np.minimum(routed, drain_lps * seconds)
                stored_l = routed - captured
                drain_intake += captured
                outflow_l += fsum(captured)

            # Take water from the surface after any drainage surcharge returns to it.
            for cell, rate in pump_rates.items():
                removed = min(stored_l[cell], rate * seconds)
                stored_l[cell] -= removed
                pump_removed[cell] += removed

        surface_total = fsum(stored_l)
        junction_total = fsum(junctions_l)
        infiltrated_total = fsum(infiltrated)
        rain_total = rain_per_cell_l * ground_m.size
        upstream_l = fsum(inflows.values())
        pump_total = fsum(pump_removed)
        balance_error = fsum((
            previous_storage, rain_total, upstream_l, -surface_total, -junction_total,
            -infiltrated_total, -downstream_l, -outflow_l, -pump_total,
        ))
        steps.append(GridStep(
            elapsed_minutes=(step + 1) * step_minutes,
            rain_l=rain_total,
            drained_l=outflow_l,
            stored_l=surface_total,
            depth_cm=tuple(map(tuple, (stored_l / (10 * cell_area_m2)).reshape(shape).tolist())),
            network_stored_l=junction_total,
            overflow_l=fsum(drain_overflow),
            upstream_l=upstream_l,
            downstream_l=downstream_l,
            infiltrated_litres=infiltrated_total,
            balance_error_l=balance_error,
            pump_discharge_litres=pump_total,
            junction_peak_storage_litres=tuple(junction_peak_l),
            junction_overflow_litres=tuple(junction_overflow_l),
            junction_first_overflow_seconds=tuple(first_overflow_seconds),
            upstream_cell_litres=tuple(inflows.items()),
            drivers=CellDrivers(rain_mm, *(tuple((values / cell_area_m2).tolist()) for values in (
                infiltrated, net_runoff, drain_intake, drain_overflow, pump_removed,
            ))),
        ))
    return steps


def main() -> None:
    steps = simulate_grid(
        ((0.08, 0.04, 0.08), (0.04, 0.00, 0.04), (0.08, 0.04, 0.08)),
        (12, 8, 0, 0, 0, 0),
        cell_area_m2=25,
        step_minutes=15,
        drain_capacity_lph=((0, 0, 0), (0, 600, 0), (0, 0, 0)),
    )
    print("Synthetic 3 × 3 terrain with one drain in the centre")
    print("Time (min)     Rain (L)    Drained (L)    Stored (L)    Centre (cm)")
    for step in steps:
        print(
            f"{step.elapsed_minutes:10g} {step.rain_l:12g}"
            f" {step.drained_l:14g} {step.stored_l:13.1f} {step.depth_cm[1][1]:14.2f}"
        )
    print("\nFinal depth in each cell (cm):")
    for row in steps[-1].depth_cm:
        print(" ".join(f"{depth:5.2f}" for depth in row))


if __name__ == "__main__":
    main()

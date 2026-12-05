"""Simulate rain and drainage across a small synthetic terrain grid."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from math import isfinite

from storm_network import DrainageNetwork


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
    inflows: Sequence[BoundaryInflow], rows: int, columns: int, steps: int, step_minutes: float,
) -> dict[int, tuple[float, ...]]:
    volumes_by_cell = {}
    litres_per_rate = step_minutes * 60 * 1000
    for entry in inflows:
        row, column = entry.row, entry.column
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
    outlets: Sequence[BoundaryOutlet], rows: int, columns: int, cell_area_m2: float, step_minutes: float,
) -> dict[int, tuple[float, float]]:
    limits = {}
    for outlet in outlets:
        row, column = outlet.row, outlet.column
        cell = _edge_index(row, column, rows, columns, "Downstream outlet")
        if cell in limits:
            raise ValueError(f"Downstream outlet cell ({row}, {column}) is listed more than once.")
        crest_volume_l = outlet.crest_depth_cm * cell_area_m2 * 10
        capacity_l = outlet.max_flow_m3s * step_minutes * 60 * 1000
        if any(not isfinite(volume) or volume < 0 for volume in (crest_volume_l, capacity_l)):
            raise ValueError("Downstream outlet depths, rates and volumes must be finite and nonnegative.")
        limits[cell] = (crest_volume_l, capacity_l)
    return limits


def _route_water(
    available_l: list[float],
    ground_m: list[float],
    neighbours: list[tuple[int, int]],
    cell_area_m2: float,
) -> list[float]:
    requested_out_l = [0.0] * len(available_l)
    transfers = []
    litres_per_metre = 1000 * cell_area_m2
    for first, second in neighbours:
        ground_gap_m = ground_m[first] - ground_m[second]
        water_gap_l = available_l[first] - available_l[second]
        # Equalizing a pair would move half its surface gap. Allow a
        # quarter of that per edge because a cell can have four neighbours.
        requested_l = (ground_gap_m * litres_per_metre + water_gap_l) / 8
        if requested_l > 0:
            source, target = first, second
        elif requested_l < 0:
            source, target = second, first
            requested_l = -requested_l
        else:
            continue
        if available_l[source] > 0:
            requested_out_l[source] += requested_l
            transfers.append((source, target, requested_l))

    # Plan all transfers from the same snapshot. Scale requests from a cell
    # together when the neighbours are asking for more water than it has.
    outgoing_l = [min(water, demand) for water, demand in zip(available_l, requested_out_l)]
    routed_l = [water - out for water, out in zip(available_l, outgoing_l)]
    for source, target, requested_l in transfers:
        share = requested_l / requested_out_l[source]
        routed_l[target] += share * outgoing_l[source]
    return routed_l


def simulate_grid(
    elevations_m: Sequence[Sequence[float]],
    rainfall_mm_per_step: Iterable[float],
    *,
    cell_area_m2: float,
    step_minutes: float,
    drain_capacity_lph: Sequence[Sequence[float]] | None = None,
    network: DrainageNetwork | None = None,
    boundary_inflows: Sequence[BoundaryInflow] = (),
    boundary_outlets: Sequence[BoundaryOutlet] = (),
) -> list[GridStep]:
    """Start dry, add rain and edge inflow, route once, then apply outlets and drains."""
    if not elevations_m or not elevations_m[0]:
        raise ValueError("elevations_m must be a nonempty rectangular grid")
    rows, columns = len(elevations_m), len(elevations_m[0])
    if any(len(row) != columns for row in elevations_m):
        raise ValueError("elevations_m must be a nonempty rectangular grid")
    ground_m = [height for row in elevations_m for height in row]
    if any(not isfinite(height) for height in ground_m):
        raise ValueError("elevations must be finite")
    if not isfinite(cell_area_m2) or cell_area_m2 <= 0:
        raise ValueError("cell_area_m2 must be finite and greater than zero")
    if not isfinite(step_minutes) or step_minutes <= 0:
        raise ValueError("step_minutes must be finite and greater than zero")

    if network is not None:
        if drain_capacity_lph is not None:
            raise ValueError("Choose either a drainage network or independent inlet sinks.")
        network.validate(rows, columns)
    if drain_capacity_lph is None:
        drain_limits_l = [0.0] * len(ground_m)
    else:
        if len(drain_capacity_lph) != rows or any(
            len(row) != columns for row in drain_capacity_lph
        ):
            raise ValueError("drain_capacity_lph must have the same shape as elevations_m")
        capacities_lph = [rate for row in drain_capacity_lph for rate in row]
        if any(not isfinite(rate) or rate < 0 for rate in capacities_lph):
            raise ValueError("drain capacities must be finite and nonnegative")
        drain_limits_l = [rate * (step_minutes / 60) for rate in capacities_lph]

    boundary_volumes = {}
    if boundary_inflows:
        rainfall_mm_per_step = tuple(rainfall_mm_per_step)
        boundary_volumes = _boundary_volumes(
            boundary_inflows, rows, columns, len(rainfall_mm_per_step), step_minutes,
        )

    outlet_limits = _outlet_limits(boundary_outlets, rows, columns, cell_area_m2, step_minutes)

    # Visit every shared edge once. Only configured outlets cross the outer boundary.
    neighbours = []
    for row in range(rows):
        for column in range(columns):
            cell = row * columns + column
            if column + 1 < columns:
                neighbours.append((cell, cell + 1))
            if row + 1 < rows:
                neighbours.append((cell, cell + columns))

    stored_l = [0.0] * len(ground_m)
    junctions_l = [0.0] * len(network.junctions) if network is not None else []
    steps = []
    for step, rain_mm in enumerate(rainfall_mm_per_step, start=1):
        if not isfinite(rain_mm) or rain_mm < 0:
            raise ValueError(f"rainfall at step {step} must be finite and nonnegative")
        rain_per_cell_l = rain_mm * cell_area_m2
        available_l = [water + rain_per_cell_l for water in stored_l]
        upstream_l = 0.0
        for cell, volumes in boundary_volumes.items():
            volume_l = volumes[step - 1]
            available_l[cell] += volume_l
            upstream_l += volume_l
        routed_l = _route_water(available_l, ground_m, neighbours, cell_area_m2)
        downstream_l = 0.0
        for cell, (crest_volume_l, capacity_l) in outlet_limits.items():
            released_l = min(max(0.0, routed_l[cell] - crest_volume_l), capacity_l)
            routed_l[cell] -= released_l
            downstream_l += released_l
        if network is not None:
            drainage = network.step(routed_l, junctions_l, columns=columns, step_minutes=step_minutes)
            stored_l = drainage.surface_l
            junctions_l = drainage.junctions_l
            outflow_l = drainage.outfall_l
            overflow_l = drainage.overflow_l
        else:
            drained_l = [min(water, limit) for water, limit in zip(routed_l, drain_limits_l)]
            stored_l = [water - drained for water, drained in zip(routed_l, drained_l)]
            outflow_l = sum(drained_l)
            overflow_l = 0.0
        depths_cm = tuple(
            tuple(water / cell_area_m2 / 10 for water in stored_l[start:start + columns])
            for start in range(0, len(stored_l), columns)
        )
        steps.append(GridStep(
            elapsed_minutes=step * step_minutes,
            rain_l=rain_per_cell_l * len(ground_m),
            drained_l=outflow_l,
            stored_l=sum(stored_l),
            depth_cm=depths_cm,
            network_stored_l=sum(junctions_l),
            overflow_l=overflow_l,
            upstream_l=upstream_l,
            downstream_l=downstream_l,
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

"""Track rainfall, water sharing, and drainage across two terrain cells."""

from collections.abc import Iterable
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class TerrainStep:
    elapsed_minutes: float
    rain_per_cell_l: float
    transferred_l: float
    drained_l: float
    left_stored_l: float
    right_stored_l: float
    left_depth_cm: float
    right_depth_cm: float


def _check_geometry(area_m2: float, left_elevation_m: float, right_elevation_m: float) -> None:
    if not isfinite(area_m2) or area_m2 <= 0:
        raise ValueError("cell_area_m2 must be finite and greater than zero")
    if not all(isfinite(z) for z in (left_elevation_m, right_elevation_m)):
        raise ValueError("cell elevations must be finite")


def transfer_between_cells(
    *,
    cell_area_m2: float,
    left_elevation_m: float,
    right_elevation_m: float,
    left_water_l: float,
    right_water_l: float,
) -> float:
    """Return litres transferred. Positive is toward the right cell."""
    _check_geometry(cell_area_m2, left_elevation_m, right_elevation_m)
    if not all(isfinite(v) and v >= 0 for v in (left_water_l, right_water_l)):
        raise ValueError("water volumes must be finite and nonnegative")

    litres_per_metre = cell_area_m2 * 1000
    ground_gap_m = left_elevation_m - right_elevation_m
    depth_gap_m = (left_water_l - right_water_l) / litres_per_metre
    surface_gap_m = ground_gap_m + depth_gap_m

    # With equal areas, one depth falls by the same amount the other rises.
    # Moving half the surface gap would bring the surfaces level.
    equalizing_transfer_l = surface_gap_m / 2 * litres_per_metre
    return max(-right_water_l, min(left_water_l, equalizing_transfer_l))


def simulate_terrain(
    rainfall_mm_per_step: Iterable[float],
    *,
    step_minutes: float,
    cell_area_m2: float,
    left_elevation_m: float,
    right_elevation_m: float,
    right_drain_capacity_lph: float,
) -> list[TerrainStep]:
    """Start dry. Add the same rain to both cells, share water, then drain the right cell."""
    _check_geometry(cell_area_m2, left_elevation_m, right_elevation_m)
    if not isfinite(step_minutes) or step_minutes <= 0:
        raise ValueError("step_minutes must be finite and greater than zero")
    if not isfinite(right_drain_capacity_lph) or right_drain_capacity_lph < 0:
        raise ValueError("right_drain_capacity_lph must be finite and nonnegative")

    drain_limit_l = right_drain_capacity_lph * (step_minutes / 60)
    left_stored_l = right_stored_l = 0.0
    steps = []
    for step, rain_mm in enumerate(rainfall_mm_per_step, start=1):
        if not isfinite(rain_mm) or rain_mm < 0:
            raise ValueError(f"rainfall at step {step} must be finite and nonnegative")

        rain_per_cell_l = rain_mm * cell_area_m2
        left_stored_l += rain_per_cell_l
        right_stored_l += rain_per_cell_l
        transferred_l = transfer_between_cells(
            cell_area_m2=cell_area_m2,
            left_elevation_m=left_elevation_m,
            right_elevation_m=right_elevation_m,
            left_water_l=left_stored_l,
            right_water_l=right_stored_l,
        )
        left_stored_l -= transferred_l
        right_stored_l += transferred_l
        drained_l = min(drain_limit_l, right_stored_l)
        right_stored_l -= drained_l

        steps.append(
            TerrainStep(
                elapsed_minutes=step * step_minutes,
                rain_per_cell_l=rain_per_cell_l,
                transferred_l=transferred_l,
                drained_l=drained_l,
                left_stored_l=left_stored_l,
                right_stored_l=right_stored_l,
                left_depth_cm=left_stored_l / cell_area_m2 / 10,
                right_depth_cm=right_stored_l / cell_area_m2 / 10,
            )
        )
    return steps


def main() -> None:
    cell_area_m2 = 25
    left_elevation_m = 0.02
    right_elevation_m = 0.0
    rainfall_mm = 20
    starting_water_l = rainfall_mm * cell_area_m2
    transferred_l = transfer_between_cells(
        cell_area_m2=cell_area_m2,
        left_elevation_m=left_elevation_m,
        right_elevation_m=right_elevation_m,
        left_water_l=starting_water_l,
        right_water_l=starting_water_l,
    )
    left_water_l = starting_water_l - transferred_l
    right_water_l = starting_water_l + transferred_l

    print("Synthetic example: 20 mm of rain on two 25 m² cells")
    print("The left cell's ground is 2 cm higher than the right cell's.")
    print(f"Moved {transferred_l:g} L from the left cell to the right cell.")
    print(f"Left:  {left_water_l:g} L, {left_water_l / cell_area_m2 / 10:g} cm deep")
    print(f"Right: {right_water_l:g} L, {right_water_l / cell_area_m2 / 10:g} cm deep")

    print("\nSame terrain with one 600 L/hour drain in the lower cell")
    print("Rain falls in the first 15 minutes. The remaining intervals are dry.")
    print("Time (min)   To drain cell (L)   Drained (L)   Left (cm)   Right (cm)")
    for step in simulate_terrain(
        (rainfall_mm, 0, 0, 0, 0, 0, 0),
        step_minutes=15,
        cell_area_m2=cell_area_m2,
        left_elevation_m=left_elevation_m,
        right_elevation_m=right_elevation_m,
        right_drain_capacity_lph=600,
    ):
        print(
            f"{step.elapsed_minutes:10g} {step.transferred_l:19g}"
            f" {step.drained_l:13g} {step.left_depth_cm:11g} {step.right_depth_cm:12g}"
        )


if __name__ == "__main__":
    main()

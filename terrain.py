"""Demonstrate water sharing between two equal-area terrain cells."""

from math import isfinite


def transfer_between_cells(
    *,
    cell_area_m2: float,
    left_elevation_m: float,
    right_elevation_m: float,
    left_water_l: float,
    right_water_l: float,
) -> float:
    """Return litres transferred. Positive is toward the right cell."""
    if not isfinite(cell_area_m2) or cell_area_m2 <= 0:
        raise ValueError("cell_area_m2 must be finite and greater than zero")
    if not all(isfinite(z) for z in (left_elevation_m, right_elevation_m)):
        raise ValueError("cell elevations must be finite")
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


def main() -> None:
    cell_area_m2 = 25
    rainfall_mm = 20
    starting_water_l = rainfall_mm * cell_area_m2
    transferred_l = transfer_between_cells(
        cell_area_m2=cell_area_m2,
        left_elevation_m=0.02,
        right_elevation_m=0.0,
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


if __name__ == "__main__":
    main()

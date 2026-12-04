"""Place capacity-limited inlet sinks onto a georeferenced terrain grid."""

import csv
from dataclasses import dataclass
from math import isfinite
from typing import TextIO

from rasterio.transform import rowcol
from rasterio.warp import transform


@dataclass(frozen=True)
class Inlet:
    name: str
    row: int
    column: int
    capacity_lps: float


def read_inlets(source: TextIO, *, crs, grid_transform, shape) -> list[Inlet]:
    reader = csv.DictReader(source)
    if reader.fieldnames != ["name", "latitude", "longitude", "capacity_lps"]:
        raise ValueError("Expected inlet columns: name, latitude, longitude, capacity_lps.")

    inlets = []
    names = set()
    height, width = shape
    for line, record in enumerate(reader, start=2):
        name = (record["name"] or "").strip()
        if not name or name in names:
            raise ValueError(f"Inlet row {line} must have a unique name.")
        try:
            latitude, longitude, capacity = (
                float(record[key]) for key in ("latitude", "longitude", "capacity_lps")
            )
        except (TypeError, ValueError) as error:
            raise ValueError(f"Invalid coordinates or capacity on inlet row {line}.") from error
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise ValueError(f"Invalid latitude or longitude on inlet row {line}.")
        if not isfinite(capacity) or capacity < 0:
            raise ValueError(f"Inlet capacity on row {line} must be finite and nonnegative.")

        xs, ys = transform("EPSG:4326", crs, [longitude], [latitude])
        row, column = rowcol(grid_transform, xs[0], ys[0])
        if not (0 <= row < height and 0 <= column < width):
            raise ValueError(f"Inlet {name} is outside the study area.")
        inlets.append(Inlet(name, int(row), int(column), capacity))
        names.add(name)

    if not inlets:
        raise ValueError("The inlet file contains no inlets.")
    return inlets


def capacity_grid_lph(inlets: list[Inlet], shape: tuple[int, int]) -> list[list[float]]:
    """Sum inlets sharing a cell and convert litres per second to litres per hour."""
    height, width = shape
    capacities = [[0.0] * width for _ in range(height)]
    for inlet in inlets:
        capacities[inlet.row][inlet.column] += inlet.capacity_lps * 3600
    return capacities

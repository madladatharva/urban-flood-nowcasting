"""Read georeferenced inlets and drainage networks into the terrain grid."""

import csv
from dataclasses import dataclass
import json
from math import isfinite
from typing import TextIO

from rasterio.transform import rowcol
from rasterio.warp import transform

from pravah.model.storm_network import DrainageNetwork, Junction, Pipe


@dataclass(frozen=True)
class Inlet:
    name: str
    row: int
    column: int
    capacity_lps: float


def grid_cell(name, latitude, longitude, *, crs, grid_transform, shape):
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise ValueError(f"Invalid latitude or longitude for {name}.")
    xs, ys = transform("EPSG:4326", crs, [longitude], [latitude])
    row, column = rowcol(grid_transform, xs[0], ys[0])
    if not (0 <= row < shape[0] and 0 <= column < shape[1]):
        raise ValueError(f"{name} is outside the study area.")
    return int(row), int(column)


def read_inlets(source: TextIO, *, crs, grid_transform, shape) -> list[Inlet]:
    reader = csv.DictReader(source)
    if reader.fieldnames != ["name", "latitude", "longitude", "capacity_lps"]:
        raise ValueError("Expected inlet columns: name, latitude, longitude, capacity_lps.")

    inlets = []
    names = set()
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
        if not isfinite(capacity) or capacity < 0:
            raise ValueError(f"Inlet capacity on row {line} must be finite and nonnegative.")

        row, column = grid_cell(
            f"Inlet {name}", latitude, longitude, crs=crs, grid_transform=grid_transform, shape=shape
        )
        inlets.append(Inlet(name, row, column, capacity))
        names.add(name)

    if not inlets:
        raise ValueError("The inlet file contains no inlets.")
    return inlets


def read_network(source: TextIO, *, crs, grid_transform, shape) -> DrainageNetwork:
    try:
        config = json.load(source)
        nodes, links = config["junctions"], config["pipes"]
    except (KeyError, TypeError) as error:
        raise ValueError("Expected a network JSON file with junctions and pipes.") from error
    if not isinstance(nodes, list) or not isinstance(links, list):
        raise ValueError("Network junctions and pipes must be lists.")

    junctions = []
    for record in nodes:
        try:
            name = record["name"]
            latitude, longitude, inlet_lps, storage_l = (
                float(record[key]) for key in ("latitude", "longitude", "inlet_lps", "storage_l")
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("Each junction needs a name, coordinates, inlet capacity and storage.") from error
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Each junction needs a nonempty name.")
        row, column = grid_cell(
            f"Junction {name}", latitude, longitude, crs=crs, grid_transform=grid_transform, shape=shape
        )
        junctions.append(Junction(name, row, column, inlet_lps, storage_l))

    indexes = {junction.name: index for index, junction in enumerate(junctions)}
    pipes = []
    for link in links:
        try:
            upstream = indexes[link["from"]]
            downstream = None if link["to"] is None else indexes[link["to"]]
            capacity_lps = float(link["capacity_lps"])
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("A pipe needs a known start, an end (or null for outfall), and a capacity.") from error
        pipes.append(Pipe(upstream, downstream, capacity_lps))

    network = DrainageNetwork(tuple(junctions), tuple(pipes))
    network.validate(*shape)
    return network


def capacity_grid_lph(inlets: list[Inlet], shape: tuple[int, int]) -> list[list[float]]:
    """Sum inlets sharing a cell and convert litres per second to litres per hour."""
    height, width = shape
    capacities = [[0.0] * width for _ in range(height)]
    for inlet in inlets:
        capacities[inlet.row][inlet.column] += inlet.capacity_lps * 3600
    return capacities

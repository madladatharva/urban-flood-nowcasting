"""Parameterized Maharashtra boundary scenarios for planning experiments.

Dam releases are shared uniformly among receiving cells as a constant rate per
interval. One percent of flow above the assumed channel threshold enters the
city floodplain. One tenth of that share enters the smaller fixed pilot.
These sensitivity assumptions have no travel-time model or observed
stage/discharge rating.
Tidal lock closes model outlets without introducing seawater. Its city sea-face
test uses the DEM values as a planning proxy for a common vertical reference.
"""

from dataclasses import dataclass, replace
from math import isfinite

import numpy as np
from rasterio.warp import transform

from pravah.model.grid import BoundaryInflow

FIELDS = {"tide_level_m", "dam_discharge_cusecs"}
CUSEC_M3S = 0.0283168
CITY_SPILL_FRACTION = 0.01
PILOT_SPILL_FRACTION = 0.001
DAM = {"pune": ("Khadakwasla Dam", 15000, 60000),
       "pcmc": ("Pavana / Mula Dam", 10000, 50000)}
# Schematic reaches, west to east, in WGS84 (longitude, latitude).
# Low land within 450 m of these lines represents the receiving corridor.
CORRIDORS = {
    "pune": ((73.772, 18.442), (73.811, 18.479), (73.819, 18.500),
             (73.842, 18.516), (73.859, 18.532), (73.878, 18.541)),
    "pcmc": ((73.763, 18.604), (73.788, 18.627), (73.822, 18.614),
             (73.831, 18.590), (73.819, 18.571), (73.840, 18.580)),
}
# Existing illustrative pilot inflow locations.
PILOT_INLETS = {"pune": (73.817865, 18.481779), "pcmc": (73.820704, 18.578910)}


def number_in_range(value, label, lower, upper):
    if type(value) not in (int, float) or not lower <= value <= upper or not isfinite(value):
        raise ValueError(f"{label} must be a finite number from {lower:g} to {upper:g}.")
    return float(value)


@dataclass(frozen=True)
class BoundaryForcing:
    area: str
    tide_level_m: float | None = None
    dam_discharge_cusecs: float = 0.0
    spill_fraction: float = PILOT_SPILL_FRACTION

    @property
    def outfall_efficiency(self):
        tide = self.tide_level_m
        if tide is None or tide <= 3.8:
            return 1.0
        if tide >= 4.5:
            return 0.0
        return 1 - 0.8 * (tide - 3.8) / 0.7

    @property
    def overbank_spill_m3s(self):
        if self.area not in DAM:
            return 0.0
        return max(0, self.dam_discharge_cusecs - DAM[self.area][1]) * CUSEC_M3S * self.spill_fraction

    def metadata(self, *, inlets=(), locked_cells=0):
        if self.tide_level_m is None and self.dam_discharge_cusecs == 0:
            return None
        output = {"model": "parameterized_planning",
                  "tide_level_m": self.tide_level_m,
                  "dam_discharge_cusecs": self.dam_discharge_cusecs}
        if self.tide_level_m is not None:
            locked = self.outfall_efficiency == 0
            label = "High-Tide Outfall Lock active" if locked else "Arabian Sea tide scenario"
            return {**output, "label": f"{label}: {self.tide_level_m:g} m",
                    "outfall_efficiency": self.outfall_efficiency, "tidal_lock": locked,
                    "locked_sea_sink_cells": locked_cells}
        name, threshold, _ = DAM[self.area]
        return {**output, "label": f"{name} Release: {self.dam_discharge_cusecs:,.0f} cusecs",
                "channel_threshold_cusecs": threshold, "spill_fraction": self.spill_fraction,
                "overbank_spill_m3s": self.overbank_spill_m3s,
                "inflow_cells": [{"row": row, "col": col} for row, col in inlets]}

    def throttle(self, network):
        factor = self.outfall_efficiency
        if network is None or factor == 1:
            return network
        return replace(network, pipes=tuple(replace(pipe, capacity_lps=pipe.capacity_lps * factor)
                                            if pipe.target is None else pipe for pipe in network.pipes))

    def locked_coast(self, elevation, land, sea):
        locked = np.zeros_like(land)
        if self.outfall_efficiency != 0:
            return locked
        locked[1:] |= sea[:-1]
        locked[:-1] |= sea[1:]
        locked[:, 1:] |= sea[:, :-1]
        locked[:, :-1] |= sea[:, 1:]
        return locked & land & (elevation <= self.tide_level_m)

    def inflows(self, cells, steps):
        if not self.overbank_spill_m3s or not cells:
            return ()
        rate = self.overbank_spill_m3s / len(cells)
        return tuple(BoundaryInflow(int(row), int(col), (rate,) * steps) for row, col in cells)


def parse_forcing(area, body, *, city=False):
    area = area.removesuffix("_city")
    tide, discharge = body.get("tide_level_m"), body.get("dam_discharge_cusecs", 0)
    if tide is not None:
        if area not in ("kurla", "mumbai"):
            raise ValueError("Tide scenarios are available for Mumbai and Kurla.")
        tide = number_in_range(tide, "Tide level in metres", 1, 5.5)
    if "dam_discharge_cusecs" in body:
        maximum = DAM[area][2] if area in DAM else 0
        if maximum == 0 and discharge != 0:
            raise ValueError("Dam release scenarios are available for Pune and PCMC.")
        discharge = number_in_range(discharge, "Dam discharge in cusecs", 0, maximum)
    return BoundaryForcing(area, tide, discharge, CITY_SPILL_FRACTION if city else PILOT_SPILL_FRACTION)


def pilot_inflow_cells(area, shape, crs, affine, archived):
    if archived:
        return tuple((entry.row, entry.column) for entry in archived)
    lon, lat = PILOT_INLETS[area]
    [x], [y] = transform("EPSG:4326", crs, [lon], [lat])
    rows, cols = shape
    def distance(cell):
        r, c = cell
        px, py = affine @ (c + 0.5, r + 0.5)
        return (px - x) ** 2 + (py - y) ** 2, r, c
    edge = [(r, c) for r in range(rows) for c in range(cols)
            if r in (0, rows - 1) or c in (0, cols - 1)]
    return (min(edge, key=distance),)


def merge_inflows(archived, added):
    schedule = {(item.row, item.column): item.flow_m3s for item in archived}
    for item in added:
        key = item.row, item.column
        previous = schedule.get(key, (0,) * len(item.flow_m3s))
        schedule[key] = tuple(a + b for a, b in zip(previous, item.flow_m3s, strict=True))
    return tuple(BoundaryInflow(*key, rates) for key, rates in schedule.items())


def city_inflow_cells(area, elevation, land, affine, crs):
    """Pick up to three low valid land cells per 900 m reach of the sketch."""
    xs, ys = transform("EPSG:4326", crs, *zip(*CORRIDORS[area]))
    rows, cols = np.nonzero(land)
    x, y = affine @ (cols + 0.5, rows + 0.5)
    closest = np.full(rows.size, np.inf)
    chainage = np.zeros_like(closest)
    offset = 0.0
    for ax, ay, bx, by in zip(xs, ys, xs[1:], ys[1:]):
        dx, dy = bx - ax, by - ay
        length = np.hypot(dx, dy)
        part = np.clip(((x - ax) * dx + (y - ay) * dy) / length**2, 0, 1)
        distance = np.hypot(x - ax - part * dx, y - ay - part * dy)
        closer = distance < closest
        closest[closer] = distance[closer]
        chainage[closer] = offset + part[closer] * length
        offset += length
    near = np.flatnonzero(closest <= 450)
    reaches = (chainage[near] // 900).astype(int)
    picked = []
    for reach in np.unique(reaches):
        cells = near[reaches == reach]
        order = np.lexsort((cols[cells], rows[cells], closest[cells], elevation[rows[cells], cols[cells]]))
        picked.extend((int(rows[i]), int(cols[i])) for i in cells[order[:3]])
    return tuple(picked)

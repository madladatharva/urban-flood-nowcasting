"""Vectorized Manning surface-only solver for rectangular projected grids."""

from dataclasses import dataclass
from itertools import chain
from math import ceil, fsum, isfinite

import numpy as np

from pravah.model.grid import DEFAULT_SUBSTEP_SECONDS, _boundary_volumes, _cell_parameters, _outlet_limits, _route_water


@dataclass(frozen=True)
class SurfaceBalance:
    rain_litres: float
    inflow_litres: float
    surface_storage_litres: float
    infiltrated_litres: float
    surface_discharge_litres: float
    pump_discharge_litres: float
    balance_error_litres: float
    roundoff_correction_litres: float = 0.0


@dataclass(frozen=True)
class SurfaceRun:
    depth_cm: np.ndarray
    balances: tuple[SurfaceBalance, ...]
    upstream_cell_litres: tuple[tuple[tuple[int, float], ...], ...] = ()


def _mask(values, shape, default, name):
    mask = np.full(shape, default, dtype=bool) if values is None else np.asarray(values)
    if mask.shape != shape or mask.dtype != np.bool_:
        raise ValueError(f"{name} must be a boolean array matching the grid.")
    return mask


def simulate_surface(elevation_m, rainfall_mm, *, cell_size_m, step_minutes=30,
                     substep_seconds=DEFAULT_SUBSTEP_SECONDS, sea_mask=None, active_mask=None,
                     impervious_fraction=None, infiltration_rate_mm_per_hr=None, manning_n=None,
                     boundary_inflows=(), boundary_outlets=(), pumps=(), floodplain_inflows=(),
                     locked_coast=None):
    """Start dry. Forcing is one uniform value or one spatial grid per interval."""
    terrain = np.asarray(elevation_m, dtype=float)
    if terrain.ndim != 2 or not terrain.size:
        raise ValueError("Elevation must be a nonempty two-dimensional grid.")
    shape = terrain.shape
    valid = _mask(active_mask, shape, True, "active_mask")
    sea = _mask(sea_mask, shape, False, "sea_mask")
    land = (valid & ~sea).ravel()
    if (sea & ~valid).any() or not land.any() or not np.isfinite(terrain[valid & ~sea]).all():
        raise ValueError("The valid domain must contain finite land and cover every sea cell.")
    if any(not isfinite(value) or value <= 0 for value in (cell_size_m, step_minutes, substep_seconds)):
        raise ValueError("Cell size, frame duration and substep must be positive and finite.")
    sea = sea.ravel()
    ground = np.where(land.reshape(shape), terrain, 0).ravel()
    rain = np.asarray(rainfall_mm, dtype=float)
    if rain.ndim == 1:
        rain = np.broadcast_to(rain[:, None, None], (len(rain), *shape))
    if rain.ndim != 3 or not len(rain) or rain.shape[1:] != shape or not np.isfinite(rain).all() or (rain < 0).any():
        raise ValueError("Rainfall must have a finite, nonnegative amount for every interval and cell.")
    impervious = _cell_parameters(impervious_fraction, shape, 1, "impervious_fraction", maximum=1)
    infiltration = _cell_parameters(infiltration_rate_mm_per_hr, shape, 0, "infiltration_rate_mm_per_hr")
    roughness = _cell_parameters(manning_n, shape, 0.025, "manning_n", positive=True)
    cell_area = cell_size_m ** 2
    infiltration_lps = (1 - impervious) * infiltration * cell_area / 3600
    indexes = np.arange(terrain.size).reshape(shape)
    first = np.concatenate((indexes[:, :-1].ravel(), indexes[:-1].ravel()))
    second = np.concatenate((indexes[:, 1:].ravel(), indexes[1:].ravel()))
    faces = valid.ravel()[first] & valid.ravel()[second] & (land[first] | land[second])
    if locked_coast is not None:
        closed = _mask(locked_coast, shape, False, "locked_coast").ravel()
        faces &= ~((closed[first] & sea[second]) | (closed[second] & sea[first]))
    first, second = first[faces], second[faces]
    face_width_n = cell_size_m / ((roughness[first] + roughness[second]) / 2)
    steps = ceil(step_minutes * 60 / substep_seconds)
    durations = [min(substep_seconds, step_minutes * 60 - i * substep_seconds) for i in range(steps)]
    inflows = _boundary_volumes(boundary_inflows, *shape, len(rain), step_minutes)
    interior = _boundary_volumes(floodplain_inflows, *shape, len(rain), step_minutes, interior=True)
    if inflows.keys() & interior.keys():
        raise ValueError("List a receiving cell only once across boundary and floodplain inflows.")
    inflows.update(interior)
    outlets = _outlet_limits(boundary_outlets, *shape, cell_area)
    if any(not land[cell] for cell in (*inflows, *outlets)):
        raise ValueError("Land boundary inflows and outlets must be on valid land.")
    inflow_cells = np.fromiter(inflows, dtype=int)
    outlet_cells = np.fromiter(outlets, dtype=int)
    crest, outlet_rates = np.asarray(list(outlets.values()), dtype=float).reshape(-1, 2).T
    pump_rates = {}
    for row, col, rate in pumps:
        if (type(row) is not int or type(col) is not int or not 0 <= row < shape[0] or not 0 <= col < shape[1]
                or isinstance(rate, bool) or not isfinite(rate) or rate <= 0):
            raise ValueError("Pump needs valid grid coordinates and a positive capacity.")
        cell = row * shape[1] + col
        if not land[cell]:
            raise ValueError("Place the pump on valid land.")
        pump_rates[cell] = pump_rates.get(cell, 0) + rate
    pump_cells = np.fromiter(pump_rates, dtype=int)
    pump_capacity = np.fromiter(pump_rates.values(), dtype=float)
    sea_cells = np.flatnonzero(sea)
    stored = np.zeros(terrain.size)
    depths = np.empty((len(rain), *shape))
    balances = []
    cell_inflows = []
    for index, frame in enumerate(rain):
        previous = stored
        rainfall = np.where(land, frame.ravel() * cell_area, 0)
        upstream = np.fromiter((amounts[index] for amounts in inflows.values()), dtype=float)
        incoming = rainfall.copy()
        incoming[inflow_cells] += upstream
        absorbed = np.zeros_like(stored)
        discharge = []
        pumped = []
        for seconds in durations:
            available = stored + incoming * (seconds / (step_minutes * 60))
            infiltration = np.minimum(available, infiltration_lps * seconds)
            absorbed += infiltration
            stored = _route_water(available - infiltration, ground, first, second, face_width_n, cell_area, seconds)
            if sea_cells.size:
                discharge.append(float(stored[sea_cells].sum()))
                stored[sea_cells] = 0
            if outlet_cells.size:
                released = np.minimum(np.maximum(0, stored[outlet_cells] - crest), outlet_rates * seconds)
                stored[outlet_cells] -= released
                discharge.append(float(released.sum()))
            if pump_cells.size:
                removed = np.minimum(stored[pump_cells], pump_capacity * seconds)
                stored[pump_cells] -= removed
                pumped.append(float(removed.sum()))
        rain_l = float(rainfall.sum())
        upstream_l = fsum(upstream)
        if inflows:
            cell_inflows.append(tuple((int(cell), float(litres)) for cell, litres in zip(inflow_cells, upstream)))
        soil_l = float(absorbed.sum())
        discharge_l = fsum(discharge)
        pump_l = fsum(pumped)
        # Sum signed cell terms together to avoid cancelling separately rounded
        # billion-litre totals on a full city domain.
        error = fsum(chain(previous, rainfall, upstream, -stored, -absorbed, (-discharge_l, -pump_l)))
        correction = 0.0
        # A few micro-litres can accumulate from repeated binary64 additions.
        # Return that roundoff to the wettest cell and record the actual adjustment.
        budget_scale = max(rain_l + upstream_l, float(previous.sum()), 1)
        if 2.5e-7 < abs(error) <= budget_scale * 1e-13:
            wettest = int(stored.argmax())
            before = stored[wettest]
            if before > abs(error):
                stored[wettest] += error
                correction = float(stored[wettest] - before)
                error = fsum((error, -correction))
        storage_l = float(stored.sum())
        balances.append(SurfaceBalance(rain_l, upstream_l, storage_l, soil_l, discharge_l, pump_l, error, correction))
        depths[index] = stored.reshape(shape) / (10 * cell_area)
    return SurfaceRun(depths, tuple(balances), tuple(cell_inflows))

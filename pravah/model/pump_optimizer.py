"""Deterministic greedy pump search. Each trial uses the same hydraulic solver."""

from dataclasses import dataclass, replace
from math import fsum
from time import perf_counter

import numpy as np
from rasterio.warp import transform

from pravah.model.forcing import number_in_range
from pravah.model.whatif import prepare_experiment, simulation_record, validate_experiment

THRESHOLD_CM = 15
CANDIDATE_DEPTH_CM = 10
CANDIDATE_LIMIT = 10
ALGORITHM = "greedy_marginal_gain_spatial_nms"
OBJECTIVES = ("roads", "peak_depth", "balanced")


def optimizer_options(count, capacity, objective):
    if type(count) is not int or not 1 <= count <= 4:
        raise ValueError("pump_count must be an integer from 1 to 4.")
    rate = number_in_range(capacity, "Pump capacity in L/s", 50, 1000)
    if objective not in OBJECTIVES:
        raise ValueError("Choose roads, peak_depth or balanced.")
    return count, rate, objective


@dataclass
class PumpSearch:
    baseline_depths: np.ndarray
    before: np.ndarray
    after: np.ndarray
    chosen: list[tuple]
    selections: list[dict]
    result: object
    evaluations: int


def _candidates(peak, lengths, cols, objective):
    peak = peak.ravel()
    lengths = lengths.ravel()
    ordered = sorted(np.flatnonzero(peak >= CANDIDATE_DEPTH_CM),
                     key=lambda cell: (lengths[cell] == 0 if objective != "peak_depth" else False,
                                       -peak[cell], int(cell)))
    accepted = []
    for cell in ordered:
        row, col = divmod(int(cell), cols)
        if all((r - row)**2 + (c - col)**2 >= 4 for r, c in accepted):
            accepted.append((row, col))
            if len(accepted) == CANDIDATE_LIMIT:
                break
    return accepted


def greedy_pumps(solve, depths, lengths, facilities, count, capacity, objective):
    """Minimize horizon-peak metrics, with at least two cells between placements."""
    result = solve(())
    evaluations = 1
    base_depths = depths(result)
    before = current = np.max(base_depths, axis=0)
    rows, cols = before.shape
    nearby = np.zeros_like(before)
    yy, xx = np.ogrid[:rows, :cols]
    for row, col in facilities:
        distance = np.hypot(yy - row, xx - col)
        nearby = np.maximum(nearby, np.maximum(0, 1 - distance / 5))

    def metrics(peak):
        excess = np.maximum(0, peak - THRESHOLD_CM)
        return (float(lengths[peak >= THRESHOLD_CM].sum()), float(peak.max()),
                float(excess.sum()), float((excess * nearby).sum()))

    base = metrics(before)

    def score(peak):
        roads, max_depth, excess, nearby_excess = metrics(peak)
        if objective == "roads":
            return roads, max_depth, excess
        if objective == "peak_depth":
            return max_depth, roads, excess
        # Same-sized cells make volume proportional to depth summed across them.
        weighted = (0.5 * roads / max(base[0], 1)
                    + 0.35 * excess / max(base[2], 1)
                    + 0.15 * nearby_excess / max(base[3], 1))
        return weighted, max_depth, roads

    remaining = _candidates(before, lengths, cols, objective)
    chosen, selected = [], []
    for _ in range(count):
        winner = None
        best_score = score(current)
        for row, col in remaining:
            trial = solve((*chosen, (row, col, capacity)))
            evaluations += 1
            peak = np.max(depths(trial), axis=0)
            trial_score = score(peak)
            if trial_score < best_score:
                best_score = trial_score
                winner = row, col, trial, peak
        if winner is None:
            break
        row, col, result, peak = winner
        reopened = lengths[(current >= THRESHOLD_CM) & (peak < THRESHOLD_CM)].sum()
        selected.append({"rank": len(chosen) + 1, "row": row, "col": col, "capacity_l_per_s": capacity,
                         "cell_depth_before_cm": round(float(current[row, col]), 3),
                         "cell_depth_after_cm": round(float(peak[row, col]), 3),
                         "marginal_roads_reopened_m": round(float(reopened), 3),
                         "rationale": f"Best marginal gain for {objective.replace('_', ' ')} among the remaining spaced candidates."})
        current = peak
        chosen.append((row, col, capacity))
        remaining.remove((row, col))
    return PumpSearch(base_depths, before, current, chosen, selected, result, evaluations)


def search_impact(search, lengths, *, pumped, error):
    return {
        "peak_depth_before_cm": round(float(search.before.max()), 3),
        "peak_depth_after_cm": round(float(search.after.max()), 3),
        "flagged_road_metres_before": round(float(lengths[search.before >= THRESHOLD_CM].sum()), 3),
        "flagged_road_metres_after": round(float(lengths[search.after >= THRESHOLD_CM].sum()), 3),
        "flagged_road_threshold_cm": THRESHOLD_CM, "flagged_road_frame": "peak across all intervals",
        "total_pumped_litres": round(pumped, 3), "water_balance_error_litres": error,
    }


def located_pumps(search, crs, affine, street):
    selected = search.selections
    if not selected:
        return []
    x, y = zip(*(affine @ (item["col"] + 0.5, item["row"] + 0.5) for item in selected))
    longitudes, latitudes = transform(crs, "EPSG:4326", x, y)
    return [{**item, "lat": round(lat, 7), "lon": round(lon, 7),
             "street_name": street(item["row"], item["col"])}
            for item, lat, lon in zip(selected, latitudes, longitudes, strict=True)]


def optimize_pumps(inputs, body, *, facilities=()):
    begin = perf_counter()
    if not isinstance(body, dict) or "pumps" in body:
        raise ValueError("Supply optimizer settings without manually placed pumps.")
    fields = {"pump_count", "capacity_l_per_s", "objective"}
    count, capacity, objective = optimizer_options(
        body.get("pump_count", 2), body.get("capacity_l_per_s", 300), body.get("objective", "balanced"),
    )
    options = validate_experiment(inputs, {key: value for key, value in body.items() if key not in fields})
    network, inflows, boundary = prepare_experiment(inputs, options)
    lengths = np.zeros(inputs.elevations.shape)
    for cell, names in inputs.roads.by_cell.items():
        lengths.flat[cell] = fsum(names.values())
    targets = [(site.row, site.col) for site in facilities if site.category in {"medical", "shelter"}]
    search = greedy_pumps(
        lambda pumps: inputs.solve(options.rainfall_mm, network, pumps, inflows=inflows),
        lambda steps: np.array([step.depth_cm for step in steps]), lengths, targets, count, capacity, objective,
    )
    pumps = tuple({"row": r, "col": c, "capacity_l_per_s": rate} for r, c, rate in search.chosen)
    reference = search.baseline_depths.reshape(len(search.baseline_depths), -1)
    record = simulation_record(inputs, replace(options, pumps=pumps), network, search.result, boundary, begin,
                               reference_depths=reference)
    record.response["impact"].update(search_impact(
        search, lengths, pumped=fsum(step.pump_discharge_litres for step in search.result),
        error=max(abs(step.balance_error_l) for step in search.result),
    ))
    record.response.update({
        "algorithm": ALGORITHM, "objective": objective, "evaluations_run": search.evaluations,
        "requested_pump_count": count,
        "recommended_pumps": located_pumps(
            search, inputs.crs, inputs.grid_transform,
            lambda row, col: inputs.roads.street(row * lengths.shape[1] + col),
        ),
    })
    record.response["compute_ms"] = round((perf_counter() - begin) * 1000, 2)
    return record

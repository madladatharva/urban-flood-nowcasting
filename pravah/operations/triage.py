"""Score distinct flood pockets and summarize modelled operational priorities."""

from dataclasses import dataclass, field
from datetime import datetime
from math import ceil, floor, fsum, hypot

from pravah.operations.advisories import depth_level
from pravah.mobility.routing import IST, TRAVEL_PROFILES, RoutingOverlays, effective_depth, utc_stamp

HOTSPOT_CM = 10.0
HOTSPOT_RADIUS_CELLS = 3
FACILITY_RADIUS_M = 250
CLOSURE_CORRIDOR_M = 100
TRAVEL_MODES = (
    ("pedestrian", "Walking"), ("two_wheeler", "Two-wheelers"), ("car", "Cars"), ("emergency", "Emergency vehicles"),
)


@dataclass
class TriageInputs:
    pilot_id: str
    study_area: str
    scenario: str
    time: datetime
    frames: dict
    roads: object
    facilities: list = field(default_factory=list)
    drivers: dict = field(default_factory=dict)
    verified_overlays: dict[datetime, RoutingOverlays] = field(default_factory=dict)
    reports: list[dict] = field(default_factory=list)
    junctions: list[dict] = field(default_factory=list)
    sim_id: str | None = None
    rainfall_source: str | None = None
    boundary_forcing: dict | None = None


def nearby_cells(cell, shape, distance_cells):
    rows, columns = shape
    row, col = divmod(cell, columns)
    extent = ceil(distance_cells)
    return [
        r * columns + c
        for r in range(max(0, row - extent), min(rows, row + extent + 1))
        for c in range(max(0, col - extent), min(columns, col + extent + 1))
        if hypot(row - r, col - c) <= distance_cells
    ]


def dominant_driver(drivers, cell):
    if not drivers:
        return "Cell drivers unavailable"
    additions = {
        "Drain surcharge overflow": drivers["drain_overflow_mm"][cell],
        "Surface runoff convergence": drivers["net_runoff_mm"][cell],
        "Direct rainfall": drivers["rain_mm"],
    }
    label = max(additions, key=additions.get)
    return label if additions[label] > 0 else "Stored water from earlier intervals"


def _facility_context(site):
    return {"id": site.id, "name": site.name, "category": site.category, "row": site.row, "col": site.col,
            "road_node_id": site.node_id}


def medical_road_is_closed(site, roads, closure_cells):
    if site.category != "medical" or not closure_cells:
        return False
    _, columns = roads.shape
    x, y = roads.graph.positions.get(site.node_id, (site.col + 0.5, site.row + 0.5))
    return any(
        cell in roads.by_cell and hypot(cell % columns + 0.5 - x, cell // columns + 0.5 - y)
        * roads.cell_size <= CLOSURE_CORRIDOR_M
        for cell in closure_cells
    )


def _windows(times, flags):
    spans = []
    first = last = None
    for time, flag in zip(times, flags):
        if flag:
            if first is None:
                first = time
            last = time
        elif first is not None:
            spans.append({"start_utc": utc_stamp(first), "last_flagged_frame_utc": utc_stamp(last)})
            first = last = None
    if first is not None:
        spans.append({"start_utc": utc_stamp(first), "last_flagged_frame_utc": utc_stamp(last)})
    return spans


def _rank_roads(roads, times, depths, closures):
    by_name = {}
    for cell, lengths in roads.by_cell.items():
        for name, metres in lengths.items():
            by_name.setdefault(name, []).append((cell, metres))
    candidates = []
    for name, pieces in by_name.items():
        peaks = [max(frame[cell] for cell, _ in pieces) for frame in depths]
        blocked = [any(cell in closed for cell, _ in pieces) for closed in closures]
        if max(peaks) < HOTSPOT_CM and not any(blocked):
            continue
        windows = []
        for mode, label in TRAVEL_MODES:
            threshold = TRAVEL_PROFILES[mode].threshold_cm
            spans = _windows(times, (closed or depth >= threshold for closed, depth in zip(blocked, peaks)))
            if spans:
                windows.append({"vehicle": mode, "label": label, "cutoff_cm": threshold, "windows": spans})
        candidates.append({
            "street_name": name, "peak_effective_depth_cm": round(max(peaks), 2),
            "flagged_metres_at_selected_frame": round(fsum(
                value for cell, value in pieces if depths[0][cell] >= HOTSPOT_CM or cell in closures[0]
            ), 2),
            "verified_closure": any(blocked), "vehicle_windows": windows,
        })
    return sorted(candidates, key=lambda item: (
        not item["verified_closure"], -item["peak_effective_depth_cm"], item["street_name"],
    ))


def build_triage(context: TriageInputs) -> dict:
    roads = context.roads
    rows, columns = roads.shape
    size = roads.cell_size
    times = sorted(time for time in context.frames if time >= context.time)
    current = context.frames[context.time]
    effective = [
        [effective_depth(cell, context.frames[time], context.verified_overlays.get(time))
         for cell in range(rows * columns)]
        for time in times
    ]
    blocked = [(context.verified_overlays[time].blocked_cells if time in context.verified_overlays else set())
               for time in times]
    closure_cells = set().union(*blocked)
    current_reports = [report for report in context.reports if report["status"] == "verified"
                       and report["frame_time_utc"] in (None, utc_stamp(context.time))]
    window_times = {utc_stamp(time) for time in times}
    reports = [report for report in context.reports if report["status"] == "verified"
               and (report["frame_time_utc"] is None or report["frame_time_utc"] in window_times)]
    active_facilities = [site for site in context.facilities if site.category in ("medical", "shelter", "transit")]
    facility_risks = []
    for site in active_facilities:
        cell = site.row * columns + site.col
        future = [frame[cell] for frame in effective]
        close_road = medical_road_is_closed(site, roads, closure_cells)
        if max(future) >= HOTSPOT_CM or cell in closure_cells or close_road:
            facility_risks.append({
                **_facility_context(site), "effective_depth_cm": round(future[0], 2),
                "peak_remaining_depth_cm": round(max(future), 2),
                "verified_closure_near_medical_road_access": close_road,
                "site_cell_closed": cell in closure_cells,
            })
    facility_risks.sort(key=lambda item: (
        not item["verified_closure_near_medical_road_access"], not item["site_cell_closed"],
        -item["peak_remaining_depth_cm"], item["name"], item["id"],
    ))

    remaining_peak = max(map(max, effective))
    critical_closure = any(item["verified_closure_near_medical_road_access"] for item in facility_risks)
    level = "RED" if critical_closure else depth_level(remaining_peak)
    score_records = []
    for cell, depth in enumerate(effective[0]):
        if depth < HOTSPOT_CM:
            continue
        row, col = divmod(cell, columns)
        series = [frame[cell] for frame in effective]
        future_peak = max(series)
        crossings = {
            threshold: next((time for time, future in zip(times, series) if future >= threshold), None)
            for threshold in (15, 25)
        }
        nearby = nearby_cells(cell, roads.shape, HOTSPOT_RADIUS_CELLS)
        road_metres = roads.flagged_metres(effective[0], HOTSPOT_CM, cells=nearby, blocked=blocked[0])
        close_sites = [
            (hypot(site.grid_point[0] - (col + 0.5), site.grid_point[1] - (row + 0.5)) * size, site)
            for site in active_facilities
        ]
        distance, facility = min(close_sites, key=lambda pair: (pair[0], pair[1].id), default=(float("inf"), None))
        nearby_reports = sorted(report["id"] for report in current_reports
                                if hypot(report["row"] - row, report["col"] - col) * size <= CLOSURE_CORRIDOR_M)
        lead = fsum(points * max(0, 1 - (when - context.time).total_seconds() / 10800)
                    for threshold, points in ((15, 3), (25, 12)) if (when := crossings[threshold]) is not None)
        scores = {
            "depth": round(min(depth, 50) * 0.6 + min(future_peak, 50) * 0.2, 2),
            "lead_time": round(lead, 2), "road_impact": round(min(15, road_metres / 12), 2),
            "facility_proximity": round(20 * max(0, 1 - distance / FACILITY_RADIUS_M), 2),
            "verified_reports": 10 if nearby_reports else 0,
        }
        vehicle_checks = [mode for mode, _ in TRAVEL_MODES
                          if future_peak >= TRAVEL_PROFILES[mode].threshold_cm or cell in closure_cells]
        volume = fsum(effective[0][neighbour] * 10 * size ** 2
                      for neighbour in nearby if effective[0][neighbour] >= HOTSPOT_CM)
        pump = min(1500, max(50, ceil(volume / (15 * 60 * 50)) * 50))
        score_records.append({
            "row": row, "col": col, "street_name": roads.street(cell),
            "priority_score": round(fsum(scores.values()), 2), "score_breakdown": scores,
            "effective_depth_cm": round(depth, 2), "model_depth_cm": round(current[cell], 2),
            "peak_remaining_depth_cm": round(future_peak, 2),
            "first_crosses_15cm_utc": utc_stamp(crossings[15]) if crossings[15] else None,
            "first_crosses_25cm_utc": utc_stamp(crossings[25]) if crossings[25] else None,
            "nearby_flagged_road_metres": round(road_metres, 2),
            "nearest_facility": {**_facility_context(facility), "distance_m": round(distance, 1)}
            if facility and distance <= FACILITY_RADIUS_M else None,
            "verified_report_ids": nearby_reports,
            "dominant_driver": dominant_driver(context.drivers.get(context.time), cell),
            "suggested_action": {
                "action": "Review barricade and dewatering need with responders on site.",
                "vehicle_classes_to_review": vehicle_checks, "potential_surface_volume_litres": round(volume, 1),
                "candidate_pump_capacity_l_per_s": pump, "target_drawdown_minutes": 15,
            },
        })

    score_records.sort(key=lambda item: (-item["priority_score"], -item["effective_depth_cm"], item["row"], item["col"]))
    hotspots = []
    suppressed = set()
    for item in score_records:
        cell = item["row"] * columns + item["col"]
        if cell in suppressed:
            continue
        hotspots.append(item)
        suppressed.update(nearby_cells(cell, roads.shape, HOTSPOT_RADIUS_CELLS))
        if len(hotspots) == 6:
            break

    surviving = sorted(context.junctions, key=lambda item: (
        -item["total_overflow_litres"], -item["peak_storage_pct"],
        item["first_overflow_time_utc"] or "", item["junction_id"],
    ))
    incidents = [{key: report[key] for key in ("id", "street_name", "severity", "reported_depth_cm", "row", "col",
                                                "frame_time_utc")} for report in reports]
    incidents.sort(key=lambda item: (item["severity"] != "road_blocked", item["id"]))
    return {
        "pilot_id": context.pilot_id, "study_area": context.study_area, "scenario": context.scenario,
        "sim_id": context.sim_id, "valid_time_utc": utc_stamp(context.time), "alert_level": level,
        **({"boundary_forcing": context.boundary_forcing} if context.boundary_forcing else {}),
        "alert_reason": "Verified road closure within 100 m of a mapped medical access node." if critical_closure
        else "Peak effective depth over the remaining forecast frames.",
        "hotspots": hotspots,
        "drainage_bottlenecks": surviving,
        "bottleneck_period": "full loaded or simulated event",
        "facilities_at_risk": facility_risks,
        "verified_incidents": incidents,
        "roads_to_barricade": _rank_roads(roads, times, effective, blocked),
        "executive_metrics": {
            "peak_effective_depth_cm": round(remaining_peak, 2),
            "peak_selected_depth_cm": round(max(effective[0]), 2),
            "flooded_cells_at_selected_frame": sum(depth >= HOTSPOT_CM for depth in effective[0]),
            "flagged_road_metres_at_selected_frame": round(roads.flagged_metres(effective[0], HOTSPOT_CM,
                                                                                blocked=blocked[0]), 2),
            "facilities_at_risk": len(facility_risks),
            "verified_incidents": len(incidents),
        },
        "provenance_and_caveats": {
            "rainfall_source": context.rainfall_source,
            "street_depth_validation": "pending",
            "drainage": "Junction and pipe parameters are illustrative.",
            "coverage": "Results cover only the loaded pilot grid.",
            "dispatch_status": "Planning aid. Confirm locations, road conditions and deployment with field teams.",
        },
    }


def format_dispatch(triage, *, as_text=False):
    response = {
        "alert_level": triage["alert_level"],
        "pilot_summary": {key: triage[key] for key in ("pilot_id", "study_area", "scenario", "sim_id", "valid_time_utc",
                                                      "alert_reason")},
        "executive_metrics": triage["executive_metrics"],
        "roads_to_barricade": triage["roads_to_barricade"],
        "pump_deployment_plan": [
            {"row": hotspot["row"], "col": hotspot["col"], "street_name": hotspot["street_name"],
             "priority_score": hotspot["priority_score"], **hotspot["suggested_action"]}
            for hotspot in triage["hotspots"]
        ],
        "drainage_bottlenecks": triage["drainage_bottlenecks"],
        "facilities_at_risk": triage["facilities_at_risk"],
        "verified_incidents": triage["verified_incidents"],
        "provenance_and_caveats": triage["provenance_and_caveats"],
    }
    if boundary := triage.get("boundary_forcing"):
        response["boundary_forcing"] = boundary
    if not as_text:
        return response

    def local(stamp, fmt="%d %b %H:%M"):
        return datetime.fromisoformat(stamp).astimezone(IST).strftime(fmt)

    pilot, metrics = response["pilot_summary"], response["executive_metrics"]
    lines = [
        f"{response['alert_level']} | {pilot['study_area']} | Municipal planning brief",
        f"{local(pilot['valid_time_utc'], '%d %b %Y, %H:%M')} IST | Scenario {pilot['scenario']}"
        + (f" | What-if {pilot['sim_id']}" if pilot["sim_id"] else ""),
        f"Peak remaining depth {metrics['peak_effective_depth_cm']:.2f} cm. "
        f"Flagged roads at selected frame {metrics['flagged_road_metres_at_selected_frame']:.0f} m.",
        f"Facilities at risk {metrics['facilities_at_risk']}. Verified incidents {metrics['verified_incidents']}.",
        "", "Roads to review",
    ]
    if boundary:
        lines.insert(2, boundary["label"] + " (parameterized planning scenario).")
    for street in response["roads_to_barricade"]:
        groups = {}
        for item in street["vehicle_windows"]:
            for span in item["windows"]:
                start, end = span["start_utc"], span["last_flagged_frame_utc"]
                groups.setdefault((start, end), []).append(f"{item['label']} ({item['cutoff_cm']:g} cm)")
        windows = [f"{', '.join(labels)} at {local(start)}" + (f"–{local(end)}" if end != start else "") + " IST"
                   for (start, end), labels in groups.items()]
        heading = street["street_name"] + (" | Verified closure" if street["verified_closure"] else "")
        lines.append(f"- {heading} | {' / '.join(windows)}")
    if not response["roads_to_barricade"]:
        lines.append("- No modelled road flags in the remaining frames.")
    lines.extend(("", "Candidate pump locations"))
    for plan in response["pump_deployment_plan"]:
        name = plan["street_name"] or "Mapped grid cell"
        lines.append(f"- {name}, row {plan['row']} column {plan['col']} | "
                     f"{plan['candidate_pump_capacity_l_per_s']} L/s estimate | priority {plan['priority_score']:g}")
    if not response["pump_deployment_plan"]:
        lines.append("- No hotspot above the modelled selection threshold.")
    lines.extend(("", "Drainage bottlenecks"))
    for junction in response["drainage_bottlenecks"]:
        first = junction["first_overflow_time_utc"]
        overflow = f"first overflow {local(first)} IST" if first else "no overflow"
        lines.append(f"- {junction['junction_id']} | {junction['status']} | "
                     f"{junction['total_overflow_litres']:.0f} L overflow | {junction['peak_storage_pct']:g}% fill | {overflow}")
    if not response["drainage_bottlenecks"]:
        lines.append("- No storm network in the selected scenario.")
    if response["facilities_at_risk"]:
        lines.extend(("", "Facilities at risk", *(f"- {site['name']}" for site in response["facilities_at_risk"])))
    if response["verified_incidents"]:
        lines.extend(("", "Verified incidents", *(
            f"- Report {item['id']} | {item['street_name'] or 'Mapped grid cell'} | {item['severity'].replace('_', ' ')}"
            for item in response["verified_incidents"]
        )))
    lines.extend(("", *(value for value in response["provenance_and_caveats"].values() if value)))
    return "\n".join(lines) + "\n"

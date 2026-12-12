"""Derive modelled city watchlists and operational summaries from a selected run."""

from dataclasses import asdict

import numpy as np

from pravah.operations.advisories import depth_level
from pravah.mobility.routing import utc_stamp

DISTRICT_SOURCE = "https://pune.gov.in/en/disaster-management/"
CONTACTS = {
    "mumbai": (("municipal_emergency", "BMC emergency operations", "1916",
                "https://mumbaisuburban.gov.in/en/disaster-management/"),
               ("municipal_emergency_backup", "BMC disaster control room", "022-22694725",
                "https://mumbaisuburban.gov.in/en/disaster-management/")),
    "pune": (("municipal_emergency", "PMC disaster control room", "020-25501269", DISTRICT_SOURCE),
             ("municipal_emergency_backup", "PMC disaster control room", "020-25506800", DISTRICT_SOURCE),
             ("municipal_general", "PMC toll-free civic contact", "1800-103-0222",
              "https://propertytax.punecorporation.org/contact.html")),
    "pcmc": (("municipal_emergency", "PCMC flood control room", "020-67331111",
              "https://www.pcmcindia.gov.in/pdf/mansoon-action-plan.pdf#page=9"),
             ("municipal_general", "PCMC SARATHI civic helpline", "8888006666",
              "https://www.pcmcindia.gov.in/contact.php")),
}
EMERGENCY = (
    ("national_emergency", "National emergency", "112", "https://www.mha.gov.in/emergency-response-support-system-erss"),
    ("state_disaster", "Maharashtra disaster response", "1070", "https://rnr.maharashtra.gov.in/en/"),
    ("district_disaster", "District disaster control room", "1077", "https://mumbaicity.gov.in/en/helpline/"),
)
CAVEATS = (
    "City surface-runoff estimate on a 200 or 250 m grid. Underground drainage, tides, and upstream river flow are outside this model.",
    "Neighborhood depth uses the maximum over valid land in a 3×3 cell window. An adjacent low cell can drive a warning.",
    "Catalog zones are operational reference labels. They do not resolve legal ward boundaries.",
    "Facility exposure uses the mapped footprint reference point. Opening and access remain unverified.",
    "The modelled thresholds do not establish safe travel. Check official warnings and field conditions.",
)
CAUTION_CM = 10
SUBMERGED_CM = 20
ARTERIAL_CM = 15
NEARBY_RADIUS_M = 750


def official_helplines(city_id):
    rows = [*CONTACTS[city_id], *EMERGENCY]
    if city_id != "mumbai":
        kind, label, phone, _ = rows[-1]
        rows[-1] = kind, label, phone, DISTRICT_SOURCE
    return [{"kind": kind, "label": label, "phone": phone, "source": source}
            for kind, label, phone, source in rows]


def depth_status(depth):
    return "SUBMERGED" if depth >= SUBMERGED_CM else "CAUTION" if depth >= CAUTION_CM else "OPEN"


def watchlist(city, sim, index):
    depths = sim.run.depth_cm
    land = city.terrain.land
    height, width = land.shape
    rows = []
    for locality, position in city.catalog:
        entry = asdict(locality)
        if position is None:
            rows.append({**entry, "status": "UNAVAILABLE", "cell_depth_cm": None, "local_max_depth_cm": None,
                         "peak_depth_cm": None, "peak_time_utc": None, "first_caution_utc": None,
                         "first_submerged_utc": None, "minutes_to_caution": None, "minutes_to_submerged": None,
                         "timeline": []})
            continue
        row, col = position
        r = slice(max(0, row - 1), min(height, row + 2))
        c = slice(max(0, col - 1), min(width, col + 2))
        local_max = depths[:, r, c][:, land[r, c]].max(axis=1)
        cell_depth = depths[:, row, col]
        statuses = [depth_status(depth) for depth in local_max]
        peak = int(local_max.argmax())

        def first_at(threshold, start=0):
            return next((i for i in range(start, len(city.times)) if local_max[i] >= threshold), None)

        caution, submerged = first_at(CAUTION_CM), first_at(SUBMERGED_CM)

        def time_at(step):
            return utc_stamp(city.times[step]) if step is not None else None

        def lead(threshold):
            step = first_at(threshold, index)
            return None if step is None else int((city.times[step] - city.times[index]).total_seconds() / 60)

        rows.append({
            **entry, "row": row, "col": col, "status": statuses[index],
            "cell_depth_cm": round(float(cell_depth[index]), 3), "local_max_depth_cm": round(float(local_max[index]), 3),
            "peak_depth_cm": round(float(local_max[peak]), 3), "peak_time_utc": time_at(peak),
            "peak_remaining_depth_cm": round(float(local_max[index:].max()), 3),
            "first_caution_utc": time_at(caution), "first_submerged_utc": time_at(submerged),
            "minutes_to_caution": lead(CAUTION_CM), "minutes_to_submerged": lead(SUBMERGED_CM),
            "timeline": [
                {"time_utc": utc_stamp(time), "status": status, "cell_depth_cm": round(float(depth), 3),
                 "local_max_depth_cm": round(float(worst), 3)}
                for time, status, depth, worst in zip(city.times, statuses, cell_depth, local_max)
            ],
        })
    return rows


def _facility_output(facility, frame):
    return {"id": facility.id, "name": facility.name, "category": facility.kind, "lat": facility.lat,
            "lon": facility.lon, "depth_cm": round(float(frame[facility.cell]), 3)}


def summarize_city(city, sim, index, locations=None):
    land = city.terrain.land
    frame = sim.run.depth_cm[index].ravel()
    area = city.terrain.area
    locations = watchlist(city, sim, index) if locations is None else locations
    hotspots = sorted((item for item in locations if item["status"] != "UNAVAILABLE" and item["category"] != "locality"),
                      key=lambda item: (-item["local_max_depth_cm"], -item["peak_depth_cm"], item["id"]))
    exposed_locations = sorted((item for item in locations if item["status"] != "UNAVAILABLE"),
                               key=lambda item: (-item["local_max_depth_cm"], -item["peak_depth_cm"], item["id"]))
    facilities = [site for site in city.routing.mapped_facilities if site.kind in ("hospital", "fire_station", "police")]
    facility_points = np.asarray([site.point for site in facilities], dtype=float).reshape(-1, 2)
    exposed = sorted((_facility_output(site, frame) for site in facilities if frame[site.cell] >= CAUTION_CM),
                     key=lambda item: (-item["depth_cm"], item["id"]))
    priority = []
    for item in locations:
        if item.get("peak_remaining_depth_cm", 0) < CAUTION_CM:
            continue
        x, y = city.terrain.point(item["lat"], item["lon"])
        cell_distances = facility_points - (x, y)
        distances = np.sqrt((cell_distances * cell_distances).sum(axis=1)) * area.cell_size_m
        nearby = sorted((i for i, m in enumerate(distances) if m <= NEARBY_RADIUS_M),
                        key=lambda i: (distances[i], facilities[i].id))[:3]
        neighbors = [{**_facility_output(facilities[i], frame), "distance_m": round(float(distances[i]))} for i in nearby]
        lead = item["minutes_to_submerged"] if item["minutes_to_submerged"] is not None else item["minutes_to_caution"]
        score = (min(60, item["local_max_depth_cm"] * 2)
                 + 25 * (1 - min(180, lead if lead is not None else 180) / 180)
                 + 15 * any(site["depth_cm"] >= CAUTION_CM for site in neighbors))
        priority.append({key: value for key, value in item.items() if key != "timeline"} |
                        {"priority_score": round(score, 1), "lead_minutes": lead, "nearby_facilities": neighbors})
    priority.sort(key=lambda item: (-item["priority_score"], -item["peak_remaining_depth_cm"], item["id"]))
    zones = {}
    for item in priority:
        zones.setdefault(item["zone"], item)
    cell_km2 = area.cell_size_m ** 2 / 1e6
    peak = float(sim.run.depth_cm[index:, land].max())
    return {
        "city_id": area.key, "city_label": area.label, "valid_time_utc": utc_stamp(city.times[index]),
        "forecast_window_end_utc": utc_stamp(city.times[-1]), "alert_level": depth_level(peak),
        "peak_remaining_depth_cm": round(peak, 3),
        **({"boundary_forcing": sim.boundary_forcing} if getattr(sim, "boundary_forcing", None) else {}),
        "flooded_land_km2_ge_10cm": round(int(((frame >= CAUTION_CM) & land.ravel()).sum()) * cell_km2, 5),
        "flooded_land_km2_ge_20cm": round(int(((frame >= SUBMERGED_CM) & land.ravel()).sum()) * cell_km2, 5),
        "flagged_arterial_km": round(city.routing.flagged_km(frame, ARTERIAL_CM), 5),
        "submerged_chokepoints": [item for item in hotspots if item["status"] == "SUBMERGED"],
        "caution_chokepoints": [item for item in hotspots if item["status"] == "CAUTION"],
        "top_priority_localities": list(zones.values())[:8],
        "most_exposed_watch_locations": [
            {key: site[key] for key in ("id", "name", "status", "local_max_depth_cm")} for site in exposed_locations[:3]
        ],
        "facilities_at_risk": exposed, "official_helplines": official_helplines(area.key),
        "methodology": list(CAVEATS), "zone_assignment": "Catalog labels for orientation, without a ward polygon join.",
        "thresholds_cm": {"caution": CAUTION_CM, "submerged": SUBMERGED_CM, "arterial": ARTERIAL_CM},
    }

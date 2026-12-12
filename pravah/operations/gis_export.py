"""GeoJSON downloads and plain-text municipal flood situation reports."""

from dataclasses import dataclass
from datetime import UTC
import json

import numpy as np
from rasterio.transform import array_bounds
from rasterio.warp import transform, transform_bounds

from pravah.cities.city_areas import CITY_CRS, WGS84
from pravah.operations.city_triage import depth_status, summarize_city, watchlist
from pravah.operations.reports_db import active_in_frame, number
from pravah.mobility.routing import IST, utc_stamp
from pravah.operations.triage import dominant_driver


@dataclass(frozen=True)
class GeoJSONExport:
    document: dict
    filename: str

    def encode(self):
        result = GeoJSONBody(json.dumps(self.document, ensure_ascii=False, allow_nan=False,
                                        separators=(",", ":")).encode("utf-8"))
        result.filename = self.filename
        return result


class GeoJSONBody(bytes):
    """An encoded body that carries its download name through the HTTP adapter."""


def _filename(scope, time):
    return f"{scope}_flood_{time.astimezone(UTC):%Y%m%dT%H%M%SZ}.geojson"


def _depth(value):
    try:
        amount = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError("min_depth_cm must be a finite nonnegative depth.") from error
    return number(amount, "Minimum depth in cm", low=0)


def _feature(kind, coordinates, properties):
    return {"type": "Feature", "geometry": {"type": kind, "coordinates": coordinates}, "properties": properties}


def _point(lon, lat, properties):
    return _feature("Point", [round(float(lon), 6), round(float(lat), 6)], properties)


def _footprint(shape, affine, crs):
    """Advertise the projected grid envelope, including boundary-cell padding."""
    return [round(value, 6) for value in transform_bounds(crs, WGS84, *array_bounds(*shape, affine))]


def _collection(features, **metadata):
    positions = [feature["geometry"]["coordinates"] for feature in features if feature["geometry"]["type"] == "Point"]
    positions.extend(point for feature in features if feature["geometry"]["type"] == "Polygon"
                     for point in feature["geometry"]["coordinates"][0])
    if positions:
        pairs = np.asarray(positions)
        metadata["bbox"] = [*pairs.min(axis=0).tolist(), *pairs.max(axis=0).tolist()]
    return {"type": "FeatureCollection", "features": features, **metadata}


def _cell_features(depth, land, affine, crs, minimum, elevation=None, drivers=None):
    """Export the exact grid corners in counterclockwise longitude/latitude order."""
    rows, cols = np.where(land & (depth >= minimum))
    if not rows.size:
        return []
    east, north = affine @ (np.concatenate((cols, cols, cols + 1, cols + 1)),
                             np.concatenate((rows, rows + 1, rows + 1, rows)))
    lon, lat = transform(crs, WGS84, east, north)
    positions = [[round(float(x), 6), round(float(y), 6)] for x, y in zip(lon, lat)]
    count = len(rows)
    result = []
    for i, (row, col) in enumerate(zip(rows.tolist(), cols.tolist())):
        depth_cm = float(depth[row, col])
        ring = [positions[corner * count + i] for corner in range(4)]
        ring.append(ring[0])
        properties = {"feature_type": "flood_cell", "row": row, "col": col, "depth_cm": round(depth_cm, 3),
                      "risk_band": depth_status(depth_cm),
                      "elevation_m": None if elevation is None else round(float(elevation[row, col]), 2)}
        if drivers is not None:
            properties["dominant_flood_driver"] = dominant_driver(drivers, row * depth.shape[1] + col)
        result.append(_feature("Polygon", [ring], properties))
    return result


def city_geojson(city, sim, index, *, min_depth_cm=10, sim_id=None):
    minimum = _depth(min_depth_cm)
    time = city.times[index]
    terrain = city.terrain
    features = _cell_features(sim.run.depth_cm[index], terrain.land, terrain.affine, CITY_CRS, minimum,
                              terrain.elevation)
    for location in watchlist(city, sim, index):
        props = {key: location[key] for key in ("id", "name", "category", "zone", "status", "peak_depth_cm",
                                                  "local_max_depth_cm", "source")}
        props["depth_cm"] = location["cell_depth_cm"]
        props["feature_type"] = "chokepoint" if location["category"] != "locality" else "locality"
        features.append(_point(location["lon"], location["lat"], props))
    area_id = terrain.area.key
    doc = _collection(features, city_id=area_id, valid_time_utc=utc_stamp(time), sim_id=sim_id,
                      min_depth_cm=minimum, model_scope="City-scale surface runoff",
                      nominal_city_bounds_wgs84=terrain.area.bounds,
                      grid_bounds_wgs84=_footprint(terrain.land.shape, terrain.affine, CITY_CRS))
    return GeoJSONExport(doc, _filename(area_id, time))


def pilot_geojson(pilot_id, time, depths, shape, affine, crs, *, min_depth_cm=5, scenario="baseline", sim_id=None,
                  elevation=None, drivers=None, junctions=(), reports=()):
    minimum = _depth(min_depth_cm)
    depth = np.asarray(depths, dtype=float).reshape(shape)
    features = _cell_features(depth, np.isfinite(depth), affine, crs, minimum, elevation, drivers)
    for junction in junctions:
        x, y = affine @ (junction["col"] + 0.5, junction["row"] + 0.5)
        lon, lat = transform(crs, WGS84, [x], [y])
        features.append(_point(lon[0], lat[0], {**junction, "feature_type": "stormwater_junction",
                                                 "asset_basis": "illustrative model junction"}))
    stamp = utc_stamp(time)
    for report in reports:
        if report["status"] == "verified" and active_in_frame(report, stamp):
            props = {key: report[key] for key in ("id", "status", "severity", "reported_depth_cm", "frame_time_utc")}
            features.append(_point(report["lon"], report["lat"], {**props, "feature_type": "verified_citizen_report"}))
    doc = _collection(features, pilot_id=pilot_id, valid_time_utc=stamp, scenario=scenario, sim_id=sim_id,
                      min_depth_cm=minimum, model_scope="30 m pilot replay",
                      grid_bounds_wgs84=_footprint(shape, affine, crs))
    return GeoJSONExport(doc, _filename(pilot_id, time))


def city_sitrep(city, sim, index, *, output_format="json", sim_id=None):
    if output_format not in {"json", "text"}:
        raise ValueError("Choose json or text for the situation report.")
    result = summarize_city(city, sim, index)
    land = city.terrain.land
    result.update({
        "report_type": "City Flood Situation Report", "sim_id": sim_id,
        "valid_time_ist": city.times[index].astimezone(IST).strftime("%d %b %Y %H:%M IST"),
        "rainfall_to_selected_frame_mm": round(float(sim.rainfall[:index + 1, land].sum(axis=0).mean()), 3),
        "total_rainfall_mm": round(float(sim.rainfall[:, land].sum(axis=0).mean()), 3),
        "rainfall_source": city.metadata.get("rainfall_source"), "coverage_warnings": list(city.terrain.warnings),
        "validation_status": "Street-depth field validation is pending.",
        "modelled_what_if": sim_id is not None,
    })
    if output_format == "json":
        return result

    lines = [
        f"{result['report_type']} — {result['city_label']}",
        f"Valid {result['valid_time_ist']} · {result['alert_level']} · {'What-if model run' if sim_id else 'Baseline model run'}",
        f"Rainfall averaged over land: {result['rainfall_to_selected_frame_mm']:.2f} mm to this frame, "
        f"{result['total_rainfall_mm']:.2f} mm over the 3-hour window.",
        f"Modelled flooded land ≥10 cm: {result['flooded_land_km2_ge_10cm']:.3f} km². "
        f"≥20 cm: {result['flooded_land_km2_ge_20cm']:.3f} km².",
        f"Flagged arterial road length ≥15 cm: {result['flagged_arterial_km']:.3f} km.",
    ]

    if boundary := result.get("boundary_forcing"):
        lines.insert(2, boundary["label"] + " (parameterized planning scenario).")

    def section(title, items, label):
        lines.extend(("", title))
        lines.extend(label(item) for item in items)
        if not items:
            lines.append("None modelled at this frame.")

    def locality_line(item):
        return (f"- {item['name']} ({item['zone']}) · {item['status']} · "
                f"{item['local_max_depth_cm']:.1f} cm neighborhood maximum")

    section("Submerged chokepoints", result["submerged_chokepoints"], locality_line)
    section("Chokepoints under caution", result["caution_chokepoints"], locality_line)
    section("Top operational priorities", result["top_priority_localities"], locality_line)
    section("Facilities at risk", result["facilities_at_risk"],
            lambda item: f"- {item['name']} ({item['category']}) · {item['depth_cm']:.1f} cm")
    section("Official helplines", result["official_helplines"], lambda item: f"- {item['label']} · {item['phone']}")
    lines.extend(("", "Method and validation", result["validation_status"], *result["methodology"],
                  *result["coverage_warnings"]))
    return "\n".join(lines) + "\n"

"""Summarize the loaded flood run's numerical, rainfall and field checks."""

from datetime import datetime, timedelta
from io import StringIO
import json
from math import fsum, isfinite
from pathlib import Path

from rasterio.errors import RasterioError
from pravah.paths import dataset_path
from pravah.operations.evaluate_rainfall import evaluate_pilot
from pravah.forecast.rainfall import STEP_MINUTES
from pravah.operations.reports_db import evaluate_verified
from pravah.mobility.routing import IST, utc_stamp
from pravah.operations.validate_replay import evaluate_files


PHYSICS = {
    "surface": "The grid starts dry. Flow across an orthogonal face is Q = (w/n) h^(5/3) √(|ΔH|/Δx), where H is ground elevation plus water depth, w is cell width and n is mean face roughness. Depth at or below 0.1 mm produces no face flow. Per-face transfer is capped at A|ΔH|/8 m³ for cell area A. Total outgoing transfer is capped by water available in the source cell.",
    "coupling": "Cell inlets transfer water into junctions at their configured rates. Each directed pipe moves available water up to its capacity once per substep. Arrivals move on the next substep. Junction storage overflow returns to the surface.",
    "water_balance": "Previous surface and junction storage + rainfall + upstream inflow − final storage − infiltration − boundary discharge − pipe outfalls − pumps. The maximum is taken across absolute per-frame residuals.",
}
PROVENANCE = (
    ("NOAA GFS", "LIVE API", "Live mode uses NOMADS. The benchmark uses NOAA’s public archive. One 0.25° cell per pilot. Hourly totals are split into two equal half-hours."),
    ("Open-Meteo", "LIVE API", "Precipitation at pilot and city centres. Used for forecast agreement in the Audit."),
    ("NASA GPM IMERG", "REAL STATIC", "Local Final V07 satellite rainfall estimates at 0.1°. Drives the Monsoon Deluge replay and provides a rainfall reference for matching GFS windows."),
    ("Copernicus GLO-30 DEM", "REAL STATIC", "Approximately 30 m surface elevation. Fine kerbs, road crowns and underpass profiles are unresolved."),
    ("OpenStreetMap roads and land cover", "REAL STATIC", "Local OSM extract. Coverage and mapping dates vary. Land-cover classes select assumed infiltration and roughness values."),
    ("OSM critical facilities", "REAL STATIC", "Mapped facilities with modelled road access. Opening, capacity and official refuge designation remain unverified."),
    ("Stormwater pipe network", "ILLUSTRATIVE SYNTHETIC — SWAP-IN READY", "Illustrative inlets, storage and pipe capacities. What-if runs accept municipal JSON or WGS84 GeoJSON, with one outgoing pipe per junction."),
    ("Citizen reports", "LIVE USER INPUT", "Local SQLite reports. Matched verified depths are a community agreement check. The default severity depths are estimates."),
)


def rainfall_total(dataset):
    return fsum(frame["rain_mm"] for frame in dataset["frames"])


def physics_summary(datasets):
    scenarios = {}
    for name, dataset in datasets.items():
        frames = dataset["frames"]
        residuals = [abs(frame["balance_error_l"]) for frame in frames if "balance_error_l" in frame]
        step = dataset.get("substep_seconds")
        try:
            step = float(step)
        except (ValueError, TypeError):
            step = None
        scenarios[name] = {
            "solver_version": dataset.get("solver_version"),
            "substep_seconds": step if step is not None and isfinite(step) and step > 0 else None,
            "frame_count": len(frames), "interval_minutes": STEP_MINUTES,
            "recorded_residual_count": len(residuals),
            "max_absolute_water_balance_error_l": max(residuals, default=None),
            "peak_depth_cm": max(frame.get("peak_depth_cm", max(frame["depth_cm"])) for frame in frames),
        }
    baseline = scenarios["baseline"]["peak_depth_cm"]
    reduction = (100 * (baseline - scenarios["network"]["peak_depth_cm"]) / baseline
                 if "network" in scenarios and baseline > 0 else None)
    return {"scenarios": scenarios, "open_drain_peak_reduction_pct": reduction}


def compare_rainfall(pilot_id, baseline, data_dir):
    source = baseline.get("rainfall_source") or ""
    total = rainfall_total(baseline)
    result = {"forecast_total_mm": total, "forecast_source": source or None}
    if not source.startswith("NOAA GFS") or not baseline.get("forecast_issued_at_utc"):
        return ({**result, "status": "imerg_replay", "imerg_total_mm": total}
                if source.startswith("NASA GPM IMERG") else {**result, "status": "not_gfs_input"})
    start = datetime.fromisoformat(baseline["start"])
    end = datetime.fromisoformat(baseline["frames"][-1]["time"])
    dates = dict.fromkeys((start.astimezone(IST).date(), end.astimezone(IST).date(),
                           start.date(), end.date()))
    forecast = {
        "area": pilot_id, "source": source, "issued_at_utc": baseline["forecast_issued_at_utc"],
        "intervals": [
            {"start_utc": (start + timedelta(minutes=index * STEP_MINUTES)).isoformat(),
             "rain_mm": frame["rain_mm"]} for index, frame in enumerate(baseline["frames"])
        ],
    }
    if baseline.get("model_initialized_at_utc"):
        forecast["model_initialized_at_utc"] = baseline["model_initialized_at_utc"]
    candidate_errors = []
    for day in dates:
        path = dataset_path(data_dir, "imerg", f"{pilot_id}_imerg_{day.isoformat()}.csv")
        if not path.is_file():
            continue
        try:
            with path.open(newline="", encoding="utf-8") as reference:
                evaluation = evaluate_pilot(pilot_id, StringIO(json.dumps(forecast)), reference)
        except (OSError, ValueError, OverflowError):
            candidate_errors.append(path.name)
        else:
            return {"status": "compared", "reference_file": path.name, **evaluation}
    if candidate_errors:
        return {**result, "status": "reference_incomplete", "reference_files": candidate_errors}
    return {**result, "status": "not_applicable_live" if "NOMADS" in source else "no_matching_reference"}


def field_evidence(replay_path, path):
    if not path.is_file():
        return {"status": "no_local_evidence"}
    try:
        report = evaluate_files(replay_path, path)
    except (OSError, RasterioError, ValueError, OverflowError):
        return {"status": "evidence_unavailable", "source_file": path.name}
    reasons = report["excluded_by_reason"]
    return {
        "status": report["status"], "source_file": path.name,
        "observations_checked": report["observations_checked"],
        "observations_matched": report["observations_matched"],
        "context_only": reasons.get("context_only", 0), "excluded_by_reason": reasons,
        "measured_depth_matched": sum(item["kind"] == "depth" and item["status"] == "matched"
                                      for item in report["results"]),
        "mean_absolute_depth_error_cm": report["mean_absolute_depth_error_cm"],
        "wet_dry_counts": report["wet_dry_counts"],
    }


def build_pilot_audit(pilot_id, study_area, datasets, replay_path, *, observations_path=None,
                      data_dir=Path("data"), examples_dir=Path("examples")):
    evidence = field_evidence(replay_path, observations_path or examples_dir / f"{pilot_id}_public_evidence.csv")
    return {
        "pilot_id": pilot_id, "study_area": study_area, "physics": physics_summary(datasets),
        "rainfall": compare_rainfall(pilot_id, datasets["baseline"], data_dir),
        "field_evidence": evidence,
    }


def citizen_metrics(replay):
    if replay.reports_db is None:
        return None
    reports = replay.reports_db.list_reports(replay.pilot_id)
    verified_by_time = {}
    for report in reports:
        if report["status"] == "verified":
            verified_by_time.setdefault(report["frame_time_utc"], []).append(report)
    columns = replay.shape[1]
    checks = [
        evaluate_verified(verified_by_time[utc_stamp(time)],
                          [depth[i:i + columns] for i in range(0, len(depth), columns)])
        for time, depth in replay.scenarios["baseline"].items() if utc_stamp(time) in verified_by_time
    ]
    count = sum(item["depth_evaluated_count"] for item in checks)
    hits = sum(item["hit_count"] for item in checks)
    error = fsum(abs(sample["delta_cm"]) for item in checks for sample in item["comparisons"])
    return {
        "total_reports": len(reports), "verified_count": sum(map(len, verified_by_time.values())),
        "depth_evaluated_count": count, "hit_count": hits, "hit_rate": hits / count if count else None,
        "mean_absolute_error_cm": error / count if count else None,
    }


def engineering_metrics(audit, cities=None):
    cities = cities or {}
    residuals = [audit["max_absolute_water_balance_error_l"],
                 *(city.get("residual_l") for city in cities.values())]
    return {
        "road_graph": {"city_count": len(cities), "nodes": sum(city["road_nodes"] for city in cities.values()),
                       "directed_edges": sum(city["road_edges"] for city in cities.values())},
        "whole_city_solves": {key: {"label": city["label"], "compute_ms": city["solve_ms"], "frames": city["frame_count"]}
                              for key, city in cities.items() if city.get("solve_ms") is not None},
        "max_absolute_water_balance_error_l": max((value for value in residuals if value is not None), default=None),
        "pipe_import_formats": ["Native JSON", "WGS84 GeoJSON"],
        "dependencies": ["Python standard library", "NumPy", "Rasterio"],
        "standalone_html": "Offline HTML export uses bundled scripts and local terrain.",
    }


def validation_payload(audits, *, run=None, citizens=None, latest_ensemble=None):
    audits = list(audits)
    scenarios = [scenario for audit in audits for scenario in audit["physics"]["scenarios"].values()]
    residuals = [row["max_absolute_water_balance_error_l"] for row in scenarios
                 if row["max_absolute_water_balance_error_l"] is not None]
    measured = [item for item in (citizens or {}).values() if item is not None]
    totals = None
    if measured:
        totals = {key: sum(item[key] for item in measured)
                  for key in ("total_reports", "verified_count", "depth_evaluated_count", "hit_count")}
        count = totals["depth_evaluated_count"]
        totals["hit_rate"] = totals["hit_count"] / count if count else None
        totals["mean_absolute_error_cm"] = fsum(
            item["depth_evaluated_count"] * item["mean_absolute_error_cm"]
            for item in measured if item["depth_evaluated_count"]
        ) / count if count else None
    payload = {
        "run": run, "method": PHYSICS,
        "ensemble_summary": (run or {}).get("ensemble_summary") or latest_ensemble,
        "ensemble_for_active_run": bool((run or {}).get("ensemble_summary")),
        "latest_live_ensemble": latest_ensemble,
        "max_absolute_water_balance_error_l": max(residuals, default=None),
        "recorded_residual_count": sum(row["recorded_residual_count"] for row in scenarios),
        "frame_count": sum(row["frame_count"] for row in scenarios),
        "pilots": {audit["pilot_id"]: {
            **audit, "citizen_reports": (citizens or {}).get(audit["pilot_id"]),
        } for audit in audits},
        "citizen_report_totals": totals,
        "citizen_method": "All stored pilot reports are counted. Depth accuracy uses verified reports with exact frame times in the loaded baseline and a reported depth. Hit rate is the fraction modelled at 5 cm or deeper in these samples.",
        "provenance": [{"layer": layer, "status": status, "limitations": details}
                       for layer, status, details in PROVENANCE],
    }
    payload["engineering"] = engineering_metrics(payload)
    return payload


def run_validation(replays, *, run=None, latest_ensemble=None):
    available = [replay for replay in replays if replay.pilot_audit is not None]
    return validation_payload((replay.pilot_audit for replay in available), run=run, latest_ensemble=latest_ensemble,
                              citizens={replay.pilot_id: citizen_metrics(replay) for replay in available})

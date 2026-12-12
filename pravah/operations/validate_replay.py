"""Compare replay depths with time-stamped surface flood observations."""

from argparse import ArgumentParser
from collections import Counter
import csv
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import json
from math import isfinite
from pathlib import Path
from statistics import mean
from typing import TextIO

import numpy as np
import rasterio
from rasterio.errors import RasterioError, TransformError
from rasterio.transform import rowcol
from rasterio.warp import transform
from rasterio.windows import Window
from pravah.paths import REPLAYS
from pravah.model.real_terrain import CELLS_PER_SIDE, STUDY_AREAS, STUDY_CRS, StudyArea, study_grid_transform

FIELDS = ("id", "latitude", "longitude", "observed_at", "kind", "depth_cm", "source", "note")


@dataclass(frozen=True)
class Observation:
    id: str
    latitude: float | None
    longitude: float | None
    observed_at: datetime | None
    kind: str
    depth_cm: float | None
    source: str
    note: str = ""


def utc_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Observation and replay times must include a UTC offset or Z.")
    return parsed.astimezone(UTC)


def read_observations(source: TextIO) -> list[Observation]:
    reader = csv.DictReader(source)
    if reader.fieldnames != list(FIELDS):
        raise ValueError("Expected observation columns " + ", ".join(FIELDS) + ".")
    observations = []
    seen = set()
    for line, row in enumerate(reader, start=2):
        if None in row or any(value is None for value in row.values()):
            raise ValueError(f"Observation row {line} has an unexpected number of columns.")
        values = {key: value.strip() for key, value in row.items()}
        name, kind = values["id"], values["kind"]
        if not name or name in seen or not values["source"]:
            raise ValueError(f"Observation row {line} needs a unique ID and a source.")
        if kind not in {"wet", "dry", "depth", "context"}:
            raise ValueError(f"Observation row {line} needs kind wet, dry, depth, or context.")
        try:
            latitude = float(values["latitude"]) if values["latitude"] else None
            longitude = float(values["longitude"]) if values["longitude"] else None
            at = utc_time(values["observed_at"]) if values["observed_at"] else None
            depth = float(values["depth_cm"]) if values["depth_cm"] else None
        except ValueError as error:
            raise ValueError(f"Observation row {line}: {error}") from error
        if latitude is not None and not -90 <= latitude <= 90:
            raise ValueError(f"Observation row {line} has invalid latitude.")
        if longitude is not None and not -180 <= longitude <= 180:
            raise ValueError(f"Observation row {line} has invalid longitude.")
        if kind == "depth" and (depth is None or not isfinite(depth) or depth < 0):
            raise ValueError(f"Observation row {line} needs a nonnegative measured depth in cm.")
        if kind != "depth" and depth is not None:
            raise ValueError(f"Only a depth observation may supply a depth on row {line}.")
        observations.append(Observation(
            name, latitude, longitude, at, kind, depth, values["source"], values["note"],
        ))
        seen.add(name)
    return observations


def _containing_cell(replay, obs: Observation) -> tuple[int, int] | None:
    try:
        xs, ys = transform("EPSG:4326", replay.crs, [obs.longitude], [obs.latitude])
    except TransformError:
        return None
    if not isfinite(xs[0]) or not isfinite(ys[0]):
        return None
    row, column = rowcol(replay.transform, xs[0], ys[0])
    if 0 <= row < replay.height and 0 <= column < replay.width:
        return int(row), int(column)
    return None


def evaluate_replay(replay, observations: list[Observation], *, max_gap_minutes=15, wet_threshold_cm=0.1) -> dict:
    if replay.crs is None or any(unit != "cm" for unit in replay.units):
        raise ValueError("Expected a georeferenced replay with depth bands in centimetres.")
    if not isfinite(max_gap_minutes) or max_gap_minutes < 0:
        raise ValueError("The maximum time gap must be finite and nonnegative.")
    if not isfinite(wet_threshold_cm) or wet_threshold_cm <= 0:
        raise ValueError("The wet threshold must be finite and positive.")
    start = utc_time(replay.tags().get("replay_start_utc", ""))
    frames = [utc_time(replay.tags(band).get("valid_time_utc", "")) for band in replay.indexes]
    if not frames or any(after <= before for before, after in zip([start, *frames], frames)):
        raise ValueError("Replay frame times must increase from the replay start.")

    results, depth_errors = [], []
    counts = {"hits": 0, "misses": 0, "false_alarms": 0, "correct_dry": 0}
    max_gap = timedelta(minutes=max_gap_minutes)
    for obs in observations:
        result = {"id": obs.id, "kind": obs.kind, "source": obs.source, "note": obs.note}
        results.append(result)
        reason = None
        if obs.kind == "context":
            reason = "context_only"
        elif obs.observed_at is None and (obs.latitude is None or obs.longitude is None):
            reason = "missing_observation_time_and_coordinates"
        elif obs.observed_at is None:
            reason = "missing_observation_time"
        elif obs.latitude is None or obs.longitude is None:
            reason = "missing_observation_coordinates"
        elif not start <= obs.observed_at <= frames[-1]:
            reason = "outside_replay_window"
        elif (cell := _containing_cell(replay, obs)) is None:
            reason = "outside_study_grid"
        else:
            row, column = cell
            nearest = sorted((abs(time - obs.observed_at), i) for i, time in enumerate(frames))
            gap, index = nearest[0]
            if gap > max_gap:
                reason = "no_close_replay_frame"
            elif len(nearest) > 1 and gap == nearest[1][0]:
                reason = "between_two_equally_close_frames"
            else:
                value = replay.read(index + 1, window=Window(column, row, 1, 1), masked=True)[0, 0]
                if np.ma.is_masked(value) or not isfinite(value) or value < 0:
                    reason = "no_model_depth"
        if reason:
            result.update(status="excluded", reason=reason)
            continue

        model_cm = float(value)
        result.update(
            status="matched", row=int(row), column=int(column), observed_at_utc=obs.observed_at.isoformat(),
            frame_at_utc=frames[index].isoformat(), time_gap_minutes=gap.total_seconds() / 60,
            model_depth_cm=model_cm,
        )
        if obs.kind == "depth":
            error = abs(model_cm - obs.depth_cm)
            result.update(observed_depth_cm=obs.depth_cm, absolute_depth_error_cm=error)
            depth_errors.append(error)
        else:
            predicts_wet = model_cm >= wet_threshold_cm
            if obs.kind == "wet":
                outcome = "hits" if predicts_wet else "misses"
            else:
                outcome = "false_alarms" if predicts_wet else "correct_dry"
            result["outcome"] = outcome
            counts[outcome] += 1

    matched = sum(counts.values()) + len(depth_errors)
    return {
        "status": "point_comparison" if matched else "no_matched_observations",
        "window_start_utc": start.isoformat(),
        "window_end_utc": frames[-1].isoformat(),
        "observations_checked": len(observations),
        "observations_matched": matched,
        "excluded_by_reason": dict(Counter(result["reason"] for result in results if result["status"] == "excluded")),
        "wet_threshold_cm": wet_threshold_cm,
        "max_time_gap_minutes": max_gap_minutes,
        "wet_dry_counts": counts if any(counts.values()) else None,
        "mean_absolute_depth_error_cm": mean(depth_errors) if depth_errors else None,
        "results": results,
    }


def evaluate_files(
    replay_path: Path, observations_path: Path, *, area: StudyArea | None = None,
    max_gap_minutes: float = 15, wet_threshold_cm: float = 0.1,
) -> dict:
    with observations_path.open(newline="", encoding="utf-8") as source:
        observations = read_observations(source)
    with rasterio.open(replay_path) as replay:
        if area and (
            replay.crs != STUDY_CRS
            or replay.shape != (CELLS_PER_SIDE, CELLS_PER_SIDE)
            or not replay.transform.almost_equals(study_grid_transform(area))
        ):
            raise ValueError(f"{replay_path} does not match the {area.name} pilot grid.")
        return evaluate_replay(
            replay, observations, max_gap_minutes=max_gap_minutes, wet_threshold_cm=wet_threshold_cm,
        )


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("observations", type=Path, nargs="?", help="CSV for one replay")
    parser.add_argument("--replay", type=Path, help="Replay GeoTIFF (default: Kurla baseline)")
    parser.add_argument("--all-pilots", action="store_true",
                        help="Check the three historical baselines against the public evidence examples")
    parser.add_argument("--max-gap-minutes", type=float, default=15)
    parser.add_argument("--wet-threshold-cm", type=float, default=0.1)
    args = parser.parse_args()
    if args.all_pilots and (args.observations or args.replay):
        parser.error("--all-pilots uses the public evidence examples and historical baseline for every pilot.")
    if not args.all_pilots and args.observations is None:
        parser.error("Supply an observations CSV or use --all-pilots.")
    settings = {"max_gap_minutes": args.max_gap_minutes, "wet_threshold_cm": args.wet_threshold_cm}
    try:
        if args.all_pilots:
            pilots = {}
            for area_id, area in STUDY_AREAS.items():
                result = evaluate_files(
                    REPLAYS / f"{area_id}_replay_depth.tif",
                    Path("examples", f"{area_id}_public_evidence.csv"), area=area, **settings,
                )
                pilots[area_id] = {"study_area": area.name, **result}
            report = {"pilots": pilots}
        else:
            replay = args.replay or REPLAYS / "kurla_replay_depth.tif"
            report = evaluate_files(replay, args.observations, **settings)
    except (OSError, RasterioError, ValueError, OverflowError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()

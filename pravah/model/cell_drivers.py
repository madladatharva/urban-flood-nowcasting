"""Write and load compact, versioned cell-level water flow accounting."""

from dataclasses import asdict
import json
from math import isfinite
from pathlib import Path

from pravah.model.grid import SOLVER_VERSION

DRIVER_SCHEMA_VERSION = 2
LEGACY_CELL_FIELDS = ("infiltrated_mm", "net_runoff_mm", "drain_intake_mm", "drain_overflow_mm")
CELL_FIELDS = (*LEGACY_CELL_FIELDS, "pump_removed_mm")


def driver_path(depth_path: Path) -> Path:
    return depth_path.with_suffix(".drivers.json")


def frame_drivers(step, *, precision=6) -> dict:
    data = asdict(step.drivers)
    for name in CELL_FIELDS:
        data[name] = [round(value, precision) for value in data[name]]
    return data


def write_drivers(depth_path, shape, steps, valid_times):
    frames = []
    for step, valid_time in zip(steps, valid_times, strict=True):
        data = frame_drivers(step)
        frames.append({"elapsed_minutes": step.elapsed_minutes, "valid_time_utc": valid_time, **data})
    document = {
        "schema_version": DRIVER_SCHEMA_VERSION,
        "solver_version": SOLVER_VERSION,
        "rows": shape[0],
        "columns": shape[1],
        "units": "mm",
        "frames": frames,
    }
    with driver_path(depth_path).open("w", encoding="utf-8") as output:
        json.dump(document, output, separators=(",", ":"), allow_nan=False)


def read_drivers(depth_path, shape, valid_times, solver_version):
    path = driver_path(depth_path)
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as source:
        data = json.load(source)
    if (
        not isinstance(data, dict) or data.get("schema_version") not in (1, DRIVER_SCHEMA_VERSION)
        or data.get("solver_version") != solver_version or data.get("units") != "mm"
        or (data.get("rows"), data.get("columns")) != shape
    ):
        raise ValueError(f"{path} does not match the replay grid or driver schema.")
    frames = data.get("frames")
    if (
        not isinstance(frames, list) or any(not isinstance(frame, dict) for frame in frames)
        or [frame.get("valid_time_utc") for frame in frames] != valid_times
    ):
        raise ValueError(f"{path} does not match the replay frame times.")
    cells = shape[0] * shape[1]

    def valid_number(value, *, signed=False):
        return type(value) in (int, float) and isfinite(value) and (signed or value >= 0)

    for frame in frames:
        if not valid_number(frame.get("rain_mm")):
            raise ValueError(f"{path} contains invalid rainfall.")
        for key in (CELL_FIELDS if data["schema_version"] == DRIVER_SCHEMA_VERSION else LEGACY_CELL_FIELDS):
            values = frame.get(key)
            if (
                not isinstance(values, list) or len(values) != cells
                or any(not valid_number(value, signed=key == "net_runoff_mm") for value in values)
            ):
                raise ValueError(f"{path} contains invalid {key} cell values.")
    return frames

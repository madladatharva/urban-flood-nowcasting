"""Read prescribed upstream flows for a historical replay."""

from datetime import datetime
import json
from typing import TextIO

from pravah.model.drainage import grid_cell
from pravah.model.grid import BoundaryInflow


def read_inflow(
    source: TextIO, *, start_utc: datetime, crs, grid_transform, shape: tuple[int, int],
) -> tuple[str, tuple[BoundaryInflow, ...]]:
    """Read georeferenced entry cells and rates starting with the replay's first interval."""
    config = json.load(source)
    if not isinstance(config, dict):
        raise ValueError("Expected an upstream inflow JSON object.")
    label = config.get("source")
    if not isinstance(label, str) or not label.strip():
        raise ValueError("Provide an upstream inflow source or mark the rates as illustrative.")
    try:
        start = datetime.fromisoformat(config.get("start_utc"))
    except (TypeError, ValueError) as error:
        raise ValueError("Upstream inflow needs a start_utc timestamp with an offset.") from error
    if start.utcoffset() is None or start != start_utc:
        raise ValueError("Upstream inflow start_utc must match the replay start and include an offset.")
    entries = config.get("entries")
    if not isinstance(entries, list) or not entries:
        raise ValueError("Upstream inflow needs at least one entry.")
    inflows = []
    for index, entry in enumerate(entries, start=1):
        try:
            latitude = float(entry["latitude"])
            longitude = float(entry["longitude"])
            rates = entry["flow_m3s"]
        except (KeyError, OverflowError, TypeError, ValueError) as error:
            raise ValueError(f"Upstream entry {index} needs latitude, longitude and flow_m3s.") from error
        if not isinstance(rates, list) or any(type(rate) not in (int, float) for rate in rates):
            raise ValueError(f"Upstream entry {index} needs a list of flow rates in m³/s.")
        row, column = grid_cell(
            f"Upstream entry {index}", latitude, longitude,
            crs=crs, grid_transform=grid_transform, shape=shape,
        )
        try:
            inflows.append(BoundaryInflow(row, column, tuple(map(float, rates))))
        except OverflowError as error:
            raise ValueError(f"Upstream entry {index} has a flow rate too large to use.") from error
    return label.strip(), tuple(sorted(inflows, key=lambda entry: (entry.row, entry.column)))

"""Read georeferenced downstream surface outlets."""

import json
from typing import TextIO

from pravah.model.drainage import grid_cell
from pravah.model.grid import BoundaryOutlet


def read_outlets(
    source: TextIO, *, crs, grid_transform, shape: tuple[int, int],
) -> tuple[str, tuple[BoundaryOutlet, ...]]:
    config = json.load(source)
    if not isinstance(config, dict):
        raise ValueError("Expected a downstream outlet JSON object.")
    label = config.get("source")
    if not isinstance(label, str) or not label.strip():
        raise ValueError("Provide a downstream outlet source or mark the settings as illustrative.")
    records = config.get("outlets")
    if not isinstance(records, list) or not records:
        raise ValueError("Provide at least one downstream outlet.")

    outlets = []
    for index, record in enumerate(records, start=1):
        try:
            latitude, longitude, crest_depth_cm, max_flow_m3s = (
                float(record[key]) for key in ("latitude", "longitude", "crest_depth_cm", "max_flow_m3s")
            )
        except (KeyError, OverflowError, TypeError, ValueError) as error:
            raise ValueError(
                f"Downstream outlet {index} needs latitude, longitude, crest_depth_cm and max_flow_m3s."
            ) from error
        row, column = grid_cell(
            f"Downstream outlet {index}", latitude, longitude,
            crs=crs, grid_transform=grid_transform, shape=shape,
        )
        outlets.append(BoundaryOutlet(row, column, crest_depth_cm, max_flow_m3s))
    return label.strip(), tuple(sorted(outlets, key=lambda outlet: (outlet.row, outlet.column)))

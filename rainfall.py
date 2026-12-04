"""Read a three-hour replay from a single NASA IMERG cell via NOAA ERDDAP."""

import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import TextIO

STEP_MINUTES = 30
REPLAY_STEPS = 6


@dataclass(frozen=True)
class RainReplay:
    start_utc: datetime
    latitude: float
    longitude: float
    depths_mm: tuple[float, ...]


def read_imerg_replay(source: TextIO, start: datetime) -> RainReplay:
    """Use six contiguous intervals, each labelled by its start time."""
    if start.utcoffset() is None:
        raise ValueError("The replay start must include a time zone, such as Z for UTC.")
    start_utc = start.astimezone(timezone.utc)
    if start_utc.minute % STEP_MINUTES or start_utc.second or start_utc.microsecond:
        raise ValueError("The replay must start on a UTC half-hour boundary.")

    rows = csv.reader(source)
    if next(rows, None) != ["time", "latitude", "longitude", "precipitation"]:
        raise ValueError("Expected an IMERG ERDDAP CSV with time, latitude, longitude, and precipitation.")
    units = next(rows, [])
    if [unit.lower() for unit in units] != ["utc", "degrees_north", "degrees_east", "mm/hr"]:
        raise ValueError("Expected UTC timestamps and precipitation rates in mm/hr.")

    expected = [
        (start_utc + timedelta(minutes=step * STEP_MINUTES)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for step in range(REPLAY_STEPS)
    ]
    samples = {}
    for row in rows:
        if not row or row[0] not in expected:
            continue
        time = row[0]
        if time in samples:
            raise ValueError(f"Duplicate sample at {time}; request only one rainfall cell.")
        try:
            latitude, longitude, rate_mm_per_hour = map(float, row[1:])
        except ValueError as error:
            raise ValueError(f"Invalid rainfall row at {time}.") from error
        if not all(isfinite(value) for value in (latitude, longitude, rate_mm_per_hour)):
            raise ValueError(f"Missing or non-finite rainfall data at {time}.")
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180 or rate_mm_per_hour < 0:
            raise ValueError(f"Out-of-range value in the rainfall row at {time}.")
        samples[time] = (latitude, longitude, rate_mm_per_hour * STEP_MINUTES / 60)

    missing = [time for time in expected if time not in samples]
    if missing:
        raise ValueError(f"Missing rainfall sample at {missing[0]}.")
    latitude, longitude, _ = samples[expected[0]]
    if any((lat, lon) != (latitude, longitude) for lat, lon, _ in samples.values()):
        raise ValueError("All rainfall samples must come from the same grid cell.")
    return RainReplay(start_utc, latitude, longitude, tuple(samples[time][2] for time in expected))

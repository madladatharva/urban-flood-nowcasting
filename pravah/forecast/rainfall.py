"""Read three hours of historical or forecast rainfall for a study area."""

import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from math import isfinite
from typing import TextIO

STEP_MINUTES = 30
REPLAY_STEPS = 6
IMERG_CELL_DEGREES = 0.1


@dataclass(frozen=True)
class RainReplay:
    start_utc: datetime
    latitude: float
    longitude: float
    depths_mm: tuple[float, ...]


@dataclass(frozen=True)
class RainForecast:
    source: str
    issued_at_utc: datetime
    start_utc: datetime
    depths_mm: tuple[float, ...]
    model_initialized_at_utc: datetime | None = None


def _forecast_time(value, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"Forecast {field} needs an ISO timestamp with a UTC offset.") from error
    if parsed.utcoffset() is None:
        raise ValueError(f"Forecast {field} needs an ISO timestamp with a UTC offset.")
    return parsed.astimezone(timezone.utc)


def read_rain_forecast(source: TextIO, area_id: str) -> RainForecast:
    """Read pilot-average accumulations over six contiguous half-hour intervals."""
    forecast = json.load(source)
    if not isinstance(forecast, dict):
        raise ValueError("Expected a rainfall forecast JSON object.")
    if forecast.get("area") != area_id:
        raise ValueError(f"The rainfall forecast must specify area {area_id}.")
    label = forecast.get("source")
    if not isinstance(label, str) or not label.strip():
        raise ValueError("The rainfall forecast needs a source or an illustrative label.")
    issued = _forecast_time(forecast.get("issued_at_utc"), "issued_at_utc")
    initialized = None
    if "model_initialized_at_utc" in forecast:
        initialized = _forecast_time(forecast["model_initialized_at_utc"], "model_initialized_at_utc")
        if initialized > issued:
            raise ValueError("Forecast model initialization must be at or before the issue time.")
    intervals = forecast.get("intervals")
    if not isinstance(intervals, list) or len(intervals) != REPLAY_STEPS:
        raise ValueError(f"Expected {REPLAY_STEPS} half-hour rainfall forecast intervals.")

    times, amounts = [], []
    for index, interval in enumerate(intervals, start=1):
        if not isinstance(interval, dict):
            raise ValueError(f"Forecast interval {index} needs a start time and a rainfall amount.")
        times.append(_forecast_time(interval.get("start_utc"), f"interval {index} start_utc"))
        amount = interval.get("rain_mm")
        try:
            depth = float(amount) if type(amount) in (int, float) else float("nan")
        except OverflowError as error:
            raise ValueError(f"Forecast interval {index} has a rainfall amount too large to use.") from error
        if not isfinite(depth) or depth < 0:
            raise ValueError(f"Forecast interval {index} needs a finite, nonnegative rainfall amount in mm.")
        amounts.append(depth)
    if issued > times[0]:
        raise ValueError("The rainfall forecast issue time must be at or before its first interval.")
    if any(current - previous != timedelta(minutes=STEP_MINUTES)
           for previous, current in zip(times, times[1:])):
        raise ValueError("Forecast intervals must be in order with a 30-minute step and no gaps.")
    return RainForecast(label.strip(), issued, times[0], tuple(amounts), initialized)


def read_imerg_replay(
    source: TextIO, start: datetime, *, area_centre: tuple[float, float] | None = None,
) -> RainReplay:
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
    if area_centre is not None:
        centre_longitude, centre_latitude = area_centre
        half_cell = IMERG_CELL_DEGREES / 2
        if abs(latitude - centre_latitude) > half_cell or abs(longitude - centre_longitude) > half_cell:
            raise ValueError("The selected IMERG cell does not cover the centre of the pilot.")
    return RainReplay(start_utc, latitude, longitude, tuple(samples[time][2] for time in expected))

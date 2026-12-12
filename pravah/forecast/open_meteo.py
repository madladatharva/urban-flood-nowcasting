"""Sample Open-Meteo and compare forecast precipitation without changing hydraulic forcing."""

from datetime import UTC, datetime, timedelta
import json
from math import fsum, isfinite
from urllib.parse import urlencode
from urllib.request import urlopen

from pravah.cities.city_areas import CITY_AREAS
from pravah.forecast.rainfall import REPLAY_STEPS, STEP_MINUTES
from pravah.model.real_terrain import STUDY_AREAS
from pravah.mobility.routing import utc_stamp

API_URL = "https://api.open-meteo.com/v1/forecast"
MODEL_ID = "ecmwf_ifs"
MODEL_LABEL = "ECMWF IFS HRES"
TIMEOUT_SECONDS = 10
MAX_RESPONSE_BYTES = 256 * 1024
STEP = timedelta(minutes=STEP_MINUTES)
HOUR = timedelta(hours=1)
CITY_CENTRES = {key: ((area.bounds[0] + area.bounds[2]) / 2, (area.bounds[1] + area.bounds[3]) / 2)
                for key, area in CITY_AREAS.items()}
LOCATIONS = {**{f"pilot:{key}": study.centre for key, study in STUDY_AREAS.items()},
             **{f"city:{key}": centre for key, centre in CITY_CENTRES.items()}}
LOCATION_LABELS = {**{f"pilot:{key}": study.name + " · Street Lab" for key, study in STUDY_AREAS.items()},
                   **{f"city:{key}": city.label for key, city in CITY_AREAS.items()}}


def parse_hourly(payload, start):
    """Open-Meteo precipitation is the amount in the hour ending at each timestamp."""
    if start.utcoffset() is None or start.minute % STEP_MINUTES or start.second or start.microsecond:
        raise ValueError("Open-Meteo sampling requires a timezone-aware half-hour boundary.")
    start = start.astimezone(UTC)
    try:
        data = payload["hourly"]
        times = data["time"]
        amounts = data["precipitation"]
        units = payload["hourly_units"]["precipitation"]
    except (KeyError, TypeError) as error:
        raise ValueError("Open-Meteo did not provide hourly precipitation.") from error
    if (units != "mm" or not isinstance(times, list) or not isinstance(amounts, list)
            or not times or len(times) != len(amounts) or any(type(time) is not int for time in times)
            or any(end - previous != 3600 for previous, end in zip(times, times[1:]))):
        raise ValueError("Open-Meteo precipitation must use contiguous UTC hours and millimetres.")
    by_end = dict(zip(times, amounts))
    schedule = []
    for i in range(REPLAY_STEPS):
        begins = start + i * STEP
        hour_end = begins.replace(minute=0) + HOUR
        value = by_end.get(int(hour_end.timestamp()))
        if type(value) not in (int, float) or not 0 <= value <= 1000:
            raise ValueError(f"Missing or invalid Open-Meteo rain for the hour ending {utc_stamp(hour_end)}.")
        schedule.append(value * (STEP / HOUR))
    return tuple(schedule)


def fetch_precipitation(locations, start, *, timeout=TIMEOUT_SECONDS):
    """Return available half-hour series for the requested centres under one request."""
    if start.utcoffset() is None:
        raise ValueError("Open-Meteo sampling requires a timezone-aware start.")
    start = start.astimezone(UTC)
    end = start + REPLAY_STEPS * STEP
    options = {
        "latitude": ",".join(str(lat) for lon, lat in locations.values()),
        "longitude": ",".join(str(lon) for lon, lat in locations.values()),
        "hourly": "precipitation", "precipitation_unit": "mm", "timezone": "UTC", "timeformat": "unixtime",
        "models": MODEL_ID,
        "start_date": start.date().isoformat(), "end_date": end.date().isoformat(),
    }
    with urlopen(API_URL + "?" + urlencode(options), timeout=timeout) as response:
        content = response.read(MAX_RESPONSE_BYTES + 1)
    if len(content) > MAX_RESPONSE_BYTES:
        raise ValueError("Open-Meteo response exceeded the size limit.")
    payload = json.loads(content)
    rows = payload if isinstance(payload, list) else [payload]
    if len(rows) != len(locations):
        raise ValueError("Open-Meteo returned the wrong number of locations.")
    result = {}
    for key, row in zip(locations, rows, strict=True):
        try:
            result[key] = parse_hourly(row, start)
        except ValueError:
            continue
    if not result:
        raise ValueError("Open-Meteo did not return any complete forecasts for the selected window.")
    return result


def summarize_ensemble(start, gfs, meteo):
    rows = {}
    for key, (lon, lat) in LOCATIONS.items():
        a, b = (value if value is not None and isfinite(value) and value >= 0 else None
                for value in (gfs.get(key), meteo.get(key)))
        totals = [value for value in (a, b) if value is not None]
        spread = abs(a - b) if len(totals) == 2 else None
        agreement = None if spread is None else "high" if spread <= 2 else "moderate" if spread <= 8 else "divergent"
        rows[key] = {"label": LOCATION_LABELS[key], "longitude": lon, "latitude": lat,
                     "gfs_total_mm": a, "open_meteo_total_mm": b,
                     "spread_mm": spread, "ensemble_mean_mm": fsum(totals) / len(totals) if totals else None,
                     "ensemble_max_mm": max(totals, default=None), "agreement": agreement,
                     "model_count": len(totals)}
    count = sum(row["model_count"] for row in rows.values())
    return {
        "status": "complete" if count == 2 * len(rows) else "partial" if count else "unavailable",
        "window_start_utc": utc_stamp(start), "window_end_utc": utc_stamp(start + REPLAY_STEPS * STEP),
        "locations": rows, "units": "mm", "open_meteo_model": MODEL_LABEL, "providers": {
            "noaa_gfs": "available" if any(row["gfs_total_mm"] is not None for row in rows.values()) else "unavailable",
            "open_meteo": "available" if any(row["open_meteo_total_mm"] is not None for row in rows.values()) else "unavailable",
        },
        "method": "At each centre, compare window totals. Hourly rain is split equally between half-hours. "
                  "High agreement is a spread of 2 mm or less, moderate is over 2 through 8 mm, and divergent is over 8 mm. "
                  f"Open-Meteo supplies {MODEL_LABEL} precipitation. NOAA GFS drives the live flood model.",
    }

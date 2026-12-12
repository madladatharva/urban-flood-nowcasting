"""Compare a three-hour rainfall forecast with NASA IMERG satellite estimates."""

from argparse import ArgumentParser
from datetime import timedelta
import json
from math import fsum
from pathlib import Path
from statistics import mean
from typing import TextIO

from pravah.forecast.rainfall import IMERG_CELL_DEGREES, REPLAY_STEPS, STEP_MINUTES, read_imerg_replay, read_rain_forecast
from pravah.model.real_terrain import STUDY_AREAS


def evaluate_pilot(area_id: str, forecast_file: TextIO, imerg_file: TextIO) -> dict:
    area = STUDY_AREAS[area_id]
    forecast = read_rain_forecast(forecast_file, area_id)
    imerg = read_imerg_replay(imerg_file, forecast.start_utc, area_centre=area.centre)
    intervals = []
    for index, (estimate, reference) in enumerate(zip(forecast.depths_mm, imerg.depths_mm, strict=True)):
        timestamp = forecast.start_utc + timedelta(minutes=index * STEP_MINUTES)
        intervals.append({
            "start_utc": timestamp.isoformat(),
            "forecast_mm": estimate,
            "imerg_mm": reference,
            "difference_mm": estimate - reference,
        })
    forecast_mm = fsum(forecast.depths_mm)
    imerg_mm = fsum(imerg.depths_mm)
    cycle = forecast.model_initialized_at_utc
    return {
        "pilot": area.name,
        "window_start_utc": forecast.start_utc.isoformat(),
        "forecast_source": forecast.source,
        "forecast_issued_at_utc": forecast.issued_at_utc.isoformat(),
        "model_initialized_at_utc": cycle.isoformat() if cycle else None,
        "imerg_cell": {"latitude": imerg.latitude, "longitude": imerg.longitude},
        "forecast_total_mm": forecast_mm,
        "imerg_total_mm": imerg_mm,
        "total_difference_mm": forecast_mm - imerg_mm,
        "mean_absolute_interval_error_mm": mean(abs(interval["difference_mm"]) for interval in intervals),
        "intervals": intervals,
    }


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--forecast-dir", type=Path, required=True, help="Folder of <area>_forecast.json files")
    parser.add_argument(
        "--imerg", nargs=2, action="append", metavar=("AREA", "CSV"), required=True,
        help="IMERG ERDDAP CSV for kurla, pune, or pcmc. Repeat for each pilot to evaluate.",
    )
    args = parser.parse_args()
    results = {}
    for area_id, csv_path in args.imerg:
        if area_id not in STUDY_AREAS or area_id in results:
            parser.error(f"Use a different pilot for each --imerg entry. Invalid or repeated pilot: {area_id}.")
        try:
            with (
                (args.forecast_dir / f"{area_id}_forecast.json").open(encoding="utf-8") as forecast_file,
                Path(csv_path).open(newline="", encoding="utf-8") as imerg_file,
            ):
                results[area_id] = evaluate_pilot(area_id, forecast_file, imerg_file)
        except (OSError, ValueError, OverflowError) as error:
            parser.error(f"{area_id}: {error}")
    if len({result["window_start_utc"] for result in results.values()}) > 1:
        parser.error("Choose one forecast folder with the same start time for every pilot.")
    print(json.dumps({
        "reference": "NASA GPM IMERG Final V07 via NOAA ERDDAP",
        "reference_cell_degrees": IMERG_CELL_DEGREES,
        "interval_minutes": STEP_MINUTES,
        "intervals_per_pilot": REPLAY_STEPS,
        "pilots": results,
    }, indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()

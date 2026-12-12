"""Locations shared by the demo, builders, and browser checks."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = Path("data")
OUTPUTS = Path("outputs")
FORECASTS = OUTPUTS / "forecasts"
CITY_RUNS = OUTPUTS / "cities"
REPLAYS = OUTPUTS / "replays"
REPORTS = OUTPUTS / "reports"
IMERG_PACK = OUTPUTS / "benchmarks" / "imerg_july_2024"


def dataset_path(directory, category, filename):
    """Prefer the grouped dataset while accepting existing flat input directories."""
    grouped = directory / category / filename
    flat = directory / filename
    if not grouped.exists() and flat.is_file():
        return flat
    return grouped

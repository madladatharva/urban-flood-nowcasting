"""Run the grid prototype on a Copernicus elevation crop near Kurla, Mumbai."""

from argparse import ArgumentParser
from pathlib import Path

import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.errors import RasterioError
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform

from grid import simulate_grid

STUDY_CENTRE = (72.8825, 19.0630)  # Longitude, latitude
STUDY_CRS = "EPSG:32643"  # WGS 84 / UTM zone 43N, in metres
CELL_SIZE_M = 30
CELLS_PER_SIDE = 30


def load_study_elevations(source_path: Path):
    """Read a 900 m square, resampled onto equal-area 30 m cells."""
    longitude, latitude = STUDY_CENTRE
    eastings, northings = transform("EPSG:4326", STUDY_CRS, [longitude], [latitude])
    half_width_m = CELL_SIZE_M * CELLS_PER_SIDE / 2
    grid_transform = from_origin(
        eastings[0] - half_width_m,
        northings[0] + half_width_m,
        CELL_SIZE_M,
        CELL_SIZE_M,
    )
    with rasterio.open(source_path) as source:
        if source.count != 1 or source.crs is None:
            raise ValueError("Expected a single-band elevation raster with a coordinate system.")
        with WarpedVRT(
            source,
            crs=STUDY_CRS,
            transform=grid_transform,
            width=CELLS_PER_SIDE,
            height=CELLS_PER_SIDE,
            resampling=Resampling.bilinear,
            dtype="float32",
            nodata=float("nan"),
        ) as study_area:
            elevations = study_area.read(1, masked=True)

    if elevations.count() != elevations.size or not np.isfinite(elevations).all():
        raise ValueError("The elevation tile does not cover the entire study area.")
    return elevations, grid_transform


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--elevation", type=Path, default=Path("data/kurla_copernicus.tif"))
    parser.add_argument("--output", type=Path, default=Path("outputs/kurla_depth.tif"))
    args = parser.parse_args()
    if args.elevation.resolve() == args.output.resolve():
        parser.error("The output path must differ from the input elevation tile.")
    if not args.elevation.is_file():
        parser.error(f"Elevation tile missing at {args.elevation}. See the README to download it.")
    try:
        elevations, grid_transform = load_study_elevations(args.elevation)
    except (RasterioError, ValueError) as error:
        parser.error(str(error))

    steps = simulate_grid(
        elevations.tolist(),
        (12, 8, 0, 0, 0, 0),
        cell_area_m2=CELL_SIZE_M ** 2,
        step_minutes=15,
    )
    final = steps[-1]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        args.output,
        "w",
        driver="GTiff",
        height=elevations.shape[0],
        width=elevations.shape[1],
        count=1,
        dtype="float32",
        crs=STUDY_CRS,
        transform=grid_transform,
        compress="deflate",
    ) as output:
        output.write(np.asarray(final.depth_cm, dtype="float32"), 1)
        output.set_band_description(1, "Simulated water depth after 90 minutes")
        output.set_band_unit(1, "cm")
        output.update_tags(scenario="synthetic rainfall; closed boundary; no drains")

    print(f"Kurla, Mumbai | {CELLS_PER_SIDE} × {CELLS_PER_SIDE} cells at {CELL_SIZE_M} m")
    print(f"Elevation range: {elevations.min():.1f} to {elevations.max():.1f} m")
    print(f"Synthetic rainfall: 20 mm; water stored at 90 min: {final.stored_l:,.0f} L")
    print(f"Wrote final simulated depth in centimetres to {args.output}")


if __name__ == "__main__":
    main()

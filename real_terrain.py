"""Run the grid prototype on a Copernicus elevation crop near Kurla, Mumbai."""

from argparse import ArgumentParser
from dataclasses import asdict
from datetime import datetime, timedelta
import json
from pathlib import Path

import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.errors import RasterioError
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform

from drainage import capacity_grid_lph, read_inlets, read_network
from grid import simulate_grid
from rainfall import STEP_MINUTES, read_imerg_replay

STUDY_CENTRE = (72.8825, 19.0630)  # Longitude, latitude
STUDY_CRS = "EPSG:32643"  # WGS 84 / UTM zone 43N, in metres
CELL_SIZE_M = 30
CELLS_PER_SIDE = 30
DEFAULT_REPLAY_START = "2024-07-07T20:30:00Z"


def study_grid_transform():
    """Define the shared origin and cell size for the Kurla grid."""
    longitude, latitude = STUDY_CENTRE
    eastings, northings = transform("EPSG:4326", STUDY_CRS, [longitude], [latitude])
    half_width_m = CELL_SIZE_M * CELLS_PER_SIDE / 2
    return from_origin(
        eastings[0] - half_width_m,
        northings[0] + half_width_m,
        CELL_SIZE_M,
        CELL_SIZE_M,
    )


def load_study_elevations(source_path: Path):
    """Read a 900 m square, resampled onto equal-area 30 m cells."""
    grid_transform = study_grid_transform()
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
    parser.add_argument("--rainfall", type=Path, help="NOAA ERDDAP CSV of one NASA IMERG cell")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--inlets", type=Path, help="CSV of independent inlet sinks")
    modes.add_argument("--network", type=Path, help="JSON of junctions, pipes and an outfall")
    parser.add_argument("--start-utc", help=f"Replay start time (default: {DEFAULT_REPLAY_START})")
    parser.add_argument("--output", type=Path, help="Path for the resulting GeoTIFF")
    args = parser.parse_args()
    if args.start_utc and not args.rainfall:
        parser.error("--start-utc requires --rainfall.")
    suffix = ("_replay" if args.rainfall else "") + (
        "_network" if args.network else "_drained" if args.inlets else ""
    )
    output_path = args.output or Path(f"outputs/kurla{suffix}_depth.tif")
    inputs = (args.elevation, args.rainfall, args.inlets, args.network)
    if any(path and path.resolve() == output_path.resolve() for path in inputs):
        parser.error("The output path must differ from the input files.")
    if not args.elevation.is_file():
        parser.error(f"Elevation tile missing at {args.elevation}. See the README to download it.")
    replay = None
    inlets = []
    network = None
    rain_mm_per_step = (12, 8, 0, 0, 0, 0)
    step_minutes = 15
    try:
        if args.rainfall:
            start = datetime.fromisoformat(args.start_utc or DEFAULT_REPLAY_START)
            with args.rainfall.open(newline="", encoding="utf-8") as source:
                replay = read_imerg_replay(source, start)
            longitude, latitude = STUDY_CENTRE
            if abs(replay.latitude - latitude) > 0.05 or abs(replay.longitude - longitude) > 0.05:
                raise ValueError("The selected IMERG cell does not cover the centre of the Kurla study area.")
            rain_mm_per_step = replay.depths_mm
            step_minutes = STEP_MINUTES
        elevations, grid_transform = load_study_elevations(args.elevation)
        if args.inlets:
            with args.inlets.open(newline="", encoding="utf-8") as source:
                inlets = read_inlets(
                    source, crs=STUDY_CRS, grid_transform=grid_transform, shape=elevations.shape
                )
        elif args.network:
            with args.network.open(encoding="utf-8") as source:
                network = read_network(
                    source, crs=STUDY_CRS, grid_transform=grid_transform, shape=elevations.shape
                )
    except (OSError, RasterioError, ValueError) as error:
        parser.error(str(error))

    steps = simulate_grid(
        elevations.tolist(),
        rain_mm_per_step,
        cell_area_m2=CELL_SIZE_M ** 2,
        step_minutes=step_minutes,
        drain_capacity_lph=capacity_grid_lph(inlets, elevations.shape) if inlets else None,
        network=network,
    )
    final = steps[-1]
    output_steps = steps if replay else [final]
    drainage_kind = "network" if network else "inlets" if inlets else "none"
    drainage_label = {
        "network": "illustrative pipe network",
        "inlets": "illustrative inlet sinks",
        "none": "no drains",
    }[drainage_kind]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        output_path,
        "w",
        driver="GTiff",
        height=elevations.shape[0],
        width=elevations.shape[1],
        count=len(output_steps),
        dtype="float32",
        crs=STUDY_CRS,
        transform=grid_transform,
        compress="deflate",
    ) as output:
        for band, step in enumerate(output_steps, start=1):
            output.write(np.asarray(step.depth_cm, dtype="float32"), band)
            output.set_band_description(band, f"Simulated water depth after {step.elapsed_minutes:g} minutes")
            output.set_band_unit(band, "cm")
            output.update_tags(
                band, drained_l=step.drained_l, stored_l=step.stored_l,
                network_stored_l=step.network_stored_l, overflow_l=step.overflow_l,
            )
            if replay:
                valid_time = replay.start_utc + timedelta(minutes=step.elapsed_minutes)
                output.update_tags(
                    band, valid_time_utc=valid_time.isoformat(), rainfall_mm=replay.depths_mm[band - 1]
                )
        output.update_tags(
            scenario=("historical satellite rainfall replay" if replay else "synthetic rainfall")
            + f"; closed boundary; {drainage_label}",
            drainage_kind=drainage_kind,
            inlets=json.dumps([asdict(node) for node in (network.junctions if network else inlets)]),
            pipes=json.dumps([asdict(pipe) for pipe in network.pipes] if network else []),
        )
        if replay:
            output.update_tags(
                rainfall_source="NASA GPM IMERG Final V07 via NOAA ERDDAP",
                rainfall_cell_latitude=replay.latitude,
                rainfall_cell_longitude=replay.longitude,
                replay_start_utc=replay.start_utc.isoformat(),
            )

    print(f"Kurla, Mumbai | {CELLS_PER_SIDE} × {CELLS_PER_SIDE} cells at {CELL_SIZE_M} m")
    print(f"Elevation range: {elevations.min():.1f} to {elevations.max():.1f} m")
    if replay:
        print(f"NASA IMERG cell: {replay.latitude:g}° N, {replay.longitude:g}° E")
        print(f"Replay begins at {replay.start_utc.isoformat()}")
        print("Rain by half hour (mm): " + ", ".join(f"{rain:.2f}" for rain in replay.depths_mm))
    rain_label = "Satellite rainfall" if replay else "Synthetic rainfall"
    print(
        f"{rain_label}: {sum(rain_mm_per_step):g} mm;"
        f" water stored at {final.elapsed_minutes:g} min: {final.stored_l:,.0f} L"
    )
    if inlets:
        print(f"{len(inlets)} illustrative inlets removed {sum(step.drained_l for step in steps):,.0f} L.")
    if network:
        print(f"Outfall discharged {sum(step.drained_l for step in steps):,.0f} L.")
        print(f"Junctions returned {sum(step.overflow_l for step in steps):,.0f} L to the surface over the run.")
        print(f"Water still stored in the network: {final.network_stored_l:,.0f} L.")
    print(f"Wrote simulated depth in centimetres to {output_path}")


if __name__ == "__main__":
    main()

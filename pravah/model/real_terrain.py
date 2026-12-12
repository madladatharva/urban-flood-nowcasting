"""Run the grid prototype on a Copernicus elevation crop for a selected pilot."""

from argparse import ArgumentParser
from dataclasses import asdict, dataclass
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

from pravah.model.cell_drivers import DRIVER_SCHEMA_VERSION, driver_path, write_drivers
from pravah.model.drainage import capacity_grid_lph, read_inlets, read_network
from pravah.model.grid import DEFAULT_SUBSTEP_SECONDS, SOLVER_VERSION, simulate_grid
from pravah.model.inflow import read_inflow
from pravah.model.landcover import read_landcover
from pravah.model.outlet import read_outlets
from pravah.forecast.rainfall import STEP_MINUTES, read_imerg_replay, read_rain_forecast
from pravah.paths import DATA, REPLAYS, dataset_path

STUDY_CRS = "EPSG:32643"  # WGS 84 / UTM zone 43N, in metres
CELL_SIZE_M = 30
CELLS_PER_SIDE = 30
DEFAULT_AREA = "kurla"


@dataclass(frozen=True)
class StudyArea:
    name: str
    centre: tuple[float, float]  # Longitude, latitude
    elevation_path: Path
    replay_start_utc: str


STUDY_AREAS = {
    "kurla": StudyArea(
        "Kurla, Mumbai", (72.8825, 19.0630),
        dataset_path(DATA, "terrain", "kurla_copernicus.tif"), "2024-07-07T20:30:00Z",
    ),
    "pune": StudyArea(
        "Sinhagad Road, Pune", (73.8220, 18.4795),
        dataset_path(DATA, "terrain", "pune_region_copernicus.tif"), "2024-07-24T22:00:00Z",
    ),
    "pcmc": StudyArea(
        "Old Sangvi, Pimpri-Chinchwad", (73.8240, 18.5750),
        dataset_path(DATA, "terrain", "pune_region_copernicus.tif"), "2024-07-24T22:00:00Z",
    ),
}
DEFAULT_STUDY_AREA = STUDY_AREAS[DEFAULT_AREA]


def add_area_argument(parser: ArgumentParser) -> None:
    parser.add_argument("--area", choices=STUDY_AREAS, default=DEFAULT_AREA,
                        help="Pilot study area (default: Kurla, Mumbai)")


def study_grid_transform(area: StudyArea = DEFAULT_STUDY_AREA):
    """Define the selected 30 m grid around the pilot centre."""
    longitude, latitude = area.centre
    eastings, northings = transform("EPSG:4326", STUDY_CRS, [longitude], [latitude])
    half_width_m = CELL_SIZE_M * CELLS_PER_SIDE / 2
    return from_origin(
        eastings[0] - half_width_m,
        northings[0] + half_width_m,
        CELL_SIZE_M,
        CELL_SIZE_M,
    )


def load_study_elevations(source_path: Path, area: StudyArea = DEFAULT_STUDY_AREA):
    """Read the selected 900 m square, resampled onto 30 m cells."""
    grid_transform = study_grid_transform(area)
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
    add_area_argument(parser)
    parser.add_argument("--elevation", type=Path, help="Override the elevation tile for this pilot")
    parser.add_argument("--roads", type=Path, help="Override the OSM map extract used for land cover")
    parser.add_argument("--substep-seconds", type=float, default=DEFAULT_SUBSTEP_SECONDS,
                        help="Maximum Manning flow step in seconds (default: 60)")
    rainfall_inputs = parser.add_mutually_exclusive_group()
    rainfall_inputs.add_argument("--rainfall", type=Path, help="Historical NASA IMERG CSV")
    rainfall_inputs.add_argument("--forecast", type=Path, help="JSON with six half-hour forecast rain amounts")
    parser.add_argument("--inflow", type=Path, help="JSON of prescribed upstream flows for the replay")
    parser.add_argument("--outlets", type=Path, help="JSON of downstream surface outlets")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--inlets", type=Path, help="CSV of independent inlet sinks")
    modes.add_argument("--network", type=Path, help="JSON of junctions, pipes and an outfall")
    parser.add_argument("--block-outfalls", action="store_true", help="Set all outfall capacities to zero")
    parser.add_argument("--start-utc", help="Override the historical replay start for this pilot")
    parser.add_argument("--output", type=Path, help="Path for the resulting GeoTIFF")
    args = parser.parse_args()
    if args.start_utc and not args.rainfall:
        parser.error("--start-utc requires --rainfall.")
    if args.block_outfalls and not args.network:
        parser.error("--block-outfalls requires --network.")
    if args.inflow and not (args.rainfall or args.forecast):
        parser.error("--inflow requires --rainfall or --forecast to define the intervals.")
    area = STUDY_AREAS[args.area]
    elevation_path = args.elevation or area.elevation_path
    default_roads = dataset_path(DATA, "roads", f"{args.area}_osm_map.json")
    roads_path = args.roads or (default_roads if default_roads.exists() else None)
    suffix = (
        ("_forecast" if args.forecast else "_replay" if args.rainfall else "")
        + ("_inflow" if args.inflow else "")
        + ("_outlets" if args.outlets else "")
        + ("_network" if args.network else "_drained" if args.inlets else "")
        + ("_blocked" if args.block_outfalls else "")
    )
    output_path = args.output or REPLAYS / f"{args.area}{suffix}_depth.tif"
    inputs = (elevation_path, roads_path, args.rainfall, args.forecast,
              args.inflow, args.outlets, args.inlets, args.network)
    products = {output_path.resolve(), driver_path(output_path).resolve()}
    if len(products) != 2 or any(path and path.resolve() in products for path in inputs):
        parser.error("The output path must differ from the input files.")
    if not elevation_path.is_file():
        parser.error(f"Elevation tile missing at {elevation_path}. See the README to download it.")
    replay = None
    forecast = None
    inlets = []
    network = None
    inflow_source, boundary_inflows = None, ()
    outlet_source, boundary_outlets = None, ()
    rain_mm_per_step = (12, 8, 0, 0, 0, 0)
    step_minutes = 15
    try:
        if args.rainfall:
            start = datetime.fromisoformat(args.start_utc or area.replay_start_utc)
            with args.rainfall.open(newline="", encoding="utf-8") as source:
                replay = read_imerg_replay(source, start, area_centre=area.centre)
        elif args.forecast:
            with args.forecast.open(encoding="utf-8") as source:
                forecast = read_rain_forecast(source, args.area)
        timed_rain = forecast or replay
        if timed_rain:
            rain_mm_per_step = timed_rain.depths_mm
            step_minutes = STEP_MINUTES
        elevations, grid_transform = load_study_elevations(elevation_path, area)
        surface = {}
        landcover_source = "Fully impervious fallback"
        if roads_path:
            with roads_path.open(encoding="utf-8") as source:
                landcover = read_landcover(source, crs=STUDY_CRS, grid_transform=grid_transform, shape=elevations.shape)
            surface = vars(landcover)
            landcover_source = f"OpenStreetMap land-cover estimates ({roads_path.name})"
        if args.inflow:
            with args.inflow.open(encoding="utf-8") as source:
                inflow_source, boundary_inflows = read_inflow(
                    source, start_utc=timed_rain.start_utc, crs=STUDY_CRS,
                    grid_transform=grid_transform, shape=elevations.shape,
                )
        if args.outlets:
            with args.outlets.open(encoding="utf-8") as source:
                outlet_source, boundary_outlets = read_outlets(
                    source, crs=STUDY_CRS, grid_transform=grid_transform, shape=elevations.shape,
                )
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
            if args.block_outfalls:
                network = network.with_blocked_outfalls()
        steps = simulate_grid(
            elevations,
            rain_mm_per_step,
            cell_area_m2=CELL_SIZE_M ** 2,
            step_minutes=step_minutes,
            drain_capacity_lph=capacity_grid_lph(inlets, elevations.shape) if inlets else None,
            network=network,
            boundary_inflows=boundary_inflows,
            boundary_outlets=boundary_outlets,
            substep_seconds=args.substep_seconds,
            **surface,
        )
    except (OSError, RasterioError, ValueError) as error:
        parser.error(str(error))

    final = steps[-1]
    output_steps = steps if timed_rain else [final]
    valid_times = [
        (timed_rain.start_utc + timedelta(minutes=step.elapsed_minutes)).isoformat() if timed_rain else None
        for step in steps
    ]
    run_label = (
        "rainfall forecast scenario" if forecast else
        "historical satellite rainfall replay" if replay else "synthetic rainfall"
    )
    drainage_kind = "network" if network else "inlets" if inlets else "none"
    drainage_label = {
        "network": "illustrative pipe network with blocked outfalls" if args.block_outfalls else "illustrative pipe network",
        "inlets": "illustrative inlet sinks",
        "none": "no drains",
    }[drainage_kind]
    boundary_labels = []
    if inflow_source:
        boundary_labels.append("upstream inflow")
    if outlet_source:
        boundary_labels.append("downstream surface outlet")
    elif inflow_source:
        boundary_labels.append("no surface outlet")
    boundary_label = "; ".join(boundary_labels) or "closed boundary"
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
                band, rain_l=step.rain_l, upstream_l=step.upstream_l, downstream_l=step.downstream_l,
                drained_l=step.drained_l, stored_l=step.stored_l,
                network_stored_l=step.network_stored_l, overflow_l=step.overflow_l,
                infiltrated_litres=step.infiltrated_litres, balance_error_l=step.balance_error_l,
                pump_discharge_litres=step.pump_discharge_litres,
            )
            if timed_rain:
                output.update_tags(
                    band, valid_time_utc=valid_times[band - 1], rainfall_mm=timed_rain.depths_mm[band - 1]
                )
        output.update_tags(
            study_area=area.name,
            study_area_id=args.area,
            scenario=f"{run_label}; {boundary_label}; {drainage_label}",
            drainage_kind=drainage_kind,
            inlets=json.dumps([asdict(node) for node in (network.junctions if network else inlets)]),
            pipes=json.dumps([asdict(pipe) for pipe in network.pipes] if network else []),
            solver_version=SOLVER_VERSION,
            driver_schema_version=DRIVER_SCHEMA_VERSION,
            substep_seconds=args.substep_seconds,
            landcover_source=landcover_source,
        )
        if inflow_source:
            output.update_tags(
                upstream_inflow_source=inflow_source,
                upstream_inflow_entries=json.dumps([asdict(entry) for entry in boundary_inflows]),
            )
        if outlet_source:
            output.update_tags(
                downstream_outlet_source=outlet_source,
                downstream_outlets=json.dumps([asdict(outlet) for outlet in boundary_outlets]),
            )
        if timed_rain:
            output.update_tags(replay_start_utc=timed_rain.start_utc.isoformat())
        if forecast:
            output.update_tags(
                rainfall_source=forecast.source,
                forecast_issued_at_utc=forecast.issued_at_utc.isoformat(),
            )
            if forecast.model_initialized_at_utc:
                output.update_tags(model_initialized_at_utc=forecast.model_initialized_at_utc.isoformat())
        elif replay:
            output.update_tags(
                rainfall_source="NASA GPM IMERG Final V07 via NOAA ERDDAP",
                rainfall_cell_latitude=replay.latitude,
                rainfall_cell_longitude=replay.longitude,
            )

    write_drivers(output_path, elevations.shape, steps, valid_times)
    print(f"{area.name} | {CELLS_PER_SIDE} × {CELLS_PER_SIDE} cells at {CELL_SIZE_M} m")
    print(f"Elevation range: {elevations.min():.1f} to {elevations.max():.1f} m")
    if forecast:
        print(f"Rainfall forecast issued at {forecast.issued_at_utc.isoformat()}. {forecast.source}")
        print(f"Forecast window starts at {forecast.start_utc.isoformat()}.")
    elif replay:
        print(f"NASA IMERG cell: {replay.latitude:g}° N, {replay.longitude:g}° E")
        print(f"Replay begins at {replay.start_utc.isoformat()}")
    if timed_rain:
        print("Rain by half hour (mm): " + ", ".join(f"{rain:.2f}" for rain in timed_rain.depths_mm))
    rain_label = "Forecast rainfall" if forecast else "Satellite rainfall" if replay else "Synthetic rainfall"
    print(
        f"{rain_label}: {sum(rain_mm_per_step):g} mm;"
        f" water stored at {final.elapsed_minutes:g} min: {final.stored_l:,.0f} L"
    )
    if inflow_source:
        print(f"Upstream inflow: {sum(step.upstream_l for step in steps):,.0f} L. {inflow_source}")
    if outlet_source:
        print(f"Downstream discharge: {sum(step.downstream_l for step in steps):,.0f} L. {outlet_source}")
    if inlets:
        print(f"{len(inlets)} illustrative inlets removed {sum(step.drained_l for step in steps):,.0f} L.")
    if network:
        print(f"Outfall discharged {sum(step.drained_l for step in steps):,.0f} L.")
        print(f"Junctions returned {sum(step.overflow_l for step in steps):,.0f} L to the surface over the run.")
        print(f"Water still stored in the network: {final.network_stored_l:,.0f} L.")
    print(f"Infiltrated: {sum(step.infiltrated_litres for step in steps):,.0f} L. {landcover_source}.")
    print(f"Wrote simulated depth in centimetres to {output_path}")


if __name__ == "__main__":
    main()

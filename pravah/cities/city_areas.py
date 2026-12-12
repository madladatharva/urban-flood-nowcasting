"""Projected macro domains and coast treatment for the three city views."""

from collections import deque
import csv
from contextlib import ExitStack
from dataclasses import dataclass
from math import ceil, floor
from pathlib import Path

import numpy as np
import rasterio
from rasterio.merge import merge
from rasterio.transform import array_bounds, from_origin
from rasterio.warp import Resampling, reproject, transform, transform_bounds
from pravah.paths import ROOT, dataset_path

CITY_CRS = "EPSG:32643"
WGS84 = "EPSG:4326"
CATALOG = ROOT / "examples" / "city_localities.csv"


@dataclass(frozen=True)
class CityArea:
    id: str
    label: str
    bounds: tuple[float, float, float, float]  # west, south, east, north
    cell_size_m: int
    dem_files: tuple[str, ...]
    pilot: str

    @property
    def key(self):
        return self.id.removesuffix("_city")

    @property
    def bbox(self):
        west, south, east, north = self.bounds
        return south, west, north, east


CITY_AREAS = {
    city.key: city for city in (
        CityArea("mumbai_city", "Mumbai · Full BMC", (72.77, 18.89, 72.99, 19.27), 250,
                 ("kurla_copernicus.tif", "mumbai_south_copernicus.tif"), "kurla"),
        CityArea("pune_city", "Pune · Full PMC", (73.76, 18.43, 73.97, 18.61), 200,
                 ("pune_region_copernicus.tif",), "pune"),
        CityArea("pcmc_city", "PCMC · Full Pimpri-Chinchwad", (73.72, 18.56, 73.89, 18.70), 200,
                 ("pune_region_copernicus.tif",), "pcmc"),
    )
}


@dataclass(frozen=True)
class Locality:
    id: str
    name: str
    lat: float
    lon: float
    kind: str
    source: str
    category: str = "locality"
    zone: str = "Unassigned"


def load_localities(area, path=CATALOG):
    with path.open(newline="", encoding="utf-8") as stream:
        return tuple(Locality(row["id"], row["name"], float(row["lat"]), float(row["lon"]),
                              row["kind"], row["source"], row.get("category") or "locality",
                              row.get("zone") or "Unassigned")
                     for row in csv.DictReader(stream) if row["city"] == area.key)


def city_grid(area):
    west, south, east, north = transform_bounds(WGS84, CITY_CRS, *area.bounds)
    size = area.cell_size_m
    left, bottom, right, top = (floor(west / size), floor(south / size), ceil(east / size), ceil(north / size))
    return (top - bottom, right - left), from_origin(left * size, top * size, size, size)


def coastal_mask(elevation, valid=None, *, maximum_m=0.05):
    """Only flood-fill valid low pixels reachable through orthogonal edges."""
    low = np.isfinite(elevation) & (elevation <= maximum_m)
    if valid is not None:
        low &= valid
    rows, cols = low.shape
    sea = np.zeros_like(low)
    queue = deque()

    def visit(row, col):
        if low[row, col] and not sea[row, col]:
            sea[row, col] = True
            queue.append((row, col))

    for row in range(rows):
        visit(row, 0)
        visit(row, cols - 1)
    for col in range(cols):
        visit(0, col)
        visit(rows - 1, col)
    while queue:
        row, col = queue.popleft()
        for y, x in ((row - 1, col), (row + 1, col), (row, col - 1), (row, col + 1)):
            if 0 <= y < rows and 0 <= x < cols:
                visit(y, x)
    return sea


@dataclass(frozen=True)
class CityTerrain:
    area: CityArea
    elevation: np.ndarray
    valid: np.ndarray
    sea: np.ndarray
    affine: object
    warnings: tuple[str, ...] = ()

    @property
    def land(self):
        return self.valid & ~self.sea

    def lonlat(self):
        y, x = np.indices(self.elevation.shape, dtype=float) + 0.5
        lon, lat = transform(CITY_CRS, WGS84, self.affine.c + self.affine.a * x.ravel(),
                             self.affine.f + self.affine.e * y.ravel())
        return np.asarray(lon).reshape(x.shape), np.asarray(lat).reshape(y.shape)

    def point(self, lat, lon):
        east, north = transform(WGS84, CITY_CRS, [lon], [lat])
        return (~self.affine) @ (east[0], north[0])


def load_city_terrain(area, data_dir=Path("data"), *, grid=None):
    paths = [dataset_path(data_dir, "terrain", name) for name in area.dem_files]
    if not paths[0].is_file():
        raise FileNotFoundError(f"Missing primary DEM tile {paths[0]}. Run city_data.py.")
    missing = [path.name for path in paths[1:] if not path.is_file()]
    warnings = tuple(f"Missing {name}. Southern or uncovered cells are excluded; this run has partial DEM coverage."
                     for name in missing)
    shape, affine = city_grid(area) if grid is None else grid
    elevation = np.full(shape, np.nan, dtype=np.float64)
    with ExitStack() as stack:
        sources = [stack.enter_context(rasterio.open(path)) for path in paths if path.is_file()]
        first = sources[0]
        if len(sources) > 1:
            source_bounds = (transform_bounds(WGS84, first.crs, *area.bounds) if grid is None else
                             transform_bounds(CITY_CRS, first.crs, *array_bounds(*shape, affine)))
            left, bottom, right, top = source_bounds
            margin = 3 * max(first.res)
            stitched, source_affine = merge(sources, bounds=(left-margin, bottom-margin, right+margin, top+margin),
                                            nodata=np.nan, dtype="float32")
            source, nodata = stitched[0], np.nan
        else:
            source, source_affine, nodata = rasterio.band(first, 1), first.transform, first.nodata
        reproject(source, elevation, src_transform=source_affine, src_crs=first.crs, src_nodata=nodata,
                  dst_transform=affine, dst_crs=CITY_CRS, dst_nodata=np.nan, resampling=Resampling.average)
    valid = np.isfinite(elevation)
    if not valid.any():
        raise ValueError(f"No DEM data overlaps {area.label}.")
    sea = coastal_mask(elevation, valid) if area.key == "mumbai" else np.zeros_like(valid)
    return CityTerrain(area, elevation, valid, sea, affine, warnings)

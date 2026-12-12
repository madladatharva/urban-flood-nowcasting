"""Check micro-zoom geometry, DEM tile selection, validation and water budgets."""

from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import numpy as np
import rasterio
from rasterio.transform import from_origin

from pravah.cities.city_areas import CITY_AREAS, CityTerrain, Locality, city_grid
from pravah.cities.micro_zoom import _clip_segment, micro_zoom


SITES = {
    "colaba": ("mumbai", 18.915091, 72.8259691),
    "andheri_subway": ("mumbai", 19.1275754, 72.8472064),
    "baner": ("pune", 18.5589937, 73.7845232),
    "wakad": ("pcmc", 18.6022495, 73.7644454),
}


def city_with_dem(site, data_dir, *, ocean=False):
    key, lat, lon = SITES[site]
    area = CITY_AREAS[key]
    if key == "mumbai":
        tiles = [("kurla_copernicus.tif", 19.3, 11), ("mumbai_south_copernicus.tif", 19.0, 5)]
        left, width, height = 72.7, 400, 300
    else:
        tiles = [("pune_region_copernicus.tif", 18.71, 9)]
        left, width, height = 73.70, 300, 300
    for name, top, value in tiles:
        with rasterio.open(data_dir / name, "w", driver="GTiff", width=width, height=height,
                           count=1, crs="EPSG:4326", transform=from_origin(left, top, .001, .001),
                           dtype="float32") as dem:
            dem.write(np.full((height, width), 0 if ocean else value, dtype=np.float32), 1)
    shape, affine = city_grid(area)
    terrain = CityTerrain(area, np.ones(shape), np.ones(shape, dtype=bool), np.zeros(shape, dtype=bool), affine)
    col, row = terrain.point(lat, lon)
    site_record = Locality(site, site.replace("_", " ").title(), lat, lon, "locality", "fixture")
    times = tuple(datetime.fromisoformat("2024-07-24T22:30:00+00:00") + i * timedelta(minutes=30) for i in range(6))
    frames = np.full((6, *shape), 4.)
    baseline = SimpleNamespace(run=SimpleNamespace(depth_cm=frames), rainfall=np.full(frames.shape, 12.))
    scaled = SimpleNamespace(run=SimpleNamespace(depth_cm=frames * 2), rainfall=baseline.rainfall * 2)

    def select(query):
        if query["sim_id"] not in (None, "scaled"):
            raise LookupError("Unknown sim")
        return (scaled if query["sim_id"] else baseline), -1

    routing = SimpleNamespace(
        mapped_roads=((77, "Test Road", "primary", False, [(col - 5, row), (col, row), (col + 5, row)]),),
        mapped_facilities=(SimpleNamespace(id="node/123", name="Test hospital", kind="hospital",
                                           lat=lat, lon=lon, point=(col, row)),),
        cell=lambda point: int(point[1]) * shape[1] + int(point[0]),
    )
    return SimpleNamespace(terrain=terrain, routing=routing, localities={site: site_record}, times=times,
                           select=select, metadata={}, data_dir=data_dir)


class MicroZoomTests(unittest.TestCase):
    def test_four_locations_use_the_correct_local_elevation(self):
        for site, expected in (("colaba", 5), ("andheri_subway", 11), ("baner", 9), ("wakad", 9)):
            with self.subTest(site=site), TemporaryDirectory() as temporary:
                city = city_with_dem(site, Path(temporary))
                output = micro_zoom(city, {"locality_id": site})
                self.assertEqual((output["rows"], output["cols"], output["cell_size_m"]), (30, 30, 30))
                self.assertEqual(set(output["elevation_m"]), {expected})
                self.assertEqual(len(output["frames"]), 6)
                self.assertEqual(len(output["frames"][0]["depth_cm_row_major"]), 900)
                self.assertEqual(output["comparison_to_macro"]["macro_cell_depth_cm"], 4)
                self.assertTrue(all(abs(frame["water_balance"]["balance_error_litres"]) < 1e-6
                                    for frame in output["frames"]))
                points = output["clipped_roads"][0]["polylines"][0]
                self.assertEqual((points[0][0], points[-1][0]), (0, 30))
                self.assertEqual(output["nearby_facilities"][0]["grid_point"], [15, 15])
                self.assertEqual(output["nearby_facilities"][0]["category"], "hospital")

    def test_zoom_uses_selected_forcing_and_pump_water_is_accounted_for(self):
        with TemporaryDirectory() as temporary:
            city = city_with_dem("baner", Path(temporary))
            result = micro_zoom(city, {"locality_id": "baner", "sim_id": "scaled", "rainfall_multiplier": .5,
                                     "pumps": [{"row": 15, "col": 15, "capacity_l_per_s": 2}]})
            self.assertEqual(result["frames"][0]["rainfall_mm"], 12)
            self.assertEqual(result["comparison_to_macro"]["macro_cell_depth_cm"], 8)
            self.assertGreater(result["frames"][0]["water_balance"]["pump_discharge_litres"], 0)
            self.assertLess(abs(result["frames"][-1]["water_balance"]["balance_error_litres"]), 1e-6)

    def test_ocean_and_bad_input(self):
        with TemporaryDirectory() as temporary:
            city = city_with_dem("colaba", Path(temporary), ocean=True)
            with self.assertRaisesRegex(ValueError, "open water"):
                micro_zoom(city, {"locality_id": "colaba"})
            with self.assertRaisesRegex(ValueError, "outside"):
                micro_zoom(city, {"lat": 25, "lon": 72})
            with self.assertRaisesRegex(ValueError, "up to four"):
                micro_zoom(city, {"locality_id": "colaba", "pumps": [{}] * 5})
            with self.assertRaises(LookupError):
                micro_zoom(city, {"locality_id": "unknown"})

    def test_clipping_rejects_lines_that_miss_the_square(self):
        self.assertIsNone(_clip_segment((-4, 31), (35, 33)))
        self.assertEqual(_clip_segment((-10, 15), (40, 15)), ((0, 15), (30, 15)))


if __name__ == "__main__":
    unittest.main()

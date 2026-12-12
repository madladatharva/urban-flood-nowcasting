"""Check city grids, ocean connectivity and the boundary between DEM tiles."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import rasterio
from rasterio.transform import from_origin

from pravah.cities.city_areas import CITY_AREAS, coastal_mask, load_city_terrain


class CityAreaTests(unittest.TestCase):
    def test_boundary_connected_water_does_not_swallow_inland_basins(self):
        elevation = np.full((6, 8), 3.)
        elevation[:, 0] = 0
        elevation[2, 1:3] = [0.03, -1]
        elevation[3, 3] = 0  # Touches the channel at a corner only.
        elevation[2:4, 5:7] = -4
        elevation[4, 1] = np.nan
        elevation[4, 2] = 0
        sea = coastal_mask(elevation)
        self.assertTrue(sea[:, 0].all())
        self.assertTrue(sea[2, 2])
        self.assertFalse(sea[3, 3])
        self.assertFalse(sea[2, 5])
        self.assertFalse(sea[4, 2])

    def test_stitches_both_mumbai_tiles_and_falls_back_with_no_data(self):
        area = CITY_AREAS["mumbai"]
        with TemporaryDirectory() as directory:
            data = Path(directory)
            north, south = (data / name for name in area.dem_files)
            for path, top, height in ((north, 19.5, 20), (south, 19.0, 12)):
                with rasterio.open(path, "w", driver="GTiff", crs="EPSG:4326", width=400, height=500,
                                   count=1, dtype="float32", transform=from_origin(72.70, top, 0.001, 0.001)) as tile:
                    tile.write(np.full((500, 400), height, dtype=np.float32), 1)
            terrain = load_city_terrain(area, data)
            bx, by = terrain.point(19.229, 72.857)
            cx, cy = terrain.point(18.9065, 72.8147)
            self.assertEqual(terrain.elevation[int(by), int(bx)], 20)
            self.assertEqual(terrain.elevation[int(cy), int(cx)], 12)
            self.assertFalse(terrain.warnings)
            south.unlink()
            partial = load_city_terrain(area, data)
            self.assertFalse(partial.valid[int(cy), int(cx)])
            self.assertTrue(partial.land[int(by), int(bx)])
            self.assertIn(south.name, partial.warnings[0])


if __name__ == "__main__":
    unittest.main()

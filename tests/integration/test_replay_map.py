from datetime import datetime, timedelta
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import rasterio
from rasterio.transform import xy
from rasterio.warp import transform

from pravah.model.real_terrain import DEFAULT_STUDY_AREA, STUDY_CRS, study_grid_transform
from pravah.server.replay_map import map_data, render_map_html
from pravah.server.route_server import load_route_replay, render_route_viewer


class ReplayMapTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dem = self.root / "elevation.tif"
        self.depth = self.root / "depth.tif"
        self.roads = self.root / "roads.json"
        self.affine = study_grid_transform()
        raster = {"driver":"GTiff", "dtype":"float32", "width":30, "height":30, "crs":STUDY_CRS,
                  "transform":self.affine}
        with rasterio.open(self.dem, "w", count=1, **raster) as source:
            source.write(np.full((30, 30), 3, dtype="float32"), 1)
        start = datetime.fromisoformat("2024-07-24T22:00:00Z")
        with rasterio.open(self.depth, "w", count=6, **raster) as source:
            source.update_tags(replay_start_utc=start.isoformat(), rainfall_source="Test forecast",
                               forecast_issued_at_utc=start.isoformat())
            for band in source.indexes:
                source.write(np.full((30, 30), band, dtype="float32"), band)
                source.set_band_unit(band, "cm")
                source.update_tags(band, valid_time_utc=(start + timedelta(minutes=30 * band)).isoformat(), rainfall_mm=3)

        points = [(4.5, 8.5), (12.4, 8.5), (25.5, 8.5), (5.2, 6.8)]
        east, north = xy(self.affine, [p[1] for p in points], [p[0] for p in points], offset="ul")
        lon, lat = transform(STUDY_CRS, "EPSG:4326", east, north)
        nodes = [{"type":"node", "id":idx, "lon":x, "lat":y} for idx, (x, y) in enumerate(zip(lon,lat),1)]
        nodes[-1]["tags"] = {"amenity":"hospital", "name":"Pilot Hospital"}
        nodes.append({"type":"way","id":8,"nodes":[1,2,3],"tags":{"highway":"primary","name":"Main Road"}})
        self.roads.write_text(json.dumps({"elements":nodes}))

    def payload(self, html):
        return json.loads(re.search(r'<script id="replay-data" type="application/json">(.+?)</script>', html).group(1))

    def assert_common_assets(self, page):
        for marker in ("function createPilotMap", "function rainfallChart", "function depthChart",
                       'id="municipal-workspace"', 'id="citizen-workspace"'):
            self.assertIn(marker, page)
        self.assertNotIn("<script src=", page)
        self.assertNotIn("__VIEWER_ASSETS__", page)

    def test_bounds_and_compact_labels_in_standalone_export(self):
        data = map_data(self.dem, self.depth, roads_path=self.roads)
        bounds = data["wgs84_bounds"]
        self.assertEqual(set(bounds["corners"]), {"nw","ne","sw","se"})
        self.assertGreater(bounds["north"] - bounds["south"], 0.008)
        self.assertLess(bounds["east"] - bounds["west"], 0.01)
        self.assertEqual({item["name"] for item in data["map_labels"]}, {"Pilot Hospital", "Main Road"})
        self.assertEqual({item["kind"] for item in data["map_labels"]}, {"medical", "street"})
        page = render_map_html(data)
        self.assert_common_assets(page)
        payload = self.payload(page)
        self.assertIn("advisories", payload["offline_advisories"]["baseline"][0])
        self.assertNotIn("live_routes", payload)

    def test_grouped_server_render_keeps_labels_assets_and_scoped_api(self):
        replay = load_route_replay(self.roads, self.depth, None, area=DEFAULT_STUDY_AREA, elevation=self.dem)
        page = render_route_viewer(
            "kurla", replay, self.roads, self.depth, elevation=self.dem,
            pilot_links={"/pilots/kurla/":"Mumbai","/pilots/pune/":"Pune","/pilots/pcmc/":"PCMC"},
        ).decode()
        self.assert_common_assets(page)
        self.assertIn(" · Kurla", page)
        payload = self.payload(page)
        self.assertTrue(payload["map_labels"])
        self.assertIn("wgs84_bounds", payload)
        self.assertEqual(payload["route_api"], "/pilots/kurla/api/v1/")
        self.assertNotIn("offline_advisories", payload)


if __name__ == "__main__":
    unittest.main()

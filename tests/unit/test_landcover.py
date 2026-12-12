"""Land-cover classification uses actual OSM tag and geometry shapes."""

from io import StringIO
import json
import unittest

from rasterio.transform import from_origin
from rasterio.warp import transform

from pravah.model.landcover import GREEN, PAVED, URBAN, read_landcover


class LandCoverTests(unittest.TestCase):
    def setUp(self):
        self.elements = []
        self.crs = "EPSG:32643"
        self.origin = (277000, 2109000)
        self.grid_transform = from_origin(*self.origin, 30, 30)

    def way(self, coords, tags=None, *, closed=False):
        xs, ys = zip(*[(self.origin[0] + x, self.origin[1] - y) for x, y in coords])
        lon, lat = transform(self.crs, "EPSG:4326", xs, ys)
        refs = []
        for x, y in zip(lon, lat):
            node_id = len(self.elements) + 1
            refs.append(node_id)
            self.elements.append({"type": "node", "id": node_id, "lon": x, "lat": y})
        if closed:
            refs.append(refs[0])
        way_id = len(self.elements) + 1
        self.elements.append({"type": "way", "id": way_id, "nodes": refs, "tags": tags or {}})
        return way_id

    def cover(self, shape):
        source = StringIO(json.dumps({"elements": self.elements}))
        return read_landcover(source, crs=self.crs, grid_transform=self.grid_transform, shape=shape)

    def test_building_park_and_unclassified_cells_have_distinct_parameters(self):
        self.way([(0, 0), (30, 0), (30, 30), (0, 30)], {"building": "apartments"}, closed=True)
        self.way([(30, 0), (60, 0), (60, 30), (30, 30)], {"leisure": "park"}, closed=True)
        cover = self.cover((1, 3))
        for index, expected in enumerate((PAVED, GREEN, URBAN)):
            actual = (cover.impervious_fraction[0, index], cover.manning_n[0, index],
                      cover.infiltration_rate_mm_per_hr[0, index])
            for value, target in zip(actual, expected):
                self.assertAlmostEqual(value, target)

    def test_ground_roads_and_railways_use_width_and_separate_levels_are_skipped(self):
        for start, tags in (
            (0, {"highway": "primary", "width": "10"}),
            (30, {"railway": "rail"}),
            (60, {"highway": "motorway", "bridge": "yes"}),
        ):
            self.way([(start + 5, 15), (start + 25, 15)], tags)
        hard_road, railway, bridge = self.cover((1, 3)).impervious_fraction[0]
        self.assertGreater(hard_road, railway)
        self.assertGreater(railway, bridge)
        self.assertAlmostEqual(bridge, URBAN[0])
        self.assertLess(hard_road, PAVED[0])

    def test_multipolygon_hole_leaves_background_unless_a_building_covers_it(self):
        shell = self.way([(0, 0), (90, 0), (90, 30), (0, 30)], closed=True)
        hole = self.way([(30, 0), (60, 0), (60, 30), (30, 30)], closed=True)
        self.elements.append({
            "id": 999, "type": "relation", "tags": {"type": "multipolygon", "landuse": "meadow"},
            "members": [{"type": "way", "ref": shell, "role": "outer"},
                        {"type": "way", "ref": hole, "role": "inner"}],
        })
        # This building occupies half of the western green cell.
        self.way([(0, 0), (15, 0), (15, 30), (0, 30)], {"building": "yes"}, closed=True)
        fractions = self.cover((1, 3)).impervious_fraction[0]
        self.assertAlmostEqual(fractions[0], (PAVED[0] + GREEN[0]) / 2)
        self.assertAlmostEqual(fractions[1], URBAN[0])
        self.assertAlmostEqual(fractions[2], GREEN[0])


if __name__ == "__main__":
    unittest.main()

from math import floor
import unittest

from rasterio.transform import from_origin, xy
from rasterio.warp import transform

from pravah.mobility.routing import Edge, RoadGraph
from pravah.mobility.shelters import extract_facilities, high_ground_points


class SheltersTests(unittest.TestCase):
    def setUp(self):
        self.crs = "EPSG:32643"
        self.grid = from_origin(277000, 2109000, 30, 30)
        self.spatial = {"crs": self.crs, "grid_transform": self.grid}
        self.elevations = [[12.0] * 24 for _ in range(3)]
        self.graph = RoadGraph(
            {1: (0.5, 1.5), 2: (1.5, 1.5), 3: (7.5, 1.5), 4: (13.5, 1.5), 5: (19.5, 1.5),
             6: (23.5, 1.5)},
            {1: [Edge(node, 30, ()) for node in (2, 3, 4, 5)]},
            {2: ("Test Road",), 3: ("Park Lane",)},
        )

    def node(self, id_, column, row, **tags):
        x, y = xy(self.grid, row, column, offset="ul")
        lon, lat = transform(self.crs, "EPSG:4326", [x], [y])
        return {"type": "node", "id": id_, "lon": lon[0], "lat": lat[0], "tags": tags}

    def test_extracts_nodes_and_centroid_with_eligible_snapping_and_deduplication(self):
        elements = [
            self.node(10, 1.6, 1.5, amenity="hospital", name="City Hospital"),
            self.node(11, 1.7, 1.5, healthcare="hospital", name=" city  hospital "),
            self.node(12, 5.2, 1.5, healthcare="clinic"),
            self.node(13, 13.5, 1.5, railway="station", name="Central"),
            self.node(14, 23.9, 1.5, amenity="fire_station", name="Too far"),
            self.node(15, -0.1, 0.1, amenity="school"),
            self.node(20, 18.5, 0.5), self.node(21, 20.5, 0.5),
            self.node(22, 20.5, 2.5), self.node(23, 18.5, 2.5),
            {"type": "way", "id": 30, "nodes": [20, 21, 22, 23, 20],
             "tags": {"amenity": "school", "name": "City School"}},
            {"type": "way", "id": 31, "nodes": [20, 99],
             "tags": {"amenity": "school", "name": "Incomplete"}},
        ]
        result = extract_facilities({"elements": elements}, self.elevations, self.graph, **self.spatial)
        by_id = {site.id: site for site in result}
        self.assertEqual(set(by_id), {"node/10", "node/12", "node/13", "way/30"})
        self.assertEqual(by_id["node/10"].category, "medical")
        self.assertEqual(by_id["node/12"].name, "Clinic near Park Lane")
        self.assertEqual(by_id["node/13"].category, "transit")
        school = by_id["way/30"]
        self.assertEqual((school.category, school.osm_type, school.node_id), ("shelter", "way", 5))
        self.assertEqual((school.row, school.col), (1, 19))
        self.assertEqual(school.road_offset_m, 0)

    def test_high_ground_uses_remaining_dry_sites_with_spacing_and_unique_road_nodes(self):
        positions = self.graph.positions
        positions[7] = (2.5, 1.5)
        self.graph.outgoing[1].append(Edge(7, 60, ()))
        for node, elevation in ((1, 40), (2, 28), (3, 24), (4, 35), (5, 19), (6, 60), (7, 26)):
            self.elevations[1][floor(positions[node][0])] = elevation
        later = [0.0] * 72
        later[24 + 13] = 2.0
        selected = high_ground_points(self.elevations, self.graph, [[0.0] * 72, later], **self.spatial)
        self.assertEqual([site.node_id for site in selected], [2, 3, 5])
        self.assertEqual(selected[0].name, "High Ground #1 (Test Road)")
        self.assertTrue(all(site.assembly_basis == "dry_across_window" for site in selected))
        for i, site in enumerate(selected):
            for other in selected[i + 1:]:
                self.assertGreaterEqual(abs(site.grid_point[0] - other.grid_point[0]) * 30, 150)

    def test_high_ground_falls_back_by_peak_depth_when_no_site_stays_dry(self):
        depths = [8.0] * 72
        depths[24 + 13] = 2.0
        depths[24 + 19] = 3.0
        chosen = high_ground_points(self.elevations, self.graph, [depths], **self.spatial)
        self.assertEqual([site.node_id for site in chosen], [4, 5, 2])
        self.assertTrue(all(site.assembly_basis == "lowest_peak_fallback" for site in chosen))


if __name__ == "__main__":
    unittest.main()

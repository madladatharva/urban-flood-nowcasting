import json
import unittest
from io import StringIO

from rasterio.transform import from_origin
from rasterio.warp import transform

from pravah.mobility.roads import road_layer, split_across_cells


class RoadScreeningTests(unittest.TestCase):
    def test_clips_road_to_grid_and_splits_it_between_cells(self):
        pieces = split_across_cells((-1, 0.5), (4, 0.5), rows=2, columns=3)
        self.assertEqual([piece.cell for piece in pieces], [0, 1, 2])
        self.assertEqual(pieces[0].start, (0, 0.5))
        self.assertEqual(pieces[-1].end, (3, 0.5))

    def test_diagonal_crossing_does_not_add_zero_length_pieces(self):
        pieces = split_across_cells((-1, -1), (3, 3), rows=2, columns=2)
        self.assertEqual([piece.cell for piece in pieces], [0, 3])
        self.assertFalse(split_across_cells((0, 0), (0, 0), rows=2, columns=2))

    def test_bridge_is_kept_on_map_without_surface_screening(self):
        crs = "EPSG:32643"
        grid_transform = from_origin(277000, 2109000, 30, 30)
        longitude, latitude = transform(
            crs, "EPSG:4326", [277005, 277055], [2108985, 2108985]
        )
        geometry = [{"lon": x, "lat": y} for x, y in zip(longitude, latitude)]
        elements = [
            {"type": "node", "id": 100 + i, **point} for i, point in enumerate(geometry)
        ] + [
            {"type": "way", "id": 1, "tags": {"highway": "primary", "name": "Bridge", "bridge": "yes"}, "geometry": geometry},
            {"type": "way", "id": 2, "tags": {"highway": "residential", "name": "Street"}, "nodes": [100, 101]},
        ]
        result = road_layer(StringIO(json.dumps({"elements": elements})),
                            crs=crs, grid_transform=grid_transform, shape=(1, 2))
        self.assertEqual(result["names"], ["Bridge", "Street"])
        self.assertEqual([piece["unassessed"] for piece in result["pieces"]], [True, True, False, False])
        self.assertEqual([piece["cell"] for piece in result["pieces"]], [0, 1, 0, 1])
        self.assertAlmostEqual(sum(piece["length_m"] for piece in result["pieces"]), 100)


if __name__ == "__main__":
    unittest.main()

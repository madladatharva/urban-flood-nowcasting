import unittest
from io import StringIO

from rasterio.transform import from_origin

from pravah.model.drainage import capacity_grid_lph, read_inlets


class DrainageInputTests(unittest.TestCase):
    def read(self, rows):
        source = StringIO("name,latitude,longitude,capacity_lps\n" + rows)
        return read_inlets(
            source, crs="EPSG:4326", grid_transform=from_origin(-1, 1, 0.5, 0.5),
            shape=(2, 2),
        )

    def test_places_inlets_and_combines_capacity_in_the_same_cell(self):
        inlets = self.read("A,0.75,-0.75,2\nB,0.8,-0.8,3\nC,0.25,-0.25,1\n")
        self.assertEqual([(inlet.row, inlet.column) for inlet in inlets], [(0, 0), (0, 0), (1, 1)])
        self.assertEqual(capacity_grid_lph(inlets, (2, 2)), [[18_000, 0], [0, 3_600]])

    def test_rejects_an_inlet_outside_the_grid(self):
        with self.assertRaisesRegex(ValueError, "outside the study area"):
            self.read("Outside,2,-0.75,4\n")

    def test_rejects_negative_capacity_and_preserves_a_closed_inlet(self):
        with self.assertRaisesRegex(ValueError, "nonnegative"):
            self.read("Negative,0.75,-0.75,-1\n")
        self.assertEqual(capacity_grid_lph(self.read("Closed,0.75,-0.75,0\n"), (2, 2)), [[0, 0], [0, 0]])


if __name__ == "__main__":
    unittest.main()

"""Validate WGS84 orientation, model exports, and field report filtering."""

from datetime import datetime
import json
import unittest

from pravah.operations.gis_export import city_geojson, city_sitrep, pilot_geojson
from pravah.model.real_terrain import DEFAULT_STUDY_AREA, STUDY_CRS, study_grid_transform
from tests.unit.test_city_triage import staged_city


class GISExportTests(unittest.TestCase):
    def polygon(self, feature, bounds):
        self.assertEqual(feature["geometry"]["type"], "Polygon")
        ring = feature["geometry"]["coordinates"][0]
        self.assertEqual(len(ring), 5)
        self.assertEqual(ring[0], ring[-1])
        for lon, lat in ring:
            self.assertTrue(bounds[0] <= lon <= bounds[2] and bounds[1] <= lat <= bounds[3])
            self.assertEqual(lon, round(lon, 6))
            self.assertEqual(lat, round(lat, 6))
        base_x, base_y = ring[0]
        area = sum((x-base_x) * (by-base_y) - (bx-base_x) * (y-base_y)
                   for (x, y), (bx, by) in zip(ring, ring[1:]))
        self.assertGreater(area, 0)

    def test_city_feature_collection_and_feature_threshold(self):
        city = staged_city()
        outcome = city_geojson(city, city.baseline, 5, min_depth_cm="20", sim_id="demo")
        doc = json.loads(outcome.encode())
        self.assertEqual(doc["type"], "FeatureCollection")
        self.assertEqual(outcome.encode().filename, "pune_flood_20240725T010000Z.geojson")
        polygons = [feature for feature in doc["features"] if feature["geometry"]["type"] == "Polygon"]
        self.assertEqual(len(polygons), 1)
        self.polygon(polygons[0], city.terrain.area.bounds)
        self.polygon(polygons[0], doc["grid_bounds_wgs84"])
        self.polygon(polygons[0], doc["bbox"])
        self.assertEqual(polygons[0]["properties"]["depth_cm"], 25)
        self.assertIn("chokepoint", [feature["properties"]["feature_type"] for feature in doc["features"]])
        self.assertNotIn("crs", doc)
        with self.assertRaises(ValueError):
            city_geojson(city, city.baseline, 5, min_depth_cm="nan")

    def test_pilot_export_only_includes_active_verified_public_report_data(self):
        time = datetime.fromisoformat("2024-07-25T01:00:00Z")
        rows = []
        for ident, status, stamp in ((1, "verified", None), (2, "verified", "2024-07-25T00:30:00Z"),
                                     (3, "pending", None)):
            rows.append({"id": ident, "status": status, "frame_time_utc": stamp, "lat": 19.063, "lon": 72.8825,
                         "severity": "knee", "reported_depth_cm": 20, "reporter_name": "Private reporter"})
        bounds = (72.875, 19.055, 72.89, 19.075)
        outcome = pilot_geojson("kurla", time, [8, 0, 0, 0], (2, 2), study_grid_transform(DEFAULT_STUDY_AREA),
                                STUDY_CRS, drivers={"drain_overflow_mm":[0]*4, "net_runoff_mm":[9, 0, 0, 0], "rain_mm":1},
                                junctions=[{"junction_id":"demo", "row":1, "col":1}], reports=rows)
        features = outcome.document["features"]
        self.assertEqual(len(features), 3)
        self.polygon(features[0], bounds)
        self.polygon(features[0], outcome.document["grid_bounds_wgs84"])
        self.assertEqual(features[0]["properties"]["dominant_flood_driver"], "Surface runoff convergence")
        self.assertEqual(features[1]["properties"]["feature_type"], "stormwater_junction")
        self.assertEqual(features[2]["properties"]["id"], 1)
        self.assertNotIn("reporter_name", features[2]["properties"])

    def test_sitrep_formats_show_source_and_model_caveats(self):
        city = staged_city()
        payload = city_sitrep(city, city.baseline, 5, sim_id="example")
        text = city_sitrep(city, city.baseline, 5, output_format="text", sim_id="example")
        self.assertEqual(payload["report_type"], "City Flood Situation Report")
        self.assertTrue(payload["modelled_what_if"])
        for text_value in ("What-if model run", "Submerged chokepoints", "City Hospital", "020-25501269",
                           "Street-depth field validation is pending"):
            self.assertIn(text_value, text)


if __name__ == "__main__":
    unittest.main()

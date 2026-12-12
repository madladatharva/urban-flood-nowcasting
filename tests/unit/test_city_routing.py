"""Exercise arterial snapping, route screening, temporal risk and refuge routing."""

from datetime import UTC, datetime, timedelta
import unittest

import numpy as np
from rasterio.transform import from_origin
from rasterio.warp import transform

from pravah.cities.city_areas import CITY_CRS, WGS84, CityArea, CityTerrain, Locality
from pravah.cities.city_nowcast import CityRun, solve
from pravah.mobility.city_routing import CityRouting
from pravah.mobility.routing import TRAVEL_PROFILES, utc_stamp


def city_fixture():
    shape = (10, 10)
    affine = from_origin(368000, 2050300, 200, 200)
    west, south, east, north = 73.5, 18.4, 74, 18.7
    area = CityArea("pune_city", "Test Pune", (west, south, east, north), 200, (), "pune")
    heights = np.full(shape, 10.)
    heights[5, 4] = 0.0
    terrain = CityTerrain(area, heights, np.ones(shape, dtype=bool), np.zeros(shape, dtype=bool), affine)
    points = [(1.5, 5.5), (4.5, 5.5), (8.5, 5.5), (1.5, 2.5), (8.5, 2.5), (7.5, 2.5)]
    eastings, northings = affine @ (np.array([x for x, y in points]), np.array([y for x, y in points]))
    longitude, latitude = transform(CITY_CRS, WGS84, eastings, northings)
    elements = [{"type":"node", "id":idx, "lon":lon, "lat":lat}
                for idx, (lon, lat) in enumerate(zip(longitude, latitude), 1)]
    elements[-1]["tags"] = {"amenity":"hospital", "name":"City Hospital"}
    elements.extend([
        {"type":"way", "id":11, "nodes":[1, 2, 3], "tags":{"highway":"primary", "name":"Main arterial"}},
        {"type":"way", "id":12, "nodes":[1, 4, 6, 5, 3], "tags":{"highway":"secondary", "name":"City bypass"}},
    ])
    routing = CityRouting(terrain, {"elements": elements})
    catalog = [
        Locality("kothrud", "Kothrud", latitude[0], longitude[0], "locality", "test"),
        Locality("hadapsar", "Hadapsar", latitude[2], longitude[2], "chokepoint", "test"),
    ]
    times = [datetime(2024, 7, 24, 22, tzinfo=UTC) + timedelta(minutes=30 * i) for i in range(1, 7)]
    forcing = np.zeros((6, *shape))
    forcing[:, 5, 4] = 25
    result, elapsed = solve(terrain, forcing)
    metadata = {
        "valid_times_utc": [utc_stamp(time) for time in times], "compute_ms": elapsed, "warnings": [],
        "rows": shape[0], "cols": shape[1], "crs": CITY_CRS, "transform": list(affine)[:6],
        "cell_size_m": 200, "sea_cells": 0, "no_data_cells": 0, "rainfall_source": {"name":"test fixture"},
    }
    return CityRun(terrain, metadata, result, forcing, routing, catalog)


class CityRoutingTests(unittest.TestCase):
    def test_route_uses_real_node_topology_and_vehicle_water_threshold(self):
        city = city_fixture()
        routing = city.routing
        start, end, _ = city.endpoints({"start_locality":"kothrud", "end_locality":"hadapsar"})
        self.assertEqual((start, end), (1, 3))
        frames = city.frames(city.baseline)
        result = routing.compare(start, end, frames, city.times[-1], TRAVEL_PROFILES["pedestrian"])
        self.assertEqual(result["shortest"]["node_ids"], (1, 2, 3))
        self.assertGreater(result["shortest"]["max_depth_cm"], 10)
        self.assertEqual(result["alternative"]["node_ids"], (1, 4, 6, 5, 3))
        self.assertGreater(result["alternative"]["distance_m"], result["shortest"]["distance_m"])
        self.assertEqual(result["alternative"]["geometry"]["type"], "LineString")
        self.assertLess(result["alternative"]["max_depth_cm"], 10)
        first = routing.compare(start, end, frames, city.times[0], TRAVEL_PROFILES["pedestrian"])
        self.assertEqual(len(first["shortest"]["temporal_advisory"]["frame_depths"]), 6)

    def test_nearest_eligible_hospital_and_citywide_simulation(self):
        city = city_fixture()
        origin = city.localities["kothrud"]
        frames = city.frames(city.baseline)
        refuge = city.routing.evacuate(origin.lat, origin.lon, frames, city.times[-1], TRAVEL_PROFILES["car"])
        self.assertEqual(refuge["best"]["destination"]["name"], "City Hospital")
        simulation = city.simulate({"rainfall_multiplier": 2, "pumps":[{"row":5, "col":4, "capacity_l_per_s":20}]})
        sim, frame = city.select({"sim_id":simulation["sim_id"]})
        self.assertEqual(frame, 5)
        self.assertGreater(simulation["impact"]["total_pumped_litres"], 0)
        self.assertEqual(sim.rainfall[0, 5, 4], 50)
        self.assertLess(simulation["impact"]["max_absolute_water_balance_error_l"], 1e-6)


if __name__ == "__main__":
    unittest.main()

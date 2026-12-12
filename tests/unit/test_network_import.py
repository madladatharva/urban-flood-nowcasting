from copy import deepcopy
import json
import unittest

from pravah.model.network_import import network_template, parse_network
from tests.unit.test_whatif import small_inputs


class NetworkImportTests(unittest.TestCase):
    def setUp(self):
        self.inputs = small_inputs()
        self.native = json.loads(json.dumps(network_template(self.inputs, "kurla", "json").document))
        self.geo = json.loads(json.dumps(network_template(self.inputs, "kurla", "geojson").document))

    def parse(self, document):
        return parse_network(document, crs=self.inputs.crs, grid_transform=self.inputs.grid_transform,
                             shape=self.inputs.elevations.shape)

    def test_templates_round_trip_to_the_same_directed_hydraulic_network(self):
        for format, document in (("json", self.native), ("geojson", self.geo)):
            with self.subTest(format=format):
                imported = self.parse(document)
                self.assertEqual(imported.network, self.inputs.scenarios["network"].network)
                self.assertEqual(imported.summary(), {"junction_count": 2, "pipe_count": 2, "outfall_count": 1,
                                                      "source_format": format, "total_inlet_capacity_l_per_s": 250})

    def test_geojson_keeps_id_for_connections_and_optional_name_for_display(self):
        self.geo["features"][0]["properties"]["name"] = "Inlet near clinic"
        result = self.parse(self.geo)
        self.assertEqual(result.network.junctions[0].name, "Inlet")
        self.assertEqual(result.overlay(result.network)["inlets"][0]["label"], "Inlet near clinic")

    def test_geojson_supports_integer_asset_ids(self):
        inlet, collector, pipe, outlet = (feature["properties"] for feature in self.geo["features"])
        inlet["id"], collector["id"] = 601, 602
        pipe["from_id"], pipe["to_id"], outlet["from_id"] = 601, 602, 602
        network = self.parse(self.geo).network
        self.assertEqual(network.junctions[0].name, "601")
        self.assertEqual((network.pipes[0].source, network.pipes[0].target), (0, 1))

    def test_invalid_geojson_positions_properties_and_links(self):
        for index, key, value, message in [
            (0, "geometry", {"type": "Point", "coordinates": [0, 0]}, "outside the study area"),
            (2, "geometry", {"type": "LineString", "coordinates": [[]]}, "at least two"),
            (2, "geometry", {"type": "LineString", "coordinates": [[0, 0], [181, 0]]}, "longitude"),
            (2, "properties", {"from_id": "Inlet", "to_id": "Inlet", "capacity_l_per_s": 1}, "self-loop"),
            (2, "properties", {"from_id": "Inlet", "to_id": "missing", "capacity_l_per_s": 1}, "unknown junction"),
            (2, "properties", {"from_id": "Inlet", "to_id": None, "capacity_l_per_s": -1}, "capacity"),
        ]:
            document = deepcopy(self.geo)
            document["features"][index][key] = value
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.parse(document)

    def test_native_limits_and_duplicate_ids(self):
        for document, message in [
            ({"junctions": [None], "pipes": []}, "Each junction"),
            ({**self.native, "junctions": self.native["junctions"] * 2}, "1–3 junctions"),
            ({**self.native, "junctions": [self.native["junctions"][0]] * 2}, "Duplicate junction"),
            ({**self.native, "padding": "x" * (256 * 1024)}, "256 KiB"),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.parse(document)

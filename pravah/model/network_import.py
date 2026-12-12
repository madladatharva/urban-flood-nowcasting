"""Validate municipal stormwater JSON and WGS84 GeoJSON against a Street Lab grid."""

from dataclasses import asdict, dataclass
import json
from math import fsum
from typing import NamedTuple

from rasterio.warp import transform

from pravah.model.drainage import grid_cell
from pravah.model.storm_network import DrainageNetwork, Junction, Pipe

MAX_NETWORK_BYTES = 256 * 1024
MAX_SIMULATION_BYTES = MAX_NETWORK_BYTES + 8 * 1024


class NetworkDownload(NamedTuple):
    document: dict
    filename: str
    content_type: str


@dataclass(frozen=True)
class NetworkImport:
    network: DrainageNetwork
    source_format: str
    labels: dict

    def summary(self):
        return {"source_format": self.source_format, "junction_count": len(self.network.junctions),
                "pipe_count": len(self.network.pipes),
                "outfall_count": sum(pipe.target is None for pipe in self.network.pipes),
                "total_inlet_capacity_l_per_s": fsum(node.inlet_lps for node in self.network.junctions)}

    def overlay(self, network):
        return {"inlets": [{**asdict(node), "label": self.labels.get(node.name, node.name)}
                           for node in network.junctions],
                "pipes": [asdict(pipe) for pipe in network.pipes]}


def _fields(value, keys, message):
    if not isinstance(value, dict) or not keys <= value.keys():
        raise ValueError(message)


def _identifier(value, label, *, allow_integer=False):
    if allow_integer and type(value) is int:
        value = str(value)
    if not isinstance(value, str) or not 1 <= len(value) <= 80 or value.strip() != value or not value.isprintable():
        raise ValueError(f"{label} must be 1–80 printable characters without surrounding spaces.")
    return value


def _number(value, lower, upper, label):
    if type(value) not in (int, float) or not lower <= value <= upper:
        raise ValueError(f"{label} must be a finite number from {lower:g} to {upper:g}.")
    return float(value)


def _position(value, label):
    if not isinstance(value, list) or len(value) not in (2, 3):
        raise ValueError(f"{label} must use WGS84 coordinates [longitude, latitude].")
    if len(value) == 3:
        _number(value[2], -12000, 100000, f"{label} altitude")
    return _number(value[0], -180, 180, f"{label} longitude"), _number(value[1], -90, 90, f"{label} latitude")


def _geojson(document, limit):
    features = document.get("features")
    if not isinstance(features, list) or len(features) > limit * 2:
        raise ValueError(f"GeoJSON needs a features array with at most {limit * 2} features.")
    nodes, links, labels = [], [], {}
    for index, feature in enumerate(features, 1):
        _fields(feature, {"type", "properties", "geometry"}, f"Feature {index} needs properties and geometry.")
        geometry, props = feature["geometry"], feature["properties"]
        feature_name = f"Feature {index}"
        if feature["type"] != "Feature":
            raise ValueError(f"{feature_name} must have type Feature.")
        _fields(geometry, {"type", "coordinates"}, f"{feature_name} needs a geometry type and coordinates.")
        coordinates = geometry["coordinates"]
        if geometry["type"] == "Point":
            _fields(props, {"id", "inlet_l_per_s", "storage_litres"},
                    f"{feature_name} needs id, inlet_l_per_s and storage_litres.")
            node_id = _identifier(props["id"], f"{feature_name} ID", allow_integer=True)
            lon, lat = _position(coordinates, feature_name)
            if "name" in props:
                labels[node_id] = _identifier(props["name"], f"{feature_name} name")
            nodes.append({"name": node_id, "longitude": lon, "latitude": lat, "inlet_lps": props["inlet_l_per_s"],
                          "storage_l": props["storage_litres"]})
        elif geometry["type"] == "LineString":
            _fields(props, {"from_id", "to_id", "capacity_l_per_s"},
                    f"{feature_name} needs from_id, to_id (or null) and capacity_l_per_s.")
            if not isinstance(coordinates, list) or len(coordinates) < 2:
                raise ValueError(f"{feature_name} needs at least two LineString coordinates.")
            for position in coordinates:
                _position(position, feature_name)
            origin = _identifier(props["from_id"], f"{feature_name} from_id", allow_integer=True)
            destination = props["to_id"]
            if destination is not None:
                destination = _identifier(destination, f"{feature_name} to_id", allow_integer=True)
            links.append({"from": origin, "to": destination, "capacity_lps": props["capacity_l_per_s"]})
        else:
            raise ValueError(f"{feature_name} must use Point or LineString geometry.")
    return nodes, links, labels


def parse_network(document, *, crs, grid_transform, shape):
    if not isinstance(document, dict):
        raise ValueError("custom_network must be a JSON object.")
    try:
        size = len(json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError, RecursionError) as error:
        raise ValueError("The pipe network must contain valid JSON with finite numbers.") from error
    if size > MAX_NETWORK_BYTES:
        raise ValueError("The pipe network must be 256 KiB or smaller.")
    limit = shape[0] * shape[1]
    is_geojson = document.get("type") == "FeatureCollection"
    if is_geojson:
        if "crs" in document:
            raise ValueError("Remove the GeoJSON crs field and export WGS84 longitude/latitude coordinates.")
        nodes, links, labels = _geojson(document, limit)
    else:
        nodes, links, labels = document.get("junctions"), document.get("pipes"), {}
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= limit or not isinstance(links, list) or len(links) > limit:
        raise ValueError(f"Supply 1–{limit} junctions and at most {limit} pipes.")
    junctions, pipes, indexes = [], [], {}
    for node in nodes:
        _fields(node, {"name", "latitude", "longitude", "inlet_lps", "storage_l"},
                "Each junction needs name, latitude, longitude, inlet_lps and storage_l.")
        node_id = _identifier(node["name"], "Junction name")
        if node_id in indexes:
            raise ValueError(f"Duplicate junction ID: {node_id}.")
        lon, lat = _position([node["longitude"], node["latitude"]], f"Junction {node_id}")
        try:
            row, col = grid_cell(f"Junction {node_id}", lat, lon, crs=crs, grid_transform=grid_transform, shape=shape)
        except OverflowError as error:
            raise ValueError(f"Junction {node_id} is outside the study area.") from error
        indexes[node_id] = len(junctions)
        junctions.append(Junction(node_id, row, col, _number(node["inlet_lps"], 0, 1e6, f"{node_id} inlet capacity"),
                                  _number(node["storage_l"], 0, 1e9, f"{node_id} storage")))
    for link in links:
        _fields(link, {"from", "to", "capacity_lps"}, "Each pipe needs from, to (or null) and capacity_lps.")
        upstream = _identifier(link["from"], "Pipe origin")
        downstream = None if link["to"] is None else _identifier(link["to"], "Pipe destination")
        if upstream not in indexes or (downstream is not None and downstream not in indexes):
            raise ValueError("Pipe references an unknown junction. Use a defined ID or null for an outfall destination.")
        if upstream == downstream:
            raise ValueError(f"Pipe at {upstream} forms a self-loop. Choose another junction or an outfall.")
        capacity = _number(link["capacity_lps"], 0, 1e6, f"Pipe from {upstream} capacity")
        pipes.append(Pipe(indexes[upstream], None if downstream is None else indexes[downstream], capacity))
    network = DrainageNetwork(tuple(junctions), tuple(pipes))
    network.validate(*shape)
    return NetworkImport(network, "geojson" if is_geojson else "json", labels)


def network_template(inputs, pilot, format):
    source = inputs.scenarios.get("network") if inputs else None
    if not source or source.network is None:
        return None
    nodes, pipes = source.network.junctions, source.network.pipes
    affine = inputs.grid_transform
    points = [affine * (node.column + .5, node.row + .5) for node in nodes]
    lon, lat = transform(inputs.crs, "EPSG:4326", *zip(*points))
    coordinates = list(zip(lon, lat))
    provenance = "Illustrative network snapped to the pilot grid. Outfall location is schematic."
    if format == "json":
        document = {"source": provenance, "junctions": [
            {"name": node.name, "latitude": lat, "longitude": lon, "inlet_lps": node.inlet_lps,
             "storage_l": node.storage_l} for node, (lon, lat) in zip(nodes, coordinates)],
            "pipes": [{"from": nodes[p.source].name, "to": nodes[p.target].name if p.target is not None else None,
                       "capacity_lps": p.capacity_lps} for p in pipes]}
        return NetworkDownload(document, f"{pilot}_pipe_template.json", "application/json")
    features = [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": coord},
         "properties": {"id": node.name, "inlet_l_per_s": node.inlet_lps, "storage_litres": node.storage_l}}
        for node, coord in zip(nodes, coordinates)]
    for pipe in pipes:
        a = coordinates[pipe.source]
        b = coordinates[pipe.target] if pipe.target is not None else (a[0] + .00015, a[1])
        features.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": [a, b]},
                         "properties": {"from_id": nodes[pipe.source].name, "capacity_l_per_s": pipe.capacity_lps,
                                        "to_id": nodes[pipe.target].name if pipe.target is not None else None}})
    return NetworkDownload({"type": "FeatureCollection", "source": provenance, "features": features},
                           f"{pilot}_pipe_template.geojson", "application/geo+json")

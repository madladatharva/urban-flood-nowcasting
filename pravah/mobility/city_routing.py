"""Arterial street screening and dry-facility reachability on city model cells."""

from dataclasses import dataclass
from math import floor, isfinite
import re

import numpy as np
from rasterio.warp import transform

from pravah.cities.city_areas import CITY_CRS, WGS84
from pravah.cities.city_data import ARTERIAL
from pravah.mobility.roads import FLAG_THRESHOLD_CM, project_road_layer, projected_ways, separate_level
from pravah.mobility.routing import (
    blocked_depth_cells, build_road_graph, route_metrics, shortest_path, shortest_paths_to, temporal_advisory,
)

ARTERIAL_RE = re.compile(ARTERIAL)
DRY_CM = 5.0
NOTICE = ("Arterial-only modelled screening. Minor streets, dedicated pedestrian routes, closures, "
          "and access to facilities need separate verification.")


@dataclass(frozen=True)
class CityFacility:
    id: str
    name: str
    category: str
    lat: float
    lon: float
    cell: int
    access_node: int
    road_offset_m: float


@dataclass(frozen=True)
class MappedFacility:
    id: str
    name: str
    kind: str
    lat: float
    lon: float
    point: tuple[float, float]
    cell: int


class CityRouting:
    def __init__(self, terrain, osm):
        self.terrain = terrain
        self.shape = terrain.land.shape
        self.land = terrain.land.ravel()
        spatial = {"crs": CITY_CRS, "grid_transform": terrain.affine, "shape": self.shape}
        arterial_elements = [item for item in osm["elements"] if item.get("type") == "node"
                             or ARTERIAL_RE.fullmatch(item.get("tags", {}).get("highway", ""))]
        extract = {"elements": arterial_elements}
        ways = list(projected_ways(extract, crs=CITY_CRS, grid_transform=terrain.affine))
        self.mapped_roads = tuple((way["id"], way["tags"].get("name:en") or way["tags"].get("name")
                                   or way["tags"].get("ref"), way["tags"]["highway"],
                                   separate_level(way["tags"]), points) for way, points in ways)
        self.graph = build_road_graph(extract, ways=ways, **spatial)
        if not self.graph.positions:
            raise ValueError("No routable arterial links overlap the city grid.")
        layer = project_road_layer(extract, ways=ways, **spatial)
        ground = [piece for piece in layer["pieces"] if not piece["unassessed"] and self.land[piece["cell"]]]
        self.metres_by_cell = np.bincount([piece["cell"] for piece in ground],
                                         weights=[piece["length_m"] for piece in ground], minlength=len(self.land))
        self.edge_count = sum(map(len, self.graph.outgoing.values()))
        self.cells = {node: self.cell(point) for node, point in self.graph.positions.items()}
        ends = {edge.target for edges in self.graph.outgoing.values() for edge in edges}
        self.starts, self.start_points = self._snap_index(self.graph.outgoing)
        self.ends, self.end_points = self._snap_index(ends)
        self._start_ids, self._end_ids = set(self.starts), set(self.ends)
        positions = np.asarray(list(self.graph.positions.values()))
        east, north = terrain.affine @ (positions[:, 0], positions[:, 1])
        longitude, latitude = transform(CITY_CRS, WGS84, east, north)
        self.coordinates = {node: (round(lon, 7), round(lat, 7))
                            for node, lon, lat in zip(self.graph.positions, longitude, latitude)}
        self.mapped_facilities = self._mapped_facilities(osm)
        self.facilities = self._facilities()

    def cell(self, point):
        x, y = map(floor, point)
        return y * self.shape[1] + x if 0 <= y < self.shape[0] and 0 <= x < self.shape[1] else None

    def _snap_index(self, candidates):
        ids = sorted(node for node in candidates if self.land[self.cells[node]])
        return np.asarray(ids, dtype=np.int64), np.asarray([self.graph.positions[node] for node in ids]).reshape(-1, 2)

    def to_cell(self, lat, lon):
        west, south, east, north = self.terrain.area.bounds
        if not all(isfinite(number) for number in (lat, lon)) or not (south <= lat <= north and west <= lon <= east):
            raise ValueError("Coordinates must fall inside this city’s coverage bounds.")
        point = self.terrain.point(lat, lon)
        cell = self.cell(point)
        if cell is None or not self.land[cell]:
            raise ValueError("This coordinate is on sea or outside available land data.")
        return cell, point

    def snap(self, lat, lon, *, destination=False):
        _, point = self.to_cell(lat, lon)
        candidates, positions = (self.ends, self.end_points) if destination else (self.starts, self.start_points)
        if not candidates.size:
            raise ValueError("No eligible arterial endpoints are available.")
        difference = positions - point
        squared = (difference * difference).sum(axis=1)
        nearest = int(squared.argmin())
        return int(candidates[nearest]), round(float(np.sqrt(squared[nearest])) * self.terrain.area.cell_size_m, 2)

    def _mapped_facilities(self, osm):
        sites = []
        for item in osm["elements"]:
            tags = item.get("tags", {})
            amenity = tags.get("amenity")
            transit = tags.get("railway") == "station" or tags.get("station") == "subway"
            if amenity not in {"hospital", "clinic", "shelter", "fire_station", "police"}:
                if not transit:
                    continue
                amenity = "station"
            if item.get("type") not in {"node", "way", "relation"}:
                continue
            if amenity == "shelter" and (tags.get("shelter_type") == "public_transport" or tags.get("public_transport")):
                continue
            location = item if item["type"] == "node" else item.get("center") or {}
            if not {"lat", "lon"} <= location.keys():
                continue
            lat, lon = location["lat"], location["lon"]
            try:
                cell, point = self.to_cell(lat, lon)
            except ValueError:
                continue
            name = tags.get("name:en") or tags.get("name") or "Mapped " + amenity.replace("_", " ")
            sites.append(MappedFacility(f"{item['type']}/{item['id']}", name, amenity, lat, lon, point, cell))
        unique = {}
        for site in sites:
            unique.setdefault((site.kind, site.name.casefold(), site.cell), site)
        return tuple(unique.values())

    def _facilities(self):
        sites = []
        for site in self.mapped_facilities:
            if site.kind not in {"hospital", "clinic", "shelter"}:
                continue
            try:
                access, offset = self.snap(site.lat, site.lon, destination=True)
            except ValueError:
                continue
            if offset > 500:
                continue
            category = "shelter" if site.kind == "shelter" else "medical"
            sites.append(CityFacility(site.id, site.name, category, site.lat, site.lon, site.cell, access, offset))
        # Mapped site centroids and point labels can represent the same facility.
        unique = {}
        for site in sites:
            key = site.category, site.name.casefold(), site.cell
            if key not in unique or site.road_offset_m < unique[key].road_offset_m:
                unique[key] = site
        return tuple(unique.values())

    def flagged_km(self, frame, threshold=FLAG_THRESHOLD_CM):
        flags = (np.asarray(frame).ravel() >= threshold) & self.land
        return float(self.metres_by_cell[flags].sum()) / 1000

    def _blocks(self, frame, profile):
        cells = blocked_depth_cells(frame, profile.threshold_cm)
        cells.update(np.flatnonzero(~self.land).tolist())
        return cells

    def _route(self, route, frames, time, profile):
        stationary = self.cells[route.nodes[0]] if not route.edges else None
        coordinates = [self.coordinates[node] for node in route.nodes]
        grid_points = [self.graph.positions[node] for node in route.nodes]
        if not route.edges:
            coordinates.append(coordinates[0])
            grid_points.append(grid_points[0])
        unknown = any(edge.unassessed or any(not self.land[cell] for cell in edge.cells) for edge in route.edges)
        lookahead = temporal_advisory(route, frames, time, profile, stationary_cell=stationary, unassessed=unknown)
        if unknown:
            lookahead.update(status="unsafe_now", safe_now=False, first_unsafe_time_utc=None,
                             message="Part of the route has no assessed surface depth.")
            for frame in lookahead["frame_depths"]:
                frame["safe"] = False
        metrics = route_metrics(route, frames[time], profile, stationary_cell=stationary)
        if unknown and metrics["risk_level"] != "unsafe":
            metrics["risk_level"] = "unknown"
        return {"distance_m": round(route.metres, 2), "node_ids": route.nodes,
                "geometry": {"type": "LineString", "coordinates": coordinates},
                "grid_points": grid_points,
                "includes_unassessed_levels": unknown, "temporal_advisory": lookahead,
                **metrics}

    def compare(self, start, end, frames, time, profile):
        if start not in self._start_ids or end not in self._end_ids:
            raise LookupError("Choose valid arterial start and destination node IDs.")
        if start == end:
            raise ValueError("Choose two distinct arterial endpoints.")
        reference = shortest_path(self.graph, start, end)
        if reference is None:
            raise LookupError("No directed arterial connection exists for these endpoints.")
        screened = shortest_path(self.graph, start, end, self._blocks(frames[time], profile))
        return {"shortest": self._route(reference, frames, time, profile),
                "alternative": self._route(screened, frames, time, profile) if screened else None,
                "same_path": screened is not None and screened.nodes == reference.nodes,
                "notice": NOTICE}

    def evacuate(self, lat, lon, frames, time, profile):
        start, offset = self.snap(lat, lon)
        frame = frames[time]
        blocked = self._blocks(frame, profile)
        candidates = [site for site in self.facilities
                      if frame[site.cell] < DRY_CM and self.cells[site.access_node] not in blocked]
        paths = shortest_paths_to(self.graph, start, {site.access_node for site in candidates}, blocked)
        reached = sorted((site for site in candidates if site.access_node in paths),
                         key=lambda site: (paths[site.access_node].metres + site.road_offset_m, site.id))
        ranked = [{"destination": vars(site), "route": self._route(paths[site.access_node], frames, time, profile)}
                  for site in reached[:4]]
        return {"start_node": start, "start_snap_distance_m": offset, "dry_threshold_cm": DRY_CM,
                "best": ranked[0] if ranked else None, "alternatives": ranked[1:],
                "notice": NOTICE + " Check facility designation, opening and capacity."}

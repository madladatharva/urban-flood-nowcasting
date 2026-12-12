"""Validation and spatial adapters for the citizen-report endpoints."""

from collections import defaultdict
from dataclasses import dataclass, field
from http import HTTPStatus
import json
from math import hypot
import re
from secrets import compare_digest

from rasterio.transform import rowcol, xy
from rasterio.warp import transform

from pravah.operations.reports_db import STATUSES, active_in_frame, evaluate_verified, number, verified_cells
from pravah.mobility.routing import RoutingOverlays, unverified_cautions, utc_stamp

MAX_POST_BYTES = 16 * 1024
REPORT_ACTION = re.compile(r"reports/([1-9][0-9]{0,18})/(confirm|moderate)")


class RequestError(Exception):
    def __init__(self, status: HTTPStatus, message: str):
        super().__init__(message)
        self.status = status


def expect_fields(body: dict, allowed: set[str]) -> None:
    if not isinstance(body, dict) or body.keys() - allowed:
        raise ValueError("The JSON object contains unexpected fields.")


def read_post_body(stream, lengths, *, transfer_encoding=None, max_bytes=MAX_POST_BYTES) -> dict:
    if transfer_encoding or len(lengths) > 1 or (lengths and not re.fullmatch(r"[0-9]+", lengths[0])):
        raise RequestError(HTTPStatus.BAD_REQUEST, "Send one valid Content-Length header.")
    length_text = (lengths[0].lstrip("0") or "0") if lengths else "0"
    if len(length_text) > len(str(max_bytes)) or int(length_text) > max_bytes:
        raise RequestError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, f"The JSON body must be {max_bytes // 1024} KiB or smaller.")
    length = int(length_text)
    if length == 0:
        return {}
    content = stream.read(length)

    def unique_keys(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate JSON keys.")
        return obj

    def invalid_constant(_):
        raise ValueError("JSON numbers must be finite.")

    try:
        if len(content) != length:
            raise ValueError("Incomplete body.")
        body = json.loads(content.decode("utf-8"), object_pairs_hook=unique_keys, parse_constant=invalid_constant)
        if not isinstance(body, dict):
            raise ValueError("Expected an object.")
        return body
    except (ValueError, RecursionError) as error:
        raise RequestError(HTTPStatus.BAD_REQUEST, "Send a valid UTF-8 JSON object.") from error


def report_location(body: dict, *, shape, crs, grid_transform, graph):
    xy_fields = body.keys() & {"lat", "lon", "row", "col"}
    if xy_fields == {"row", "col"}:
        row, col = body["row"], body["col"]
        if type(row) is not int or type(col) is not int or not (0 <= row < shape[0] and 0 <= col < shape[1]):
            raise ValueError("The location is outside the pilot grid.")
        x, y = xy(grid_transform, row, col)
        lons, lats = transform(crs, "EPSG:4326", [x], [y])
        lon, lat = lons[0], lats[0]
        point = col + 0.5, row + 0.5
    elif xy_fields == {"lat", "lon"}:
        lat = number(body["lat"], "Latitude", low=-90, high=90)
        lon = number(body["lon"], "Longitude", low=-180, high=180)
        xs, ys = transform("EPSG:4326", crs, [lon], [lat])
        rows, cols = rowcol(grid_transform, xs, ys, op=lambda value: value)
        point = float(cols[0]), float(rows[0])
        if not (0 <= point[1] < shape[0] and 0 <= point[0] < shape[1]):
            raise ValueError("The location is outside the pilot grid.")
        col, row = map(int, point)
    else:
        raise ValueError("Supply either lat and lon or row and col.")
    nearest = min(
        ((hypot(graph.positions[node][0] - point[0], graph.positions[node][1] - point[1]), node, names[0])
         for node, names in graph.street_names.items() if names and node in graph.positions),
        default=None,
    )
    return {"lat": round(lat, 8), "lon": round(lon, 8), "row": row, "col": col,
            "street_name": nearest[2] if nearest else None}


def create_report(store, pilot_id, body, *, shape, crs, grid_transform, graph):
    optional = {"note", "reporter_name", "frame_time_utc", "reported_depth_cm"}
    expect_fields(body, optional | {"row", "col", "lat", "lon", "severity"})
    location = report_location(body, shape=shape, crs=crs, grid_transform=grid_transform, graph=graph)
    return store.create_report(pilot_id, **location, severity=body.get("severity"),
                               **{key: body[key] for key in optional if key in body})


def change_report(store, pilot_id, report_id, action, body, *, admin_token=None, supplied_token=None):
    if action == "confirm":
        expect_fields(body, set())
        return store.confirm_report(report_id, pilot_id)
    if admin_token is not None and (
        supplied_token is None or not compare_digest(admin_token.encode("utf-8"), supplied_token.encode("utf-8"))
    ):
        raise RequestError(HTTPStatus.FORBIDDEN, "A matching X-Admin-Token header is required to moderate reports.")
    expect_fields(body, {"status", "officer", "note"})
    return store.moderate_report(report_id, body.get("status"), pilot_id=pilot_id,
                                 officer=body.get("officer"), note=body.get("note"))


def summarize_reports(reports, depth_cm, columns):
    counts = dict.fromkeys(STATUSES, 0)
    for report in reports:
        counts[report["status"]] += 1
    grid = [depth_cm[index:index + columns] for index in range(0, len(depth_cm), columns)]
    verified = [report for report in reports if report["status"] == "verified"]
    return {"counts": counts, "total": len(reports), "model_validation": evaluate_verified(verified, grid)}


@dataclass
class ReportSnapshot:
    """One consistent read for both current screening and its future frames."""

    reports: list[dict]
    columns: int
    overlays: dict = field(default_factory=dict, init=False)
    report_ids: set[int] = field(default_factory=set, init=False)

    def for_frame(self, time):
        cells = verified_cells(self.reports, utc_stamp(time))
        if cells.report_ids:
            self.report_ids.update(cells.report_ids)
            self.overlays[time] = RoutingOverlays(
                {row * self.columns + col: depth for (row, col), depth in cells.cell_depth_overrides.items()},
                {row * self.columns + col for row, col in cells.blocked_cells},
            )
        return self.overlays.get(time)

    def annotations(self, time, route=None, stationary_cell=None) -> dict:
        result = {}
        if self.report_ids:
            result["verified_reports_applied"] = {"count": len(self.report_ids), "ids": sorted(self.report_ids)}
        if route is None:
            return result
        pending = defaultdict(list)
        frame = utc_stamp(time)
        for report in self.reports:
            if report["status"] == "pending" and active_in_frame(report, frame):
                cell = report["row"] * self.columns + report["col"]
                pending[cell].append({key: report[key] for key in (
                    "id", "row", "col", "severity", "street_name", "confirmations", "status",
                )})
        cautions = unverified_cautions(route, pending, stationary_cell)
        if cautions:
            result["unverified_cautions"] = cautions
        return result

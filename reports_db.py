"""Persist pilot-scoped flood reports and compare verified observations with the model."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from math import fsum, isfinite
from pathlib import Path
import sqlite3
from threading import RLock

SEVERITIES = {
    "ankle": (15.0, "Ankle-deep (~15 cm)"),
    "knee": (40.0, "Knee-deep (~40 cm)"),
    "waist": (75.0, "Waist-deep (~75 cm)"),
    "road_blocked": (None, "Road blocked / impassable"),
}
PILOTS = {"kurla", "pune", "pcmc"}
STATUSES = ("pending", "verified", "dismissed", "resolved")
MODERATION_STATUSES = ("verified", "dismissed", "resolved")
SCHEMA = """
CREATE TABLE IF NOT EXISTS citizen_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pilot_id TEXT NOT NULL CHECK (pilot_id IN ('kurla', 'pune', 'pcmc')),
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    row INTEGER NOT NULL,
    col INTEGER NOT NULL,
    street_name TEXT,
    severity TEXT NOT NULL CHECK (severity IN ('ankle', 'knee', 'waist', 'road_blocked')),
    reported_depth_cm REAL,
    note TEXT,
    reporter_name TEXT DEFAULT 'Citizen',
    frame_time_utc TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'verified', 'dismissed', 'resolved')),
    confirmations INTEGER NOT NULL DEFAULT 1,
    moderated_by TEXT,
    moderation_note TEXT,
    moderated_at_utc TEXT,
    created_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reports_by_pilot ON citizen_reports(pilot_id, id DESC);
"""


class ReportNotFound(LookupError):
    pass


class ReportInactive(ValueError):
    pass


def utc_frame(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        time = datetime.fromisoformat(value)
        if time.utcoffset() is None:
            raise ValueError
        return time.astimezone(UTC).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("Supply an ISO 8601 time with a UTC offset or Z.") from error


def now_utc() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def clean_text(value: str | None, limit: int, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text.")
    value = value.strip()
    if len(value) > limit:
        raise ValueError(f"{label} must be at most {limit} characters.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError(f"{label} contains invalid text.") from error
    if "\x00" in value:
        raise ValueError(f"{label} contains invalid text.")
    return value or None


def number(value, label, *, low, high=float("inf")) -> float:
    if type(value) not in (float, int):
        raise ValueError(f"{label} must be a finite number.")
    try:
        value = float(value)
    except OverflowError as error:
        raise ValueError(f"{label} must be a finite number.") from error
    if not isfinite(value) or not low <= value <= high:
        raise ValueError(f"{label} is outside the accepted range.")
    return value


def _pilot(pilot_id):
    if not isinstance(pilot_id, str) or pilot_id not in PILOTS:
        raise ValueError("Unknown pilot.")
    return pilot_id


def _report_id(value):
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise ReportNotFound("Unknown report.")
    return value


def active_in_frame(report: dict, frame_time_utc: str | None) -> bool:
    return frame_time_utc is None or report["frame_time_utc"] in (None, frame_time_utc)


@dataclass
class VerifiedReportCells:
    cell_depth_overrides: dict[tuple[int, int], float] = field(default_factory=dict)
    blocked_cells: set[tuple[int, int]] = field(default_factory=set)
    report_ids: list[int] = field(default_factory=list)


def verified_cells(reports: list[dict], frame_time_utc: str | None = None) -> VerifiedReportCells:
    cells = VerifiedReportCells()
    for report in reports:
        if report["status"] != "verified" or not active_in_frame(report, frame_time_utc):
            continue
        cell = report["row"], report["col"]
        if report["severity"] == "road_blocked":
            cells.blocked_cells.add(cell)
        if (depth := report["reported_depth_cm"]) is not None:
            cells.cell_depth_overrides[cell] = max(depth, cells.cell_depth_overrides.get(cell, 0.0))
        cells.report_ids.append(report["id"])
    cells.report_ids.sort()
    return cells


class ReportsDB:
    """Use one guarded connection for memory, short-lived WAL connections on disk."""

    def __init__(self, path: str | Path = ":memory:"):
        self.path = ":memory:" if str(path) == ":memory:" else str(Path(path).resolve())
        self._lock = RLock()
        self._memory = None
        if self.path == ":memory:":
            self._memory = self._connect(shared=True)
        else:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._connection() as db:
                if self._memory is None:
                    db.execute("PRAGMA journal_mode=WAL").fetchone()
                db.executescript(SCHEMA)
        except BaseException:
            self.close()
            raise

    def _connect(self, *, shared=False):
        connection = sqlite3.connect(self.path, timeout=5, check_same_thread=not shared)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _connection(self):
        if self.path == ":memory:":
            with self._lock:
                if self._memory is None:
                    raise RuntimeError("The in-memory reports store is closed.")
                with self._memory:
                    yield self._memory
        else:
            db = self._connect()
            try:
                with db:
                    yield db
            finally:
                db.close()

    def close(self):
        with self._lock:
            if self._memory is not None:
                self._memory.close()
                self._memory = None

    def create_report(self, pilot_id, lat, lon, row, col, severity, *, street_name=None, reported_depth_cm=None,
                      note=None, reporter_name=None, frame_time_utc=None) -> dict:
        _pilot(pilot_id)
        lat = number(lat, "Latitude", low=-90, high=90)
        lon = number(lon, "Longitude", low=-180, high=180)
        if any(type(index) is not int or not 0 <= index < 30 for index in (row, col)):
            raise ValueError("Report cell must be inside the pilot grid.")
        if not isinstance(severity, str) or severity not in SEVERITIES:
            raise ValueError("Choose severity ankle, knee, waist or road_blocked.")
        depth = (SEVERITIES[severity][0] if reported_depth_cm is None
                 else number(reported_depth_cm, "Reported depth", low=0))
        values = (
            pilot_id, lat, lon, row, col, street_name, severity, depth,
            clean_text(note, 240, "Note"), clean_text(reporter_name, 60, "Reporter name") or "Citizen",
            utc_frame(frame_time_utc), now_utc(),
        )
        with self._connection() as db:
            cursor = db.execute("""
                INSERT INTO citizen_reports (
                    pilot_id, lat, lon, row, col, street_name, severity, reported_depth_cm,
                    note, reporter_name, frame_time_utc, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, values)
            return dict(self._row(db, cursor.lastrowid))

    def list_reports(self, pilot_id, status=None, frame_time_utc=None) -> list[dict]:
        params = [_pilot(pilot_id)]
        conditions = ["pilot_id = ?"]
        if status is not None and status != "all":
            if status not in STATUSES:
                raise ValueError("Choose status all, pending, verified, dismissed or resolved.")
            conditions.append("status = ?")
            params.append(status)
        if frame_time_utc is not None:
            conditions.append("(frame_time_utc IS NULL OR frame_time_utc = ?)")
            params.append(utc_frame(frame_time_utc))
        with self._connection() as db:
            cursor = db.execute(
                "SELECT * FROM citizen_reports WHERE " + " AND ".join(conditions) + " ORDER BY id DESC", params,
            )
            return [dict(row) for row in cursor]

    @staticmethod
    def _row(db, report_id, pilot_id=None):
        report = db.execute("SELECT * FROM citizen_reports WHERE id = ?", (_report_id(report_id),)).fetchone()
        if report is None or (pilot_id is not None and report["pilot_id"] != _pilot(pilot_id)):
            raise ReportNotFound("Unknown report.")
        return report

    def get_report(self, report_id, pilot_id=None) -> dict | None:
        try:
            with self._connection() as db:
                return dict(self._row(db, report_id, pilot_id))
        except ReportNotFound:
            return None

    def confirm_report(self, report_id, pilot_id=None) -> dict:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            report = self._row(db, report_id, pilot_id)
            if report["status"] in ("dismissed", "resolved"):
                raise ReportInactive("Only pending or verified reports can be confirmed.")
            db.execute("UPDATE citizen_reports SET confirmations = confirmations + 1 WHERE id = ?", (report_id,))
            return dict(self._row(db, report_id, pilot_id))

    def moderate_report(self, report_id, status, officer=None, note=None, pilot_id=None) -> dict:
        if status not in MODERATION_STATUSES:
            raise ValueError("Choose status verified, dismissed or resolved.")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._row(db, report_id, pilot_id)
            db.execute("""
                UPDATE citizen_reports SET status = ?, moderated_by = ?, moderation_note = ?, moderated_at_utc = ?
                WHERE id = ?
            """, (status, clean_text(officer, 60, "Officer"), clean_text(note, 240, "Moderation note"),
                  now_utc(), report_id))
            return dict(self._row(db, report_id, pilot_id))

    def active_verified_overlays(self, pilot_id, frame_time_utc=None) -> VerifiedReportCells:
        return verified_cells(self.list_reports(pilot_id, "verified", frame_time_utc))

    def evaluate_against_model(self, pilot_id, depth_grid, frame_time_utc, wet_threshold_cm=5.0) -> dict:
        reports = self.list_reports(pilot_id, "verified", frame_time_utc)
        return evaluate_verified(reports, depth_grid, wet_threshold_cm)


def evaluate_verified(reports, depth_grid, wet_threshold_cm=5.0) -> dict:
    """Compare one snapshot of verified reports against the unmodified model depths."""
    wet_threshold = number(wet_threshold_cm, "Wet threshold", low=0)
    comparisons = []
    for report in reports:
        if (reported := report["reported_depth_cm"]) is None:
            continue
        modelled = float(depth_grid[report["row"]][report["col"]])
        delta = modelled - reported
        comparisons.append({
            "id": report["id"], "street_name": report["street_name"], "reported_depth_cm": reported,
            "model_depth_cm": modelled, "delta_cm": delta,
            "agreement": "model_underpredicted" if delta < -10 else "model_overpredicted" if delta > 10 else "close",
        })
    hits = sum(item["model_depth_cm"] >= wet_threshold for item in comparisons)
    count = len(comparisons)
    return {
        "verified_total": len(reports), "depth_evaluated_count": count, "hit_count": hits,
        "hit_rate": hits / count if count else None,
        "mean_abs_error_cm": fsum(abs(item["delta_cm"]) / count for item in comparisons) if count else None,
        "comparisons": comparisons,
    }

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from pravah.operations.report_api import MAX_POST_BYTES, RequestError, read_post_body
from pravah.operations.reports_db import ReportInactive, ReportNotFound, ReportsDB, SEVERITIES

FIRST = "2024-07-24T23:30:00Z"
SECOND = "2024-07-25T00:00:00Z"


class ReportsDBTests(unittest.TestCase):
    def setUp(self):
        self.db = ReportsDB()
        self.addCleanup(self.db.close)

    def report(self, severity="ankle", col=0, **kwargs):
        return self.db.create_report("kurla", 19.06, 72.88, 0, col, severity, **kwargs)

    def test_creation_defaults_severity_and_trims_text(self):
        for severity, (depth, _) in SEVERITIES.items():
            with self.subTest(severity=severity):
                report = self.report(severity, reporter_name="   ", note="  Rain on this road  ")
                self.assertEqual(report["reported_depth_cm"], depth)
                self.assertEqual(report["status"], "pending")
                self.assertEqual(report["confirmations"], 1)
                self.assertEqual(report["note"], "Rain on this road")
                self.assertEqual(report["reporter_name"], "Citizen")
                self.assertTrue(report["created_at_utc"].endswith("Z"))
        measured = self.report("road_blocked", reported_depth_cm=11.75, reporter_name=" Asha ")
        self.assertEqual(measured["reported_depth_cm"], 11.75)
        self.assertEqual(measured["reporter_name"], "Asha")

    def test_scope_and_confirmation_moderation_transitions(self):
        report_id = self.report()["id"]
        self.assertIsNone(self.db.get_report(report_id, "pune"))
        self.assertIsNone(self.db.get_report(10**25))
        with self.assertRaises(ReportNotFound):
            self.db.confirm_report(report_id, "pune")
        self.assertEqual(self.db.confirm_report(report_id)["confirmations"], 2)
        verified = self.db.moderate_report(report_id, "verified", officer=" Shreya ", note=" Reviewed ")
        self.assertEqual(verified["status"], "verified")
        self.assertEqual(verified["moderated_by"], "Shreya")
        self.assertEqual(verified["moderation_note"], "Reviewed")
        self.assertTrue(verified["moderated_at_utc"].endswith("Z"))
        self.assertEqual(self.db.confirm_report(report_id)["confirmations"], 3)
        for state in ("resolved", "dismissed"):
            self.db.moderate_report(report_id, state)
            with self.subTest(state=state), self.assertRaises(ReportInactive):
                self.db.confirm_report(report_id)

    def test_verified_overlay_uses_max_depth_and_exact_or_general_frame(self):
        general = self.report("ankle")["id"]
        measured = self.report("knee", reported_depth_cm=50, frame_time_utc="2024-07-08T05:00:00+05:30")
        self.assertEqual(measured["frame_time_utc"], "2024-07-07T23:30:00Z")
        specific = self.report("knee", reported_depth_cm=55, frame_time_utc=FIRST)["id"]
        closed = self.report("road_blocked", col=1, frame_time_utc=FIRST)["id"]
        self.report("waist", col=2, frame_time_utc=FIRST)
        for report_id in (general, specific, closed):
            self.db.moderate_report(report_id, "verified")
        self.assertEqual([report["id"] for report in self.db.list_reports("kurla", "verified", FIRST)],
                         [closed, specific, general])
        first = self.db.active_verified_overlays("kurla", FIRST)
        self.assertEqual(first.cell_depth_overrides, {(0, 0): 55})
        self.assertEqual(first.blocked_cells, {(0, 1)})
        self.assertEqual(first.report_ids, [general, specific, closed])
        later = self.db.active_verified_overlays("kurla", SECOND)
        self.assertEqual(later.cell_depth_overrides, {(0, 0): 15})
        self.assertEqual(later.blocked_cells, set())

    def test_model_agreement_uses_original_depths_and_skips_null_depth_closures(self):
        self.report("waist", col=0)
        for col, severity in enumerate(("ankle", "knee", "waist", "ankle", "road_blocked")):
            self.db.moderate_report(self.report(severity, col)["id"], "verified")
        metrics = self.db.evaluate_against_model("kurla", [[5, 60, 74, 2, 0]], FIRST)
        self.assertEqual((metrics["verified_total"], metrics["depth_evaluated_count"], metrics["hit_count"]), (5, 4, 3))
        self.assertEqual(metrics["hit_rate"], 0.75)
        self.assertEqual(metrics["mean_abs_error_cm"], 11)
        comparisons = list(reversed(metrics["comparisons"]))
        self.assertEqual([c["delta_cm"] for c in comparisons], [-10, 20, -1, -13])
        self.assertEqual([c["agreement"] for c in comparisons],
                         ["close", "model_overpredicted", "close", "model_underpredicted"])
        empty = self.db.evaluate_against_model("pcmc", [[0]], FIRST)
        self.assertIsNone(empty["hit_rate"])
        self.assertIsNone(empty["mean_abs_error_cm"])

    def test_file_wal_persistence_and_concurrent_confirmation(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary, "reports.sqlite3")
            db = ReportsDB(path)
            report = db.create_report("pune", 18.48, 73.82, 1, 1, "knee")
            with ThreadPoolExecutor(max_workers=6) as pool:
                confirmations = list(pool.map(lambda _: db.confirm_report(report["id"])["confirmations"], range(30)))
            self.assertEqual(sorted(confirmations), list(range(2, 32)))
            other = ReportsDB(path)
            self.assertEqual(other.get_report(report["id"])["confirmations"], 31)
            with closing(sqlite3.connect(path)) as connection:
                self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_memory_connection_can_be_used_across_threads(self):
        report = self.report()
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: self.db.confirm_report(report["id"]), range(15)))
        self.assertEqual(self.db.get_report(report["id"])["confirmations"], 16)

    def test_creation_rejects_invalid_fields(self):
        for kwargs in ({"reporter_name": "x" * 61}, {"note": "x" * 241}, {"severity": []},
                       {"frame_time_utc": "2024-07-24T23:30"}, {"reported_depth_cm": float("inf")},
                       {"reported_depth_cm": True}, {"reported_depth_cm": -1}, {"col": 30}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.report(**kwargs)

    def test_json_reader_rejects_large_malformed_and_non_object_bodies(self):
        with self.assertRaises(RequestError) as large:
            read_post_body(BytesIO(), [str(MAX_POST_BYTES + 1)])
        self.assertEqual(large.exception.status, 413)
        for body in (b"[]", b'{"row": NaN}', b'{"row":1,"row":2}', b"\xff", b'{"row"'):
            with self.subTest(body=body), self.assertRaises(RequestError) as malformed:
                read_post_body(BytesIO(body), [str(len(body))])
            self.assertEqual(malformed.exception.status, 400)
        self.assertEqual(read_post_body(BytesIO(b'{"ok": true}'), ["12"]), {"ok": True})


if __name__ == "__main__":
    unittest.main()

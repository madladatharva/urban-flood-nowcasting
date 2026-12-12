"""Check audit values against known raster tags and matching reference rainfall."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import rasterio

from pravah.model.real_terrain import STUDY_AREAS, STUDY_CRS, study_grid_transform
from pravah.server.replay_map import read_replay
from pravah.operations.reports_db import ReportsDB
from pravah.server.route_server import RouteReplay, handle_get
from pravah.mobility.routing import RoadGraph
from pravah.operations.validation_report import build_pilot_audit, compare_rainfall, engineering_metrics, validation_payload


class ValidationReportTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.pilot = STUDY_AREAS["pune"]
        self.start = datetime(2024, 7, 24, 22, tzinfo=UTC)
        self.baseline_path = self.layer("baseline", 20, 0.0125)
        self.baseline = self.read(self.baseline_path)
        self.network = self.read(self.layer("network", 15, -0.025))
        self.blocked = self.read(self.layer("blocked", 35, 0.05))
        evidence = self.root / "pune_public_evidence.csv"
        latitude, longitude = self.pilot.centre[1], self.pilot.centre[0]
        evidence.write_text(
            "id,latitude,longitude,observed_at,kind,depth_cm,source,note\n"
            "context,,,,context,,news,Event context\n"
            f"wet,{latitude},{longitude},2024-07-24T22:30:00Z,wet,,photo,None\n",
            encoding="utf-8",
        )
        imerg = self.root / "pune_imerg_2024-07-25.csv"
        imerg.write_text("time,latitude,longitude,precipitation\nUTC,degrees_north,degrees_east,mm/hr\n"
                         + "".join(
            f"{self.start + timedelta(minutes=i * 30):%Y-%m-%dT%H:%M:%SZ},{latitude},{longitude},6\n"
            for i in range(6)), encoding="utf-8")

    def test_audit_distinguishes_active_ensemble_from_a_later_attempt(self):
        active = {"status": "complete"}
        latest = {"status": "partial"}
        audit = validation_payload([], run={"ensemble_summary": active}, latest_ensemble=latest)
        self.assertTrue(audit["ensemble_for_active_run"])
        self.assertEqual(audit["ensemble_summary"], active)
        self.assertEqual(audit["latest_live_ensemble"], latest)
        archive = validation_payload([], run={"kind": "archive"}, latest_ensemble=latest)
        self.assertFalse(archive["ensemble_for_active_run"])
        self.assertEqual(archive["ensemble_summary"], latest)

    def test_engineering_uses_actual_archive_metrics_and_handles_offline_exports(self):
        audit = validation_payload([])
        self.assertEqual(audit["engineering"]["road_graph"]["city_count"], 0)
        self.assertIsNone(audit["engineering"]["max_absolute_water_balance_error_l"])
        self.assertEqual(audit["engineering"]["pipe_import_formats"], ["Native JSON", "WGS84 GeoJSON"])
        cities = {
            "pune": {"label": "Pune", "road_nodes": 120, "road_edges": 235, "frame_count": 6,
                     "solve_ms": 87.5, "residual_l": 1e-8},
            "pcmc": {"label": "PCMC", "road_nodes": 100, "road_edges": 181, "frame_count": 6,
                     "solve_ms": 44, "residual_l": 2e-7},
        }
        result = engineering_metrics({**audit, "max_absolute_water_balance_error_l": 7e-9}, cities)
        self.assertEqual(result["road_graph"], {"city_count": 2, "nodes": 220, "directed_edges": 416})
        self.assertEqual(result["whole_city_solves"]["pune"]["compute_ms"], 87.5)
        self.assertEqual(result["max_absolute_water_balance_error_l"], 2e-7)

    def layer(self, name, peak_cm, last_residual):
        path = self.root / f"{name}.tif"
        with rasterio.open(path, "w", driver="GTiff", crs=STUDY_CRS,
                           transform=study_grid_transform(self.pilot), width=30, height=30,
                           count=6, dtype="float32") as raster:
            raster.update_tags(replay_start_utc=self.start.isoformat(), solver_version="manning-1", substep_seconds=60,
                               forecast_issued_at_utc=(self.start - timedelta(hours=1)).isoformat(),
                               rainfall_source="NOAA GFS 0.25° via the NOAA public archive")
            for band in raster.indexes:
                raster.write(np.full((30, 30), peak_cm * band / 6, dtype="float32"), band)
                raster.set_band_unit(band, "cm")
                raster.update_tags(band, valid_time_utc=(self.start + timedelta(minutes=30 * band)).isoformat(),
                                   rainfall_mm=2, balance_error_l=last_residual if band == 6 else 0)
        return path

    def read(self, path):
        return read_replay(path, (30, 30), study_grid_transform(self.pilot), area=self.pilot)

    def test_physics_rainfall_and_field_evidence_come_from_loaded_files(self):
        audit = build_pilot_audit("pune", self.pilot.name,
                                 {"baseline":self.baseline, "network":self.network, "blocked":self.blocked},
                                 self.baseline_path, data_dir=self.root, examples_dir=self.root)
        report = validation_payload([audit])
        self.assertEqual(report["max_absolute_water_balance_error_l"], 0.05)
        self.assertEqual((report["recorded_residual_count"], report["frame_count"]), (18, 18))
        self.assertEqual(audit["physics"]["scenarios"]["network"]["substep_seconds"], 60)
        self.assertEqual(audit["physics"]["open_drain_peak_reduction_pct"], 25)
        rain = audit["rainfall"]
        self.assertEqual((rain["status"], rain["forecast_total_mm"], rain["imerg_total_mm"]), ("compared", 12, 18))
        self.assertEqual((rain["total_difference_mm"], rain["mean_absolute_interval_error_mm"]), (-6, 1))
        evidence = audit["field_evidence"]
        self.assertEqual((evidence["observations_matched"], evidence["context_only"], evidence["measured_depth_matched"]),
                         (1, 1, 0))
        self.assertIsNone(evidence["mean_absolute_depth_error_cm"])
        self.assertIn("Open-Meteo", {row["layer"] for row in report["provenance"]})

    def test_single_pilot_endpoint_keeps_untimed_or_unmatched_reports_out_of_accuracy(self):
        audit = build_pilot_audit("pune", self.pilot.name, {"baseline": self.baseline},
                                 self.baseline_path, data_dir=self.root, examples_dir=self.root)
        store = ReportsDB()
        self.addCleanup(store.close)
        frames = {datetime.fromisoformat(frame["time"]): frame["depth_cm"] for frame in self.baseline["frames"]}
        replay = RouteReplay(RoadGraph({}, {}), {}, {"baseline":frames}, pilot_id="pune",
                             reports_db=store, pilot_audit=audit)
        stamp = next(reversed(frames)).isoformat()
        for when, severity in ((stamp, "ankle"), (stamp, "road_blocked"), (None, "knee"),
                               ("2024-07-26T00:00:00Z", "ankle")):
            report = store.create_report("pune", 18.45, 73.85, 0, 0, severity, frame_time_utc=when)
            store.moderate_report(report["id"], "verified")
        _, report = handle_get(replay, "/api/v1/validation")
        totals = report["citizen_report_totals"]
        self.assertEqual((totals["total_reports"], totals["verified_count"], totals["depth_evaluated_count"]), (4, 4, 1))
        self.assertEqual((totals["hit_rate"], totals["mean_absolute_error_cm"]), (1, 5))

    def test_live_without_matching_reference_has_no_accuracy_number(self):
        live = {**self.baseline, "rainfall_source": "NOAA GFS 0.25° via NOMADS"}
        rain = compare_rainfall("pune", live, self.root / "missing")
        self.assertEqual(rain["status"], "not_applicable_live")
        self.assertNotIn("mean_absolute_interval_error_mm", rain)


if __name__ == "__main__":
    unittest.main()

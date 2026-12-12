"""Verify the server-rendered workspaces and make sure city forcing follows the run switcher."""

from dataclasses import replace
from datetime import datetime
from html.parser import HTMLParser
from http import HTTPStatus
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from pravah.cities.city_areas import CITY_AREAS
from pravah.server.city_map_page import CITY_NAMES
from pravah.cities.city_nowcast import CityRun, CityRunSelection
from pravah.server.route_server import serve_response
from tests.unit.test_city_routing import city_fixture


class PageMarkup(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.ids = []
        self.links = []
        self.feed(body.decode("utf-8"))

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if tag == "a" and "href" in attrs:
            self.links.append(attrs["href"])


class CityWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = city_fixture()
        cls.cities = {
            key: CityRun(replace(fixture.terrain, area=replace(area, cell_size_m=200)), fixture.metadata,
                         fixture.baseline.run, fixture.baseline.rainfall, fixture.routing, fixture.localities.values())
            for key, area in CITY_AREAS.items()
        }
        cls.pages = {"/": b"Kurla pilot", "/pilots/kurla/": b'<nav aria-label="Choose a city"></nav>'}

    def get(self, path, *, cities=True):
        return serve_response({}, self.pages, path, cities=self.cities if cities else None)

    def test_grouped_root_and_explicit_overview_render_all_destinations(self):
        for path in ("/", "/overview/", "/overview/?ref=demo"):
            with self.subTest(path=path):
                status, body, mime = self.get(path)
                self.assertEqual((status, mime), (HTTPStatus.OK, "text/html"))
                self.assertIn(b"Multi-City Command Overview", body)
                markup = PageMarkup(body)
                for key, area in CITY_AREAS.items():
                    self.assertIn(f"/cities/{key}/", markup.links)
                    self.assertIn(f"/pilots/{area.pilot}/", markup.links)
                self.assertIn("regional-metrics", markup.ids)
                self.assertEqual(len(markup.ids), len(set(markup.ids)))

    def test_explicit_overview_works_when_legacy_root_stays_kurla(self):
        self.assertEqual(self.get("/", cities=False), (HTTPStatus.OK, b"Kurla pilot", "text/html"))
        self.assertIn(b"Multi-City Command Overview", self.get("/overview/", cities=False)[1])
        self.assertEqual(self.get("/cities/pune/", cities=False)[0], HTTPStatus.NOT_FOUND)

    def test_city_pages_have_unique_controls_and_preserve_encoded_query_on_redirect(self):
        query = "mode=municipal&location=baner&opaque=%2Ftmp%3Fa%3Db%0D%0A"
        for key, area in CITY_AREAS.items():
            with self.subTest(city=key):
                status, redirect, _ = self.get(f"/cities/{key}?{query}")
                self.assertEqual(status, HTTPStatus.PERMANENT_REDIRECT)
                self.assertEqual(redirect.location, f"/cities/{key}/?{query}")
                status, body, mime = self.get(redirect.location)
                self.assertEqual((status, mime), (HTTPStatus.OK, "text/html"))
                self.assertIn(CITY_NAMES[key].encode(), body)
                markup = PageMarkup(body)
                self.assertIn(f"/pilots/{area.pilot}/", markup.links)
                for field in ("city-canvas", "city-sim-form", "city-sitrep-dialog", "micro-canvas", "run-switcher"):
                    self.assertIn(field, markup.ids)
                self.assertEqual(len(markup.ids), len(set(markup.ids)))
        self.assertEqual(self.get("/cities/unknown/")[0], HTTPStatus.NOT_FOUND)

    def test_city_api_returns_coverage_and_both_official_pmc_disaster_numbers(self):
        status, body, kind = self.get("/api/v1/cities")
        self.assertEqual((status, kind), (HTTPStatus.OK, "application/json"))
        entry = json.loads(body)["cities"]["pune"]
        self.assertEqual((entry["coverage_km2"], entry["cell_size_m"]), (4.0, 200))
        self.assertIsNone(entry["verified_incidents"])
        status, body, _ = self.get("/cities/pune/api/v1/advisory?lang=all")
        self.assertEqual(status, HTTPStatus.OK)
        for message in json.loads(body)["advisories"].values():
            self.assertIn("020-25501269 / 020-25506800", message["share_text"])

    def test_new_gfs_window_reuses_terrain_but_runs_with_new_times_and_forcing(self):
        city = self.cities["pune"]
        selector = CityRunSelection({"pune": city})
        snapshot = SimpleNamespace(id="saved-gfs", summary={"window_start_utc": "2024-07-26T02:00:00Z", "token": "test-1"},
                                   replays={"pune": SimpleNamespace(model_initialized_at_utc="2024-07-26T00:00:00Z")})
        rain = np.full(city.baseline.rainfall.shape, 2.)
        with patch("pravah.cities.city_nowcast.read_city_gfs", return_value={"pune": (rain, {"name": "Saved GFS grid"})}) as read:
            loaded, fallback = selector.select(snapshot)
            self.assertIs(selector.select(snapshot)[0], loaded)
            read.assert_called_once()
            newer = SimpleNamespace(id=snapshot.id,
                                    summary={"window_start_utc": "2024-07-26T06:00:00Z", "token": "test-2"},
                                    replays=snapshot.replays)
            later, _ = selector.select(newer)
            self.assertEqual(read.call_count, 2)
            self.assertEqual(later["pune"].times[-1], datetime.fromisoformat("2024-07-26T09:00:00Z"))
        now = loaded["pune"]
        self.assertFalse(fallback)
        self.assertIs(now.terrain, city.terrain)
        self.assertEqual(now.times[-1], datetime.fromisoformat("2024-07-26T05:00:00Z"))
        self.assertEqual(now.stats(now.baseline, -1)["total_rain_mm"], 12.0)

    def test_missing_city_forcing_discloses_the_archive_fallback(self):
        city = self.cities["pune"]
        selector = CityRunSelection({"pune": city})
        snapshot = SimpleNamespace(id="custom", summary={"window_start_utc": "2024-07-26T02:00:00Z", "token": "test-2"},
                                   replays={"pune": SimpleNamespace(model_initialized_at_utc=None)})
        loaded, fallback = selector.select(snapshot)
        self.assertIs(loaded["pune"], city)
        self.assertIn("saved city archive", fallback)

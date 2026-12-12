from datetime import UTC, datetime, timedelta
from io import BytesIO
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from pravah.forecast.open_meteo import LOCATIONS, fetch_precipitation, parse_hourly, summarize_ensemble

START = datetime(2026, 12, 10, 18, tzinfo=UTC)


def response(start=START, amounts=(99, 2, 8, 4, 12)):
    return {"hourly_units": {"precipitation": "mm"},
            "hourly": {"time": [int((start + timedelta(hours=i)).timestamp()) for i in range(len(amounts))],
                       "precipitation": list(amounts)}}


class OpenMeteoTests(unittest.TestCase):
    def test_hour_ending_rates_conserve_the_three_hour_depth(self):
        self.assertEqual(parse_hourly(response(), START), (1, 1, 4, 4, 2, 2))
        self.assertEqual(parse_hourly(response(), START + timedelta(minutes=30)), (1, 4, 4, 2, 2, 6))

    def test_missing_or_invalid_target_hour_is_rejected(self):
        for amounts in [(0, 2, 3), (0, 2, None, 3), (0, -2, 3, 4), (0, True, 3, 4), (0, 2, float("nan"), 4)]:
            with self.subTest(amounts=amounts), self.assertRaisesRegex(ValueError, "Missing or invalid"):
                parse_hourly(response(amounts=amounts), START)
        missing_hour = response()
        missing_hour["hourly"]["time"].pop(1)
        missing_hour["hourly"]["precipitation"].pop(1)
        with self.assertRaisesRegex(ValueError, "contiguous UTC hours"):
            parse_hourly(missing_hour, START)

    def test_multiple_locations_use_one_request_and_preserve_partial_coverage(self):
        payload = [response(), response(amounts=(0, 1))]
        with patch("pravah.forecast.open_meteo.urlopen", return_value=BytesIO(json.dumps(payload).encode())) as request:
            result = fetch_precipitation({"pilot:pune": LOCATIONS["pilot:pune"], "city:pune": LOCATIONS["city:pune"]}, START)
        self.assertEqual(result, {"pilot:pune": (1, 1, 4, 4, 2, 2)})
        query = parse_qs(urlsplit(request.call_args.args[0]).query)
        self.assertEqual(query["timezone"], ["UTC"])
        self.assertEqual(query["hourly"], ["precipitation"])
        self.assertEqual(query["models"], ["ecmwf_ifs"])
        self.assertNotIn("apikey", query)
        self.assertEqual(request.call_args.kwargs["timeout"], 10)

    def test_agreement_boundaries_and_missing_models(self):
        result = summarize_ensemble(START, {"pilot:kurla": 10, "pilot:pune": 10, "pilot:pcmc": 10},
                                    {"pilot:kurla": 8, "pilot:pune": 2, "pilot:pcmc": 1, "city:pune": 3})
        rows = result["locations"]
        self.assertEqual([rows[key]["agreement"] for key in ("pilot:kurla", "pilot:pune", "pilot:pcmc")],
                         ["high", "moderate", "divergent"])
        self.assertEqual(rows["pilot:pune"]["spread_mm"], 8)
        self.assertEqual(rows["pilot:pune"]["ensemble_mean_mm"], 6)
        self.assertEqual(rows["pilot:pune"]["ensemble_max_mm"], 10)
        self.assertEqual(rows["city:pune"]["model_count"], 1)
        self.assertIsNone(rows["city:pune"]["agreement"])
        self.assertIsNone(rows["city:mumbai"]["ensemble_mean_mm"])
        self.assertEqual(result["status"], "partial")

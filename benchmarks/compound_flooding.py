"""Benchmark compound forcing and greedy pumps on the saved July 2024 demo."""

import json
from http import HTTPStatus
from urllib.parse import urlencode

import numpy as np

from pravah.cities.city_nowcast import DEFAULT_CITY_RUN, load_city_runs
from demo import resolve_archive
from pravah.server.route_server import DEMO_ROUTES, handle_get, load_forecast_site, serve_post


def main():
    replays, _ = load_forecast_site(resolve_archive())
    cities = load_city_runs(DEFAULT_CITY_RUN)

    def post(prefix, action, body):
        status, payload = serve_post(replays, f"{prefix}/api/v1/{action}", body, cities=cities)
        if status != HTTPStatus.OK:
            raise RuntimeError(f"{prefix}/{action}: {status} {payload}")
        return payload

    def pilots(area, forced):
        replay = replays[f"/pilots/{area}"]
        results = []
        for options in ({}, forced):
            response = post(f"/pilots/{area}", "simulate", {"base_scenario": "network", **options})
            depths = np.array(list(replay._simulation(response["sim_id"]).depths.values()))
            results.append({"peak_cm": float(depths.max()),
                            "max_flooded_km2_ge_10cm": float((depths >= 10).sum(axis=1).max()) * 900 / 1e6,
                            "inflow_litres": sum(frame["inflow_litres"] for frame in response["water_balance"]["frames"]),
                            "max_error_litres": response["water_balance"]["max_abs_frame_error_litres"]})
        return results

    def city_runs(area, forced):
        return [{**{k: response["impact"][k] for k in ("peak_depth_cm", "max_flooded_land_km2_ge_10cm",
                                                      "max_absolute_water_balance_error_l", "baseline_peak_receiving_cell_depth_cm",
                                                      "peak_receiving_cell_depth_cm") if k in response["impact"]},
                 "inflow_litres": sum(frame["inflow_litres"] for frame in response["balances"])}
                for options in ({}, forced) for response in [post(f"/cities/{area}", "simulate", options)]]

    print("Before → After", flush=True)
    for area, forced in [("kurla", {"tide_level_m": 4.8}), ("pune", {"dam_discharge_cusecs": 45000}),
                         ("pcmc", {"dam_discharge_cusecs": 15000})]:
        print(area, json.dumps(pilots(area, forced)), flush=True)
        city = "mumbai" if area == "kurla" else area
        print(city + " city", json.dumps(city_runs(city, forced)), flush=True)
    result = post("/pilots/kurla", "optimize-pumps",
                  {"base_scenario": "network", "tide_level_m": 4.8, "pump_count": 2, "capacity_l_per_s": 300})
    replay = replays["/pilots/kurla"]
    start, end = DEMO_ROUTES["kurla"]
    query = urlencode({"start": start, "end": end, "time": result["frames"][-1]["time"], "sim_id": result["sim_id"]})
    status, routed = handle_get(replay, "/pilots/kurla/api/v1/routes?" + query, api_prefix="/pilots/kurla/api/v1")
    assert status == HTTPStatus.OK and routed["sim_id"] == result["sim_id"]
    print("Kurla optimizer", json.dumps({key: result[key] for key in
          ("compute_ms", "evaluations_run", "recommended_pumps", "impact")}), flush=True)
    print("Kurla /routes accepted the winning simulation.", flush=True)


if __name__ == "__main__":
    main()

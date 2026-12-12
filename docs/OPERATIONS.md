# Data setup and operations

Start with the [project README](../README.md) for installation and the synthetic demo. Run commands in this guide from the repository root.

- [Launch the Maharashtra command center](#launch-the-maharashtra-command-center)
- [Build the citywide runs](#build-the-citywide-runs)
- [Run the first prototype](#run-the-first-prototype)
- [Run the real-terrain demo](#run-the-real-terrain-demo)
- [Replay a Mumbai storm](#replay-a-mumbai-storm)
- [Replay the Pune and Pimpri-Chinchwad pilots](#replay-the-pune-and-pimpri-chinchwad-pilots)
- [Add upstream inflow to a historical replay](#add-upstream-inflow-to-a-historical-replay)
- [Run a 0–3 hour forecast scenario](#run-a-03-hour-forecast-scenario)
- [Use the local routing API](#use-the-local-routing-api)
- [Check the forecast rainfall against satellite estimates](#check-the-forecast-rainfall-against-satellite-estimates)
- [Check a replay against flood observations](#check-a-replay-against-flood-observations)
- [Compound-flood and pump planning scenarios](#compound-flood-and-pump-planning-scenarios)

A project based on SIH26085 that aims to estimate where urban streets will flood over the next 0–3 hours. It combines rainfall forecasts, terrain elevation, and storm-drain capacity to estimate how water moves and where it collects.

See the [requirements checklist](requirements.md) for the project scope and source links.

## Launch the Maharashtra command center

```sh
.venv/bin/python demo.py
```

Open the [Command Overview](http://127.0.0.1:8001/) to compare the July benchmark across [Mumbai](http://127.0.0.1:8001/cities/mumbai/), [Pune](http://127.0.0.1:8001/cities/pune/) and [PCMC](http://127.0.0.1:8001/cities/pcmc/). The linked 30 m labs are [Kurla](http://127.0.0.1:8001/pilots/kurla/), [Sinhagad Rd](http://127.0.0.1:8001/pilots/pune/) and [Old Sangvi](http://127.0.0.1:8001/pilots/pcmc/). Live whole-city and Street Lab pages use MapLibre GL JS 6 with OpenFreeMap Liberty by default, plus Classic OSM, Esri satellite, Minimal Light and Dark Command. Choose **Offline Terrain** for local Copernicus elevation. If the basemap cannot load or WebGL2 is unavailable, the viewer opens the local terrain map automatically. Standalone replay exports load no external assets. [MapLibre v6](https://maplibre.org/maplibre-gl-js/docs/guides/v5-to-v6-migration-guide/) · [OpenFreeMap attribution and terms](https://openfreemap.org/#attribution) · [OSM Standard tile usage](https://operations.osmfoundation.org/policies/tiles/) · [Esri imagery and usage terms](https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer)

For the five-minute professor demo, start at Overview, run Pune’s **2× Cloudburst** and compare Deccan → Aundh, then zoom in at Baner. Switch to Kurla to show multilingual alerts, hospital routing, a verified road closure and a virtual pump. Finish with **Audit & Methodology**. Rehearse with a separate database using `--reports-db <path> --fresh-db`, which clears reports only in the selected database. [Five-minute walkthrough and exact steps](DEMO_WALKTHROUGH.md)

Use the Sun/Moon button beside Audit to switch themes. The selection follows you across the command center. Dark Mode switches Streets or Minimal Light to Dark Command, while Classic OSM, Satellite and Offline Terrain stay selected. The same theme control works in standalone HTML exports.

Run the browser layout audit with `.venv/bin/python -m tests.browser.verify_ui_layout`. It requires Node.js with Puppeteer available and uses Chrome (set `CHROME_PATH` for another executable). It starts its own demo with a temporary reports database and checks all seven pages at three viewport sizes in Light and Dark, plus the terrain fallback and the standalone export. The audit intercepts Classic OSM tile requests with a local fixture to avoid sending automated traffic to the public OSM tile service.

## Build the citywide runs

```sh
.venv/bin/python -m pravah.cities.city_data
.venv/bin/python -m pravah.cities.city_nowcast
.venv/bin/python demo.py
```

The first command caches the South Mumbai Copernicus tile and the OSM arterial roads and facilities. Bring the Pune-region DEM and July GFS files from the earlier setup. The default city build writes GeoTIFFs, forcing and JSON metadata to `outputs/cities/20240724T18Z_20240724T22Z/`. The demo loads that cache alongside its 30 m pilot labs. Pass `--city-run <folder>` to select another build. Running `python -m pravah.server.route_server --forecast-run <folder>` by itself opens the legacy Kurla viewer at `/`. Add `--city-run <folder>` to enable the command center there. [Pune-region DEM](#replay-the-pune-and-pimpri-chinchwad-pilots) · [July GFS](#replay-an-archived-weather-model-forecast) · [OpenStreetMap data and ODbL](https://www.openstreetmap.org/copyright)

| Method | City endpoint | Inputs and output |
| --- | --- | --- |
| GET | `/api/v1/cities` | Latest-frame rain, peak depth, land coverage and flagged arterial road length for Mumbai, Pune and PCMC. Average land rainfall covers all six intervals. |
| GET | `/cities/{city}/api/v1/overview` | Optional ISO `time` and `sim_id`. Returns row-major depths in cm, a UTM grid transform, six-frame locality timelines and chokepoints. Sea and uncovered cells are `null`. |
| GET | `/cities/{city}/api/v1/routes` | `start_locality` and `end_locality`, or four endpoint coordinates, or two OSM node IDs in `start` and `end`. Also accepts `time`, `sim_id` and `vehicle`. The alternatives are screened at that frame, with lookahead for remaining frames. |
| GET | `/cities/{city}/api/v1/evacuate` | `lat` and `lon`, optional `time`, `vehicle` and `sim_id`. Returns a dry mapped hospital or shelter reachable on screened arterial links when one is available. |
| POST | `/cities/{city}/api/v1/simulate` | JSON with `rainfall_multiplier` from 0.25 to 3 or six uniform `rainfall_mm` values. Optional `pumps` have `capacity_l_per_s` and either zero-based `row` and `col` or `lat` and `lon`. Use the returned `sim_id` to inspect or route against the result. |
| POST | `/cities/{city}/api/v1/micro-zoom` | `{"locality_id":"baner"}` or latitude and longitude. Accepts `sim_id`, `rainfall_multiplier` (0.25–3) and up to four pumps in zero-based local grid coordinates. Returns six 30 m frames for a 900 m square with roads, facilities, water budgets and a final-frame comparison to the containing macro cell. |
| GET | `/cities/{city}/api/v1/chokepoints`, `/cities/{city}/api/v1/triage` | Optional `time` and `sim_id`. The watchlist compares the exact cell with the maximum valid-land depth in the surrounding 3 × 3 window. Triage adds area, roads, facilities, priorities and verified contacts. |
| GET | `/cities/{city}/api/v1/export.geojson` | Optional `time`, `sim_id` and `min_depth_cm` (default 10). Downloads WGS84 cell polygons and catalog points. |
| GET | `/cities/{city}/api/v1/sitrep` | Optional `time`, `sim_id` and `format=json\|text`. Returns the city situation report with rainfall, operational impacts and methodology. |
| GET | `/cities/{city}/api/v1/advisory` | Optional `time`, `locality_id`, `sim_id` and `lang=en\|mr\|hi\|all`. Includes a short, labelled model advisory and verified emergency contacts. |

```sh
curl 'http://127.0.0.1:8001/cities/pune/api/v1/routes?start_locality=kothrud&end_locality=hadapsar&vehicle=car&time=2024-07-25T01%3A00%3A00Z'
```

Mumbai uses 250 m cells. Pune and PCMC use 200 m cells. These domains use rectangular coverage without ward polygons. Each macro cell samples its containing 0.25° NOAA GFS cell. Two half-hour amounts are computed from each hourly accumulation change. **Fetch Live GFS** builds the Street Lab forecast in the background. The city grids then solve against the matching saved GRIB inputs. If an imported Street Lab run has no usable matching GFS files, the city screens show the saved city archive and label the difference. Supply `--gfs-dir`, `--cycle-utc` and `--start-utc` to prebuild another saved NOAA cycle, or `--imerg-dir` to use matching local single-cell IMERG series where available.

The city solver starts dry and models surface flow, simplified infiltration, virtual pumps and coastal discharge. Pipe networks remain in the 30 m labs. Coast-connected low cells act as zero-stage sinks, with no tide or backwater. The land and roads flagged in the city overview use a 10 cm threshold. Locality status changes to caution at 5 cm and flooded at 15 cm. Bridge and tunnel road levels lack assessed depths and are excluded from screened alternatives. Locality points are OSM reference features. A chokepoint label marks a location to inspect. Confirm road conditions and facility access in the field.

For operational triage, the watchlist uses 10 cm for caution and 20 cm for submergence. The city triage arterial total counts road segments in cells at or above 15 cm. Catalog ward and zone labels are operational references. Emergency contacts in the API carry links to their official sources. At 30 m, on-demand zooms use the containing macro cell's rainfall schedule and ground terrain. Non-coastal edges of the zoom are closed, so differences in peak depth reflect both local terrain and model boundaries. The output records whether an additional micro rainfall multiplier was applied.

To export an existing 30 m pilot, use `/pilots/{id}/api/v1/export.geojson` (or `/api/v1/export.geojson` in single-pilot mode). Supply an exact `time` and optionally `scenario`, `sim_id` and `min_depth_cm` (default 5). The download includes modelled depths, available dominant drivers, illustrative stormwater junctions and active verified report markers. City and pilot exports use exact projected cell corners and include the WGS84 model grid footprint. A city grid can extend slightly beyond its nominal geographic rectangle at the edges.

## Run the first prototype

Run `python3 -m pravah.model.simulation` from this directory. The script uses standard Python and synthetic rainfall to compare two storms on one street. It reports how much water enters, drains, and remains during each interval, along with the average depth in a fixed pool.

The street model starts dry, assumes all rain runs into the pool, and uses a fixed drain capacity.

Run `python3 -m pravah.model.terrain` to see water move between two neighbouring areas at different elevations. The second example follows one storm with a drain in the lower area. Each interval adds rainfall, moves water between the cells, and drains water from the lower cell. The model assumes level ground within each cell, instant redistribution, and a fixed drain capacity.

Run `.venv/bin/python -m pravah.model.grid` for a 3 × 3 terrain with a drain in the centre. It prints the interval water balance and final depths. The solver uses sub-stepped Manning transfers between orthogonal cells. Its timing has yet to be calibrated against measured flow. Run `.venv/bin/python -m unittest tests.unit.test_grid` to check the grid model.

## Run the real-terrain demo

The sample uses a 900 m square near Kurla, Mumbai, centred at 19.0630° N, 72.8825° E. It resamples [Copernicus DEM GLO-30](https://registry.opendata.aws/copernicus-dem/) onto a 30 m grid in UTM zone 43N, then writes a GeoTIFF of simulated water depth in centimetres. The elevations can include roofs and vegetation. The demo applies synthetic rain with a closed boundary and no drainage network.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
mkdir -p data/terrain data/roads data/imerg
curl --fail --location \
  https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N19_00_E072_00_DEM/Copernicus_DSM_COG_10_N19_00_E072_00_DEM.tif \
  --output data/terrain/kurla_copernicus.tif
.venv/bin/python -m pravah.model.real_terrain
```

Elevation source: Copernicus DEM GLO-30, 2021 release via AWS, tile N19 E072. [Licence and attribution terms](https://dataspace.copernicus.eu/sites/default/files/media/files/2025-06/copernicus_contributing_mission_data_access_v2_cop_dem_licenses.pdf#page=15). Produced using Copernicus WorldDEM-30 © DLR e.V. 2010–2014 and © Airbus Defence and Space GmbH 2014–2018 provided under COPERNICUS by the European Union and ESA; all rights reserved.

When `data/roads/<area>_osm_map.json` exists, the solver uses mapped footprints and buffered roads and railways to estimate fractional land cover. Pass `--roads` to use another extract. Unclassified cells use 75% impervious cover, Manning friction 0.035 and an 8 mm/h pervious infiltration rate. Without a map extract the solver uses a fully impervious surface. `--substep-seconds` sets the maximum internal step (60 seconds by default). Timed runs still write one depth band every 30 minutes. Each band includes `infiltrated_litres` and `balance_error_l`.

## Replay a Mumbai storm

The sample replays 02:00–05:00 IST on 8 July 2024. It uses a single 0.1° cell of [NASA GPM IMERG Final V07 via NOAA](https://erddap.aoml.noaa.gov/hdb/erddap/info/precipitation_2024_v07/index.html), at 19.05° N, 72.85° E. Each rate in mm/hour is multiplied by half an hour to get the amount applied to every terrain cell. These are satellite estimates for a broad area. The replay uses a closed boundary and no drains, and needs local observations before its depths can be validated.

```sh
mkdir -p data/imerg
curl --fail --location --globoff \
  'https://erddap.aoml.noaa.gov/hdb/erddap/griddap/precipitation_2024_v07.csv?precipitation[(2024-07-07T20:30:00Z):1:(2024-07-07T23:00:00Z)][(19.05)][(72.85)]' \
  --output data/imerg/kurla_imerg_2024-07-08.csv
.venv/bin/python -m pravah.model.real_terrain --rainfall data/imerg/kurla_imerg_2024-07-08.csv
```

The replay writes `outputs/replays/kurla_replay_depth.tif` with six depth layers, one for the end of each 30-minute interval. NASA product DOI [10.5067/GPM/IMERG/3B-HH/07](https://doi.org/10.5067/GPM/IMERG/3B-HH/07).

Run `.venv/bin/python -m pravah.server.replay_map` after the replay to export the offline viewer, then open `outputs/replays/kurla_replay_map.html` in a browser. The slider selects a depth layer. Select a map cell to inspect its depth, elevation, and coordinates.

To compare drainage against that baseline, place the [illustrative inlets](../examples/kurla_illustrative_inlets.csv) into the same replay and export both runs:

```sh
.venv/bin/python -m pravah.model.real_terrain --rainfall data/imerg/kurla_imerg_2024-07-08.csv \
  --inlets examples/kurla_illustrative_inlets.csv
.venv/bin/python -m pravah.server.replay_map --compare-replay outputs/replays/kurla_replay_drained_depth.tif
```

Open `outputs/replays/kurla_drainage_comparison.html` and toggle **Use illustrative inlets**. The example places inlets in three distinct cells where the baseline pooled water. Their coordinates and capacities are demonstration inputs. In this scenario, each inlet directly removes water from its cell, limited by its rate and the water present.

For a shared bottleneck, run the [illustrative pipe network](../examples/kurla_illustrative_network.json) and export its comparison:

```sh
.venv/bin/python -m pravah.model.real_terrain --rainfall data/imerg/kurla_imerg_2024-07-08.csv \
  --network examples/kurla_illustrative_network.json
.venv/bin/python -m pravah.server.replay_map --compare-replay outputs/replays/kurla_replay_network_depth.tif \
  --output outputs/replays/kurla_network_comparison.html
```

Toggle **Use illustrative pipe network** in the exported map. Inlets feed one shared junction and an outlet beyond the study area. Each step admits surface water, moves it at most one pipe hop, and returns anything beyond a junction's storage limit to the surface. A pipe with a zero capacity is closed. This example uses assumed storage and capacity, and represents overflow without calculating pipe pressures or travel times.

Overlay road centre lines on the same replay:

```sh
curl --fail --location --compressed \
  'https://api.openstreetmap.org/api/0.6/map.json?bbox=72.8779,19.0586,72.8871,19.0674' \
  --output data/roads/kurla_osm_map.json
.venv/bin/python -m pravah.server.replay_map --roads data/roads/kurla_osm_map.json \
  --compare-replay outputs/replays/kurla_replay_network_depth.tif
```

Open `outputs/replays/kurla_road_screening.html`. The exporter splits road lines wherever they cross a terrain cell. The map flags each piece when that cell reaches the illustrative 10 cm threshold and shows the flagged length at the selected time. Bridges, tunnels and roads tagged at a separate level are drawn but excluded from the screening. Road geometry reflects the map at download time and cannot establish access or passability during the 2024 event. Road data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), ODbL.

Generate a route comparison for one demo trip between two OpenStreetMap road nodes:

```sh
.venv/bin/python -m pravah.server.replay_map --roads data/roads/kurla_osm_map.json \
  --compare-replay outputs/replays/kurla_replay_network_depth.tif \
  --route 7380517077 13394483489
```

Open `outputs/replays/kurla_route_comparison.html`. The shortest route minimizes mapped length. The alternative also excludes road edges that cross model cells at or above 10 cm, plus separate levels where the model cannot estimate road depth. Routes stay inside the study square and use shared road nodes, mapped one-way directions, and basic motor access tags. The demo does not apply turn restrictions, verified closures, or changing conditions over the duration of a trip.

## Replay the Pune and Pimpri-Chinchwad pilots

Pass `--area` to select a pilot. Each pilot uses a 900 m square of 30 m cells. The original Mumbai commands select `kurla` by default.

| Area | Centre | Historical rainfall window (IST) |
| --- | --- | --- |
| `pune` | Sinhagad Road, 18.4795° N, 73.8220° E | 25 July 2024, 03:30–06:30 |
| `pcmc` | Old Sangvi, 18.5750° N, 73.8240° E | 25 July 2024, 03:30–06:30 |

Download the shared Copernicus DEM GLO-30 tile (2021 release, N18 E073, same licence and attribution as the Kurla tile) and [NASA IMERG Final V07 samples via NOAA](https://erddap.aoml.noaa.gov/hdb/erddap/info/precipitation_2024_v07/index.html). The pilots use separate IMERG cells.

```sh
mkdir -p data/terrain data/roads data/imerg
curl --fail --location \
  'https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N18_00_E073_00_DEM/Copernicus_DSM_COG_10_N18_00_E073_00_DEM.tif' \
  --output data/terrain/pune_region_copernicus.tif
rain_url='https://erddap.aoml.noaa.gov/hdb/erddap/griddap/precipitation_2024_v07.csv?precipitation[(2024-07-24T22:00:00Z):1:(2024-07-25T00:30:00Z)]'
curl --fail --location --globoff "${rain_url}[(18.45)][(73.85)]" \
  --output data/imerg/pune_imerg_2024-07-25.csv
curl --fail --location --globoff "${rain_url}[(18.55)][(73.85)]" \
  --output data/imerg/pcmc_imerg_2024-07-25.csv
.venv/bin/python -m pravah.model.real_terrain --area pune --rainfall data/imerg/pune_imerg_2024-07-25.csv
.venv/bin/python -m pravah.model.real_terrain --area pcmc --rainfall data/imerg/pcmc_imerg_2024-07-25.csv
```

The commands write `outputs/replays/pune_replay_depth.tif` and `outputs/replays/pcmc_replay_depth.tif` with six half-hour depth layers each. These baselines apply the historical satellite rain uniformly within each pilot with no drains or upstream river inflow. Upstream flow is needed to represent the documented river flooding.

Download an OpenStreetMap extract for each pilot and use it to export the offline road maps. Omit `--roads` for a depth-only map.

```sh
curl --fail --location --compressed \
  'https://api.openstreetmap.org/api/0.6/map.json?bbox=73.8174,18.4751,73.8266,18.4839' \
  --output data/roads/pune_osm_map.json
curl --fail --location --compressed \
  'https://api.openstreetmap.org/api/0.6/map.json?bbox=73.8194,18.5706,73.8286,18.5794' \
  --output data/roads/pcmc_osm_map.json
.venv/bin/python -m pravah.server.replay_map --area pune --roads data/roads/pune_osm_map.json
.venv/bin/python -m pravah.server.replay_map --area pcmc --roads data/roads/pcmc_osm_map.json
```

Open `outputs/replays/pune_road_screening.html` or `outputs/replays/pcmc_road_screening.html`. These maps use present-day road geometry with the historical rainfall replay. Road data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), ODbL.

## Add upstream inflow to a historical replay

`--inflow` adds water at an edge cell before each routing step. Set `start_utc` to the replay start with a UTC offset. Give each entry its latitude and longitude inside an edge cell and six `flow_m3s` values in interval order. Each rate is the average cubic metres per second over one half hour. For example, 0.04 m³/s adds 72,000 litres in 30 minutes. Include a `source` that identifies the data or labels the rates as illustrative.

```sh
.venv/bin/python -m pravah.model.real_terrain --area pune --rainfall data/imerg/pune_imerg_2024-07-25.csv \
  --inflow examples/pune_illustrative_inflow.json
.venv/bin/python -m pravah.model.real_terrain --area pcmc --rainfall data/imerg/pcmc_imerg_2024-07-25.csv \
  --inflow examples/pcmc_illustrative_inflow.json
.venv/bin/python -m pravah.server.replay_map --area pune --replay outputs/replays/pune_replay_inflow_depth.tif \
  --output outputs/replays/pune_inflow_map.html
.venv/bin/python -m pravah.server.replay_map --area pcmc --replay outputs/replays/pcmc_replay_inflow_depth.tif \
  --output outputs/replays/pcmc_inflow_map.html
```

These examples use assumed rates at edge cells near the mapped Mutha and Pavana channels. The map shows the inflow source and interval volume. With inflow alone, surface water stays inside the grid.

### Let water leave at the downstream edge

`--outlets` opens selected edge cells. After surface routing, each outlet removes water above `crest_depth_cm` (a depth relative to the terrain cell) up to `max_flow_m3s` multiplied by the interval length. The examples use a 2 cm crest and a cap of 0.02 m³/s, or 36,000 litres per half-hour. Water exits here before the storm drains run. All other edges stay closed except for prescribed inflows.

```sh
.venv/bin/python -m pravah.model.real_terrain --area pune --rainfall data/imerg/pune_imerg_2024-07-25.csv \
  --inflow examples/pune_illustrative_inflow.json --outlets examples/pune_illustrative_outlets.json
.venv/bin/python -m pravah.model.real_terrain --area pcmc --rainfall data/imerg/pcmc_imerg_2024-07-25.csv \
  --inflow examples/pcmc_illustrative_inflow.json --outlets examples/pcmc_illustrative_outlets.json
.venv/bin/python -m pravah.server.replay_map --area pune --replay outputs/replays/pune_replay_inflow_outlets_depth.tif \
  --output outputs/replays/pune_outlet_map.html
.venv/bin/python -m pravah.server.replay_map --area pcmc --replay outputs/replays/pcmc_replay_inflow_outlets_depth.tif \
  --output outputs/replays/pcmc_outlet_map.html
```

The depth layers record rain, infiltration, upstream inflow, downstream discharge, storm-drain discharge, and surface and pipe storage in litres per interval. The maps show the inflow and outlet sources and the separate volumes. The outlet settings are illustrative. An event reconstruction needs measured upstream flows, downstream water levels or a calibrated relationship between water level and discharge, and a check against observed flooding.

## Run a 0–3 hour forecast scenario

`--forecast` reads a rainfall forecast JSON for the selected pilot. Provide a rainfall source label, an issue time, and six consecutive half-hour intervals in order. Each `rain_mm` is the rainfall accumulated over that interval, applied uniformly over the pilot. Give every timestamp a UTC offset. The map shows when the rainfall was issued and the valid time of each simulated depth.

```sh
.venv/bin/python -m pravah.model.real_terrain --area pune --forecast examples/pune_illustrative_forecast.json
.venv/bin/python -m pravah.server.replay_map --area pune --replay outputs/replays/pune_forecast_depth.tif \
  --output outputs/replays/pune_forecast_map.html
```

The example uses assumed rainfall and starts with a dry grid. It exercises the forecast workflow with an unvalidated scenario. IMD's public Mumbai radar page publishes recent observations as images. Its district nowcast API publishes warning categories. A live radar-derived run still needs numerical rainfall forecasts that cover the pilots and the half-hour intervals. [IMD radar products](https://mausam.imd.gov.in/mumbai/index_radar.php) · [IMD API reference](https://api.imd.gov.in/public/api_reference.html)

To test route screening on the forecast, use `.venv/bin/python -m pravah.server.route_server --area pune --replay outputs/replays/pune_forecast_depth.tif --viewer` after downloading the pilot's roads.

### Use rainfall forecast files from another provider

Place `kurla_forecast.json`, `pune_forecast.json`, and `pcmc_forecast.json` in one local folder. Use the same format as the [single-pilot example](../examples/pune_illustrative_forecast.json). All three must cover the same six half-hour intervals. Use the provider's original issue time and put the product, coverage and any conversion assumptions in `source`. Each `rain_mm` is the amount accumulated over one half-hour, representative of that pilot.

```sh
.venv/bin/python -m pravah.forecast.nowcast --forecast-dir data/rain_forecasts/example_run
```

The command reads local files without downloading weather data. It checks each pilot's identity, source, issue time, and time steps before building under `outputs/forecasts/imported/`. Updated input files produce a separate run folder. Pass the folder containing the printed index to `python -m pravah.server.route_server --forecast-run` to open the same three pilots in the route viewer. The drainage comparison options also work with local input files.

For a Doppler-derived run, obtain numerical rainfall forecasts covering the three pilots in this format. The public IMD radar and API pages provide imagery and regional warnings. IMD's Mumbai SWIRLS demonstration link and Radar Data Supply Portal require sign-in. The portal guide describes how to request radar data. Confirm that the requested product contains forecast rainfall amounts, units, coverage and valid times before converting it. [IMD public API reference](https://api.imd.gov.in/public/api_reference.html) · [IMD Mumbai SWIRLS entry](https://nwp.imd.gov.in/fdp_now/menu_1.php) · [IMD radar data request guide](https://radarapi.imd.gov.in/Received_data/dsp_userguide.pdf)

### Try a numeric weather-model forecast

The NOAA Global Forecast System (GFS) adapter provides a test input while Doppler-radar access is pending. After downloading the elevation tiles above, run this from the repository root:

```sh
.venv/bin/python -m pravah.forecast.nowcast
```

The command starts the three-hour window at the next whole hour. It tries the four most recent NOAA model cycles, newest first, until it finds all four hourly rain layers. Open the printed `outputs/forecasts/live/<cycle>_<start>/index.html` for the maps and forecast rainfall totals for Kurla, Sinhagad Road and Old Sangvi. Each map uses the local OpenStreetMap extract when present. The folder appears after all three maps and depth rasters are ready.

To run one pilot manually, choose an available forecast cycle and a whole-hour start. The example uses the 06:00 UTC cycle and a 14:00–17:00 UTC window on 6 December 2026. Use a recent available cycle when NOMADS no longer serves that date.

```sh
.venv/bin/python -m pravah.forecast.gfs_forecast --cycle-utc 2026-12-06T06:00:00Z \
  --start-utc 2026-12-06T14:00:00Z
.venv/bin/python -m pravah.model.real_terrain --area pune \
  --forecast data/gfs/20261206T06Z_20261206T14Z/pune_forecast.json \
  --output outputs/replays/pune_gfs_20261206T14Z_depth.tif
```

The adapter writes raw GRIB2 subsets and one JSON file per pilot. It samples the closest 0.25° cell, subtracts each pair of consecutive rain accumulations, and splits each hourly amount evenly between two half-hour steps. Pune and PCMC can share a GFS cell at this resolution. The forecast keeps the model's initialization separate from the time the last required layer reached NOAA's public archive. [NOAA GFS](https://www.ncei.noaa.gov/products/weather-climate-models/global-forecast) · [NOMADS subsetting](https://nomads.ncep.noaa.gov/info.php?page=opendap_grib_migration) · [NOAA archive](https://registry.opendata.aws/noaa-gfs-bdp-pds/)

### Replay an archived weather-model forecast

Supply both timestamps to `nowcast.py` to rebuild the three maps for a historical forecast window:

```sh
.venv/bin/python -m pravah.forecast.nowcast --cycle-utc 2024-07-24T18:00:00Z \
  --start-utc 2024-07-24T22:00:00Z
```

This example covers 03:30–06:30 IST on 25 July 2024, the same window as the Pune and PCMC satellite replays. The command uses the NOAA file index to fetch only the required surface precipitation records and checks that all four layers reached the archive before or at the window start. Open the printed index under `outputs/forecasts/archive/`. These maps use forecast rain and a dry initial grid. Comparing them with the historical rain replay can reveal differences in the rainfall input. Checking street flood depths requires separate flood observations. [NOAA archive](https://registry.opendata.aws/noaa-gfs-bdp-pds/) · [NOAA partial downloads](https://nomads.ncep.noaa.gov/info.php?page=fastdownload)

### Compare illustrative drainage in the forecast

Add `--compare-drainage` to either forecast command. For the July example, run:

```sh
.venv/bin/python -m pravah.forecast.nowcast --compare-drainage \
  --cycle-utc 2024-07-24T18:00:00Z --start-utc 2024-07-24T22:00:00Z
```

This creates a folder ending in `_drainage`. Toggle **Use illustrative pipe network** on each map to compare the same rainfall with and without drains. The model can store water in junctions, discharge it through an outfall, and return excess water to the surface. The [Kurla layout](../examples/kurla_illustrative_network.json), [Pune layout](../examples/pune_illustrative_network.json), and [PCMC layout](../examples/pcmc_illustrative_network.json) place assumed inlets near modelled low points. The flow and storage values are demonstration assumptions.

Use `--compare-blockage` to add a third scenario:

```sh
.venv/bin/python -m pravah.forecast.nowcast --compare-blockage \
  --cycle-utc 2024-07-24T18:00:00Z --start-utc 2024-07-24T22:00:00Z
```

Open the index in the resulting `_blockage` folder. Under **Drainage scenario**, choose **No Drains**, **Open Drains**, or **Blocked Outfalls**. The blockage sets the pipe outlet capacities to zero from the first interval. Inlets, storage, internal pipe capacities, rain, and terrain stay fixed between the open and blocked networks. Water can still enter and move through pipes, fill their junctions, and return to the surface when storage fills.

Use `--force` after changing a terrain or drainage input, the road extract or the HTML template. A successful rebuild replaces the generated run after all scenarios and maps are ready. `run.json` records the solver version, driver schema version and configured substep. Use `--output-root outputs/replays/comparisons` to build beside an older archive for comparison.

## Use the local routing API

Open all three pilots from a single forecast folder created by `nowcast.py`:

```sh
.venv/bin/python -m pravah.server.route_server \
  --forecast-run outputs/forecasts/archive/20240724T18Z_20240724T22Z_blockage
```

The viewer opens on the Kurla map. Choose **Mumbai · Kurla**, **Pune · Sinhagad Rd**, or **PCMC · Old Sangvi** and move the timeline. **Citizen View** gives you shareable alerts, route and refuge screening, street-level depth charts, and community reports. **Municipal Command** shows priority hotspots, incident moderation, what-if interventions, and the printable dispatch brief. Open **Rainfall, water balance & provenance** for the input and model readings. The viewer needs the OpenStreetMap extracts and terrain files for all three pilots. [Open the local forecast viewer](http://127.0.0.1:8000/)

Drag to pan after zooming in with the wheel or map buttons. **Terrain** is the local backdrop. **Street Map** requests the visible OpenStreetMap tiles in the online viewer and falls back to terrain when any of those tiles fails. A newly exported standalone HTML file embeds the map, advisories, rainfall and street-depth charts, and available cell driver data. Live simulations and report submission require the server. [OpenStreetMap tile usage policy](https://operations.osmfoundation.org/policies/tiles/)

For direct API calls, use `/pilots/<area>/api/v1/replay`, `/pilots/<area>/api/v1/nodes`, or `/pilots/<area>/api/v1/routes`, where `<area>` is `kurla`, `pune`, or `pcmc`.

`GET /api/v1/runs` lists saved runs, the active run, and the refresh state. In that list, a run's top-level rainfall total is the wettest pilot's total. Per-pilot values are in `pilots`. `POST /api/v1/runs/activate` takes `{"run_id":"archive"}` or another listed ID. `POST /api/v1/runs/fetch-live` accepts an empty JSON object or `{"force":true}` and starts a background job. Live forecasts are saved under `outputs/forecasts/live/`. Pass `--runs-root` to discover additional runs. Switches preserve the shared report database and expire earlier what-if IDs. The admin token applies to report moderation.

`GET /api/v1/validation` reports the active run’s solver settings, scenario peaks, recorded water-balance residuals, available GFS–IMERG comparisons, and field and citizen validation. For each pilot it checks local IMERG files named `data/<pilot>_imerg_YYYY-MM-DD.csv` covering the six required intervals. A missing reference or timed depth sample leaves the corresponding metrics empty. The same endpoint is available in single-pilot mode, and standalone exports embed a static audit.

`GET /pilots/<area>/api/v1/advisory` takes a valid frame `time` and optional `scenario`, `sim_id`, `row` and `col`, and `include_reports` (default `true`). Set `lang=en`, `mr`, `hi`, or `all` to load all three advisory translations for instant switching. The response includes `share_text` for WhatsApp or SMS. Advisories can flag observed closures and explain modelled risk, including when the loaded event is an archived replay.

For cell-level accounting, request `/pilots/<area>/api/v1/cell?row=23&column=16&time=2024-07-25T01:00:00Z&scenario=blocked`. In single-pilot mode the endpoint is `/api/v1/cell`. Row and column are zero-based and time is a frame end. The matching GeoTIFF sidecar `*.drivers.json` stores direct rain, infiltration, signed net surface and boundary flow, drainage intake, and drainage overflow in millimetres per interval. The API returns these five values for one cell. Net flow includes upstream inflow and downstream surface discharge. Older runs without sidecars can still serve routes and maps.

Open **Forecast data status** to see the loaded rainfall source, availability time, forecast window, coverage, and street-depth validation status in each pilot. A window is marked **ended** as soon as its final time passes. The grouped API exposes this at `GET /api/v1/status`, and route responses include the selected run's window status. The panel describes the loaded run. Load a fresh run to update the rainfall and depth layers.

Point `--forecast-run` at a `_drainage` folder to screen a trip in both scenarios. The map recalculates the route when you toggle the network. API callers can choose the scenario with `scenario=baseline` or `scenario=network`.

Use a `_blockage` folder to compare all three scenarios in the route viewer. Request `scenario=blocked` to screen a route with the outfalls closed.

### Open one pilot or a historical replay

Start the server after generating the baseline and network replays. The network input is optional. The server listens only on this computer.

```sh
.venv/bin/python -m pravah.server.route_server --network-replay outputs/replays/kurla_replay_network_depth.tif
```

`GET /api/v1/replay` lists the loaded scenarios and valid frame times. `GET /api/v1/nodes` gives eligible OpenStreetMap node IDs and their coordinates. To compare the demo trip at 05:00 IST, run this from a second terminal:

```sh
curl 'http://127.0.0.1:8000/api/v1/routes?start=7380517077&end=13394483489&time=2024-07-07T23:30:00Z&scenario=network'
```

The response includes the shortest route and the screened alternative as GeoJSON lines with distances in metres. When the two nodes are connected but no route passes the screen, `alternative` is `null`. The default scenario is `baseline`. Request one of the listed times with a UTC offset or `Z`. Stop the local server with Ctrl+C.

Set `vehicle=pedestrian`, `two_wheeler`, `car`, or `emergency` to apply the model's 10, 15, 25, or 40 cm threshold. Omitting the parameter preserves the original 10 cm threshold and uses a 26 km/h baseline for ETA. The mode adjusts screening and ETA on the shared directed OSM road graph. Each path reports peak depth, risk and estimated travel time, with a lookahead for the recommended path over the remaining frames. The limits are simulation assumptions. Follow local directions and avoid floodwater.

Turn on **Refuges** to see dry and wet candidates. To check the nearest reachable candidate, choose a start and select **Find Nearest Dry Hospital / Shelter**. `GET /api/v1/shelters` takes `time` and optional `scenario` and `vehicle`. `GET /api/v1/evacuate` also takes `start` and an optional `category` of `any`, `medical`, `shelter` or `high_ground`. Both endpoints use the pilot prefix in the grouped viewer. A destination must be below 5 cm in the selected frame to qualify for the search. Facilities are from the local OSM extract. High-ground points are modelled candidates chosen separately for each drainage scenario. Facility opening, capacity, access and official designation are unverified.

Add `--viewer` to the server command to select your own trip. Search for each street or use **Pick on map** beside the start and destination. On the map, you can move from cell to cell with the arrow keys and select a nearby road point with Enter. The map requests fresh routes as you change the time or drainage scenario. The exported HTML files still work offline with their original demo trip. [Open the local map](http://127.0.0.1:8000/)

For the Pune and PCMC replays, start the server with `.venv/bin/python -m pravah.server.route_server --area pune --viewer` or `.venv/bin/python -m pravah.server.route_server --area pcmc --viewer`. Run one pilot per server and use `--port` to run them simultaneously. The viewer loads an example trip when both road nodes are available in the extract. Try the last frame at 06:30 IST to see whether the shortest route crosses a flagged cell and the model can find an alternative.

### Collect and review citizen reports

In **Citizen View**, choose **Report Waterlogging Here** to use the inspected cell, or **Choose spot on map** to select a different spot. Pending reports add a caution to intersecting routes. A verified depth can only increase the depth used for screening. A verified road closure excludes the cell in every travel mode. In **Municipal Command**, **Resolve** and **Dismiss** remove that report's influence. Each moderation action refreshes the advisory, triage, routes, refuge searches and markers. The model check compares verified depth reports with the original model, including its wet-hit fraction and mean absolute depth error.

Reports use a local SQLite file. Grouped mode defaults to `reports.sqlite3` inside the forecast run. Single-pilot mode defaults to `outputs/reports/street_lab.sqlite3`. Forecast rebuilding replaces generated maps and preserves the report database. Use `--reports-db :memory:` for a disposable demo. Set `--admin-token` to require the same value in the viewer's moderation field or the API's `X-Admin-Token` header.

| Method | Relative API path | Input |
| --- | --- | --- |
| GET | `reports` | Optional `status=all\|pending\|verified\|dismissed\|resolved` and ISO `time` |
| POST | `reports` | JSON with `row` and `col` (zero-based), or WGS84 `lat` and `lon`, and `severity=ankle\|knee\|waist\|road_blocked`. Optional `note`, `reporter_name`, `reported_depth_cm`, `frame_time_utc`. |
| POST | `reports/{id}/confirm` | Empty JSON object |
| POST | `reports/{id}/moderate` | JSON with `status=verified\|dismissed\|resolved`, optional `officer` and `note` |
| GET | `reports/summary` | Exact frame `time` and optional `scenario` |

Use the same single-pilot or grouped API prefix as routing. A report without a frame applies throughout the loaded window for its pilot. Set `include_reports=false` on routes, evacuation or shelters for a model-only comparison. Depth comparisons use model depth minus reported depth. A closure without a depth contributes to the verified count and has no depth error.

### Test interventions and prepare a municipal brief

In the live viewer, choose a drainage scenario and open **Municipal Command**. Change the rainfall multiplier or drain clogging, or place up to six virtual pumps. **Run Live Simulation** switches the depth map, routes, refuge results and cell inspection to the experiment. **Reset** clears the experiment. The impact card measures the largest depth over all six frames and road metres at 10 cm or more in the final frame. The pump accounting records actual water removed.

`POST /simulate` under a pilot's API prefix accepts `base_scenario`, `rainfall_multiplier` or six `rainfall_mm` amounts, `global_clog_pct`, optional `junction_clogs` by junction name or zero-based index, and `pumps` with `row`, `col` and `capacity_l_per_s`. A junction override scales its inlet and outgoing pipe. At 100% global clogging every inlet and pipe is sealed. To demonstrate surcharge, use the blocked-outfall scenario with open intakes or reopen individual upstream junctions via overrides. An experiment ID lasts until eviction from the 24-run cache or a server restart.

`GET /triage` and `GET /dispatch` take a valid frame `time` and either a `scenario` or `sim_id`. Verified reports are included by default. `/dispatch?format=text` produces a copyable planning brief. The score and its component values are available in the triage response, and the bottleneck ranking covers the full event. Hotspots, transport cutoffs and pump estimates are modelled planning inputs. Confirm the field conditions and deployment details before use.

The priority score assigns up to 40 points for depth, 15 for lead time, 15 for flagged roads within 90 m, 20 for facility proximity and 10 for a nearby verified report. After ranking, a hotspot suppresses other peaks within three cells. The pilot alert uses peak effective depth over the remaining frames and can rise to RED for a verified closure within 100 m of a mapped medical access road node.

## Check the forecast rainfall against satellite estimates

Generate the 25 July GFS forecast above and use the Pune and PCMC IMERG files from the historical replay setup:

```sh
mkdir -p outputs/validation
.venv/bin/python -m pravah.operations.evaluate_rainfall \
  --forecast-dir data/gfs/archive/20240724T18Z_20240724T22Z \
  --imerg pune data/imerg/pune_imerg_2024-07-25.csv \
  --imerg pcmc data/imerg/pcmc_imerg_2024-07-25.csv \
  > outputs/validation/rainfall_comparison_2024-07-25.json
```

For Kurla, use the IMERG file from the 8 July Mumbai replay. This forecast window covers 02:30–05:30 IST:

```sh
mkdir -p outputs/validation
.venv/bin/python -m pravah.forecast.nowcast --cycle-utc 2024-07-07T12:00:00Z \
  --start-utc 2024-07-07T21:00:00Z
.venv/bin/python -m pravah.operations.evaluate_rainfall \
  --forecast-dir data/gfs/archive/20240707T12Z_20240707T21Z \
  --imerg kurla data/imerg/kurla_imerg_2024-07-08.csv \
  > outputs/validation/rainfall_comparison_2024-07-08.json
```

The report pairs the forecast and satellite rain by interval start. It multiplies each IMERG rate in mm/hour by 0.5 hours to get millimetres of rain. A negative total difference means the forecast gives less rain than IMERG. The mean absolute interval error averages the size of the six differences. The GFS adapter divides hourly rain evenly between half-hours, so the interval differences include that approximation. The 0.25° GFS and 0.1° IMERG cells cover different areas, and IMERG is an estimate. Use street-level observations to check flood depths separately. [NASA IMERG](https://gpm.nasa.gov/data/imerg) · [NOAA ERDDAP](https://erddap.aoml.noaa.gov/hdb/erddap/info/precipitation_2024_v07/index.html)

## Check a replay against flood observations

Run the public evidence examples against the three historical baselines after generating the replays:

```sh
mkdir -p outputs/validation
.venv/bin/python -m pravah.operations.validate_replay --all-pilots > outputs/validation/public_evidence_validation.json
```

The report gives the checked window, matched count, and exclusion reasons for each pilot. The public examples document local flooding and related events. They currently have zero point matches because the reports lack a confirmed outdoor point and measurement time within the pilot. The reports leave wet/dry scores and depth error empty when the necessary evidence is missing.

Supply an evidence CSV and a replay to check one scenario:

```sh
.venv/bin/python -m pravah.operations.validate_replay examples/kurla_public_evidence.csv \
  --replay outputs/replays/kurla_replay_network_depth.tif
```

Pass `--observations` to the map exporter to display how many records matched the selected scenario:

```sh
.venv/bin/python -m pravah.server.replay_map --area pune \
  --observations examples/pune_public_evidence.csv \
  --output outputs/replays/pune_replay_evidence.html
```

For a usable record, supply a surface observation's latitude, longitude, timestamp with UTC offset, and source. Use `wet` or `dry` for an observed condition, `depth` with a measured depth in centimetres, or `context` for supporting reports. The checker samples the containing cell in the nearest replay frame within 15 minutes and skips exact time ties. A 0.1 cm model threshold is used for wet/dry checks and can be changed with `--wet-threshold-cm`. The counts describe the supplied points, and depth error is reported only for measured depths.

Keep raw data under `data/` and generated results under `outputs/`. Both directories are ignored by Git.

## Compound-flood and pump planning scenarios

In **Municipal Command → What-If Lab**, set a tide for Mumbai or Kurla, or a dam release for Pune or PCMC. These controls run parameterized planning scenarios. The presets, including the 55,000 cusecs July stress case, are model inputs. Mumbai’s Mithi reaches the sea at Mahim Creek. Public records describe how high tide and upstream releases have compounded flooding in the region. [MMRDA Mithi overview](https://mmrda.maharashtra.gov.in/en/divisions/town-country-planning/mithi-river-development-and-protection-authority/overview) · [IMD 2024 monsoon report, Pune case](https://mausamaudit.imd.gov.in/imd_latest/monsoonreport2024.pdf#page=119) · [Maharashtra Pavana telemetry archive](https://nwdp.nwic.gov.in/en/dataset/river-water-level-telemetry-hourly-maharashtra-surface-water-department/resource/e684c4b6-0714-4579-9d42-10991f23501b)

- **Tidal scenarios.** Kurla’s gravity pipe outfalls run at full capacity up to 3.8 m. Above 3.8 m their efficiency drops linearly toward 20%, with a complete lock at 4.5 m. At that lock threshold, Mumbai’s city solver also closes the orthogonal faces between sea and adjacent land at or below the input elevation. This scenario approximates tide and DEM heights on a common vertical reference. The city solver handles coastal surface discharge and the lab models pipe outlet capacity.
- **Dam scenarios.** The model converts cubic feet per second to cubic metres per second using a factor of 0.0283168. It sends **0.1%** of the release above the assumed channel threshold into the fixed 30 m study and **1%** into the whole-city grid. The thresholds are 15,000 cusecs for Pune and 10,000 for PCMC. Pilots use archived inlet cells when available or snap the illustrative inlet location to an edge. City runs choose low cells near the schematic river corridor. The applied water is constant over the six intervals, with no calibrated floodplain rating, travel time or river stage. The cell drivers and domain water balance report the injected water.
- **Pump search.** The optimizer tries up to 10 cells reaching 10 cm, at least 60 m apart, and reruns the same hydraulic solver for each marginal placement. The road objective uses modeled road metres reaching 15 cm at any time in the window. The balanced objective combines remaining flagged roads, excess depth above 15 cm and additional weight near facilities. It evaluates a shortlist and may return fewer pumps than requested if no remaining candidate improves the objective.

| Method and path | Inputs and result |
| --- | --- |
| `POST /pilots/{pilot}/api/v1/simulate` and `POST /cities/{city}/api/v1/simulate` | Existing rainfall and pump options plus `tide_level_m` or `dam_discharge_cusecs` where applicable. The selected planning condition also appears in the associated advisory and brief. |
| `POST /pilots/{pilot}/api/v1/optimize-pumps` | Accepts `pump_count`, `capacity_l_per_s`, `objective` (`balanced`, `roads`, or `peak_depth`) and the existing simulation forcing settings. Returns the six frames, recommended cells, before/after impact and a pilot `sim_id` accepted by the existing map and routing APIs. |
| `POST /cities/{city}/api/v1/micro-zoom` | Add `auto_optimize_pumps` from 1 to 4 to test 300 L/s pumps in the selected 900 m tile. The zoom retains its existing local rainfall and terrain model and reports the recommended cells and comparison. |

For example, use the July benchmark with a tidal lock and two pumps in Kurla:

```sh
curl -fsS http://127.0.0.1:8001/pilots/kurla/api/v1/optimize-pumps \
  -H 'Content-Type: application/json' \
  -d '{"base_scenario":"network","tide_level_m":4.8,"pump_count":2,"capacity_l_per_s":300}'
```

Run the archived comparison with `.venv/bin/python -m benchmarks.compound_flooding` when the July pilot and city caches are present.

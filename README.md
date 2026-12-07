# Urban Flood Nowcasting System

A project based on SIH26085 that aims to estimate where urban streets will flood over the next 0–3 hours. It combines rainfall forecasts, terrain elevation, and storm-drain capacity to estimate how water moves and where it collects.

See the [requirements checklist](docs/requirements.md) for the project scope and source links.

## Run the first prototype

Run `python3 simulation.py` from this directory. The script uses standard Python and synthetic rainfall to compare two storms on one street. It reports how much water enters, drains, and remains during each interval, along with the average depth in a fixed pool.

The street model starts dry, assumes all rain runs into the pool, and uses a fixed drain capacity.

Run `python3 terrain.py` to see water move between two neighbouring areas at different elevations. The second example follows one storm with a drain in the lower area. Each interval adds rainfall, moves water between the cells, and drains water from the lower cell. The model assumes level ground within each cell, instant redistribution, and a fixed drain capacity.

Run `python3 grid.py` for a 3 × 3 terrain with a drain in the centre. It prints the water balance during the storm and a grid of final depths. This prototype uses synthetic uniform rainfall, a closed boundary, and a simplified rule for sharing water across neighbouring cells. Its timing has yet to be calibrated against real flow. Run `python3 -m unittest test_grid` to check the grid model.

## Run the real-terrain demo

The sample uses a 900 m square near Kurla, Mumbai, centred at 19.0630° N, 72.8825° E. It resamples [Copernicus DEM GLO-30](https://registry.opendata.aws/copernicus-dem/) onto a 30 m grid in UTM zone 43N, then writes a GeoTIFF of simulated water depth in centimetres. The elevations can include roofs and vegetation. The demo applies synthetic rain with a closed boundary and no drainage network.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
mkdir -p data
curl --fail --location \
  https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N19_00_E072_00_DEM/Copernicus_DSM_COG_10_N19_00_E072_00_DEM.tif \
  --output data/kurla_copernicus.tif
.venv/bin/python real_terrain.py
```

Elevation source: Copernicus DEM GLO-30, 2021 release via AWS, tile N19 E072. [Licence and attribution terms](https://dataspace.copernicus.eu/sites/default/files/media/files/2025-06/copernicus_contributing_mission_data_access_v2_cop_dem_licenses.pdf#page=15). Produced using Copernicus WorldDEM-30 © DLR e.V. 2010–2014 and © Airbus Defence and Space GmbH 2014–2018 provided under COPERNICUS by the European Union and ESA; all rights reserved.

## Replay a Mumbai storm

The sample replays 02:00–05:00 IST on 8 July 2024. It uses a single 0.1° cell of [NASA GPM IMERG Final V07 via NOAA](https://erddap.aoml.noaa.gov/hdb/erddap/info/precipitation_2024_v07/index.html), at 19.05° N, 72.85° E. Each rate in mm/hour is multiplied by half an hour to get the amount applied to every terrain cell. These are satellite estimates for a broad area. The replay uses a closed boundary and no drains, and needs local observations before its depths can be validated.

```sh
curl --fail --location --globoff \
  'https://erddap.aoml.noaa.gov/hdb/erddap/griddap/precipitation_2024_v07.csv?precipitation[(2024-07-07T20:30:00Z):1:(2024-07-07T23:00:00Z)][(19.05)][(72.85)]' \
  --output data/kurla_imerg_2024-07-08.csv
.venv/bin/python real_terrain.py --rainfall data/kurla_imerg_2024-07-08.csv
```

The replay writes `outputs/kurla_replay_depth.tif` with six depth layers, one for the end of each 30-minute interval. NASA product DOI [10.5067/GPM/IMERG/3B-HH/07](https://doi.org/10.5067/GPM/IMERG/3B-HH/07).

Run `.venv/bin/python replay_map.py` after the replay to export the offline viewer, then open `outputs/kurla_replay_map.html` in a browser. The slider selects a depth layer. Select a map cell to inspect its depth, elevation, and coordinates.

To compare drainage against that baseline, place the [illustrative inlets](examples/kurla_illustrative_inlets.csv) into the same replay and export both runs:

```sh
.venv/bin/python real_terrain.py --rainfall data/kurla_imerg_2024-07-08.csv \
  --inlets examples/kurla_illustrative_inlets.csv
.venv/bin/python replay_map.py --compare-replay outputs/kurla_replay_drained_depth.tif
```

Open `outputs/kurla_drainage_comparison.html` and toggle **Use illustrative inlets**. The example places inlets in three distinct cells where the baseline pooled water. Their coordinates and capacities are demonstration inputs. In this scenario, each inlet directly removes water from its cell, limited by its rate and the water present.

For a shared bottleneck, run the [illustrative pipe network](examples/kurla_illustrative_network.json) and export its comparison:

```sh
.venv/bin/python real_terrain.py --rainfall data/kurla_imerg_2024-07-08.csv \
  --network examples/kurla_illustrative_network.json
.venv/bin/python replay_map.py --compare-replay outputs/kurla_replay_network_depth.tif \
  --output outputs/kurla_network_comparison.html
```

Toggle **Use illustrative pipe network** in the exported map. Inlets feed one shared junction and an outlet beyond the study area. Each step admits surface water, moves it at most one pipe hop, and returns anything beyond a junction's storage limit to the surface. A pipe with a zero capacity is closed. This example uses assumed storage and capacity, and represents overflow without calculating pipe pressures or travel times.

Overlay road centre lines on the same replay:

```sh
curl --fail --location --compressed \
  'https://api.openstreetmap.org/api/0.6/map.json?bbox=72.8779,19.0586,72.8871,19.0674' \
  --output data/kurla_osm_map.json
.venv/bin/python replay_map.py --roads data/kurla_osm_map.json \
  --compare-replay outputs/kurla_replay_network_depth.tif
```

Open `outputs/kurla_road_screening.html`. The exporter splits road lines wherever they cross a terrain cell. The map flags each piece when that cell reaches the illustrative 10 cm threshold and shows the flagged length at the selected time. Bridges, tunnels and roads tagged at a separate level are drawn but excluded from the screening. Road geometry reflects the map at download time and cannot establish access or passability during the 2024 event. Road data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), ODbL.

Generate a route comparison for one demo trip between two OpenStreetMap road nodes:

```sh
.venv/bin/python replay_map.py --roads data/kurla_osm_map.json \
  --compare-replay outputs/kurla_replay_network_depth.tif \
  --route 7380517077 13394483489
```

Open `outputs/kurla_route_comparison.html`. The shortest route minimizes mapped length. The alternative also excludes road edges that cross model cells at or above 10 cm, plus separate levels where the model cannot estimate road depth. Routes stay inside the study square and use shared road nodes, mapped one-way directions, and basic motor access tags. The demo does not apply turn restrictions, verified closures, or changing conditions over the duration of a trip.

## Replay the Pune and Pimpri-Chinchwad pilots

Pass `--area` to select a pilot. Each pilot uses a 900 m square of 30 m cells. The original Mumbai commands select `kurla` by default.

| Area | Centre | Historical rainfall window (IST) |
| --- | --- | --- |
| `pune` | Sinhagad Road, 18.4795° N, 73.8220° E | 25 July 2024, 03:30–06:30 |
| `pcmc` | Old Sangvi, 18.5750° N, 73.8240° E | 25 July 2024, 03:30–06:30 |

Download the shared Copernicus DEM GLO-30 tile (2021 release, N18 E073, same licence and attribution as the Kurla tile) and [NASA IMERG Final V07 samples via NOAA](https://erddap.aoml.noaa.gov/hdb/erddap/info/precipitation_2024_v07/index.html). The pilots use separate IMERG cells.

```sh
mkdir -p data
curl --fail --location \
  'https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N18_00_E073_00_DEM/Copernicus_DSM_COG_10_N18_00_E073_00_DEM.tif' \
  --output data/pune_region_copernicus.tif
rain_url='https://erddap.aoml.noaa.gov/hdb/erddap/griddap/precipitation_2024_v07.csv?precipitation[(2024-07-24T22:00:00Z):1:(2024-07-25T00:30:00Z)]'
curl --fail --location --globoff "${rain_url}[(18.45)][(73.85)]" \
  --output data/pune_imerg_2024-07-25.csv
curl --fail --location --globoff "${rain_url}[(18.55)][(73.85)]" \
  --output data/pcmc_imerg_2024-07-25.csv
.venv/bin/python real_terrain.py --area pune --rainfall data/pune_imerg_2024-07-25.csv
.venv/bin/python real_terrain.py --area pcmc --rainfall data/pcmc_imerg_2024-07-25.csv
```

The commands write `outputs/pune_replay_depth.tif` and `outputs/pcmc_replay_depth.tif` with six half-hour depth layers each. These baselines apply the historical satellite rain uniformly within each pilot with no drains or upstream river inflow. Upstream flow is needed to represent the documented river flooding.

Download an OpenStreetMap extract for each pilot and use it to export the offline road maps. Omit `--roads` for a depth-only map.

```sh
curl --fail --location --compressed \
  'https://api.openstreetmap.org/api/0.6/map.json?bbox=73.8174,18.4751,73.8266,18.4839' \
  --output data/pune_osm_map.json
curl --fail --location --compressed \
  'https://api.openstreetmap.org/api/0.6/map.json?bbox=73.8194,18.5706,73.8286,18.5794' \
  --output data/pcmc_osm_map.json
.venv/bin/python replay_map.py --area pune --roads data/pune_osm_map.json
.venv/bin/python replay_map.py --area pcmc --roads data/pcmc_osm_map.json
```

Open `outputs/pune_road_screening.html` or `outputs/pcmc_road_screening.html`. These maps use present-day road geometry with the historical rainfall replay. Road data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), ODbL.

## Add upstream inflow to a historical replay

`--inflow` adds water at an edge cell before each routing step. Set `start_utc` to the replay start with a UTC offset. Give each entry its latitude and longitude inside an edge cell and six `flow_m3s` values in interval order. Each rate is the average cubic metres per second over one half hour. For example, 0.04 m³/s adds 72,000 litres in 30 minutes. Include a `source` that identifies the data or labels the rates as illustrative.

```sh
.venv/bin/python real_terrain.py --area pune --rainfall data/pune_imerg_2024-07-25.csv \
  --inflow examples/pune_illustrative_inflow.json
.venv/bin/python real_terrain.py --area pcmc --rainfall data/pcmc_imerg_2024-07-25.csv \
  --inflow examples/pcmc_illustrative_inflow.json
.venv/bin/python replay_map.py --area pune --replay outputs/pune_replay_inflow_depth.tif \
  --output outputs/pune_inflow_map.html
.venv/bin/python replay_map.py --area pcmc --replay outputs/pcmc_replay_inflow_depth.tif \
  --output outputs/pcmc_inflow_map.html
```

These examples use assumed rates at edge cells near the mapped Mutha and Pavana channels. The map shows the inflow source and interval volume. With inflow alone, surface water stays inside the grid.

### Let water leave at the downstream edge

`--outlets` opens selected edge cells. After surface routing, each outlet removes water above `crest_depth_cm` (a depth relative to the terrain cell) up to `max_flow_m3s` multiplied by the interval length. The examples use a 2 cm crest and a cap of 0.02 m³/s, or 36,000 litres per half-hour. Water exits here before the storm drains run. All other edges stay closed except for prescribed inflows.

```sh
.venv/bin/python real_terrain.py --area pune --rainfall data/pune_imerg_2024-07-25.csv \
  --inflow examples/pune_illustrative_inflow.json --outlets examples/pune_illustrative_outlets.json
.venv/bin/python real_terrain.py --area pcmc --rainfall data/pcmc_imerg_2024-07-25.csv \
  --inflow examples/pcmc_illustrative_inflow.json --outlets examples/pcmc_illustrative_outlets.json
.venv/bin/python replay_map.py --area pune --replay outputs/pune_replay_inflow_outlets_depth.tif \
  --output outputs/pune_outlet_map.html
.venv/bin/python replay_map.py --area pcmc --replay outputs/pcmc_replay_inflow_outlets_depth.tif \
  --output outputs/pcmc_outlet_map.html
```

The depth layers record rain, upstream inflow, downstream discharge, storm-drain discharge, and surface and pipe storage in litres per interval. The maps show the inflow and outlet sources and the separate volumes. The outlet settings are illustrative. An event reconstruction needs measured upstream flows, downstream water levels or a calibrated relationship between water level and discharge, and a check against observed flooding.

## Run a 0–3 hour forecast scenario

`--forecast` reads a rainfall forecast JSON for the selected pilot. Provide a rainfall source label, an issue time, and six consecutive half-hour intervals in order. Each `rain_mm` is the rainfall accumulated over that interval, applied uniformly over the pilot. Give every timestamp a UTC offset. The map shows when the rainfall was issued and the valid time of each simulated depth.

```sh
.venv/bin/python real_terrain.py --area pune --forecast examples/pune_illustrative_forecast.json
.venv/bin/python replay_map.py --area pune --replay outputs/pune_forecast_depth.tif \
  --output outputs/pune_forecast_map.html
```

The example uses assumed rainfall and starts with a dry grid. It exercises the forecast workflow with an unvalidated scenario. IMD's public Mumbai radar page publishes recent observations as images. Its district nowcast API publishes warning categories. A live radar-derived run still needs numerical rainfall forecasts that cover the pilots and the half-hour intervals. [IMD radar products](https://mausam.imd.gov.in/mumbai/index_radar.php) · [IMD API reference](https://api.imd.gov.in/public/api_reference.html)

To test route screening on the forecast, use `.venv/bin/python route_server.py --area pune --replay outputs/pune_forecast_depth.tif --viewer` after downloading the pilot's roads.

### Use rainfall forecast files from another provider

Place `kurla_forecast.json`, `pune_forecast.json`, and `pcmc_forecast.json` in one local folder. Use the same format as the [single-pilot example](examples/pune_illustrative_forecast.json). All three must cover the same six half-hour intervals. Use the provider's original issue time and put the product, coverage and any conversion assumptions in `source`. Each `rain_mm` is the amount accumulated over one half-hour, representative of that pilot.

```sh
.venv/bin/python nowcast.py --forecast-dir data/rain_forecasts/example_run
```

The command reads local files without downloading weather data. It checks each pilot's identity, source, issue time, and time steps before building under `outputs/nowcasts/imported/`. Updated input files produce a separate run folder. Pass the folder containing the printed index to `route_server.py --forecast-run` to open the same three pilots in the route viewer. The drainage comparison options also work with local input files.

For a Doppler-derived run, obtain numerical rainfall forecasts covering the three pilots in this format. The public IMD radar and API pages provide imagery and regional warnings. IMD's Mumbai SWIRLS demonstration link and Radar Data Supply Portal require sign-in. The portal guide describes how to request radar data. Confirm that the requested product contains forecast rainfall amounts, units, coverage and valid times before converting it. [IMD public API reference](https://api.imd.gov.in/public/api_reference.html) · [IMD Mumbai SWIRLS entry](https://nwp.imd.gov.in/fdp_now/menu_1.php) · [IMD radar data request guide](https://radarapi.imd.gov.in/Received_data/dsp_userguide.pdf)

### Try a numeric weather-model forecast

The NOAA Global Forecast System (GFS) adapter provides a test input while Doppler-radar access is pending. After downloading the elevation tiles above, run this from the repository root:

```sh
.venv/bin/python nowcast.py
```

The command starts the three-hour window at the next whole hour. It tries the four most recent NOAA model cycles, newest first, until it finds all four hourly rain layers. Open the printed `outputs/nowcasts/<cycle>_<start>/index.html` for the maps and forecast rainfall totals for Kurla, Sinhagad Road and Old Sangvi. Each map uses the local OpenStreetMap extract when present. The folder appears after all three maps and depth rasters are ready.

To run one pilot manually, choose an available forecast cycle and a whole-hour start. The example uses the 06:00 UTC cycle and a 14:00–17:00 UTC window on 6 December 2026. Use a recent available cycle when NOMADS no longer serves that date.

```sh
.venv/bin/python gfs_forecast.py --cycle-utc 2026-12-06T06:00:00Z \
  --start-utc 2026-12-06T14:00:00Z
.venv/bin/python real_terrain.py --area pune \
  --forecast data/gfs/20261206T06Z_20261206T14Z/pune_forecast.json \
  --output outputs/pune_gfs_20261206T14Z_depth.tif
```

The adapter writes raw GRIB2 subsets and one JSON file per pilot. It samples the closest 0.25° cell, subtracts each pair of consecutive rain accumulations, and splits each hourly amount evenly between two half-hour steps. Pune and PCMC can share a GFS cell at this resolution. The forecast keeps the model's initialization separate from the time the last required layer reached NOAA's public archive. [NOAA GFS](https://www.ncei.noaa.gov/products/weather-climate-models/global-forecast) · [NOMADS subsetting](https://nomads.ncep.noaa.gov/info.php?page=opendap_grib_migration) · [NOAA archive](https://registry.opendata.aws/noaa-gfs-bdp-pds/)

### Replay an archived weather-model forecast

Supply both timestamps to `nowcast.py` to rebuild the three maps for a historical forecast window:

```sh
.venv/bin/python nowcast.py --cycle-utc 2024-07-24T18:00:00Z \
  --start-utc 2024-07-24T22:00:00Z
```

This example covers 03:30–06:30 IST on 25 July 2024, the same window as the Pune and PCMC satellite replays. The command uses the NOAA file index to fetch only the required surface precipitation records and checks that all four layers reached the archive before or at the window start. Open the printed index under `outputs/nowcasts/archive/`. These maps use forecast rain and a dry initial grid. Comparing them with the historical rain replay can reveal differences in the rainfall input. Checking street flood depths requires separate flood observations. [NOAA archive](https://registry.opendata.aws/noaa-gfs-bdp-pds/) · [NOAA partial downloads](https://nomads.ncep.noaa.gov/info.php?page=fastdownload)

### Compare illustrative drainage in the forecast

Add `--compare-drainage` to either forecast command. For the July example, run:

```sh
.venv/bin/python nowcast.py --compare-drainage \
  --cycle-utc 2024-07-24T18:00:00Z --start-utc 2024-07-24T22:00:00Z
```

This creates a folder ending in `_drainage`. Toggle **Use illustrative pipe network** on each map to compare the same rainfall with and without drains. The model can store water in junctions, discharge it through an outfall, and return excess water to the surface. The [Kurla layout](examples/kurla_illustrative_network.json), [Pune layout](examples/pune_illustrative_network.json), and [PCMC layout](examples/pcmc_illustrative_network.json) use assumed locations and capacities. The Pune and PCMC inlet cells were selected from modelled pooling in this example.

Use `--compare-blockage` to add a third scenario:

```sh
.venv/bin/python nowcast.py --compare-blockage \
  --cycle-utc 2024-07-24T18:00:00Z --start-utc 2024-07-24T22:00:00Z
```

Open the index in the resulting `_blockage` folder. Under **Drainage scenario**, choose **No drains**, **Open illustrative network**, or **Blocked outfalls**. The blockage sets the pipe outlet capacities to zero from the first interval. Inlets, storage, internal pipe capacities, rain, and terrain stay fixed between the open and blocked networks. Water can still enter and move through pipes, fill their junctions, and return to the surface when storage fills.

## Use the local routing API

Open all three pilots from a single forecast folder created by `nowcast.py`:

```sh
.venv/bin/python route_server.py \
  --forecast-run outputs/nowcasts/archive/20240724T18Z_20240724T22Z
```

The viewer opens on the Kurla map. Choose **Mumbai**, **Pune**, or **PCMC** and move the timeline. Search a mapped street for the start or destination, or use **Pick on map** to place it directly. Search uses street names and road references in the selected pilot. A result selects a point on that street. **Try an example trip** loads a route within the selected pilot. Open **Model details** for the rainfall input, drainage scenarios and model readings. The viewer needs the OpenStreetMap extracts and terrain files for all three pilots. [Open the local forecast viewer](http://127.0.0.1:8000/)

For direct API calls, use `/pilots/<area>/api/v1/replay`, `/pilots/<area>/api/v1/nodes`, or `/pilots/<area>/api/v1/routes`, where `<area>` is `kurla`, `pune`, or `pcmc`.

Open **Forecast data status** to see the loaded rainfall source, availability time, forecast window, coverage, and street-depth validation status in each pilot. A window is marked **ended** as soon as its final time passes. The grouped API exposes this at `GET /api/v1/status`, and route responses include the selected run's window status. The panel describes the loaded run. Load a fresh run to update the rainfall and depth layers.

Point `--forecast-run` at a `_drainage` folder to screen a trip in both scenarios. The map recalculates the route when you toggle the network. API callers can choose the scenario with `scenario=baseline` or `scenario=network`.

Use a `_blockage` folder to compare all three scenarios in the route viewer. Request `scenario=blocked` to screen a route with the outfalls closed.

### Open one pilot or a historical replay

Start the server after generating the baseline and network replays. The network input is optional. The server listens only on this computer.

```sh
.venv/bin/python route_server.py --network-replay outputs/kurla_replay_network_depth.tif
```

`GET /api/v1/replay` lists the loaded scenarios and valid frame times. `GET /api/v1/nodes` gives eligible OpenStreetMap node IDs and their coordinates. To compare the demo trip at 05:00 IST, run this from a second terminal:

```sh
curl 'http://127.0.0.1:8000/api/v1/routes?start=7380517077&end=13394483489&time=2024-07-07T23:30:00Z&scenario=network'
```

The response includes the shortest route and the screened alternative as GeoJSON lines with distances in metres. When the two nodes are connected but no route passes the screen, `alternative` is `null`. The default scenario is `baseline`. Request one of the listed times with a UTC offset or `Z`. Stop the local server with Ctrl+C.

Add `--viewer` to the server command to select your own trip. Search for each street or use **Pick on map** beside the start and destination. On the map, you can move from cell to cell with the arrow keys and select a nearby road point with Enter. The map requests fresh routes as you change the time or drainage scenario. The exported HTML files still work offline with their original demo trip. [Open the local map](http://127.0.0.1:8000/)

For the Pune and PCMC replays, start the server with `.venv/bin/python route_server.py --area pune --viewer` or `.venv/bin/python route_server.py --area pcmc --viewer`. Run one pilot per server and use `--port` to run them simultaneously. The viewer loads an example trip when both road nodes are available in the extract. Try the last frame at 06:30 IST to see whether the shortest route crosses a flagged cell and the model can find an alternative.

## Check the forecast rainfall against satellite estimates

Generate the 25 July GFS forecast above and use the Pune and PCMC IMERG files from the historical replay setup:

```sh
.venv/bin/python evaluate_rainfall.py \
  --forecast-dir data/gfs/archive/20240724T18Z_20240724T22Z \
  --imerg pune data/pune_imerg_2024-07-25.csv \
  --imerg pcmc data/pcmc_imerg_2024-07-25.csv \
  > outputs/rainfall_comparison_2024-07-25.json
```

For Kurla, use the IMERG file from the 8 July Mumbai replay. This forecast window covers 02:30–05:30 IST:

```sh
.venv/bin/python nowcast.py --cycle-utc 2024-07-07T12:00:00Z \
  --start-utc 2024-07-07T21:00:00Z
.venv/bin/python evaluate_rainfall.py \
  --forecast-dir data/gfs/archive/20240707T12Z_20240707T21Z \
  --imerg kurla data/kurla_imerg_2024-07-08.csv \
  > outputs/rainfall_comparison_2024-07-08.json
```

The report pairs the forecast and satellite rain by interval start. It multiplies each IMERG rate in mm/hour by 0.5 hours to get millimetres of rain. A negative total difference means the forecast gives less rain than IMERG. The mean absolute interval error averages the size of the six differences. The GFS adapter divides hourly rain evenly between half-hours, so the interval differences include that approximation. The 0.25° GFS and 0.1° IMERG cells cover different areas, and IMERG is an estimate. Use street-level observations to check flood depths separately. [NASA IMERG](https://gpm.nasa.gov/data/imerg) · [NOAA ERDDAP](https://erddap.aoml.noaa.gov/hdb/erddap/info/precipitation_2024_v07/index.html)

## Check a replay against flood observations

Run the public evidence examples against the three historical baselines after generating the replays:

```sh
.venv/bin/python validate_replay.py --all-pilots > outputs/public_evidence_validation.json
```

The report gives the checked window, matched count, and exclusion reasons for each pilot. The public examples document local flooding and related events. They currently have zero point matches because the reports lack a confirmed outdoor point and measurement time within the pilot. The reports leave wet/dry scores and depth error empty when the necessary evidence is missing.

Supply an evidence CSV and a replay to check one scenario:

```sh
.venv/bin/python validate_replay.py examples/kurla_public_evidence.csv \
  --replay outputs/kurla_replay_network_depth.tif
```

Pass `--observations` to the map exporter to display how many records matched the selected scenario:

```sh
.venv/bin/python replay_map.py --area pune \
  --observations examples/pune_public_evidence.csv \
  --output outputs/pune_replay_evidence.html
```

For a usable record, supply a surface observation's latitude, longitude, timestamp with UTC offset, and source. Use `wet` or `dry` for an observed condition, `depth` with a measured depth in centimetres, or `context` for supporting reports. The checker samples the containing cell in the nearest replay frame within 15 minutes and skips exact time ties. A 0.1 cm model threshold is used for wet/dry checks and can be changed with `--wet-threshold-cm`. The counts describe the supplied points, and depth error is reported only for measured depths.

Keep raw data under `data/` and generated results under `outputs/`. Both directories are ignored by Git.

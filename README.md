# Urban Flood Nowcasting System

A research prototype for estimating street flooding over the next three hours in Mumbai, Pune and Pimpri-Chinchwad. Based on Smart India Hackathon problem statement **SIH26085**, it combines rainfall forecasts, terrain and a surface-water model to estimate where water may collect.

## What you can do

- **Explore city forecasts.** Scrub six half-hour frames, inspect modelled water depth and review chokepoints.
- **Compare trips.** See where the shortest route crosses modelled floodwater and whether a screened alternative is available.
- **Inspect a street.** Use the 30 m Street Labs for Kurla, Sinhagad Road and Old Sangvi, or open a local 30 m simulation from a city map.
- **Try an intervention.** Change rainfall or place virtual pumps, compare the results, and export maps and situation reports.

This is a demonstration model for research and planning. Depths and travel screening depend on model assumptions and available inputs. Illustrative drainage networks and candidate facilities require field verification.

## Start from a fresh clone

From the repository root, create a Python environment and run the synthetic grid example. This example needs no downloaded terrain or weather files.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pravah.model.grid
```

The example prints rainfall, drainage, stored water and depth for a small terrain grid.

### Open the full map demo

The GitHub repository contains the source code and sample configuration. The full viewer uses locally prepared terrain, road extracts and forecast outputs in `data/` and `outputs/`. Follow the [data preparation and benchmark build instructions](docs/OPERATIONS.md#replay-the-pune-and-pimpri-chinchwad-pilots), then [build the archived forecast with drainage and blockage scenarios](docs/OPERATIONS.md#compare-illustrative-drainage-in-the-forecast) and [prepare the city cache](docs/OPERATIONS.md#build-the-citywide-runs).

```sh
.venv/bin/python demo.py
```

Open the [local command overview](http://127.0.0.1:8001/) and follow the [five-minute demo walkthrough](docs/DEMO_WALKTHROUGH.md). Use **Layers** to switch basemaps and **Audit** to inspect data sources, validation and water balance. The Sun/Moon button remembers your theme.

The live viewer uses MapLibre with OpenFreeMap Liberty by default. Classic OSM, Esri imagery, Minimal Light, Dark Command and local terrain are also available. The viewer falls back to local terrain when the online map is unavailable. Standalone HTML exports can be opened without a network connection. [OpenFreeMap attribution](https://openfreemap.org/#attribution) · [OpenStreetMap tile usage](https://operations.osmfoundation.org/policies/tiles/) · [Esri World Imagery](https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer)

### If the demo does not start

| What you see | What to check |
| --- | --- |
| July 2024 benchmark is missing | Build the archived pilot snapshots using the operations guide, or pass `--forecast-run <folder>` for a prepared run. |
| Street Labs open but city maps are unavailable | Build the city cache, or pass `--city-run <folder>` for an existing city build. |
| The browser cannot connect | Keep the terminal running `demo.py` open and use the address it prints. If port 8001 is busy, start it with `--port 8002`. |

## How it fits together

Rainfall and terrain feed the flood solver. The solver writes timed depth grids, which the route server uses for map overlays, route screening and comparison runs. The viewer renders the maps and charts in the browser.

| Where | What lives there |
| --- | --- |
| [demo.py](demo.py) | Starts the multi-city demo. |
| [pravah/model](pravah/model/) | Surface hydraulics, drainage, boundary conditions and pump scenarios. |
| [pravah/forecast](pravah/forecast/) | Weather inputs, forecast builds, the IMERG benchmark and run selection. |
| [pravah/cities](pravah/cities/) | City coverage, terrain and road data, city nowcasts and Street Zoom. |
| [pravah/mobility](pravah/mobility/) | Road graphs, flood-screened routing and refuge candidates. |
| [pravah/operations](pravah/operations/) | Incident reports, advisories, municipal triage, exports and validation. |
| [pravah/server](pravah/server/) and [web](web/) | HTTP API, page rendering, HTML templates, styles and browser scripts. |
| [tests](tests/) and [benchmarks](benchmarks/) | Unit, integration and browser checks, plus the compound flooding benchmark. |
| [examples](examples/) | Sample rainfall, observation and illustrative drainage inputs. |
| [docs](docs/) | The [operations guide](docs/OPERATIONS.md), [demo walkthrough](docs/DEMO_WALKTHROUGH.md) and [requirements checklist](docs/requirements.md). |

Local inputs live under `data/`, including `terrain/`, `roads/`, `gfs/` and `imerg/`. Generated results live under `outputs/`, with separate folders for city runs, forecasts, benchmarks, replays and the reports database. Git ignores both directories.

## Verify a change

```sh
.venv/bin/python -m unittest discover -v
.venv/bin/python -m tests.browser.verify_ui_layout
.venv/bin/python -m tests.browser.verify_showcase
```

The browser audit requires the prepared demo data, Node.js with Puppeteer available, and Chrome. Set `CHROME_PATH` if Chrome is installed in a different location. The audit uses a temporary reports database and checks all seven pages at desktop and mobile sizes in both themes, plus the offline export.

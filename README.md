# Urban Flood Nowcasting System

A project based on SIH26085 that aims to estimate where urban streets will flood over the next 0–3 hours. It combines rainfall forecasts, terrain elevation, and storm-drain capacity to estimate how water moves and where it collects.

See the [requirements checklist](docs/requirements.md) for the project scope and source links.

## Run the first prototype

Run `python3 simulation.py` from this directory. The script uses standard Python and synthetic rainfall to compare two storms on one street. It reports how much water enters, drains, and remains during each interval, along with the average depth in a fixed pool.

The street model starts dry, assumes all rain runs into the pool, and uses a fixed drain capacity.

Run `python3 terrain.py` to see water move between two neighbouring areas at different elevations. The second example follows one storm with a drain in the lower area. Each interval adds rainfall, moves water between the cells, and drains water from the lower cell. The model assumes level ground within each cell, instant redistribution, and a fixed drain capacity.

Run `python3 grid.py` for a 3 × 3 terrain with a drain in the centre. It prints the water balance during the storm and a grid of final depths. This prototype uses synthetic uniform rainfall, a closed boundary, and a simplified rule for sharing water across neighbouring cells. Its timing has yet to be calibrated against real flow. Run `python3 -m unittest test_grid` to check the grid model.

Keep raw data under `data/` and generated results under `outputs/`. Both directories are ignored by Git.

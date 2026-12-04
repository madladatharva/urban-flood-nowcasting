# Urban Flood Nowcasting System

A project based on SIH26085 that aims to estimate where urban streets will flood over the next 0–3 hours. It combines rainfall forecasts, terrain elevation, and storm-drain capacity to estimate how water moves and where it collects.

See the [requirements checklist](docs/requirements.md) for the project scope and source links.

## Run the first prototype

Run `python3 simulation.py` from this directory. The script uses standard Python and synthetic rainfall to compare two storms on one street. It reports how much water enters, drains, and remains during each interval, along with the average depth in a fixed pool.

The model starts dry, assumes all rain runs into the pool, and uses a fixed drain capacity. It treats the street as one storage area. A later model will represent water moving between locations.

Keep raw data under `data/` and generated results under `outputs/`. Both directories are ignored by Git.

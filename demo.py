"""Launch the Maharashtra Urban Flood Nowcasting demonstration."""

from argparse import ArgumentParser
from contextlib import closing
from datetime import datetime
from pathlib import Path
import os
import sqlite3

from rasterio.errors import RasterioError

from pravah.cities.city_nowcast import DEFAULT_CITY_RUN, load_city_runs
from pravah.forecast.monsoon_benchmark import PACK_ID, PACK_PATH, read_pack
from pravah.operations.reports_db import ReportsDB
from pravah.server.route_server import serve_forecast
from pravah.mobility.routing import IST
from pravah.forecast.run_manager import JULY_BENCHMARK
from pravah.paths import FORECASTS, REPORTS, ROOT


def demo_parser():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--forecast-run", type=Path, help="Override the July 2024 benchmark folder.")
    parser.add_argument("--default-run", choices=(PACK_ID, "archive", "live"), default=PACK_ID,
                        help="Start on IMERG, July NOAA GFS (archive), or the latest saved live forecast. "
                             "With IMERG selected, live refreshes add selectable forecasts to the menu.")
    parser.add_argument("--runs-root", type=Path, help="Directory containing additional saved runs.")
    parser.add_argument("--city-run", type=Path, help="Override the city cache loaded alongside the 30 m labs.")
    parser.add_argument("--port", type=int, default=8001, help="Local viewer port (default: 8001).")
    parser.add_argument("--fresh-db", action="store_true", help="Clear only the demo report database.")
    parser.add_argument("--reports-db", type=Path, help="Use a separate SQLite file for demo reports.")
    parser.add_argument("--admin-token", help="Require this token to moderate reports in the viewer.")
    return parser


def resolve_archive(custom=None, *, root=ROOT):
    if custom is not None:
        path = custom.resolve()
        if all((path / f"{pilot}.tif").is_file() for pilot in ("kurla", "pune", "pcmc")):
            return path
        raise FileNotFoundError(f"{path} needs the three baseline pilot GeoTIFFs.")
    path = root / FORECASTS / "archive" / JULY_BENCHMARK
    if all((path / f"{pilot}{suffix}.tif").is_file()
           for pilot in ("kurla", "pune", "pcmc") for suffix in ("", "_network", "_blocked")):
        return path
    raise FileNotFoundError("The July 2024 benchmark is missing. See README.md to rebuild it, or pass --forecast-run.")


def resolve_startup(custom=None, *, root=ROOT):
    if custom is not None:
        return resolve_archive(custom, root=root)
    try:
        return resolve_archive(root=root)
    except FileNotFoundError:
        pack = root / PACK_PATH
        if (pack / "run.json").is_file() and read_pack(pack):
            return resolve_archive(pack, root=root)
        raise


def clear_demo_reports(path):
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise ValueError("The demo database must be an ordinary file dedicated to this demo.")
    store = ReportsDB(path)
    store.close()
    with closing(sqlite3.connect(path, timeout=5)) as connection, connection:
        connection.execute("DELETE FROM citizen_reports")
        connection.execute("DELETE FROM sqlite_sequence WHERE name = 'citizen_reports'")


def print_banner(url, run, cities=None):
    start = datetime.fromisoformat(run["window_start_utc"]).astimezone(IST)
    end = datetime.fromisoformat(run["window_end_utc"]).astimezone(IST)
    print(f"Urban Flood Nowcasting · {run['label']}")
    if run["window_mode"] == "per_pilot":
        for pilot, info in run["pilots"].items():
            starts = datetime.fromisoformat(info["window_start_utc"]).astimezone(IST)
            ends = datetime.fromisoformat(info["window_end_utc"]).astimezone(IST)
            print(f"{pilot:<19}{starts:%d %b %Y %H:%M}–{ends:%H:%M} IST")
    else:
        print(f"{start:%d %b %Y %H:%M}–{end:%H:%M} IST")
    origin = url.rstrip("/")
    print(f"Overview           {url if cities else origin + '/overview/'}")
    for key, label in (("mumbai", "Mumbai"), ("pune", "Pune"), ("pcmc", "PCMC")):
        if cities and key in cities:
            print(f"{label:<19}{origin}/cities/{key}/")
    for key, label in (("kurla", "Kurla"), ("pune", "Sinhagad Rd"), ("pcmc", "Old Sangvi")):
        print(f"{label + ' Street Lab':<23}{origin}/pilots/{key}/")
    print(flush=True)


def main(argv=None):
    parser = demo_parser()
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535.")
    try:
        folder = resolve_startup(args.forecast_run)
        extra = args.runs_root.resolve() if args.runs_root is not None else None
        city_run = args.city_run.resolve() if args.city_run is not None else None
        reports = args.reports_db.absolute() if args.reports_db else ROOT / REPORTS / "demo.sqlite3"
        os.chdir(ROOT)
        if city_run is None:
            if (DEFAULT_CITY_RUN / "run.json").is_file():
                city_run = DEFAULT_CITY_RUN
            elif folder == ROOT / PACK_PATH:
                city_run = folder
        cities = load_city_runs(city_run) if city_run else None
        if args.fresh_db:
            clear_demo_reports(reports)
        serve_forecast(folder, args.port, reports, admin_token=args.admin_token, runs_root=extra,
                       on_listening=lambda url, run: print_banner(url, run, cities), cities=cities,
                       benchmark_path=ROOT / PACK_PATH, default_run=None if args.forecast_run else args.default_run)
    except (OSError, ValueError, sqlite3.Error, RasterioError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()

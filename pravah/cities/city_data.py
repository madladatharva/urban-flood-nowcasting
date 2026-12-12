"""Cache public Copernicus and OpenStreetMap inputs once for offline city use."""

from argparse import ArgumentParser
from contextlib import suppress
import json
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
from time import sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import rasterio
from rasterio.errors import RasterioError

from pravah.cities.city_areas import CITY_AREAS
from pravah.paths import dataset_path

TILE_ROOT = "https://copernicus-dem-30m.s3.amazonaws.com"
DEM_TILES = {
    "kurla_copernicus.tif": "Copernicus_DSM_COG_10_N19_00_E072_00_DEM",
    "mumbai_south_copernicus.tif": "Copernicus_DSM_COG_10_N18_00_E072_00_DEM",
}
OVERPASS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
)
ARTERIAL = r"^(motorway|trunk|primary|secondary|tertiary|motorway_link|trunk_link|primary_link|secondary_link|tertiary_link)$"
USER_AGENT = "UrbanFloodNowcast/7.0 (SIH26085 student flood research; offline extracts)"


def request(url):
    return Request(url, headers={"User-Agent": USER_AGENT})


def arterial_query(area):
    bbox = ",".join(map(str, area.bbox))
    # Output road node references and locations separately, and facility
    # centroids with tags, without recursing into entire facility polygons.
    return (
        f'[out:json][timeout:60];way["highway"~"{ARTERIAL}"]({bbox})->.roads;'
        '(.roads;node(w.roads););out body;'
        f'(nwr["amenity"~"^(hospital|clinic|fire_station|police|shelter)$"]({bbox});'
        f'nwr["railway"="station"]({bbox});nwr["station"="subway"]({bbox}););out center;'
    )


def query_overpass(query, *, retries=1):
    failures = []
    for endpoint in OVERPASS:
        for attempt in range(retries + 1):
            try:
                url = endpoint + "?" + urlencode({"data": query})
                with urlopen(request(url), timeout=75) as response:
                    payload = json.load(response)
                if not isinstance(payload.get("elements"), list) or payload.get("remark"):
                    raise ValueError(payload.get("remark", "Expected a complete Overpass result."))
                return payload
            except HTTPError as error:
                failures.append(f"{endpoint}: HTTP {error.code}")
                if error.code in (403, 406, 429) or 400 <= error.code < 500:
                    # Let this provider recover from rate limiting without immediate retries.
                    break
            except (OSError, ValueError) as error:
                failures.append(f"{endpoint}: {error}")
            if attempt < retries:
                sleep(2)
    raise RuntimeError("Could not retrieve a complete OSM extract. " + "; ".join(failures))


def cached_tile(path, tile, *, force=False):
    if path.is_file() and not force:
        return
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, suffix=".tif", delete=False) as output:
            temporary = Path(output.name)
            with urlopen(request(f"{TILE_ROOT}/{tile}/{tile}.tif"), timeout=90) as response:
                copyfileobj(response, output)
        with rasterio.open(temporary) as raster:
            if raster.crs is None or raster.count != 1 or raster.width < 100:
                raise ValueError(f"Invalid Copernicus tile {tile}.")
        temporary.replace(path)
    finally:
        if temporary is not None:
            with suppress(FileNotFoundError):
                temporary.unlink()


def cache_roads(area, path, *, force=False):
    if path.is_file() and not force:
        return
    payload = query_overpass(arterial_query(area))
    combined = {}
    for element in payload["elements"]:
        key = element["type"], element["id"]
        previous = combined.get(key, {})
        combined[key] = {**previous, **element, "tags": {**previous.get("tags", {}), **element.get("tags", {})}}
    if not any(element["type"] == "way" and "highway" in element["tags"] for element in combined.values()):
        raise ValueError(f"OSM returned no arterial ways for {area.label}.")
    payload["elements"] = list(combined.values())
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, suffix=".json", mode="w", encoding="utf-8", delete=False) as output:
            temporary = Path(output.name)
            json.dump(payload, output, separators=(",", ":"), ensure_ascii=False)
        temporary.replace(path)
    finally:
        if temporary is not None:
            with suppress(FileNotFoundError):
                temporary.unlink()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--city", choices=tuple(CITY_AREAS), action="append", help="Select one or more cities (default: all).")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    cities = [CITY_AREAS[key] for key in (args.city or CITY_AREAS)]
    args.data_dir.mkdir(parents=True, exist_ok=True)
    errors = []
    for filename in dict.fromkeys(name for city in cities for name in city.dem_files):
        try:
            path = dataset_path(args.data_dir, "terrain", filename)
            if filename in DEM_TILES:
                path.parent.mkdir(parents=True, exist_ok=True)
                cached_tile(path, DEM_TILES[filename], force=args.force)
            elif not path.is_file():
                raise FileNotFoundError(f"Missing {path}. Follow Pune-region DEM setup in README.md.")
            print(f"DEM ready: {path}", flush=True)
        except (OSError, ValueError, RasterioError) as error:
            errors.append(str(error))
    for city in cities:
        try:
            path = dataset_path(args.data_dir, "roads", f"city_{city.key}_roads.json")
            path.parent.mkdir(parents=True, exist_ok=True)
            cache_roads(city, path, force=args.force)
            print(f"Arterials and facilities ready: {path}", flush=True)
        except (OSError, RuntimeError, ValueError) as error:
            errors.append(str(error))
    if errors:
        parser.error(" ".join(errors))


if __name__ == "__main__":
    main()

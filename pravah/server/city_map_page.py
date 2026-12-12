"""Server-rendered command workspace and shared navigation for the local viewer."""

from functools import lru_cache
from html import escape
import json

from rasterio.warp import transform

from pravah.cities.city_areas import CITY_AREAS, CITY_CRS, WGS84
from pravah.operations.city_triage import official_helplines
from pravah.paths import ROOT

CITY_NAMES = {"mumbai": "Mumbai · BMC", "pune": "Pune · PMC", "pcmc": "PCMC · Pimpri-Chinchwad"}
LAB_NAMES = {"kurla": "Kurla", "pune": "Sinhagad Rd", "pcmc": "Old Sangvi"}
EXAMPLES = {
    "mumbai": ("milan_subway", "borivali", "car", "Milan Subway → Borivali"),
    "pune": ("deccan", "aundh", "two_wheeler", "Deccan → Aundh"),
    "pcmc": ("old_sangvi", "wakad", "car", "Old Sangvi → Wakad"),
}
CONTACT_BADGES = {"mumbai": "BMC 1916", "pune": "PMC 020-25506800", "pcmc": "PCMC 020-67331111"}


def navigation(*, current=None, city_id=None, available=()):
    links = [("/overview/", "← Overview" if current == "pilot" else "Overview", current == "overview")]
    for key in available:
        label = CITY_NAMES[key].split(" · ")[0]
        links.append((f"/cities/{key}/", label, current == key))
    if city_id:
        pilot = CITY_AREAS[city_id].pilot
        if current == "pilot":
            links.append((f"/cities/{city_id}/", "City Map ↔ Lab", False))
        else:
            links.append((f"/pilots/{pilot}/", "City Map ↔ Lab", False))
    elif current == "overview" and available:
        links.append(("#city-command-cards", "30 m Street Labs", False))
    return '<nav aria-label="Flood workspaces">' + " ".join(
        f'<a href="{path}"{" aria-current=page" if selected else ""}>{label}</a>'
        for path, label, selected in links
    ) + "</nav>"


@lru_cache
def asset(path):
    folder = "templates" if path.endswith(".html") else "assets"
    return (ROOT / "web" / folder / path).read_text(encoding="utf-8")


def shared_parts():
    # Keep the Data Run and audit controls identical in the three kinds of workspace.
    pilot = asset("replay_map.template.html")
    toolbar = pilot[pilot.index('    <div class="shell run-toolbar"'):pilot.index("  </header>")]
    audit = pilot[pilot.index('  <dialog id="audit-dialog"'):].split("</dialog>", 1)[0] + "</dialog>"
    mode = pilot[pilot.index('        <div id="workspace-mode"'):pilot.index('      __PILOT_NAV__')]
    return toolbar, audit, mode.rsplit("</div>", 1)[0]


def base_page(title, body, data, *, token, nav, workspace=False, fallback=""):
    toolbar, audit, mode = shared_parts()
    style = "@layer legacy {\n" + asset("replay_map.css") + "\n" + asset("city_map.css") + "\n}\n" + asset("ui_theme.css")
    scripts = ["ui_shell.js", "replay_run_controls.js", "showcase_tour.js", "city_map.js"]
    if workspace:
        scripts[2:2] = ["replay_map_view.js", "city_micro_zoom.js"]
    script = "\n".join(asset(path) for path in scripts)
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · Urban Flood Nowcasting</title>
<meta name="flood-run-token" content="{escape(token, quote=True)}">
<link rel="icon" href="data:,"><script>{asset("theme_bootstrap.js")}</script><style>{style}</style>
</head><body class="city-page{' city-overview-page' if not workspace else ''}">
<a class="skip-link" href="#workspace">Skip to workspace</a>
<header class="masthead"><div class="shell masthead-inner">
<p class="brand"><span class="brand-mark" aria-hidden="true">≋</span>Urban Flood Nowcasting <span class="command-brand">· Maharashtra Urban Command</span></p>
{nav}
{f'<div class="masthead-actions">{mode}</div>' if workspace else ''}
</div>{toolbar}</header>
<main id="workspace" class="shell">
<p id="dry-forecast-note" class="dry-forecast-note" hidden></p>
{f'<p class="city-notice" role="status">{escape(fallback)}</p>' if fallback else ''}
{body}</main>
{audit}
<script id="city-data" type="application/json">{encoded}</script>
<script>{script}</script>
{f'<script type="module">{asset("maplibre_view.js")}</script>' if workspace else ""}
</body></html>""".encode("utf-8")


@lru_cache(maxsize=6)
def grid_display(city):
    # Cell centres and map corners use the same projected grid as the route solver.
    terrain = city.terrain
    rows, cols = terrain.land.shape
    lon, lat = terrain.lonlat()
    corners = {}
    for key, point in {"nw": (0, 0), "ne": (cols, 0), "sw": (0, rows), "se": (cols, rows)}.items():
        x, y = terrain.affine @ point
        lng, ltd = transform(CITY_CRS, WGS84, [x], [y])
        corners[key] = [ltd[0], lng[0]]
    return {
        "rows": rows, "cols": cols, "cell_size": terrain.area.cell_size_m,
        "centers": [[round(float(y), 7), round(float(x), 7)] if land else None
                    for y, x, land in zip(lat.ravel(), lon.ravel(), terrain.land.ravel())],
        "elevation": [round(float(e), 1) if valid else None
                      for e, valid in zip(terrain.elevation.ravel(), terrain.valid.ravel())],
        "sea": terrain.sea.ravel().tolist() if terrain.sea.any() else None,
        "corners": corners,
    }


def render_city_map(city, available, *, token, grouped, fallback=""):
    area = city.terrain.area
    label = CITY_NAMES[area.key]
    lab = LAB_NAMES[area.pilot]
    body = asset("city_map.template.html")
    locations = [{"id": site.id, "name": site.name, "lat": site.lat, "lon": site.lon,
                  "point": city.terrain.point(site.lat, site.lon)}
                 for site, cell in city.catalog if cell is not None]
    phones = "".join(
        f'<a href="tel:{item["phone"].replace("-", "")}"><span>{escape(item["label"])}</span>'
        f'<strong>{escape(item["phone"])}</strong></a>' for item in official_helplines(area.key)
    )
    replacements = {"__CITY__": label, "__PILOT__": area.pilot, "__LAB__": lab,
                    "__RESOLUTION__": str(area.cell_size_m), "__PHONES__": phones,
                    "__EXAMPLE__": EXAMPLES[area.key][3]}
    for needle, value in replacements.items():
        body = body.replace(needle, value)
    data = {**grid_display(city), "city_id": area.key, "study_area": label, "live_routes": True,
            "example": EXAMPLES[area.key], "locations": locations, "times": city.metadata["valid_times_utc"],
            "runs_url": "/api/v1/runs" if grouped else None, "validation_url": "/api/v1/validation"}
    # Scope the dry banner to city data, which can differ from the Street Lab footprint.
    land = city.terrain.land
    data["frame_rain_mm"] = city.baseline.rainfall[:, land].mean(axis=1).round(4).tolist()
    if not fallback:
        data["city_rain_mm"] = city.stats(city.baseline, -1)["total_rain_mm"]
    return base_page(label, body, data, token=token, nav=navigation(current=area.key, city_id=area.key, available=available),
                     workspace=True, fallback=fallback)

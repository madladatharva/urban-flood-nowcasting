"""Render the regional index with an accessible city card for each configured area."""

from pravah.cities.city_areas import CITY_AREAS
from pravah.server.city_map_page import CITY_NAMES, CONTACT_BADGES, LAB_NAMES, asset, base_page, navigation


def render_city_overview(available, *, token, grouped, fallback=""):
    cards = []
    for key, area in CITY_AREAS.items():
        loaded = key in available
        controls = (f'<a class="city-button primary" href="/cities/{key}/">Open Whole-City Map</a>'
                    if loaded else '<p class="note">Whole-city archive unavailable.</p>')
        if grouped:
            controls += (f'<a class="city-button" href="/pilots/{area.pilot}/">30 m Street Lab'
                         f'<span> · {LAB_NAMES[area.pilot]}</span></a>')
        cards.append(f"""
        <article class="city-panel overview-card" data-city-card="{key}">
          <div class="city-panel-head"><h2>{CITY_NAMES[key]}</h2><span class="alert-tier" data-field="tier">—</span></div>
          <p class="overview-frame" data-field="frame"></p>
          <p class="note" data-field="coverage">{area.cell_size_m} m grid</p>
          <dl class="city-metrics overview-metrics" data-field="metrics"></dl>
          <h3>Watch locations</h3><ul class="overview-watch" data-field="watch"></ul>
          <p class="contact-badge"><a href="tel:{CONTACT_BADGES[key].split()[-1].replace('-', '')}">{CONTACT_BADGES[key]}</a></p>
          <div class="overview-actions">{controls}</div>
        </article>""")
    body = asset("city_overview.template.html").replace("__CITY_CARDS__", "".join(cards))
    data = {"overview": True, "available": list(available), "study_area": "Maharashtra Urban Command",
            "live_routes": True, "runs_url": "/api/v1/runs" if grouped else None,
            "validation_url": "/api/v1/validation" if grouped else None}
    return base_page("Multi-City Command Overview", body, data, token=token,
                     nav=navigation(current="overview", available=available), fallback=fallback)

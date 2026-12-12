/* Regional command cards and city workspaces. The current frame and simulation scope every read. */
(() => {
  const data = JSON.parse(document.getElementById("city-data").textContent);
  const id = name => document.getElementById(name);
  const date = new Intl.DateTimeFormat("en-GB", {timeZone:"Asia/Kolkata", day:"numeric", month:"short", year:"numeric"});
  const clock = new Intl.DateTimeFormat("en-GB", {timeZone:"Asia/Kolkata", hour:"2-digit", minute:"2-digit", hourCycle:"h23"});
  const time = stamp => clock.format(new Date(stamp)) + " IST";
  const units = (value, unit, digits = 2) => value == null ? "—" : Number(value).toFixed(digits) + " " + unit;

  function element(tag, content, className) {
    const node = document.createElement(tag);
    if (content != null) node.textContent = content;
    if (className) node.className = className;
    return node;
  }

  async function request(url, {signal, body, asText = false} = {}) {
    const response = await fetch(url, body === undefined ? {signal} : {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body), signal,
    });
    if (!response.ok) {
      const details = await response.json().catch(() => ({}));
      const error = new Error(details.message || "The request could not be completed.");
      error.status = response.status;
      throw error;
    }
    return asText ? response.text() : response.json();
  }

  function metrics(node, entries) {
    node.replaceChildren(...entries.map(([label, value]) => {
      const item = element("div");
      const reading = element("dd", value);
      if (node.id === "regional-metrics") {
        item.className = "kpi";
        reading.className = "kpi-value";
      }
      item.append(element("dt", label), reading);
      return item;
    }));
  }

  function badge(status) {
    const chip = element("span", status, "city-risk");
    chip.dataset.risk = status;
    return chip;
  }

  function tier(node, value) {
    node.textContent = value;
    node.dataset.tier = value;
    node.setAttribute("aria-label", "Modelled alert tier: " + value);
  }

  function fillRegionalCard(card, summary, triage) {
    const select = field => card.querySelector('[data-field="' + field + '"]');
    tier(select("tier"), triage.alert_level);
    select("coverage").textContent = units(summary.coverage_km2, "km²", 1) + " of modelled land · " + summary.cell_size_m + " m cells";
    select("frame").textContent = date.format(new Date(summary.valid_time_utc)) + " · " + time(summary.valid_time_utc);
    metrics(select("metrics"), [
      ["Peak at this frame", units(summary.current_peak_depth_cm, "cm")], ["Rainfall over 3 h", units(summary.total_rain_mm, "mm")],
      ["Flooded ≥10 cm", units(triage.flooded_land_km2_ge_10cm, "km²")], ["Flooded ≥20 cm", units(triage.flooded_land_km2_ge_20cm, "km²")],
      ["Flagged arterials", units(triage.flagged_arterial_km, "km")],
    ]);
    card.dataset.tier = triage.alert_level;
    select("metrics").children[0].classList.add("overview-peak");
    const flooded = select("metrics").children[2];
    const share = 100 * triage.flooded_land_km2_ge_10cm / summary.coverage_km2;
    const progress = element("progress", null, "overview-area-bar");
    progress.max = 100;
    progress.value = Number.isFinite(share) ? share : 0;
    progress.setAttribute("aria-label", progress.value.toFixed(1) + "% of city grid land at 10 cm or deeper");
    flooded.append(progress, element("small", progress.value.toFixed(1) + "% of covered land"));
    const ranked = triage.most_exposed_watch_locations.slice(0, 3);
    select("watch").replaceChildren(...(ranked.length ? ranked.map(site => {
      const item = element("li");
      const link = element("a", site.name);
      link.href = "/cities/" + summary.city_id + "/?location=" + encodeURIComponent(site.id);
      const status = element("span", null, "city-watch-reading");
      status.append(element("span", units(site.local_max_depth_cm, "cm", 1)), badge(site.status));
      item.append(link, status);
      return item;
    }) : [element("li", "No covered watch locations in this grid.", "note")]));
  }

  async function regional() {
    if (!data.available.length) {
      id("regional-status").textContent = "Load the whole-city archive to see regional indicators.";
      return;
    }
    try {
      const {cities} = await request("/api/v1/cities");
      const pairs = await Promise.allSettled(Object.entries(cities).map(async ([key, summary]) => {
        const path = "/cities/" + key + "/api/v1/triage?" + new URLSearchParams({time:summary.valid_time_utc});
        const triage = await request(path);
        fillRegionalCard(document.querySelector('[data-city-card="' + key + '"]'), summary, triage);
        return {summary, triage};
      }));
      const visible = pairs.flatMap(item => item.status === "fulfilled" ? [item.value] : []);
      const add = select => visible.reduce((total, item) => total + select(item), 0);
      const complete = visible.length === data.available.length;
      const reportsKnown = complete && visible.every(item => item.summary.verified_incidents != null);
      const chokeAlerts = add(item => item.triage.submerged_chokepoints.length + item.triage.caution_chokepoints.length);
      const reports = reportsKnown ? add(item => item.summary.verified_incidents) : null;
      const status = id("overview-live-status");
      status.textContent = "Maharashtra · " + visible.length + " city grids loaded";
      metrics(id("regional-metrics"), [
        ["Modelled land coverage", visible.length ? units(add(item => item.summary.coverage_km2), "km²") : "—"],
        ["Flooded land ≥10 cm", visible.length ? units(add(item => item.triage.flooded_land_km2_ge_10cm), "km²") : "—"],
        ["Flagged arterial roads", visible.length ? units(add(item => item.triage.flagged_arterial_km), "km") : "—"],
        ["Chokepoint & citizen alerts", reports != null ? chokeAlerts + reports : "—"],
      ]);
      if (visible.length) {
        id("regional-metrics").lastElementChild.append(element("small",
          chokeAlerts + " chokepoints · " + (reports == null ? "incidents unavailable" : reports + " verified incidents"), "overview-alert-breakdown"));
        const stamps = [...new Set(visible.map(item => item.summary.valid_time_utc))];
        id("regional-window").textContent = stamps.length === 1 ?
          date.format(new Date(stamps[0])) + " · " + time(stamps[0]) + " · Final model frame"
          : "Final model frames from multiple dates · local times on each city card";
      }
      id("regional-status").textContent = complete
        ? "Regional totals sum the city grids. Overlap between model bounds can count twice."
        : "Some city metrics are temporarily unavailable. Totals reflect the cities shown.";
    } catch (error) {
      id("regional-status").textContent = error.message;
    }
  }

  connectRunControls(data, () => {
    const url = new URL(location.href);
    url.searchParams.delete("sim_id");
    url.searchParams.delete("time");
    location.replace(url);
  });
  if (data.overview) {
    initTheme();
    const loaded = regional();
    mountShowcaseTour(data, {async overview() {
      const status = await request("/api/v1/runs");
      if (status.active_run_id !== "imerg_monsoon" && status.runs.some(run => run.id === "imerg_monsoon")) {
        await request("/api/v1/runs/activate", {body:{run_id:"imerg_monsoon"}});
        location.reload();
        return;
      }
      await loaded;
      id("city-command-cards").classList.add("showcase-highlight");
      id("city-command-cards").scrollIntoView({block:"nearest"});
      return status.active_run_id === "imerg_monsoon" ? "Three city grids showing the July IMERG events."
        : "Showing the available NOAA GFS archive.";
    }});
    return;
  }

  const shell = mountSpatial({city:true, live:true});
  const base = "/cities/" + data.city_id + "/api/v1/";
  const canvas = id("city-canvas");
  canvas.width = data.cols * 9;
  canvas.height = data.rows * 9;
  const mapWidth = canvas.width;
  const mapHeight = canvas.height;
  const ctx = canvas.getContext("2d");
  const sx = canvas.width / data.cols;
  const sy = canvas.height / data.rows;
  const terrain = terrainPainter(data.elevation, data.sea, data.rows, data.cols);
  const floods = createFloodLayer(data.rows, data.cols);
  const settings = new URLSearchParams(location.search);
  const points = new Map(data.locations.map(site => [site.id, site]));
  const preferredFrame = data.times.indexOf(settings.get("time"));
  const state = {
    frame: preferredFrame < 0 ? data.times.length - 1 : preferredFrame, sim: settings.get("sim_id") || null,
    mode: settings.get("mode") === "municipal" ? "municipal" : "citizen",
    selected: points.get(settings.get("location")) || null, heights:null, named:new Map(),
    language:"en", advisory:null, routes:null, evacuation:null, requestRoute:false, requestEvac:false,
    endpoints:{start:null, end:null}, picking:null, timer:0, pump:null, baseDepth:null, multiplier:1, residual:null,
  };
  const jobs = new Map();

  function cancel(key) {
    jobs.get(key)?.abort();
    jobs.delete(key);
  }

  async function latest(key, work, onValue, onError) {
    cancel(key);
    const controller = new AbortController();
    jobs.set(key, controller);
    try {
      const value = await work(controller.signal);
      if (jobs.get(key) === controller) onValue(value);
    } catch (error) {
      if (jobs.get(key) === controller && error.name !== "AbortError") onError(error);
    } finally {
      if (jobs.get(key) === controller) jobs.delete(key);
    }
  }

  function selectedURL(operation, fields = {}, sim = state.sim) {
    const query = new URLSearchParams({time:data.times[state.frame], ...fields});
    if (sim) query.set("sim_id", sim);
    return base + operation + "?" + query;
  }

  function saveView() {
    const url = new URL(location.href);
    const values = {time:data.times[state.frame], sim_id:state.sim, mode:state.mode === "municipal" ? "municipal" : null,
      location:state.selected?.id};
    for (const [key, value] of Object.entries(values)) {
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    history.replaceState(null, "", url);
  }

  function pointPixels([x, y]) {
    return [x * sx, y * sy];
  }

  const routePaths = new WeakMap();
  function cacheRoute(route) {
    if (!route?.grid_points?.length) return;
    const path = new Path2D();
    appendMapPath(path, route.grid_points, sx, sy);
    routePaths.set(route, path);
  }

  function routeLine(route, color, dashed) {
    mapRoute(ctx, routePaths.get(route), color, 3, dashed, camera.cssScale());
  }

  function mapBadge(point, letter, color) {
    if (!point) return;
    const [x,y] = pointPixels(point);
    const scale = 1 / camera.cssScale();
    ctx.beginPath();
    ctx.arc(x,y,8*scale,0,Math.PI*2);
    ctx.fillStyle = color;
    ctx.fill();
    ctx.lineWidth = 1.5*scale;
    ctx.strokeStyle = "#fff";
    ctx.stroke();
    ctx.fillStyle = "#fff";
    ctx.font = "700 " + 9*scale + "px system-ui";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(letter,x,y);
  }

  const nearestLabel = nearestMapLabels(data.rows, data.cols, data.locations);
  let mapLabels = data.locations.map(site => ({name:site.name, point:site.point, offsetY:-9}));
  const pinColor = {OPEN:"#28674d", CAUTION:"#b7741b", SUBMERGED:"#a93542"};
  let nativeFeatures = [];
  function draw() {
    nativeFeatures = buildNativeFeatures();
    camera.paint();
  }
  function buildNativeFeatures() {
    const items = [];
    function marker(point, kind, props) { items.push({position:pointPixels(point),kind,...props}); }
    function route(item, kind, color, tag) {
      if (!item?.grid_points?.length) return;
      items.push({points:item.grid_points.map(pointPixels), coordinates:item.geometry?.coordinates, kind, color});
      if (tag) marker(item.grid_points.at(-1),"endpoint",{tag,color});
    }
    if (id("layer-pins").checked) {
      const labels = id("layer-labels").checked;
      for (const site of data.locations) marker(site.point,"pin",{
        name:labels ? site.name : "",color:pinColor[state.named.get(site.id)?.status] || "#53685e"});
    }
    if (id("layer-routes").checked) {
      const shortest = state.routes?.shortest;
      route(shortest,"shortest","#526584","B");
      route(state.routes?.alternative,"detour","#2447dc");
      if (shortest?.grid_points?.length) marker(shortest.grid_points[0],"endpoint",{tag:"A",color:"#294778"});
    }
    if (id("layer-evac").checked) route(state.evacuation?.best?.route,"evac","#00805b","+");
    if (state.pump) marker([state.pump.col + .5,state.pump.row + .5],"pump",{tag:"P",color:"#00805b"});
    if (state.selected) marker(state.selected.point,"selected",{color:"#18342c"});
    return items;
  }
  function updateFlood() {
    floods.update(state.heights, shell.layerState.delta ? state.baseDepth : null, data.sea);
    draw();
  }
  function renderMap() {
    camera.start(ctx);
    ctx.imageSmoothingEnabled = !shell.layerState.grid;
    ctx.drawImage(terrain(), 0, 0, mapWidth, mapHeight);
    ctx.imageSmoothingEnabled = true;
    if (state.heights && id("layer-depth").checked) {
      floods.draw(ctx, mapWidth, mapHeight, shell.layerState.grid, shell.layerState.opacity);
    }
    if (id("layer-routes").checked) {
      routeLine(state.routes?.shortest, "#425674", true);
      routeLine(state.routes?.alternative, "#2447dc", false);
      const route = state.routes?.shortest?.grid_points;
      mapBadge(route?.[0],"A","#294778");
      mapBadge(route?.at(-1),"B","#294778");
    }
    if (id("layer-evac").checked) {
      const route = state.evacuation?.best?.route;
      routeLine(route, "#00805b", false);
      mapBadge(route?.grid_points?.at(-1),"+","#00805b");
    }
    if (state.pump) mapBadge([state.pump.col + .5,state.pump.row + .5],"P","#00805b");
    const scale = 1 / camera.cssScale();
    if (id("layer-pins").checked) {
      for (const site of data.locations) {
        const [x, y] = pointPixels(site.point);
        ctx.beginPath();
        ctx.arc(x, y, 4.3 * scale, 0, Math.PI * 2);
        ctx.lineWidth = 2 * scale;
        ctx.strokeStyle = "#ffffff";
        const status = state.named.get(site.id)?.status;
        ctx.fillStyle = pinColor[status] || "#53685e";
        ctx.fill();
        ctx.stroke();
      }
    }
    if (state.selected) {
      const [x, y] = pointPixels(state.selected.point);
      ctx.lineWidth = 2 * scale;
      ctx.strokeStyle = isDarkTheme() ? "#f1f5f9" : "#18342c";
      ctx.strokeRect(x - 6 * scale, y - 6 * scale, 12 * scale, 12 * scale);
    }
    ctx.restore();
    if (id("layer-pins").checked && id("layer-labels").checked) {
      camera.labelScreen(ctx, mapLabels, sx, sy);
    }
  }

  function pick(x, y) {
    const tolerance = 11 / camera.cssScale();
    let snapped = null;
    let nearest = tolerance;
    if (id("layer-pins").checked) {
      for (const site of data.locations) {
        const [px, py] = pointPixels(site.point);
        const distance = Math.hypot(x - px, y - py);
        if (distance < nearest) {
          nearest = distance;
          snapped = site;
        }
      }
    }
    const col = Math.floor(x / sx);
    const row = Math.floor(y / sy);
    const center = col >= 0 && col < data.cols && row >= 0 && row < data.rows ? data.centers[row * data.cols + col] : null;
    if (!snapped && !center) {
      id("city-map-status").textContent = "Choose a covered land cell.";
      return;
    }
    const site = snapped || {name:"Selected land cell", point:[col + .5, row + .5], lat:center[0], lon:center[1]};
    if (state.picking === "pump") {
      state.pump = {row:Math.floor(site.point[1]), col:Math.floor(site.point[0]), capacity_l_per_s:300};
      id("city-pump-location").hidden = false;
      id("city-clear-pump").hidden = false;
      id("city-pump-location").textContent = "300 L/s · row " + (state.pump.row + 1) + ", column " + (state.pump.col + 1);
      setPicking(null);
      draw();
      return;
    }
    const routePick = state.picking;
    if (routePick) {
      const end = routePick;
      state.endpoints[end] = site;
      id(end + "-locality").value = site.id || "";
      const select = id(end + "-locality");
      const pinned = select.querySelector('[value="__map__"]');
      pinned?.remove();
      if (!site.id) {
        select.add(new Option("Selected map point", "__map__"));
        select.value = "__map__";
      }
      setPicking(null);
      inputsChanged();
      id("city-route-form").scrollIntoView({block:"nearest"});
    }
    select(site);
    if (state.mode === "citizen" && !routePick) shell.showPanel("citizen", 1);
  }

  function hover(x,y) {
    const col = Math.floor(x / sx), row = Math.floor(y / sy);
    if (col < 0 || row < 0 || col >= data.cols || row >= data.rows) return null;
    const index = row * data.cols + col;
    if (!data.centers[index]) return null;
    return {name:nearestLabel[index] || "Selected land cell", depth:state.heights?.[index], elevation:data.elevation[index]};
  }

  const camera = createPilotMap({canvas, bounds:{corners:data.corners}, redraw:renderMap, onPick:pick, onHover:hover,
    columns:data.cols, cellSize:data.cell_size, maxZoom:5, nativeMap:{rows:data.rows, cols:data.cols, overlay:() => ({
      terrain:terrain(), flood:floods.image, version:floods.version, depth:Boolean(state.heights && id("layer-depth").checked),
      grid:shell.layerState.grid, opacity:shell.layerState.opacity, features:nativeFeatures,
    })}});
  shell.layerState.changed = updateFlood;
  const micro = connectStreetZoom({api:base + "micro-zoom", request, units, time});
  const kpiValues = summary => [
    ["Flooded ≥10 cm", units(summary.flooded_land_km2_ge_10cm, "km²")],
    ["Flooded ≥20 cm", units(summary.flooded_land_km2_ge_20cm, "km²")],
    ["Flagged arterials", units(summary.flagged_arterial_km, "km")],
    ["Submerged", summary.submerged_chokepoints.length], ["Caution", summary.caution_chokepoints.length],
    ["Facilities at risk", summary.facilities_at_risk.length],
  ];

  function setMapLabels() {
    mapLabels = [...data.locations].sort((a, b) => (state.named.get(b.id)?.local_max_depth_cm || 0) -
      (state.named.get(a.id)?.local_max_depth_cm || 0)).map(site => ({name:site.name, point:site.point,
        offsetY:-9, kind:state.named.get(site.id)?.status === "OPEN" ? "street" : "watch"}));
  }

  function clearFrame() {
    state.heights = null;
    state.baseDepth = null;
    state.named = new Map();
    setMapLabels();
    id("city-watchlist").replaceChildren();
    id("city-citizen-watch-list").replaceChildren();
    id("city-kpis").replaceChildren();
    id("city-sim-comparison").hidden = true;
    renderSelection();
    draw();
  }

  function renderWatch(list) {
    const ranked = list.filter(site => points.has(site.id)).sort((a, b) =>
      b.local_max_depth_cm - a.local_max_depth_cm || a.name.localeCompare(b.name));
    id("city-citizen-watch-list").replaceChildren(...ranked.map(site => {
      const row = element("li");
      const inspect = element("button", null, "watch-action");
      inspect.type = "button";
      inspect.append(element("strong",site.name), badge(site.status),element("small",units(site.local_max_depth_cm,"cm") + " neighborhood peak"));
      inspect.addEventListener("click", () => { select(points.get(site.id), true); shell.showPanel("citizen",1); });
      row.append(inspect);
      return row;
    }));
    id("city-watchlist").replaceChildren(...ranked.map(site => {
      const row = element("li");
      const button = element("button", null, "watch-action");
      button.type = "button";
      button.dataset.location = site.id;
      const lead = site.minutes_to_submerged ?? site.minutes_to_caution;
      const remaining = lead === 0 ? "Threshold reached" : lead == null ? "No threshold in forecast" : lead + " min to threshold";
      button.append(element("strong", site.name), badge(site.status),
        element("small", units(site.local_max_depth_cm, "cm") + " · " + remaining));
      button.addEventListener("click", () => select(points.get(site.id), true));
      const zoom = element("button", "30 m Zoom");
      zoom.type = "button";
      zoom.setAttribute("aria-label", "30 m Zoom at " + site.name);
      zoom.addEventListener("click", () => {
        select(points.get(site.id), true);
        openMicro();
      });
      row.append(button, zoom);
      return row;
    }));
  }

  function refreshFrame({checkExpired = false} = {}) {
    const stamp = data.times[state.frame];
    id("city-clock").textContent = time(stamp);
    renderRainTicks();
    id("city-time").value = state.frame;
    id("city-time").setAttribute("aria-valuetext", time(stamp) + ", frame " + (state.frame + 1) + " of " + data.times.length);
    id("city-geojson").href = selectedURL("export.geojson");
    id("city-map-status").textContent = "Updating frame…";
    clearFrame();
    const wanted = state.sim;
    const calls = [selectedURL("overview"), selectedURL("triage"), selectedURL("chokepoints")];
    if (wanted) calls.push(selectedURL("triage", {}, null), selectedURL("overview", {}, null));
    latest("frame", signal => Promise.all(calls.map(url => request(url, {signal}))), ([overview, triage, watch, baseline, baseOverview]) => {
      state.heights = overview.depth_cm_row_major;
      state.baseDepth = baseOverview?.depth_cm_row_major ?? null;
      state.multiplier = overview.rainfall_multiplier ?? 1;
      renderRainTicks();
      id("city-provenance").textContent = (overview.rainfall_source.name || overview.rainfall_source) +
        " · Copernicus terrain · OSM arterial roads";
      id("city-water-balance").textContent = state.residual == null ? "Open Audit for the baseline water balance and provenance."
        : "What-if maximum absolute mass-balance residual " + state.residual.toExponential(2) + " L.";
      state.named = new Map(watch.localities.map(site => [site.id, site]));
      setMapLabels();
      updateFlood();
      tier(id("alert-tier"), triage.alert_level);
      const summary = kpiValues(triage);
      metrics(id("city-kpis"), [
        ["Flooded land", summary[0][1] + " at ≥10 cm"],
        summary[2],
        summary[5],
        ["Chokepoints on alert", summary[3][1] + summary[4][1]],
      ]);
      id("city-ops-detail").textContent = summary[1][1] + " at ≥20 cm · " + summary[3][1] + " submerged · " + summary[4][1] + " caution";
      if (baseline) {
        const fields = kpiValues(baseline);
        metrics(id("sim-impact"), kpiValues(triage).map(([label, after], i) => [label, fields[i][1] + " → " + after]));
        id("city-sim-comparison").hidden = false;
        if (checkExpired) {
          if (overview.rainfall_multiplier != null) setRain(overview.rainfall_multiplier);
          id("city-sim-status").textContent = "Active what-if · solved in " + units(overview.compute_ms, "ms", 1) +
            (overview.boundary_forcing ? " · " + overview.boundary_forcing.label : "");
        }
      }
      id("city-map-status").textContent = "";
      const start = new Date(Date.parse(data.times[0]) - 30 * 60 * 1000);
      id("city-window").textContent = clock.format(start) + "–" + time(data.times.at(-1)) + " IST · " +
        (state.sim ? overview.rainfall_multiplier + "× rain" : "Baseline");
      id("city-window").title = date.format(start) + " · " + (overview.rainfall_source.name || overview.rainfall_source);
      renderWatch(watch.localities);
      renderSelection();
      updateTrajectory();
      draw();
    }, error => {
      if (checkExpired && wanted && error.status === 404) {
        state.sim = null;
        id("city-sim-status").textContent = "This what-if has expired. The base data run is active.";
        refreshContext();
      } else id("city-map-status").textContent = error.message;
    });
  }

  function renderSelection() {
    const site = state.selected;
    id("selection-name").textContent = site?.name || "Inspect a location";
    id("location-picker").value = site?.id || "";
    id("open-micro").disabled = !site;
    id("city-evacuate").disabled = !site;
    if (!site) id("city-depth-chart").replaceChildren();
    if (!site) {
      id("selection-depth").textContent = "Pick a pin, a land cell, or a named location.";
      return;
    }
    const col = Math.floor(site.point[0]);
    const row = Math.floor(site.point[1]);
    const reading = state.named.get(site.id);
    const depth = state.heights?.[row * data.cols + col];
    let localPeak = reading?.local_max_depth_cm ?? depth;
    if (!reading && state.heights && depth != null) {
      for (let y = Math.max(0, row - 1); y <= Math.min(data.rows - 1, row + 1); y++) {
        for (let x = Math.max(0, col - 1); x <= Math.min(data.cols - 1, col + 1); x++) {
          localPeak = Math.max(localPeak, state.heights[y * data.cols + x] ?? 0);
        }
      }
    }
    id("selection-depth").textContent = depth == null ? "Loading this frame’s depth…"
      : units(depth, "cm") + " at cell · " + units(localPeak, "cm") + " neighborhood peak" +
        (reading ? " · " + reading.status : "");
  }

  function select(site, focus = false) {
    state.selected = site;
    id("city-map-status").textContent = "";
    saveView();
    renderSelection();
    if (site && focus) camera.focus(...pointPixels(site.point));
    draw();
    updateTrajectory();
    fetchAdvisory();
    fetchEvacuation();
  }

  function renderAdvice() {
    const advice = state.advisory?.advisories[state.language];
    const panel = id("city-advice");
    panel.lang = state.language;
    const guidance = advice ? element("details") : null;
    if (guidance) {
      guidance.append(element("summary", {en:"Travel guidance", mr:"प्रवासासाठी सूचना", hi:"यात्रा संबंधी सलाह"}[state.language]),
        ...advice.travel_guidance.map(line => element("p", line, "note")),
        element("p", advice.vehicle_clearance_guidance, "note"));
    }
    panel.replaceChildren(...(advice ? [element("h3", advice.headline), element("p", advice.summary, "note"), guidance] :
      [element("p", "Loading advisory…", "note")]));
    id("copy-city-advice").disabled = !advice;
  }

  function fetchAdvisory() {
    const fields = {lang:"all"};
    if (state.selected?.id) fields.locality_id = state.selected.id;
    state.advisory = null;
    id("advice-status").textContent = "";
    renderAdvice();
    latest("advisory", signal => request(selectedURL("advisory", fields), {signal}), value => {
      state.advisory = value;
      renderAdvice();
    }, error => id("city-advice").replaceChildren(element("p", error.message, "note")));
  }

  async function copy(value, status) {
    try {
      await navigator.clipboard.writeText(value);
      status.textContent = "Copied.";
      uiToast(status.id === "advice-status" ? "WhatsApp alert copied" : "Situation report copied");
    } catch {
      status.textContent = "Clipboard unavailable. Select and copy the text below.";
      const field = element("textarea");
      field.value = value;
      field.readOnly = true;
      field.setAttribute("aria-label", "Text to copy");
      status.append(field);
      field.select();
    }
  }

  function routeFields() {
    const {start, end} = state.endpoints;
    if (!start || !end) return null;
    const vehicle = id("city-vehicle").value;
    return start.id && end.id ? {start_locality:start.id, end_locality:end.id, vehicle}
      : {start_lat:start.lat, start_lon:start.lon, end_lat:end.lat, end_lon:end.lon, vehicle};
  }

  function routeDetails(title, route) {
    const article = element("div", null, "city-route-option");
    article.append(element("h3", title), element("p", route ?
      units(route.distance_m / 1000, "km") + " · " + units(route.estimated_minutes, "min", 1) +
      " · " + units(route.max_depth_cm, "cm") + " peak depth" : "No arterial route passed the selected depth screen.", "note"));
    if (route) article.append(element("p", route.temporal_advisory.message, "notice-small"));
    return article;
  }

  function fetchRoutes() {
    const fields = routeFields();
    const output = id("city-route-result");
    const strip = id("route-departures");
    cancel("routes");
    state.routes = null;
    draw();
    if (!state.requestRoute) { strip.hidden = true; return; }
    if (!fields) {
      strip.hidden = true;
      output.textContent = "Choose both endpoints.";
      return;
    }
    output.textContent = "Screening arterial routes…";
    return latest("routes", signal => request(selectedURL("routes", fields), {signal}), value => {
      state.routes = value;
      cacheRoute(value.shortest);
      cacheRoute(value.alternative);
      output.replaceChildren(routeDetails("Shortest arterial route", value.shortest),
        routeDetails(value.same_path ? "Same path passed screening" : "Flood-screened detour", value.alternative),
        element("p", value.notice, "note"));
      const path = value.alternative || value.shortest;
      uiDepartures(strip, path.temporal_advisory.departure_window, data.times[state.frame], stamp => {
        const index = data.times.findIndex(time => Date.parse(time) === Date.parse(stamp));
        if (index < 0) return;
        stop();
        state.frame = index;
        refreshContext();
      }, Boolean(value.alternative));
      draw();
    }, error => {
      output.textContent = error.message;
      strip.hidden = true;
    });
  }

  function fetchEvacuation() {
    cancel("evac");
    state.evacuation = null;
    draw();
    if (!state.requestEvac) return;
    const output = id("city-evac-result");
    const site = state.selected;
    if (!site) {
      output.textContent = "Select a location to find a modelled hospital route.";
      return;
    }
    output.textContent = "Screening hospital access…";
    const fields = {lat:site.lat, lon:site.lon, vehicle:id("city-vehicle").value};
    latest("evac", signal => request(selectedURL("evacuate", fields), {signal}), value => {
      state.evacuation = value;
      cacheRoute(value.best?.route);
      output.textContent = (value.best ? value.best.destination.name + " · " + units(value.best.route.distance_m / 1000, "km") +
        " · " + units(value.best.route.estimated_minutes, "min", 1) + ". " : "No hospital access route passed the model screen. ") + value.notice;
      draw();
    }, error => output.textContent = error.message);
  }

  function refreshContext(options) {
    id("city-experiment").hidden = !state.sim;
    id("city-active-scenario").hidden = !state.sim;
    shell.activeSimulation(Boolean(state.sim));
    saveView();
    refreshFrame(options);
    fetchAdvisory();
    fetchRoutes();
    fetchEvacuation();
    if (id("city-sitrep-dialog").open) fetchSitrep();
  }

  function inputsChanged() {
    if (state.requestRoute) fetchRoutes();
  }

  function setPicking(which) {
    state.picking = which;
    canvas.classList.toggle("is-picking", Boolean(which));
    id("pick-start").setAttribute("aria-pressed", String(which === "start"));
    id("pick-end").setAttribute("aria-pressed", String(which === "end"));
    id("city-place-pump").setAttribute("aria-pressed", String(which === "pump"));
    const task = {start:"Choose an origin", end:"Choose a destination", pump:"Place 300 L/s pump"};
    shell.updatePick(which ? task[which] + " on the map · Esc to cancel" : "", () => setPicking(null));
    if (which) {
      canvas.scrollIntoView({block:"nearest"});
    }
  }

  function switchMode(mode) {
    if (state.mode !== mode) setPicking(null);
    state.mode = mode;
    id("city-citizen").hidden = mode !== "citizen";
    id("city-municipal").hidden = mode !== "municipal";
    id("workspace-mode").querySelectorAll("button").forEach(button => {
      button.setAttribute("aria-pressed", String(button.dataset.mode === mode));
    });
    saveView();
  }

  function openMicro() {
    const site = state.selected;
    if (!site) return;
    const target = site.id ? {locality_id:site.id} : {lat:site.lat, lon:site.lon};
    return micro.open({...target, ...(state.sim ? {sim_id:state.sim} : {})}, state.frame);
  }

  function fetchSitrep() {
    const panel = id("city-sitrep-text");
    panel.textContent = "";
    id("city-sitrep-status").textContent = "Loading report…";
    id("copy-city-sitrep").disabled = true;
    id("print-city-sitrep").disabled = true;
    latest("sitrep", signal => request(selectedURL("sitrep", {format:"text"}), {signal, asText:true}), value => {
      panel.textContent = value;
      id("city-sitrep-status").textContent = "";
      id("copy-city-sitrep").disabled = false;
      id("print-city-sitrep").disabled = false;
    }, error => id("city-sitrep-status").textContent = error.message);
  }

  for (const picker of ["start-locality", "end-locality", "location-picker"]) {
    id(picker).append(...data.locations.map(site => new Option(site.name, site.id)));
  }
  for (const end of ["start", "end"]) {
    id(end + "-locality").addEventListener("change", event => {
      state.endpoints[end] = points.get(event.target.value) || null;
      id(end + "-locality").querySelector('[value="__map__"]')?.remove();
      setPicking(null);
      inputsChanged();
    });
    id("pick-" + end).addEventListener("click", () => setPicking(state.picking === end ? null : end));
  }
  id("workspace-mode").addEventListener("click", event => {
    const choice = event.target.closest("[data-mode]");
    if (choice) switchMode(choice.dataset.mode);
  });
  id("location-picker").addEventListener("change", event => select(points.get(event.target.value) || null, true));
  ["layer-depth", "layer-pins", "layer-evac", "layer-routes", "layer-labels"].forEach(name => id(name).addEventListener("change", draw));
  id("city-time").addEventListener("input", event => {
    stop();
    state.frame = Number(event.target.value);
    refreshContext();
  });
  function stop() {
    clearInterval(state.timer);
    state.timer = 0;
    id("city-play").textContent = "Play";
  }
  id("city-play").addEventListener("click", () => {
    if (state.timer) {
      stop();
      return;
    }
    if (state.frame === data.times.length - 1) {
      state.frame = 0;
      refreshContext();
    }
    id("city-play").textContent = "Pause";
    state.timer = setInterval(() => {
      if (state.frame + 1 < data.times.length) {
        state.frame += 1;
        refreshContext();
      }
      if (state.frame === data.times.length - 1) stop();
    }, 850);
  });
  id("city-languages").addEventListener("click", event => {
    const button = event.target.closest("[data-language]");
    if (!button) return;
    state.language = button.dataset.language;
    id("city-languages").querySelectorAll("button").forEach(choice => choice.setAttribute("aria-pressed", String(choice === button)));
    id("advice-status").textContent = "";
    renderAdvice();
  });
  id("copy-city-advice").addEventListener("click", () => copy(state.advisory.advisories[state.language].share_text, id("advice-status")));
  id("city-route-form").addEventListener("submit", event => {
    event.preventDefault();
    state.requestRoute = true;
    fetchRoutes();
  });
  function runExampleTrip() {
    const [start, end, vehicle] = data.example;
    id("start-locality").value = start;
    id("end-locality").value = end;
    id("city-vehicle").value = vehicle;
    state.endpoints = {start:points.get(start), end:points.get(end)};
    for (const end of ["start","end"]) id(end + "-locality").querySelector('[value="__map__"]')?.remove();
    setPicking(null);
    state.requestRoute = true;
    updateVehicles();
    fetchEvacuation();
    return fetchRoutes();
  }
  id("city-example").addEventListener("click", runExampleTrip);
  id("city-vehicle").addEventListener("change", () => {
    inputsChanged();
    fetchEvacuation();
  });
  id("city-evacuate").addEventListener("click", () => {
    state.requestEvac = true;
    fetchEvacuation();
  });

  const selector = id("city-vehicle");
  selector.closest("label").hidden = true;
  const vehicles = element("div", null, "ui-vehicle");
  vehicles.setAttribute("role","group");
  vehicles.setAttribute("aria-label","Travel mode and depth limits");
  for (const [value,label,limit,icon] of uiVehicles) {
    const button = uiButton(label,icon);
    button.dataset.vehicle = value;
    button.append(element("small", limit + " cm"));
    vehicles.append(button);
    button.addEventListener("click", () => {
      selector.value = value;
      selector.dispatchEvent(new Event("change"));
    });
  }
  selector.closest("label").before(vehicles);
  function updateVehicles() {
    for (const button of vehicles.children) button.setAttribute("aria-pressed",String(button.dataset.vehicle === selector.value));
  }
  selector.addEventListener("change",updateVehicles);
  updateVehicles();
  const multiplier = id("rain-multiplier");
  const syncPreset = uiPresets(multiplier, id("cloudburst"));
  const simStatus = id("city-sim-status");
  const boundary = uiBoundaryForcing(id("city-boundary-forcing"), data.city_id);
  function setRain(value) {
    multiplier.value = value;
    id("rain-value").textContent = value + "×";
    syncPreset();
  }
  multiplier.addEventListener("input", () => setRain(multiplier.value));
  id("city-place-pump").addEventListener("click", () => setPicking(state.picking === "pump" ? null : "pump"));
  function clearPump() {
    state.pump = null;
    id("city-pump-location").hidden = true;
    id("city-clear-pump").hidden = true;
    setPicking(null);
    draw();
  }
  id("city-clear-pump").addEventListener("click",clearPump);
  id("city-sim-form").addEventListener("submit", event => {
    event.preventDefault();
    const value = Number(multiplier.value);
    const run = id("run-city-sim");
    run.disabled = true;
    simStatus.textContent = "Running " + value + "× rainfall…";
    latest("simulate", signal => request(base + "simulate", {signal, body:{rainfall_multiplier:value, ...boundary.read(), pumps:state.pump ? [state.pump] : []}}), result => {
      run.disabled = false;
      state.sim = result.sim_id;
      state.residual = result.impact.max_absolute_water_balance_error_l;
      uiToast("City simulation solved in " + units(result.compute_ms,"ms",1));
      simStatus.textContent = "Active what-if · " + value + "× rainfall · solved in " + units(result.compute_ms, "ms", 1) +
        (result.boundary_forcing ? " · " + result.boundary_forcing.label : "");
      refreshContext();
    }, error => {
      run.disabled = false;
      simStatus.textContent = error.message;
    });
  });
  id("reset-city-sim").addEventListener("click", () => {
    cancel("simulate");
    id("run-city-sim").disabled = false;
    state.sim = null;
    state.residual = null;
    clearPump();
    boundary.reset();
    setRain(1);
    simStatus.textContent = "Base data run restored.";
    refreshContext();
  });
  id("open-micro").addEventListener("click", openMicro);
  id("city-sitrep").addEventListener("click", () => {
    id("city-sitrep-dialog").showModal();
    fetchSitrep();
  });
  id("city-sitrep-dialog").addEventListener("close", () => cancel("sitrep"));
  id("copy-city-sitrep").addEventListener("click", () => copy(id("city-sitrep-text").textContent, id("city-sitrep-status")));
  id("print-city-sitrep").addEventListener("click", () => window.print());

  const rainfallTicks = element("div", null, "rain-ticks");
  rainfallTicks.setAttribute("aria-label","Rainfall by forecast interval");
  data.times.forEach((stamp,index) => {
    const tick = uiButton(clock.format(new Date(stamp)));
    tick.addEventListener("click", () => {
      stop();
      state.frame = index;
      refreshContext();
    });
    rainfallTicks.append(tick);
  });
  const jumpWhatIf = uiButton("Live What-If");
  jumpWhatIf.id = "city-active-scenario";
  jumpWhatIf.hidden = true;
  jumpWhatIf.addEventListener("click", () => { switchMode("municipal"); shell.showPanel("municipal",1); });
  id("city-time").parentElement.append(rainfallTicks,jumpWhatIf);
  function renderRainTicks() {
    const max = Math.max(...data.frame_rain_mm) * Math.max(1,state.multiplier);
    [...rainfallTicks.children].forEach((tick,index) => {
      uiRainBar(tick,data.frame_rain_mm[index] * state.multiplier,max,time(data.times[index]));
      tick.setAttribute("aria-pressed",String(index === state.frame));
    });
  }

  const unnamedFrames = new Map();
  function updateTrajectory() {
    const site = state.selected;
    const container = id("city-depth-chart");
    if (!site) {
      cancel("trajectory");
      container.replaceChildren();
      return;
    }
    const named = state.named.get(site.id);
    const timeline = named?.timeline;
    const labels = data.times.map(stamp => clock.format(new Date(stamp)));
    if (timeline?.length) {
      cancel("trajectory");
      uiDepthChart(container, timeline.map(record => record.cell_depth_cm), labels, state.frame);
      return;
    }
    if (site.id) return;
    const key = state.sim || "base";
    const cell = Math.floor(site.point[1]) * data.cols + Math.floor(site.point[0]);
    const render = frames => uiDepthChart(container,frames.map(frame => frame.depth_cm_row_major[cell]),labels,state.frame);
    if (unnamedFrames.has(key)) {
      render(unnamedFrames.get(key));
      return;
    }
    const timeURLs = data.times.map(stamp => selectedURL("overview",{time:stamp}));
    latest("trajectory", signal => Promise.all(timeURLs.map(url => request(url,{signal}))), frames => {
      unnamedFrames.clear();
      unnamedFrames.set(key,frames);
      render(frames);
    },error => { container.textContent = error.message; });
  }

  switchMode(state.mode);
  refreshContext({checkExpired:true});
  if (state.selected) camera.focus(...pointPixels(state.selected.point));
  mountShowcaseTour(data, {
    async puneRoute() {
      switchMode("citizen");
      shell.showPanel("citizen", 0);
      stop();
      state.sim = null;
      state.frame = data.times.length - 1;
      refreshContext();
      await runExampleTrip();
      if (!state.routes) throw new Error("The Pune example trip could not be calculated.");
      return state.routes.alternative && !state.routes.same_path ?
        "The model found a screened detour for the two-wheeler." : "The trip comparison is ready.";
    },
    async banerZoom() {
      const baner = points.get("baner");
      if (!baner) throw new Error("Baner is outside the loaded city data.");
      select(baner, true);
      const result = await openMicro();
      if (!result) throw new Error("The Baner street zoom could not be solved.");
      return "Baner solved in " + result.compute_ms.toFixed(1) + " ms.";
    },
  });
})();

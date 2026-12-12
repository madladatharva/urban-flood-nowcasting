/* Connect both workspaces to the same map, timeline, and active forecast. */
(() => {
const data = JSON.parse(document.getElementById("replay-data").textContent);
const id = name => document.getElementById(name);
const map = id("map");
const shell = mountSpatial({city:false,live:Boolean(data.live_routes)});
const mapWidth = map.width;
const mapHeight = map.height;
const context = map.getContext("2d");
const slider = id("timeline");
const play = id("play");
const scenarios = {baseline: data, network: data.comparison, blocked: data.blocked_comparison};
let scenarioName = "baseline";
const showRoads = id("show-roads");
const showDrains = id("show-drains");
const showLabels = id("show-labels");
const showReports = id("show-reports");
const showRoutes = id("show-routes");
const travelMode = id("travel-mode");
const refugeCategory = id("refuge-category");
const showRefuges = id("show-refuges");
const picker = data.live_routes ? createRoutePicker(draw, data.route_api) : null;
const reports = picker && data.report_severities ? connectCitizenReports({
  apiBase: data.route_api, redraw: draw, refreshRoutes: () => {
    picker.refreshReportInfluence();
    municipal?.invalidateTriage();
    invalidateAdvisory();
  },
  stopRoutePicking: () => { picker.stopPicking(); municipal?.stopPicking(); },
  map, severities: data.report_severities, requiresToken: data.reports_require_token,
}) : null;
const municipal = picker && data.live_whatif ? connectMunicipalTools({
  apiBase: data.route_api, pilot: data.pilot_id, redraw: draw, map,
  showImportedDrains: () => { showDrains.checked = true; },
  dryForcing: data.frames.every(frame => frame.rain_mm === 0),
  stopOtherPicking: () => { picker.stopPicking(); reports?.stopPicking(); },
  onTriage: result => {
    const metrics = result.executive_metrics;
    id("peak").textContent = metrics.peak_selected_depth_cm.toFixed(2) + " cm";
    id("flagged-roads").textContent = litres.format(metrics.flagged_road_metres_at_selected_frame) + " m";
    id("at-risk-count").textContent = litres.format(metrics.facilities_at_risk);
  },
  focusCell: (row, col) => {
    selectCell(row, col);
    mapView.focus((col + 0.5) * width, (row + 0.5) * height);
    draw();
    map.focus();
    map.scrollIntoView({block: "nearest"});
  },
}) : null;
const searchFields = picker
  ? ["start", "end"].map(endpoint => connectStreetSearch(picker, endpoint, [data.columns / 2, data.rows / 2]))
  : [];
const width = mapWidth / data.columns;
const height = mapHeight / data.rows;
const terrain = terrainPainter(data.elevation_m,null,data.rows,data.columns);
const floods = createFloodLayer(data.rows,data.columns);
const clock = new Intl.DateTimeFormat("en-GB", {
  hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: "Asia/Kolkata",
});
const calendar = new Intl.DateTimeFormat("en-GB", {
  day: "numeric", month: "long", year: "numeric", timeZone: "Asia/Kolkata",
});
const time = timestamp => clock.format(new Date(timestamp));
const lastFrame = data.frames.length - 1;
const startDate = calendar.format(new Date(data.start));
const endDate = calendar.format(new Date(data.frames[lastFrame].time));
const litres = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
let peakFrame = 0;
let peakDepth = -Infinity;
for (const [index, frame] of data.frames.entries()) {
  const depth = frame.peak_depth_cm ?? Math.max(...frame.depth_cm);
  if (depth >= peakDepth) {
    peakDepth = depth;
    peakFrame = index;
  }
}
const initialDepths = data.frames[peakFrame].depth_cm;
let selected = initialDepths.indexOf(Math.max(...initialDepths));
let timer = null;
let hasInspected = false;
let mode = "citizen";
let language = "en";
let advisoryKey = null;
let advisoryRequest = null;
let advisory = null;

const roadCells = new Map();
const nameLengths = new Map();
const assessedRoads = new Path2D();
const separateRoads = new Path2D();
const roadLabel = nearestMapLabels(data.rows, data.columns, data.map_labels || []);
const mainRoad = new Array(data.rows * data.columns);
function appendRoad(path, piece) {
  path.moveTo(piece.from[0] * width, piece.from[1] * height);
  path.lineTo(piece.to[0] * width, piece.to[1] * height);
}
for (const piece of data.roads?.pieces || []) {
  appendRoad(piece.unassessed ? separateRoads : assessedRoads, piece);
  const name = data.roads.names[piece.road];
  if (!nameLengths.has(piece.cell)) nameLengths.set(piece.cell, new Map());
  const lengths = nameLengths.get(piece.cell);
  lengths.set(name, (lengths.get(name) || 0) + piece.length_m);
  if (!roadCells.has(piece.cell)) roadCells.set(piece.cell, new Set());
  roadCells.get(piece.cell).add(name + (piece.unassessed ? " (separate level)" : ""));
}
for (const [cell, lengths] of nameLengths) {
  const names = [...lengths];
  names.sort((a,b) => b[1] - a[1]);
  roadLabel[cell] = names[0][0];
  mainRoad[cell] = names.find(([name]) => !name.startsWith("Unnamed "))?.[0] ?? roadLabel[cell];
}
const drainPaths = new WeakMap();
function drainagePaths(scenario) {
  if (drainPaths.has(scenario)) return drainPaths.get(scenario);
  const pipes = new Path2D(), inlets = new Path2D();
  const radius = Math.min(width, height) * .28;
  for (const pipe of scenario.pipes || []) {
    const from = scenario.inlets[pipe.source];
    const to = pipe.target === null ? {row: from.row, column: from.column + .4} : scenario.inlets[pipe.target];
    pipes.moveTo((from.column + .5) * width, (from.row + .5) * height);
    pipes.lineTo((to.column + .5) * width, (to.row + .5) * height);
  }
  for (const inlet of scenario.inlets) {
    const x = (inlet.column + .5) * width, y = (inlet.row + .5) * height;
    inlets.moveTo(x + radius, y);
    inlets.arc(x, y, radius, 0, 2 * Math.PI);
  }
  const paths = {pipes, inlets};
  drainPaths.set(scenario, paths);
  return paths;
}
let activeDepths;
let activeDrainage = scenarios[scenarioName];
let nativeFeatures = [];
const chart = connectReplayCharts({data, jump, clock: time});
const mapView = createPilotMap({canvas:map, bounds:data.wgs84_bounds, redraw:renderMap, prepare:prepareMap, onPick:pickMap, onHover:hover,
  columns:data.columns,cellSize:data.cell_size_m, nativeMap:data.live_routes ? {rows:data.rows, cols:data.columns, overlay:() => ({
    terrain:terrain(), flood:floods.image, version:floods.version, depth:id("show-depth").checked,
    grid:shell.layerState.grid, opacity:shell.layerState.opacity, features:nativeFeatures,
  })} : null});
shell.layerState.changed = draw;
id("show-depth").addEventListener("change",draw);

function selectCell(row, col) {
  selected = row * data.columns + col;
  hasInspected = true;
}
function jump(index) {
  pause();
  slider.value = index;
  draw();
}

function invalidateAdvisory() {
  advisoryKey = null;
  draw();
}

function setTier(level) {
  const tier = id("alert-tier");
  tier.textContent = level || "—";
  tier.dataset.tier = level || "";
  id("advisory-card").dataset.tier = level || "";
}

function renderAdvisory() {
  const item = advisory?.advisories?.[language];
  const body = id("advisory-body");
  body.lang = language;
  id("copy-advisory").disabled = !item;
  id("advisory-time").textContent = advisory?.valid_time_ist.split(", ").at(-1) || "";
  if (!item) {
    id("advisory-headline").textContent = "Reading flood conditions…";
    id("advisory-summary").textContent = "";
    id("advisory-travel").replaceChildren();
    id("advisory-action").textContent = "";
    return;
  }
  setTier(advisory.alert_level);
  id("advisory-headline").textContent = item.headline;
  id("advisory-summary").textContent = item.summary;
  id("advisory-action").textContent = item.recommended_action;
  id("advisory-travel").replaceChildren(...item.travel_guidance.map(guidance => {
    const entry = document.createElement("li");
    entry.textContent = guidance;
    return entry;
  }));
}

function refreshAdvisory(frame, index, scenario, simulation) {
  const params = new URLSearchParams({time: frame.time, scenario, lang: "all"});
  if (simulation) params.set("sim_id", simulation.sim_id);
  if (hasInspected) {
    params.set("row", Math.floor(selected / data.columns));
    params.set("col", selected % data.columns);
  }
  const key = params.toString();
  if (advisoryKey === key) return;
  advisoryKey = key;
  advisoryRequest?.abort();
  id("advisory-fallback").hidden = true;
  id("copy-advisory-status").textContent = "";
  if (!data.live_routes) {
    advisory = data.offline_advisories?.[scenario]?.[index];
    renderAdvisory();
    return;
  }
  advisory = null;
  setTier(null);
  renderAdvisory();
  advisoryRequest = new AbortController();
  const request = advisoryRequest;
  fetch(data.route_api + "advisory?" + key, {signal: request.signal}).then(async response => {
    const value = await response.json();
    if (request !== advisoryRequest) return;
    if (!response.ok) throw new Error(value.message);
    advisory = value;
    renderAdvisory();
    draw();
  }).catch(error => {
    if (request !== advisoryRequest || request.signal.aborted) return;
    id("advisory-headline").textContent = "Advisory unavailable";
    id("advisory-summary").textContent = error.message;
  });
}

function markPressed(group, field, value) {
  for (const button of group.querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset[field] === value));
  }
}

function setMode(value) {
  mode = value;
  document.body.dataset.workspace = value;
  const people = value === "citizen";
  id("citizen-workspace").hidden = !people;
  id("municipal-workspace").hidden = people;
  id(people ? "citizen-street-slot" : "municipal-street-slot").append(id("street-card"));
  id(people ? "citizen-reports-slot" : "municipal-reports-slot").append(id("citizen-reports"));
  id(people ? "rainfall-mini" : "audit-rain-slot").append(id("rainfall-chart"));
  id("rainfall-mini").hidden = !people;
  id("reports-title").textContent = people ? "Community flood reports" : "Incident moderation";
  id("report-filters").hidden = people;
  id("report-placement").hidden = !people;
  if (!people) reports?.stopPicking();
  else municipal?.stopPicking();
  picker?.stopPicking();
  reports?.setWorkspace(people, Math.floor(selected / data.columns), selected % data.columns);
  markPressed(id("workspace-mode"), "mode", value);
  draw();
}

id("workspace-mode").addEventListener("click", event => {
  const button = event.target.closest("button[data-mode]");
  if (button) setMode(button.dataset.mode);
});
id("advisory-language").addEventListener("click", event => {
  const button = event.target.closest("button[data-lang]");
  if (!button) return;
  language = button.dataset.lang;
  id("advisory-fallback").hidden = true;
  id("copy-advisory-status").textContent = "";
  markPressed(id("advisory-language"), "lang", language);
  renderAdvisory();
});
id("copy-advisory").addEventListener("click", async () => {
  const item = advisory?.advisories?.[language];
  if (!item) return;
  try {
    await navigator.clipboard.writeText(item.share_text);
    id("copy-advisory-status").textContent = "Copied!";
    uiToast("WhatsApp alert copied");
  } catch {
    const fallback = id("advisory-fallback");
    fallback.value = item.share_text;
    fallback.hidden = false;
    fallback.focus();
    fallback.select();
    id("copy-advisory-status").textContent = "Text selected. Use your device’s copy command.";
  }
});
id("offline-live-note").hidden = !!picker;
id("offline-operations-note").hidden = !!municipal;
if (!picker) id("citizen-check").textContent = "No citizen comparison in this export.";
showRefuges.disabled = !picker;
showReports.disabled = !reports;
showRoads.disabled = !data.roads;


id("event-date").textContent = startDate === endDate
  ? startDate + " · " + time(data.start) + "–" + time(data.frames[lastFrame].time) + " IST"
  : startDate + " " + time(data.start) + " – " + endDate + " " + time(data.frames[lastFrame].time) + " IST";
id("study-extent").textContent = data.columns * data.cell_size_m + " × " + data.rows * data.cell_size_m + " m pilot";
slider.max = lastFrame;
slider.value = peakFrame;
id("first-time").textContent = time(data.frames[0].time);
id("last-time").textContent = time(data.frames[lastFrame].time);
for (const [index, frame] of data.frames.entries()) {
  const button = document.createElement("button");
  button.type = "button";
  button.dataset.frame = index;
  button.textContent = time(frame.time);
  button.setAttribute("aria-label", "Show " + time(frame.time) + " IST");
  button.addEventListener("click", () => jump(index));
  id("timeline-ticks").append(button);
}
for (const [scenario, title] of [["baseline","No Drains"], ["network","Open Drains"], ["blocked","Blocked Outfalls"]]) {
  if (!scenarios[scenario]) continue;
  const button = document.createElement("button");
  button.type = "button";
  button.dataset.scenario = scenario;
  button.textContent = title;
  button.addEventListener("click", () => {
    scenarioName = scenario;
    draw();
  });
  id("scenario-pills").append(button);
}
id("travel-buttons").classList.add("ui-vehicle");
for (const [value,, ,icon] of uiVehicles) id("travel-buttons").querySelector('[data-vehicle="' + value + '"]').prepend(uiIcon(icon));
const phoneStrip = id("pilot-phones");
const municipalContacts = (data.official_helplines || []).filter(item => item.kind === "municipal_emergency" ||
  item.kind === "national_emergency" || item.phone === "020-25506800");
for (const contact of municipalContacts) {
  const link = document.createElement("a");
  link.href = "tel:" + contact.phone.replaceAll("-","");
  const label = document.createElement("span");
  label.textContent = contact.label;
  const phone = document.createElement("strong");
  phone.textContent = contact.phone;
  link.append(label,phone);
  phoneStrip.lastElementChild.append(link);
}
phoneStrip.hidden = municipalContacts.length === 0;
if (municipal) uiPresets(id("whatif-rain"));
id("active-sim-badge").addEventListener("click", () => { setMode("municipal"); shell.showPanel("municipal",1); });
id("route-shortcut").addEventListener("click", () => { setMode("citizen"); shell.showPanel("citizen",0); });
if (data.upstream_inflow_source) {
  id("upstream-source").textContent = data.upstream_inflow_source;
  if (!data.downstream_outlet_source) id("upstream-source").textContent += " Surface water has no downstream outlet.";
  id("upstream-source").hidden = false;
  id("upstream-row").hidden = false;
}
if (data.downstream_outlet_source) {
  id("downstream-source").textContent = data.downstream_outlet_source;
  id("downstream-source").hidden = false;
  id("downstream-row").hidden = false;
}
if (data.blocked_comparison) {
  id("scenario-note").textContent = "All runs use the same rain and terrain. The blocked scenario closes the illustrative outfalls.";
} else if (data.comparison) {
  if (data.comparison.drainage_kind === "network") {
    id("scenario-note").textContent = "Both runs use the same rain and terrain. The pipe layout and capacities are illustrative.";
  } else {
    id("scenario-note").textContent = "Both runs use the same rain and terrain. Inlet locations and capacities are illustrative.";
  }
} else if (data.inlets.length) {
  id("scenario-note").textContent = "The model applies rainfall and illustrative drainage to the terrain grid.";
}
const source = data.rainfall_source || "NASA GPM IMERG satellite rainfall";
const sourceTitle = source.split(". ", 1)[0];
id("forecast-source").textContent = sourceTitle;
if (sourceTitle !== source) {
  id("source-details").textContent = source;
  id("source-details").hidden = false;
}
if (data.forecast_issued_at_utc) {
  const issued = data.forecast_issued_at_utc;
  const cycle = data.model_initialized_at_utc;
  const sourceTime = cycle ? "Rainfall available " : "Rainfall issued ";
  id("forecast-issued").textContent = sourceTime + calendar.format(new Date(issued)) + " at " + time(issued) + " IST";
  id("forecast-issued").hidden = false;
  if (cycle) {
    id("model-cycle").textContent = "Model initialized " + calendar.format(new Date(cycle)) + " at " + time(cycle) + " IST";
    id("model-cycle").hidden = false;
  }
  const forecastEnd = Date.parse(data.frames[lastFrame].time);
  const forecastStart = Date.parse(data.start);
  function updateForecastLabel() {
    const now = Date.now();
    if (now >= forecastEnd) {
      id("run-type").textContent = "Archived forecast scenario";
      id("route-notice").textContent = "These routes show the selected archived forecast time. Follow local directions and avoid floodwater.";
      return;
    }
    const upcoming = now < forecastStart;
    id("run-type").textContent = upcoming ? "Upcoming forecast scenario" : "Forecast window in progress";
    const transition = upcoming ? forecastStart : forecastEnd;
    window.setTimeout(updateForecastLabel, Math.min(transition - now, 2147483647));
  }
  updateForecastLabel();
  id("timeline-title").textContent = "Forecast time";
  id("rain-label").textContent = "Forecast rainfall";
  id("satellite-source").hidden = true;
  if (!data.comparison && !data.inlets.length) {
    id("scenario-note").textContent = "The model applies forecast rain to the terrain grid.";
  }
}
if (data.roads) {
  id("road-control").hidden = false;
  id("road-attribution").hidden = false;
  id("road-threshold").textContent = "Flagged at " + data.roads.flag_threshold_cm + " cm+";
  id("road-snapshot").textContent = data.roads.snapshot
    ? "Map snapshot: " + data.roads.snapshot.slice(0, 10) + "."
    : "Road geometry reflects the map at download time.";
}
if (data.routes || picker) {
  id("route-panel").hidden = false;
}
if (picker) {
  id("route-title").textContent = "Safe travel & nearby shelters";
  id("route-shortcut").hidden = false;
  id("route-picker").hidden = false;
  id("refuge-panel").hidden = false;
  map.setAttribute("aria-label", "Depth map. Use arrow keys to inspect a spot and Enter to pick a road point.");
}

if (data.status_url) {
  const statusPanel = id("forecast-status");
  const statusMessage = id("forecast-status-message");
  const pilotList = id("pilot-status-list");
  const refreshStatus = id("refresh-forecast-status");
  const labels = {archived: "Window ended", upcoming: "Window ahead", in_window: "Window in progress"};
  const localDateTime = timestamp => calendar.format(new Date(timestamp)) + " at " + time(timestamp) + " IST";
  async function loadStatus() {
    if (refreshStatus.disabled) return;
    refreshStatus.disabled = true;
    statusMessage.textContent = "Checking loaded forecasts…";
    pilotList.replaceChildren();
    try {
      const response = await fetch(data.status_url);
      if (!response.ok) throw new Error("Forecast status unavailable");
      const report = await response.json();
      statusMessage.textContent = "Checked " + localDateTime(report.checked_at_utc);
      for (const [area, pilot] of Object.entries(report.pilots)) {
        const item = document.createElement("li");
        const link = document.createElement("a");
        link.href = "/pilots/" + encodeURIComponent(area) + "/";
        link.textContent = pilot.study_area;
        const state = document.createElement("strong");
        state.textContent = labels[pilot.state] || "Historical replay";
        const window = document.createElement("p");
        window.textContent = localDateTime(pilot.start_utc) + " to " + localDateTime(pilot.end_utc);
        const source = document.createElement("p");
        source.textContent = (pilot.rainfall_source || "Rainfall source pending").split(". ", 1)[0];
        const coverage = document.createElement("p");
        coverage.textContent = pilot.coverage_side_m + " × " + pilot.coverage_side_m
          + " m pilot area. Street-depth validation " + pilot.street_depth_validation + ".";
        const issued = document.createElement("p");
        if (pilot.forecast_issued_at_utc) {
          issued.textContent = "Rainfall available " + localDateTime(pilot.forecast_issued_at_utc);
        }
        item.append(link, state, window, source);
        if (issued.textContent) item.append(issued);
        item.append(coverage);
        pilotList.append(item);
      }
    } catch {
      statusMessage.textContent = "Forecast data status is unavailable. Try refreshing status.";
    } finally {
      refreshStatus.disabled = false;
    }
  }
  statusPanel.hidden = false;
  statusPanel.addEventListener("toggle", () => {
    if (statusPanel.open) loadStatus();
  });
  refreshStatus.addEventListener("click", loadStatus);
}

let flaggedRoads, markedDepths, markedThreshold, flaggedMetres = 0;
function updateRoads(depths) {
  const threshold = data.travel_thresholds?.[travelMode.value] ?? data.roads.flag_threshold_cm;
  if (markedDepths !== depths || markedThreshold !== threshold) {
    markedDepths = depths;
    markedThreshold = threshold;
    flaggedRoads = new Path2D();
    flaggedMetres = 0;
    for (const piece of data.roads.pieces) {
      if (piece.unassessed || !(depths[piece.cell] >= threshold)) continue;
      appendRoad(flaggedRoads, piece);
      flaggedMetres += piece.length_m;
    }
    id("road-threshold").textContent = "Flagged at " + threshold + " cm+";
    if (!municipal) id("flagged-roads").textContent = litres.format(flaggedMetres) + " m";
  }
  const names = [...(roadCells.get(selected) || [])];
  id("cell-roads").textContent = names.length
    ? "Roads: " + names.slice(0, 3).join(", ") + (names.length > 3 ? " (and " + (names.length - 3) + " more)" : "")
    : "No mapped road crosses this cell.";
}

const roadStyles = [
  {colour:"#45555c", width:2.3, dash:[]},
  {colour:"#ae431f", width:5, dash:[]},
  {colour:"#665f77", width:3, dash:[8, 5]},
];
function renderRoads() {
  context.save();
  context.lineCap = "round";
  for (const [index,path] of [assessedRoads, flaggedRoads, separateRoads].entries()) {
    const style = roadStyles[index];
    context.setLineDash(style.dash);
    context.strokeStyle = "#fbfcf9";
    context.lineWidth = style.width + 2;
    context.stroke(path);
    context.strokeStyle = style.colour;
    context.lineWidth = style.width;
    context.stroke(path);
  }
  context.restore();
}

const routePaths = new WeakMap();
function cacheRoute(route) {
  const points = route?.points;
  if (!points?.length || routePaths.has(points)) return;
  const path = new Path2D();
  appendMapPath(path, points, width, height);
  routePaths.set(points, path);
}
function traceRoute(route, colour, dashed, thickness) {
  mapRoute(context, routePaths.get(route.points), colour, thickness * .54, dashed, mapView.cssScale());
}

function labelEndpoint(point, name, colour = "#193242") {
  const x = point[0] * width;
  const y = point[1] * height;
  context.beginPath();
  const size = 1 / mapView.cssScale();
  context.arc(x, y, 8 * size, 0, 2 * Math.PI);
  context.fillStyle = colour;
  context.fill();
  context.lineWidth = 1.5 * size;
  context.strokeStyle = "#fff";
  context.stroke();
  context.fillStyle = "#fff";
  context.font = "bold " + 11 * size + "px system-ui";
  context.textAlign = "center";
  context.textBaseline = "middle";
  context.fillText(name, x, y);
}

function updateRoutePair(shortest, route, shortestUnassessed) {
  const alternative = route.alternative;
  cacheRoute(shortest);
  cacheRoute(alternative);
  id("route-output").hidden = false;
  id("shortest-route").textContent = litres.format(shortest.metres) + " m";
  id("alternative-route").textContent = alternative ? litres.format(alternative.metres) + " m" : "Unavailable";
  drawRouteMetrics("shortest", shortest);
  drawRouteMetrics("alternative", alternative);
  const advisory = id("temporal-advisory");
  advisory.hidden = !route.temporal_advisory;
  advisory.textContent = route.temporal_advisory?.message ?? "";
  uiDepartures(id("route-departures"), route.temporal_advisory?.departure_window, data.frames[Number(slider.value)].time,
    stamp => {
      const index = data.frames.findIndex(frame => Date.parse(frame.time) === Date.parse(stamp));
      if (index >= 0) jump(index);
    }, Boolean(alternative));
  drawReportCautions("route-report-cautions", route.unverified_cautions);
  let status = "Both options follow the same path at this time.";
  if (!alternative) status = "No route meets the screening rules inside this study area.";
  else if (shortest.intersects_verified_closure) status = "A verified report blocks part of the shortest route.";
  else if (route.shortest_flagged) status = "The shortest route crosses flagged cells.";
  else if (shortestUnassessed) status = "The shortest route crosses a separate level with unknown depth.";
  else if (!route.same_path) status = "The paths differ under the screening rules at this time.";
  id("route-status").textContent = status;
  id("route-legend").hidden = !showRoutes.checked;
}

function renderRoutePair(shortest, route) {
  if (!showRoutes.checked) return;
  if (!route.same_path) traceRoute(shortest, "#425674", true, 7);
  if (route.alternative) traceRoute(route.alternative, "#2447dc", false, 6);
  labelEndpoint(shortest.points[0], "A");
  labelEndpoint(shortest.points.at(-1), "B");
}

function drawRouteMetrics(prefix, route) {
  const metrics = id(prefix + "-metrics");
  metrics.hidden = !route?.risk_level;
  if (metrics.hidden) return;
  id(prefix + "-stats").textContent = route.max_depth_cm.toFixed(2) + " cm peak · "
    + route.estimated_minutes.toFixed(1) + " min";
  const badge = id(prefix + "-risk");
  const risk = route.intersects_verified_closure ? "closure"
    : route.includes_unassessed_levels ? "unknown" : route.risk_level;
  badge.dataset.risk = risk;
  badge.textContent = {safe: "Below caution", caution: "Caution", unsafe: "At or above limit",
                       unknown: "Depth unknown", closure: "Verified closure"}[risk];
}

function drawReportCautions(element, cautions) {
  const count = cautions?.length || 0;
  id(element).hidden = count === 0;
  id(element).textContent = count ? count + (count === 1 ? " pending report" : " pending reports")
    + " along this route. Awaiting review." : "";
}

let facilityList;
const facilityCells = new Map();
function updateRefuges(state) {
  const showPins = showRefuges.checked;
  id("find-refuge").disabled = state.start === null;
  id("clear-refuge").hidden = !state.seekingRefuge;
  id("refuge-status").textContent = state.refugeStatus;
  id("refuge-pin-status").textContent = showPins ? state.facilitiesStatus : "";
  id("refuge-legend").hidden = !showPins || !state.facilities.length;
  if (facilityList !== state.facilities) {
    facilityList = state.facilities;
    facilityCells.clear();
    for (const site of facilityList) {
      const [x,y] = site.grid_point;
      const cell = Math.floor(y) * data.columns + Math.floor(x);
      if (!facilityCells.has(cell)) facilityCells.set(cell, site);
    }
  }
  const route = state.refuge;
  id("refuge-result").hidden = !route;
  if (!route) return;
  const place = route.destination;
  const labels = {medical: "Medical facility", shelter: "Shelter candidate", high_ground: "High-ground candidate"};
  id("refuge-name").textContent = place.name;
  id("refuge-details").textContent = labels[place.category] + " · " + litres.format(route.metres) + " m · "
    + route.estimated_minutes.toFixed(1) + " min · " + place.depth_cm.toFixed(2) + " cm at the destination"
    + (place.road_offset_m >= 1 ? " · " + litres.format(place.road_offset_m) + " m from the road endpoint" : "");
  id("refuge-advisory").textContent = route.temporal_advisory.message;
  drawReportCautions("refuge-report-cautions", route.unverified_cautions);
  cacheRoute(route);
}

function renderRefuges(state) {
  if (showRefuges.checked) {
    for (const site of state.facilities) {
      const [gridX, gridY] = site.grid_point;
      const x = gridX * width;
      const y = gridY * height;
      context.beginPath();
      const available = site.is_dry && site.accessible;
      if (available) {
        context.arc(x, y, 7, 0, Math.PI * 2);
      } else {
        context.moveTo(x, y - 8);
        context.lineTo(x + 8, y);
        context.lineTo(x, y + 8);
        context.lineTo(x - 8, y);
        context.closePath();
      }
      context.fillStyle = available ? "#22704f" : "#9b4b22";
      context.fill();
      context.strokeStyle = "#fff";
      context.lineWidth = 2;
      context.stroke();
    }
  }
  const route = state.refuge;
  if (!route) return;
  traceRoute(route, "#00805b", false, 7);
  labelEndpoint(route.points[0], "A");
  labelEndpoint(route.destination.grid_point, "R", "#176847");
}

let reportList;
const activeReports = new Map();
function updateCitizenReports() {
  if (reportList !== reports.state.reports) {
    reportList = reports.state.reports;
    activeReports.clear();
    for (const report of reportList) {
      const key = report.row * data.columns + report.col;
      if (report.status === "verified" || (report.status === "pending" && !activeReports.has(key))) activeReports.set(key, report);
    }
  }
  id("citizen-report-legend").hidden = !showReports.checked || activeReports.size === 0;
}
function renderCitizenReports() {
  for (const report of activeReports.values()) {
    const x = (report.col + 0.5) * width;
    const y = (report.row + 0.5) * height;
    if (report.status === "verified") {
      labelEndpoint([report.col + 0.5, report.row + 0.5], "!", "#b32751");
    } else {
      context.beginPath();
      context.moveTo(x, y - 11);
      context.lineTo(x + 10, y + 8);
      context.lineTo(x - 10, y + 8);
      context.closePath();
      context.fillStyle = "#e7a139";
      context.fill();
      context.strokeStyle = "#684111";
      context.lineWidth = 2;
      context.stroke();
    }
  }
}

let nodeList, endpointPaths;
function updateLiveRoutes(frame, scenario, simId) {
  const state = picker.state;
  searchFields.forEach(field => field.sync());
  picker.refresh(frame.time, scenario, travelMode.value, refugeCategory.value, showRefuges.checked, simId);
  for (const [endpoint, buttonId] of [["start", "pick-start"], ["end", "pick-end"]]) {
    id(buttonId).disabled = !state.ready;
    id(buttonId).setAttribute("aria-pressed", state.picking === endpoint);
  }
  id("clear-route").disabled = !state.ready || (state.start === null && state.end === null && !state.picking);
  const example = id("example-route");
  example.hidden = !data.route_example;
  example.disabled = !state.ready;
  id("picker-guidance").textContent = state.guidance;
  if (state.nodes !== nodeList) {
    nodeList = state.nodes;
    endpointPaths = {start:new Path2D(), end:new Path2D()};
    for (const node of nodeList.values()) {
      const [x, y] = node.grid_point;
      for (const endpoint of ["start", "end"]) {
        if (!node["can_" + endpoint]) continue;
        const path = endpointPaths[endpoint];
        path.moveTo(x * width + 4, y * height);
        path.arc(x * width, y * height, 4, 0, 2 * Math.PI);
      }
    }
  }
  if (state.result) {
    updateRoutePair(state.result.shortest, state.result, state.result.shortest_unassessed);
  } else {
    id("route-output").hidden = true;
    id("shortest-route").textContent = id("alternative-route").textContent = "—";
    id("route-status").textContent = state.status;
    id("route-legend").hidden = true;
  }
  updateRefuges(state);
}

function renderLiveRoutes() {
  const state = picker.state;
  if (state.picking) {
    context.fillStyle = "#193242";
    context.fill(endpointPaths[state.picking]);
  }
  if (state.result) renderRoutePair(state.result.shortest, state.result);
  else {
    for (const [node, label] of [[state.start, "A"], [state.end, "B"]]) {
      if (node !== null) labelEndpoint(state.nodes.get(node).grid_point, label);
    }
  }
  renderRefuges(state);
}

function draw() { mapView.invalidate(); }
function prepareMap() {
  const frameIndex = Number(slider.value);
  const comparing = scenarioName !== "baseline";
  const scenario = scenarios[scenarioName];
  const network = scenario.drainage_kind === "network";
  const validation = data.validation?.[scenarioName];
  if (validation) {
    const note = id("validation-note");
    const count = validation.observations_checked;
    const matched = validation.observations_matched;
    note.textContent = matched
      ? "Matched " + matched + " of " + count + " submitted street evidence records."
      : "No street observations matched this scenario (" + count + " evidence records checked).";
    note.hidden = false;
  }
  const simulation = municipal?.simulationFor(scenarioName);
  const frame = simulation?.frames[frameIndex] ?? scenario.frames[frameIndex];
  const gis = id("pilot-geojson");
  gis.hidden = !data.live_routes;
  if (data.live_routes) {
    const query = new URLSearchParams({time: frame.time, scenario: scenarioName});
    if (simulation) query.set("sim_id", simulation.sim_id);
    gis.href = data.route_api + "export.geojson?" + query;
  }
  id("map-title").textContent = simulation ? "What-if water depth" : "Modelled water depth";
  const intervalStart = frameIndex ? data.frames[frameIndex - 1].time : data.start;
  shell.activeSimulation(Boolean(simulation));
  activeDepths = frame.depth_cm;
  floods.update(activeDepths, shell.layerState.delta && simulation ? scenario.frames[frameIndex].depth_cm : null);
  id("road-legend").hidden = !data.roads || !showRoads.checked;
  id("flagged-roads-row").hidden = !data.roads;
  id("cell-roads").hidden = !data.roads;
  if (data.roads) updateRoads(activeDepths);

  if (picker) updateLiveRoutes(frame, scenarioName, simulation?.sim_id);
  else if (data.routes) {
    const route = data.routes.scenarios[Object.keys(scenarios).indexOf(scenarioName)][frameIndex];
    updateRoutePair(data.routes.shortest, route, data.routes.shortest_unassessed);
  }
  if (reports) {
    reports.refresh(frame.time, scenarioName);
    reports.setWorkspace(mode === "citizen", Math.floor(selected / data.columns), selected % data.columns);
    updateCitizenReports();
  }
  municipal?.refresh(frame.time, scenarioName, Math.floor(selected / data.columns), selected % data.columns);

  const pick = picker?.state.picking;
  const banner = id("pick-banner");
  banner.textContent = municipal?.state.picking ? "Place " + id("pump-capacity").value + " L/s pump"
    : reports?.state.picking ? "Choose the report location"
    : pick === "start" ? "Choose point A · Origin" : pick === "end" ? "Choose point B · Destination" : "";
  shell.updatePick(banner.textContent ? banner.textContent + " on the map · Esc to cancel" : "", () => {
    municipal?.stopPicking();
    reports?.stopPicking();
    picker?.stopPicking();
    draw();
  });
  banner.hidden = !banner.textContent;
  map.classList.toggle("is-picking", !banner.hidden);
  markPressed(id("scenario-pills"), "scenario", scenarioName);
  markPressed(id("travel-buttons"), "vehicle", travelMode.value);
  const rainfallFrames = simulation?.frames ?? scenario.frames;
  const scaleRain = Math.max(...rainfallFrames.map(item => item.rain_mm));
  for (const [index, button] of [...id("timeline-ticks").children].entries()) {
    uiRainBar(button,rainfallFrames[index].rain_mm,scaleRain,time(rainfallFrames[index].time) + " IST");
    button.setAttribute("aria-pressed", String(index === frameIndex));
  }
  id("active-sim-badge").hidden = !simulation;
  chart.update({frames: simulation?.frames ?? scenario.frames, index:frameIndex, cell:selected,
    scenario:scenarioName, simId:simulation?.sim_id});
  refreshAdvisory(frame, frameIndex, scenarioName, simulation);
  id("current-time").textContent = time(frame.time) + " IST";
  id("interval").textContent = time(intervalStart) + "–" + time(frame.time) + " · Interval " + (frameIndex + 1) + " of " + data.frames.length;
  slider.setAttribute("aria-valuetext", calendar.format(new Date(frame.time)) + " " + time(frame.time) + " IST");
  id("rain").textContent = frame.rain_mm.toFixed(2) + " mm";
  if (data.upstream_inflow_source) id("upstream").textContent = litres.format(frame.upstream_l) + " L";
  if (data.downstream_outlet_source) id("downstream").textContent = litres.format(frame.downstream_l) + " L";
  if (!municipal) id("peak").textContent = Math.max(...frame.depth_cm).toFixed(2) + " cm";
  id("drained-row").hidden = !scenario.inlets.length;
  id("drained-label").textContent = network ? "Discharged at outfall" : "Water removed by inlets";
  id("drained").textContent = litres.format(frame.drained_l) + " L";
  id("network-storage-row").hidden = !network;
  id("overflow-row").hidden = !network;
  id("network-storage").textContent = litres.format(frame.network_stored_l) + " L";
  id("overflow").textContent = litres.format(frame.overflow_l) + " L";
  const inspection = advisory?.selected_cell;
  const actualDepth = inspection?.depth_cm ?? frame.depth_cm[selected];
  id("street-name").textContent = mainRoad[selected] || "Selected map cell";
  id("cell-depth").textContent = actualDepth.toFixed(2) + " cm";
  const risk = inspection?.road_blocked || actualDepth >= 35 ? "severe" : actualDepth >= 10 ? "unsafe" : actualDepth >= 5 ? "caution" : "safe";
  id("street-risk").dataset.risk = risk;
  id("street-risk").textContent = {safe:"Safe by model", caution:"Caution", unsafe:"Avoid", severe:"Severe"}[risk];
  const balance = simulation?.water_balance.frames[frameIndex];
  const error = balance?.balance_error_litres ?? frame.balance_error_l;
  const stored = balance?.surface_storage_litres ?? frame.stored_l;
  const infiltrated = balance?.infiltrated_litres ?? frame.infiltrated_litres;
  id("balance-reading").textContent = error == null ? "Water balance details were unavailable for this frame."
    : "Surface storage " + litres.format(stored) + " L · Infiltrated " + litres.format(infiltrated)
      + " L · Mass-balance residual " + (error === 0 ? "0" : error.toExponential(2)) + " L.";
  id("change-row").hidden = !comparing;
  if (comparing) {
    const change = frame.depth_cm[selected] - data.frames[frameIndex].depth_cm[selected];
    id("cell-change").textContent = (change > 0 ? "+" : "") + change.toFixed(2) + " cm";
  }
  id("cell-elevation").textContent = data.elevation_m[selected].toFixed(1) + " m";
  const [lat, lon] = data.coordinates[selected];
  id("cell-location").textContent = lat.toFixed(5) + "° N · " + lon.toFixed(5) + "° E";
  activeDrainage = simulation?.custom_network_overlay ?? scenario;
  if (data.live_routes) nativeFeatures = buildNativeFeatures(activeDrainage);
  const multiplier = simulation?.parameters?.rainfall_multiplier;
  id("native-scenario").textContent = simulation ? (multiplier == null ? "What-if" : multiplier + "× rain") :
    {baseline:"Baseline",network:"Open drains",blocked:"Blocked outfall"}[scenarioName];
}

let nativeRoadKey, nativeRoads = [];
let nativeNodesKey, nativeNodes = [];
function buildNativeFeatures(scenario) {
  const items = [];
  const pixel = ([x,y]) => [x*width,y*height];
  function line(points, kind, color) { if (points?.length > 1) items.push({points:points.map(pixel),kind,color}); }
  function marker(position, kind, color, tag = "", name = "") {
    if (position) items.push({position:pixel(position),kind,color,tag,name});
  }
  if (data.roads && showRoads.checked) {
    if (nativeRoadKey !== flaggedRoads) {
      nativeRoadKey = flaggedRoads;
      nativeRoads = data.roads.pieces.map(piece => {
        const kind = piece.unassessed ? "separate" : activeDepths[piece.cell] >= markedThreshold ? "flagged" : "road";
        return {points:[pixel(piece.from),pixel(piece.to)],kind,color:{road:"#52646b",flagged:"#ab461e",separate:"#71657f"}[kind]};
      });
    }
    items.push(...nativeRoads);
  }
  if (showDrains.checked) {
    for (const pipe of scenario.pipes || []) {
      const from = scenario.inlets[pipe.source];
      const to = pipe.target === null ? {row: from.row, column: from.column + .4} : scenario.inlets[pipe.target];
      line([[from.column+.5,from.row+.5],[to.column+.5,to.row+.5]],"pipe","#172a33");
    }
    for (const inlet of scenario.inlets) marker([inlet.column+.5,inlet.row+.5],"pin","#de8c18","",inlet.label || inlet.name);
  }
  if (showLabels.checked) {
    for (const label of data.map_labels || []) marker(label.point,"pin","#48665e","",label.name);
  }
  const state = picker.state;
  if (state.nodes !== nativeNodesKey) {
    nativeNodesKey = state.nodes;
    nativeNodes = [...state.nodes.values()];
  }
  if (state.picking) {
    for (const node of nativeNodes) if (node["can_"+state.picking]) marker(node.grid_point,"junction","#193242");
  }
  if (showRoutes.checked && state.result) {
    const {shortest,alternative,same_path} = state.result;
    if (!same_path) line(shortest.points,"shortest","#526584");
    line(alternative?.points,"detour","#2447dc");
    marker(shortest.points[0],"endpoint","#294778","A");
    marker(shortest.points.at(-1),"endpoint","#294778","B");
  } else if (!state.result) {
    marker(state.nodes.get(state.start)?.grid_point,"endpoint","#294778","A");
    marker(state.nodes.get(state.end)?.grid_point,"endpoint","#294778","B");
  }
  if (showRefuges.checked) {
    for (const site of state.facilities) marker(site.grid_point,"refuge",site.is_dry && site.accessible ? "#22704f" : "#9b4b22","+");
  }
  if (state.refuge) {
    line(state.refuge.points,"evac","#00805b");
    marker(state.refuge.points[0],"endpoint","#176847","A");
    marker(state.refuge.destination.grid_point,"refuge","#176847","+");
  }
  if (showReports.checked) {
    for (const report of activeReports.values()) marker([report.col+.5,report.row+.5],"report",
      report.status === "verified" ? "#b32751" : "#9a600e","!");
  }
  for (const pump of municipal?.state.pumps || []) marker([pump.col+.5,pump.row+.5],"pump",pump.optimized ? "#007c91" : "#006050","P");
  marker([selected%data.columns+.5,Math.floor(selected/data.columns)+.5],"selected","#18342c");
  return items;
}

function renderMap() {
  mapView.start(context);
  context.imageSmoothingEnabled = !shell.layerState.grid;
  context.drawImage(terrain(), 0, 0, mapWidth, mapHeight);
  context.imageSmoothingEnabled = true;
  if (id("show-depth").checked) floods.draw(context, mapWidth, mapHeight, shell.layerState.grid, shell.layerState.opacity);
  if (data.roads && showRoads.checked) renderRoads();

  if (showDrains.checked) {
    const {pipes,inlets} = drainagePaths(activeDrainage);
    context.strokeStyle = "#172a33";
    context.lineWidth = 2.5;
    context.setLineDash([8, 5]);
    context.stroke(pipes);
    context.setLineDash([]);
    context.fillStyle = "#ffc357";
    context.fill(inlets);
    context.lineWidth = 2;
    context.stroke(inlets);
  }
  const x = selected % data.columns * width;
  const y = Math.floor(selected / data.columns) * height;
  context.strokeStyle = "#122939";
  context.lineWidth = 5;
  context.strokeRect(x + 3, y + 3, width - 6, height - 6);
  context.strokeStyle = "#fff";
  context.lineWidth = 2;
  context.strokeRect(x + 3, y + 3, width - 6, height - 6);
  if (picker) renderLiveRoutes();
  else if (data.routes) {
    const route = data.routes.scenarios[Object.keys(scenarios).indexOf(scenarioName)][Number(slider.value)];
    renderRoutePair(data.routes.shortest, route);
  }
  if (reports && showReports.checked) renderCitizenReports();
  for (const pump of municipal?.state.pumps || []) labelEndpoint([pump.col + .5, pump.row + .5], "P", "#006c80");
  context.restore();
  if (showLabels.checked) mapView.labelScreen(context, data.map_labels || [], width, height);
}

function pause() {
  window.clearInterval(timer);
  timer = null;
  play.textContent = "Play";
  play.setAttribute("aria-pressed", "false");
}

play.addEventListener("click", () => {
  if (timer !== null) {
    pause();
    return;
  }
  if (Number(slider.value) === lastFrame) {
    slider.value = 0;
    draw();
  }
  play.textContent = "Pause";
  play.setAttribute("aria-pressed", "true");
  timer = window.setInterval(() => {
    slider.value = Number(slider.value) + 1;
    draw();
    if (Number(slider.value) === lastFrame) pause();
  }, 850);
});
slider.addEventListener("input", () => {
  pause();
  draw();
});
showRoads.addEventListener("change", draw);
showRoutes.addEventListener("change", draw);
for (const layer of [showDrains, showLabels, showReports, showRefuges]) layer.addEventListener("change", draw);
id("travel-buttons").addEventListener("click", event => {
  const button = event.target.closest("button[data-vehicle]");
  if (!button) return;
  travelMode.value = button.dataset.vehicle;
  draw();
});
id("report-here").addEventListener("click", () => reports?.select(Math.floor(selected / data.columns), selected % data.columns));
if (picker) {
  travelMode.addEventListener("change", draw);
  refugeCategory.addEventListener("change", draw);

  id("find-refuge").addEventListener("click", picker.findRefuge);
  id("clear-refuge").addEventListener("click", picker.clearRefuge);
  for (const [endpoint, buttonId] of [["start", "pick-start"], ["end", "pick-end"]]) {
    id(buttonId).addEventListener("click", () => {
      reports?.stopPicking();
      municipal?.stopPicking();
      searchFields.forEach(field => field.close());
      picker.begin(endpoint);
      if (picker.state.picking) map.focus();
    });
  }
  id("clear-route").addEventListener("click", () => {
    picker.clear();
    searchFields.forEach(field => field.reset());
  });
  id("example-route").addEventListener("click", () => {
    picker.useExample(data.route_example);
    draw();
  });
  id("search-start").addEventListener("focus", searchFields[1].close);
  id("search-end").addEventListener("focus", searchFields[0].close);
}
function hover(px, py) {
  const col = Math.floor(px / width);
  const row = Math.floor(py / height);
  if (col < 0 || row < 0 || col >= data.columns || row >= data.rows) return null;
  const index = row * data.columns + col;
  const hazard = showReports.checked ? activeReports.get(index) : null;
  const shelter = showRefuges.checked ? facilityCells.get(index) : null;
  const name = roadLabel[index] || "Selected map cell";
  return {name:hazard ? (hazard.status === "verified" ? "Verified report · " : "Pending report · ") + (hazard.street_name || name)
    : shelter?.name || name, depth:activeDepths?.[index], elevation:data.elevation_m[index],
    blocked:hazard?.status === "verified" && hazard.severity === "road_blocked"};
}

function pickMap(px, py) {
  if (px < 0 || py < 0 || px >= mapWidth || py >= mapHeight) return;
  const x = Math.max(0, Math.min(data.columns - 0.001, px / width));
  const y = Math.max(0, Math.min(data.rows - 0.001, py / height));
  const row = Math.floor(y);
  const col = Math.floor(x);
  if (municipal?.state.picking) {
    selectCell(row, col);
    municipal.placePump(row, col);
  } else if (reports?.state.picking) {
    selectCell(row, col);
    reports.select(row, col);
  } else if (picker?.state.picking) {
    picker.select(x, y);
  } else {
    selectCell(row, col);
    if (mode === "citizen") shell.showPanel("citizen",1);
    draw();
  }
}
map.addEventListener("keydown", event => {
  if (municipal?.state.picking && event.key === "Enter") {
    event.preventDefault();
    municipal.placePump(Math.floor(selected / data.columns), selected % data.columns);
    return;
  }
  if (reports?.state.picking && event.key === "Enter") {
    event.preventDefault();
    reports.select(Math.floor(selected / data.columns), selected % data.columns);
    return;
  }
  if (picker?.state.picking && event.key === "Enter") {
    event.preventDefault();
    picker.select(selected % data.columns + 0.5, Math.floor(selected / data.columns) + 0.5);
    return;
  }
  const offsets = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] };
  const offset = offsets[event.key];
  if (!offset) return;
  event.preventDefault();
  const row = Math.max(0, Math.min(data.rows - 1, Math.floor(selected / data.columns) + offset[0]));
  const column = Math.max(0, Math.min(data.columns - 1, selected % data.columns + offset[1]));
  selectCell(row, column);
  draw();
});
let initialMode = "citizen";
if (data.runs_url) {
  try {
    if (sessionStorage.getItem("flood-workspace-on-reload") === "municipal") initialMode = "municipal";
    sessionStorage.removeItem("flood-workspace-on-reload");
  } catch {}
}
setMode(initialMode);
if (picker) picker.load(data.auto_demo_route ? data.route_example : null);
const runControls = connectRunControls(data, () => {
  try { sessionStorage.setItem("flood-workspace-on-reload", mode); } catch {}
  window.location.reload();
});
if (data.runs_url) mountShowcaseTour(data, {
  async kurlaPumps() {
    if (!municipal || !scenarios.network) throw new Error("This run has no open-drains simulation for Kurla.");
    setMode("municipal");
    shell.showPanel("municipal", 1);
    scenarioName = "network";
    jump(data.frames.length - 1);
    const result = await municipal.showcasePumps("network");
    if (!result) throw new Error("The high-tide pump scenario could not be solved.");
    shell.activeSimulation(true);
    shell.showImpact();
    draw();
    return result.recommended_pumps.length + " pumps placed · solved in " + result.compute_ms.toFixed(1) + " ms.";
  },
  async engineering() {
    if (!await runControls.openAudit(1)) throw new Error("The engineering audit could not be opened.");
    return "The scorecard shows the actual run and tour timings.";
  },
});
})();

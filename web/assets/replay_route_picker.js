function createRoutePicker(redraw, apiBase) {
  const state = {
    nodes: new Map(),
    ready: false,
    hasNamedRoads: false,
    start: null,
    end: null,
    labels: {start: "", end: ""},
    picking: null,
    guidance: "Loading mapped roads…",
    status: "",
    result: null,
    seekingRefuge: false,
    refuge: null,
    refugeStatus: "",
    facilities: [],
    facilitiesStatus: "",
  };
  const requests = new Map();

  function guidanceFor(endpoint) {
    return "Select a road point on the map for the " + (endpoint === "start" ? "start." : "destination.");
  }

  async function load(example) {
    try {
      const response = await fetch(apiBase + "nodes");
      if (!response.ok) throw new Error("Road nodes unavailable.");
      const body = await response.json();
      state.nodes = new Map(body.nodes.map(node => [node.id, node]));
      state.ready = state.nodes.size > 0;
      state.hasNamedRoads = body.nodes.some(node => node.street_names?.length);
      state.guidance = state.ready ? "Search a street or pick a point on the map." : "No eligible roads are available here.";
    } catch {
      state.guidance = "Road nodes could not be loaded. Reload to try again.";
    }
    useExample(example);
    redraw();
  }

  function useExample(example) {
    if (!example?.every(node => state.nodes.has(node))) return;
    [state.start, state.end] = example;
    for (const endpoint of ["start", "end"]) state.labels[endpoint] = pointLabel(state[endpoint]);
    state.picking = null;
    state.guidance = "Pick a different start or end to change the trip.";
  }

  function begin(endpoint) {
    if (!state.ready) return;
    state.picking = state.picking === endpoint ? null : endpoint;
    state.guidance = state.picking ? guidanceFor(state.picking) : "Pick a start or end to select it on the map.";
    redraw();
  }

  function clear() {
    state.start = state.end = state.picking = null;
    state.labels.start = state.labels.end = "";
    state.seekingRefuge = false;
    state.guidance = "Search a street or pick a point on the map.";
    redraw();
  }

  function forget(endpoint) {
    if (state[endpoint] === null) return;
    state[endpoint] = null;
    state.labels[endpoint] = "";
    state.picking = null;
    state.guidance = "Choose a new " + (endpoint === "start" ? "start." : "destination.");
    redraw();
  }

  function pointLabel(id) {
    return state.nodes.get(id).street_names?.[0] || "Map point";
  }

  function choose(endpoint, id, label = pointLabel(id), keepPicking = false) {
    const other = endpoint === "start" ? "end" : "start";
    if (id === state[other]) {
      state.guidance = "Choose a different point for the " + (endpoint === "start" ? "start." : "destination.");
    } else {
      state[endpoint] = id;
      state.labels[endpoint] = label;
      state.picking = keepPicking && state[other] === null ? other : null;
      state.guidance = state.picking ? guidanceFor(state.picking) : (
        state[other] === null ? "Choose the other point to compare routes." : "Both points selected."
      );
    }
    redraw();
  }

  function findStreets(query, endpoint, centre) {
    const key = textKey(query);
    if (!key) return [];
    const matches = new Map();
    const other = endpoint === "start" ? state.end : state.start;
    for (const node of state.nodes.values()) {
      if (node.id === other || !node["can_" + endpoint]) continue;
      const labels = node.street_names || [];
      const distance = Math.hypot(node.grid_point[0] - centre[0], node.grid_point[1] - centre[1]);
      for (const name of labels) {
        const normalizedName = textKey(name);
        if (!normalizedName.includes(key)) continue;
        const rank = normalizedName === key ? 0 : Number(!normalizedName.startsWith(key)) + 1;
        const near = labels.find(label => textKey(label) !== normalizedName);
        const existing = matches.get(normalizedName);
        if (!existing || distance < existing.distance) {
          matches.set(normalizedName, {id: node.id, name, near, rank, distance});
        }
      }
    }
    return [...matches.values()].sort((a, b) => a.rank - b.rank || a.name.localeCompare(b.name)).slice(0, 6);
  }

  function textKey(value) {
    return value.normalize("NFKC").toLocaleLowerCase().replace(/[\p{P}\s]+/gu, "");
  }

  function select(x, y) {
    if (!state.picking) return;
    let nearest = null;
    let distance = 1.5;  // Grid cells, about 45 m in this study area.
    for (const node of state.nodes.values()) {
      if (node["can_" + state.picking] !== true) continue;
      const gap = Math.hypot(node.grid_point[0] - x, node.grid_point[1] - y);
      if (gap < distance) {
        nearest = node.id;
        distance = gap;
      }
    }
    if (nearest === null) {
      state.guidance = "Try a point closer to a road.";
      redraw();
      return;
    }
    choose(state.picking, nearest, undefined, true);
  }

  function path(raw) {
    return raw && {
      ...raw,
      metres: raw.distance_m,
      points: raw.node_ids.map(node => state.nodes.get(node).grid_point),
    };
  }

  function cancel(endpoint) {
    requests.get(endpoint)?.controller.abort();
    requests.delete(endpoint);
  }

  function query(endpoint, params, pending, success, failure) {
    const key = params ? new URLSearchParams(params).toString() : null;
    if (key === (requests.get(endpoint)?.key ?? null)) return;
    cancel(endpoint);
    pending(Boolean(key));
    if (!key) return;
    const active = { key, controller: new AbortController() };
    requests.set(endpoint, active);
    async function loadResult() {
      try {
        const response = await fetch(apiBase + endpoint + "?" + key, { signal: active.controller.signal });
        const body = await response.json();
        if (requests.get(endpoint) !== active) return;
        if (response.ok) success(body);
        else failure(body.message);
      } catch {
        if (requests.get(endpoint) !== active) return;
        failure();
      }
      redraw();
    }
    loadResult();
  }

  function refresh(time, scenario, vehicle, category, showFacilities, simId) {
    const frame = {time, scenario, vehicle, ...(simId ? {sim_id: simId} : {})};
    const start = state.start;
    const end = state.end;
    query("routes", start !== null && end !== null ? {...frame, start, end} : null,
      active => {
        state.result = null;
        state.status = active ? "Calculating routes…" : "";
      }, body => {
        state.result = {
          shortest: path(body.shortest),
          alternative: path(body.alternative),
          shortest_flagged: body.shortest.intersects_flagged_cells,
          shortest_unassessed: body.shortest.includes_unassessed_levels,
          same_path: body.same_path,
          temporal_advisory: body.temporal_advisory,
          unverified_cautions: body.unverified_cautions,
        };
      }, message => { state.status = message || "The route request failed. Change the time or trip to try again."; });
    query("evacuate", state.seekingRefuge && start !== null ? {...frame, start, category} : null,
      active => {
        state.refuge = null;
        state.refugeStatus = active ? "Looking for a reachable refuge…" : "";
      }, body => {
        state.refuge = path(body.best);
        if (state.refuge) state.refuge.unverified_cautions = body.unverified_cautions;
        state.refugeStatus = state.refuge ? "" : body.message;
      }, message => { state.refugeStatus = message || "The refuge search failed. Try searching again."; });
    query("shelters", showFacilities || state.seekingRefuge ? frame : null, active => {
      state.facilities = [];
      state.facilitiesStatus = active ? "Loading refuge pins…" : "";
    }, body => {
      state.facilities = body.facilities.filter(site => site.category !== "transit");
      state.facilitiesStatus = state.facilities.length ? "" : "No refuge pins in this pilot.";
    }, message => { state.facilitiesStatus = message || "Refuge pins are unavailable at this time."; });
  }

  function findRefuge() {
    if (state.start === null) return;
    state.picking = null;
    state.seekingRefuge = true;
    state.guidance = "Change the start or choose a destination to compare a trip.";
    cancel("evacuate");
    redraw();
  }

  function clearRefuge() {
    state.seekingRefuge = false;
    redraw();
  }

  function refreshReportInfluence() {
    ["routes", "evacuate", "shelters"].forEach(cancel);
    redraw();
  }

  function stopPicking() {
    if (!state.picking) return;
    state.picking = null;
    state.guidance = "Search a street or pick a point on the map.";
  }

  return {
    state, load, useExample, begin, clear, forget, choose, findStreets, select, refresh, findRefuge, clearRefuge,
    refreshReportInfluence, stopPicking,
  };
}

function connectStreetSearch(picker, endpoint, centre) {
  const field = document.getElementById("search-" + endpoint);
  const wrapper = field.closest(".route-point");
  const results = document.getElementById("street-results-" + endpoint);
  const message = document.getElementById("street-message-" + endpoint);
  let lastNode = null;
  let lastLabel = "";

  function hide() {
    results.replaceChildren();
    results.hidden = true;
    message.textContent = "";
  }

  function show() {
    const matches = picker.findStreets(field.value, endpoint, centre);
    hide();
    if (!field.value.trim()) return;
    if (!matches.length) {
      message.textContent = "No matching street in this pilot. Try a shorter name or use the map.";
      return;
    }
    for (const match of matches) {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = match.name;
      if (match.near) {
        const near = document.createElement("span");
        near.textContent = "Near " + match.near;
        button.append(near);
      }
      button.addEventListener("click", () => {
        picker.choose(endpoint, match.id, match.name);
        field.focus({preventScroll: true});
        hide();
      });
      item.append(button);
      results.append(item);
    }
    results.hidden = false;
    message.textContent = matches.length === 1 ? "1 matching street." : matches.length + " matching streets shown.";
  }

  field.addEventListener("input", () => {
    if (picker.state[endpoint] !== null) {
      const {value, selectionStart, selectionEnd} = field;
      picker.forget(endpoint);
      field.value = value;
      field.setSelectionRange(selectionStart, selectionEnd);
    }
    show();
  });
  field.addEventListener("focus", () => {
    if (picker.state[endpoint] === null) show();
  });
  field.addEventListener("keydown", event => {
    if (event.key !== "ArrowDown" && event.key !== "Enter") return;
    const first = results.querySelector("button");
    if (first) {
      event.preventDefault();
      first.focus();
    }
  });
  wrapper.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    field.focus({preventScroll: true});
    hide();
  });
  function sync() {
    const node = picker.state[endpoint];
    const label = picker.state.labels[endpoint];
    if (node !== lastNode || label !== lastLabel) {
      field.value = label;
      lastNode = node;
      lastLabel = label;
      hide();
    }
    const hasNames = picker.state.hasNamedRoads;
    field.disabled = !hasNames;
    field.placeholder = picker.state.ready && !hasNames ? "Use the map to pick a point" : "Search a street";
  }

  function reset() {
    field.value = "";
    hide();
  }

  return {sync, reset, close: hide};
}

function connectCitizenReports({ apiBase, redraw, refreshRoutes, stopRoutePicking, map, severities, requiresToken }) {
  const id = name => document.getElementById(name);
  const panel = id("citizen-reports");
  const drop = id("drop-report");
  const form = id("report-form");
  const severity = id("report-severity");
  const note = id("report-note");
  const status = id("citizen-report-status");
  const token = id("report-admin-token");
  const summary = id("citizen-check");
  const list = id("citizen-report-list");
  const state = { picking: false, location: null, reports: [] };
  let frame = null;
  let controller = null;
  let saving = false;
  let pilotSignature = null;
  let displaySignature = null;
  let citizen = true;
  let selectedCell = null;
  let filter = "pending";
  let workspaceKey = null;
  const quick = document.createElement("div");
  quick.className = "ui-presets";
  quick.setAttribute("role", "group");
  quick.setAttribute("aria-label", "Submit a report at this location");
  for (const [value, label] of Object.entries(severities)) {
    severity.add(new Option(label, value));
    const button = uiButton({ankle:"Ankle",knee:"Knee",waist:"Waist",road_blocked:"Blocked"}[value] || label);
    button.title = "Submit " + label.toLowerCase() + " report";
    button.addEventListener("click", () => {
      severity.value = value;
      form.requestSubmit();
    });
    quick.append(button);
  }
  severity.closest(".route-option").after(quick);
  panel.hidden = false;
  id("report-token-field").hidden = true;

  function setPicking(active) {
    state.picking = active;
    drop.setAttribute("aria-pressed", String(active));
    drop.textContent = active ? "Cancel map selection" : "Choose spot on map";
    if (active) {
      stopRoutePicking();
      status.textContent = "Choose a map cell. Keyboard users can move with the arrow keys and press Enter.";
      map.focus();
    } else if (!state.location) {
      status.textContent = "";
    }
    redraw();
  }

  function select(row, col) {
    state.location = {row, col};
    setPicking(false);
    form.hidden = false;
    id("report-location").textContent = "Selected map cell " + (row + 1) + ", " + (col + 1);
    status.textContent = "";
    severity.focus();
  }

  function cancelPlacement() {
    state.location = null;
    form.hidden = true;
    setPicking(false);
  }

  function action(label, path, body, moderate = false) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.addEventListener("click", () => write(path, body, moderate));
    return button;
  }

  function renderList() {
    const displayed = citizen ? state.reports.filter(report => selectedCell
      && Math.hypot(report.row - selectedCell.row, report.col - selectedCell.col) <= 5
      && (report.status === "pending" || report.status === "verified")).slice(0, 5)
      : state.reports.filter(report => report.status === filter || (filter === "resolved" && report.status === "dismissed"));
    const entries = displayed.map(report => {
      const item = document.createElement("li");
      const heading = document.createElement("div");
      heading.className = "report-heading";
      const street = document.createElement("strong");
      street.textContent = report.street_name || "Map cell " + (report.row + 1) + ", " + (report.col + 1);
      const pill = document.createElement("span");
      pill.className = "report-pill";
      pill.dataset.status = report.status;
      pill.textContent = report.status[0].toUpperCase() + report.status.slice(1);
      heading.append(street, pill);
      const meta = document.createElement("p");
      meta.className = "note report-meta";
      const badge = document.createElement("span");
      badge.className = "report-severity";
      badge.dataset.severity = report.severity;
      badge.textContent = severities[report.severity];
      meta.append(badge, " · " + report.confirmations + (report.confirmations === 1 ? " confirmation" : " confirmations"));
      item.append(heading, meta);
      if (report.note) {
        const description = document.createElement("p");
        description.className = "note report-meta";
        description.textContent = report.note;
        item.append(description);
      }
      if (report.status === "pending" || report.status === "verified") {
        const buttons = document.createElement("div");
        buttons.className = "report-actions";
        const path = "reports/" + report.id + "/";
        if (citizen) buttons.append(action("+1 Confirm", path + "confirm", {}));
        else {
          if (report.status === "pending") buttons.append(action("Verify", path + "moderate", {status:"verified"}, true));
          buttons.append(action("Resolve", path + "moderate", {status:"resolved"}, true));
          buttons.append(action("Dismiss", path + "moderate", {status:"dismissed"}, true));
        }
        item.append(buttons);
      }
      return item;
    });
    list.replaceChildren(...entries);
    id("citizen-report-empty").hidden = entries.length > 0;
    id("citizen-report-empty").textContent = citizen ? "No active reports near this spot." : "No " + filter + " reports for this frame.";
  }

  function renderSummary(data) {
    const metrics = data.model_validation;
    const rate = metrics.hit_rate == null ? "—" : new Intl.NumberFormat("en-IN", {
      style:"percent", maximumFractionDigits:1,
    }).format(metrics.hit_rate);
    const error = metrics.mean_abs_error_cm == null ? "—" : metrics.mean_abs_error_cm.toFixed(1) + " cm";
    summary.textContent = "Hit rate " + rate + " · Mean absolute error " + error;
    id("verified-count").textContent = metrics.verified_total;
  }

  async function load(invalidate = false) {
    if (!frame) return;
    if (controller) controller.abort();
    const request = new AbortController();
    controller = request;
    const selectedFrame = frame;
    const timeAndScenario = new URLSearchParams(selectedFrame);
    try {
      const responses = await Promise.all(["reports", "reports/summary?" + timeAndScenario].map(
        endpoint => fetch(apiBase + endpoint, {signal: request.signal}),
      ));
      if (responses.some(response => !response.ok)) throw new Error("Could not refresh citizen reports.");
      const [observations, validation] = await Promise.all(responses.map(response => response.json()));
      if (request !== controller) return;
      const nextPilot = JSON.stringify(observations.reports);
      const changed = pilotSignature !== null && pilotSignature !== nextPilot;
      pilotSignature = nextPilot;
      const selectedTime = Date.parse(selectedFrame.time);
      const display = observations.reports.filter(report =>
        report.frame_time_utc === null || Date.parse(report.frame_time_utc) === selectedTime);
      const nextDisplay = JSON.stringify(display);
      if (displaySignature !== nextDisplay) {
        state.reports = display;
        displaySignature = nextDisplay;
        renderList();
      }
      renderSummary(validation);
      if (changed || invalidate) refreshRoutes();
      else redraw();
    } catch (error) {
      if (request !== controller || request.signal.aborted) return;
      summary.textContent = "Model check unavailable";
      if (invalidate) refreshRoutes();
      status.textContent = "Could not refresh citizen reports. Try again.";
    }
  }

  async function write(path, body, moderate) {
    if (saving) return;
    saving = true;
    id("submit-report").disabled = true;
    panel.setAttribute("aria-busy", "true");
    try {
      const headers = {"Content-Type":"application/json"};
      if (moderate && requiresToken) headers["X-Admin-Token"] = token.value;
      const response = await fetch(apiBase + path, {method:"POST", headers, body: JSON.stringify(body)});
      const report = await response.json();
      if (!response.ok) throw new Error(report.message);
      if (path === "reports") {
        cancelPlacement();
        form.reset();
      }
      status.textContent = path === "reports" ? "Report submitted for review."
        : (moderate ? "Report " + report.status + "." : "Confirmation added.");
      await load(true);
      uiToast(path === "reports" ? "Report submitted for review" : moderate && report.status === "verified"
        ? "Report verified — routes updated" : moderate ? "Report " + report.status : "Confirmation added");
    } catch (error) {
      status.textContent = error.message || "Could not save the report.";
    } finally {
      panel.removeAttribute("aria-busy");
      id("submit-report").disabled = false;
      saving = false;
    }
  }

  drop.addEventListener("click", () => setPicking(!state.picking));
  id("cancel-report").addEventListener("click", cancelPlacement);
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (state.location) write("reports", {...state.location, severity: severity.value, note: note.value});
  });
  window.setInterval(() => {
    if (!document.hidden && !saving) load();
  }, 8000);

  function refresh(time, scenario) {
    if (frame?.time === time && frame?.scenario === scenario) return;
    frame = {time, scenario};
    // Never draw a marker from a report exclusive to the previously selected frame.
    state.reports = [];
    displaySignature = null;
    list.replaceChildren();
    id("citizen-report-empty").hidden = true;
    summary.textContent = "Checking reports…";
    id("verified-count").textContent = "—";
    load();
  }

  function setWorkspace(citizenView, row, col) {
    const key = citizenView ? row + "/" + col : "municipal";
    if (workspaceKey === key) return;
    workspaceKey = key;
    const changedMode = citizen !== citizenView;
    citizen = citizenView;
    if (!citizen && changedMode) cancelPlacement();
    selectedCell = {row, col};
    id("report-token-field").hidden = citizen || !requiresToken;
    renderList();
  }
  id("report-filters").addEventListener("click", event => {
    const button = event.target.closest("button[data-status]");
    if (!button) return;
    filter = button.dataset.status;
    for (const item of id("report-filters").querySelectorAll("button")) {
      item.setAttribute("aria-pressed", String(item === button));
    }
    renderList();
  });
  return {state, refresh, select, setWorkspace, stopPicking: () => { if (state.picking) setPicking(false); }};
}

function connectMunicipalTools({apiBase, redraw, stopOtherPicking, focusCell, onTriage, showImportedDrains, map, dryForcing, pilot}) {
  const id = name => document.getElementById(name);
  const panel = id("municipal-tools");
  const rain = id("whatif-rain");
  const testRain = id("whatif-test-rain");
  const clog = id("whatif-clog");
  const capacity = id("pump-capacity");
  const place = id("place-pump");
  const run = id("run-whatif");
  const optimize = id("find-optimal-pumps");
  const drop = id("pipe-drop");
  const filePicker = id("pipe-file");
  const upload = id("pipe-pick");
  const pipeSummary = id("pipe-summary");
  const pipeError = id("pipe-error");
  let uploadRevision = 0;
  let customNetwork = null;
  let customJunctions = [];
  for (const format of ["json", "geojson"]) id("pipe-template-" + format).href = apiBase + "network-template?format=" + format;
  const boundary = uiBoundaryForcing(id("pilot-boundary-forcing"), pilot, inputsChanged);
  const status = id("whatif-status");
  const hotspots = id("triage-hotspots");
  const brief = id("dispatch-dialog");
  const text = id("dispatch-text");
  const state = {scenario: null, simulation: null, pumps: [], picking: false, junctionClogs: Object.create(null)};
  const lookups = new Map();
  let frame;
  let running = null;
  let briefRequest;
  let junctionKey = "";
  const litres = new Intl.NumberFormat("en-IN", {maximumFractionDigits: 0});
  panel.hidden = false;
  id("whatif-test-rain-row").hidden = !dryForcing;

  function cancel(endpoint) {
    lookups.get(endpoint)?.controller.abort();
    lookups.delete(endpoint);
  }

  function lookup(endpoint, params, pending, render, fail) {
    const key = params?.toString() ?? null;
    if (key === (lookups.get(endpoint)?.key ?? null)) return;
    cancel(endpoint);
    pending();
    if (key === null) return;
    const active = {key, controller: new AbortController()};
    lookups.set(endpoint, active);
    fetch(apiBase + endpoint + "?" + key, {signal: active.controller.signal}).then(async response => {
      const body = await response.json();
      if (lookups.get(endpoint) !== active) return;
      if (!response.ok) throw new Error(body.message);
      render(body);
    }).catch(error => {
      if (lookups.get(endpoint) === active) fail(error);
    });
  }

  function clearSimulation() {
    running?.abort();
    running = null;
    run.disabled = optimize.disabled = upload.disabled = false;
    id("whatif-recommendations").replaceChildren();
    state.simulation = null;
    if (customNetwork) {
      pipeSummary.textContent = "Custom pipe file selected. Run again to apply it.";
      pipeSummary.hidden = false;
    }
    id("whatif-impact").hidden = true;
  }

  function setPicking(active) {
    state.picking = active;
    place.setAttribute("aria-pressed", String(active));
    place.replaceChildren(uiIcon("pump"), active ? "Cancel pump placement" : "Place Virtual Pump on Map");
    if (active) {
      stopOtherPicking();
      status.textContent = "Choose a map cell, or use the arrow keys and press Enter.";
      map.focus();
    } else {
      status.textContent = "";
    }
  }

  function renderPumps() {
    const entries = state.pumps.map((pump, index) => {
      const item = document.createElement("li");
      const label = document.createElement("span");
      label.textContent = pump.capacity_l_per_s + " L/s · row " + pump.row + ", col " + pump.col;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "Remove";
      remove.setAttribute("aria-label", "Remove pump " + (index + 1));
      remove.addEventListener("click", () => {
        state.pumps.splice(index, 1);
        inputsChanged();
        place.focus();
      });
      item.append(label, remove);
      return item;
    });
    id("pump-list").replaceChildren(...entries);
    place.disabled = state.pumps.length >= 6;
  }

  function inputsChanged() {
    const wasRunning = state.simulation || running;
    clearSimulation();
    setPicking(false);
    if (wasRunning) status.textContent = "Inputs changed. Run again to apply them.";
    id("whatif-rain-value").textContent = Number(rain.value).toLocaleString("en-IN") + "×";
    rain.disabled = Number(testRain.value) > 0;
    id("whatif-clog-value").textContent = clog.value + "%";
    renderPumps();
    redraw();
  }

  function placePump(row, col) {
    if (state.pumps.length >= 6) return;
    state.pumps.push({row, col, capacity_l_per_s: Number(capacity.value)});
    inputsChanged();
    status.textContent = "Pump placed. Run What-If to see its effect.";
    place.focus();
  }

  async function runSimulation(automatic = false, imported = null) {
    const request = new AbortController();
    running?.abort();
    running = request;
    setPicking(false);
    run.disabled = optimize.disabled = upload.disabled = true;
    pipeError.hidden = true;
    const network = imported ?? customNetwork;
    status.textContent = automatic ? "Evaluating pump locations…" : "Running the six-frame intervention…";
    try {
      const forcing = Number(testRain.value) > 0
        ? {rainfall_mm: Array(6).fill(Number(testRain.value))}
        : {rainfall_multiplier: Number(rain.value)};
      const pumps = automatic ? {
        pump_count: Number(id("whatif-auto-count").value), capacity_l_per_s: 300,
        objective: id("whatif-auto-objective").value,
      } : {pumps: state.pumps.map(({row, col, capacity_l_per_s}) => ({row, col, capacity_l_per_s}))};
      const response = await fetch(apiBase + (automatic ? "optimize-pumps" : "simulate"), {
        method: "POST", headers: {"Content-Type": "application/json"}, signal: request.signal,
        body: JSON.stringify({base_scenario: state.scenario, ...forcing, ...boundary.read(), ...pumps,
                              global_clog_pct: clog.disabled ? 0 : Number(clog.value),
                              junction_clogs: imported ? {} : state.junctionClogs,
                              ...(network ? {custom_network: network} : {})}),
      });
      const result = await response.json();
      if (running !== request) return;
      if (!response.ok) throw new Error(result.message);
      state.simulation = result;
      if (result.custom_network_summary) {
        if (imported) state.junctionClogs = Object.create(null);
        customNetwork = network;
        customJunctions = result.custom_network_overlay.inlets.map(inlet => inlet.name);
        clog.disabled = false;
        const counts = result.custom_network_summary;
        pipeSummary.textContent = "Custom GIS network loaded: " + counts.junction_count + " junctions, " +
          counts.pipe_count + " pipes — solved in " + result.compute_ms.toFixed(1) + " ms";
        pipeSummary.hidden = false;
        showImportedDrains();
      }
      if (automatic) {
        uiEngineeringReading("pumps", {ms:result.compute_ms, evaluations:result.evaluations_run,
          count:result.recommended_pumps.length});
        state.pumps = result.parameters.pumps.map(pump => ({...pump, optimized: true}));
        renderPumps();
      }
      uiPumpResults(id("whatif-recommendations"), result.recommended_pumps || []);
      id("whatif-road-basis").textContent = automatic ?
        "Flagged roads, any frame at 15 cm+" : "Flagged roads, final frame at 10 cm+";
      const impact = result.impact;
      id("whatif-peak").textContent = impact.peak_depth_before_cm.toFixed(2) + " → " + impact.peak_depth_after_cm.toFixed(2) + " cm";
      id("whatif-road").textContent = litres.format(impact.flagged_road_metres_before) + " → "
        + litres.format(impact.flagged_road_metres_after) + " m";
      const signed = value => (value > 0 ? "+" : "") + value;
      id("whatif-hazards").textContent = signed(impact.cells_ge_15cm_after - impact.cells_ge_15cm_before)
        + " / " + signed(impact.cells_ge_25cm_after - impact.cells_ge_25cm_before);
      id("whatif-pumped").textContent = litres.format(impact.total_pumped_litres) + " L";
      id("whatif-runtime").textContent = result.compute_ms.toFixed(1) + " ms" +
        (automatic ? " · " + result.evaluations_run + " simulations" : "");
      uiToast(imported ? pipeSummary.textContent : "Live simulation solved in " + result.compute_ms.toFixed(1) + " ms");
      id("whatif-impact").hidden = false;
      const placed = automatic ? result.recommended_pumps.length + " of " + result.requested_pump_count +
        " pumps placed. " : "";
      const imposed = result.boundary_forcing ? result.boundary_forcing.label + ". " : "";
      status.textContent = placed + imposed + "What-if active for the map, routes and refuge search.";
      redraw();
      return result;
    } catch (error) {
      if (running === request) {
        status.textContent = error.message || "The what-if simulation failed.";
        if (imported) showPipeError(status.textContent);
      }
    } finally {
      if (running === request) {
        running = null;
        run.disabled = optimize.disabled = upload.disabled = false;
      }
    }
  }

  function refresh(time, scenario, row, col) {
    if (state.scenario !== scenario) {
      if (state.scenario !== null && (state.simulation || running)) {
        clearSimulation();
        status.textContent = "Loaded drainage scenario changed. Run again to test interventions.";
      }
      state.scenario = scenario;
      state.junctionClogs = Object.create(null);
      junctionKey = "";
      const label = {baseline: "No drains", network: "Open illustrative network", blocked: "Blocked outfalls"}[scenario];
      id("whatif-base").textContent = "Base scenario: " + label;
      clog.disabled = scenario === "baseline" && !customNetwork;
    }
    const simId = state.simulation?.sim_id;
    frame = new URLSearchParams({time, scenario, ...(simId ? {sim_id: simId} : {})});
    const visible = !panel.closest("[hidden]");
    lookup("triage", visible ? frame : null, () => {
      hotspots.replaceChildren();
      id("triage-status").textContent = visible ? "Checking hotspots…" : "";
    }, result => {
      id("triage-status").textContent = result.alert_level + " · " + result.alert_reason;
      hotspots.replaceChildren(...result.hotspots.slice(0, 5).map(hotspot => {
        const item = document.createElement("li");
        const button = document.createElement("button");
        button.type = "button";
        const heading = document.createElement("strong");
        heading.textContent = hotspot.street_name || "Map cell " + hotspot.row + ", " + hotspot.col;
        const details = document.createElement("span");
        details.textContent = hotspot.effective_depth_cm.toFixed(1) + " cm · Priority "
          + hotspot.priority_score.toFixed(0) + " · " + hotspot.dominant_driver;
        button.append(heading, details);
        button.addEventListener("click", () => focusCell(hotspot.row, hotspot.col));
        item.append(button);
        return item;
      }));
      if (!result.hotspots.length) id("triage-status").textContent += " No hotspots at this frame.";
      onTriage(result);
      renderJunctions(result.drainage_bottlenecks);
    }, error => { id("triage-status").textContent = error.message || "Could not load triage."; });
  }

  function renderJunctions(junctions) {
    const table = id("bottleneck-table");
    table.hidden = junctions.length === 0;
    id("bottleneck-empty").hidden = !table.hidden;
    id("bottleneck-rows").replaceChildren(...junctions.map(item => {
      const row = document.createElement("tr");
      const name = document.createElement("th");
      name.scope = "row";
      name.textContent = item.junction_id;
      const label = document.createElement("small");
      label.dataset.status = item.status;
      label.textContent = {normal:"Normal", near_capacity:"Near capacity", surcharging:"Surcharging"}[item.status];
      name.append(label);
      const fill = document.createElement("td");
      fill.textContent = item.peak_storage_pct.toFixed(0) + "%";
      const bar = document.createElement("span");
      bar.className = "junction-fill";
      bar.style.setProperty("--fill",Math.max(0,Math.min(100,item.peak_storage_pct)) + "%");
      fill.append(bar);
      const overflow = document.createElement("td");
      overflow.textContent = litres.format(item.total_overflow_litres) + " L";
      row.append(name,fill,overflow);
      return row;
    }));
    const names = (customNetwork ? [...customJunctions] : junctions.map(item => item.junction_id)).sort();
    id("junction-options").hidden = names.length === 0;
    const key = JSON.stringify(names);
    if (junctionKey === key) return;
    junctionKey = key;
    id("junction-controls").replaceChildren(...names.map(name => {
      const label = document.createElement("label");
      label.className = "route-option";
      const title = document.createElement("span");
      title.textContent = name;
      const select = document.createElement("select");
      for (const value of ["", 0, 25, 50, 75, 100]) select.add(new Option(value === "" ? "Global setting" : value + "%", value));
      select.value = state.junctionClogs[name] ?? "";
      select.addEventListener("change", () => {
        if (select.value === "") delete state.junctionClogs[name];
        else state.junctionClogs[name] = Number(select.value);
        inputsChanged();
      });
      label.append(title, select);
      return label;
    }));
  }

  function showPipeError(message) {
    pipeError.textContent = message;
    pipeError.hidden = false;
  }

  async function importPipeFile(file) {
    if (!file || running) return;
    const revision = ++uploadRevision;
    pipeError.hidden = true;
    if (file.size > 256 * 1024) {
      showPipeError("Choose a pipe network file no larger than 256 KiB.");
      return;
    }
    let document;
    try {
      document = JSON.parse(await file.text());
      if (!document || typeof document !== "object" || Array.isArray(document)) throw new Error();
    } catch {
      if (revision === uploadRevision) showPipeError("Choose a valid JSON or GeoJSON file containing an object.");
      return;
    }
    if (revision === uploadRevision && !running) await runSimulation(false, document);
  }

  upload.addEventListener("click", () => filePicker.click());
  filePicker.addEventListener("change", () => {
    importPipeFile(filePicker.files[0]);
    filePicker.value = "";
  });
  drop.addEventListener("dragover", event => {
    event.preventDefault();
    if (!running) drop.dataset.drag = "";
  });
  drop.addEventListener("dragleave", event => {
    if (!drop.contains(event.relatedTarget)) delete drop.dataset.drag;
  });
  drop.addEventListener("drop", event => {
    event.preventDefault();
    delete drop.dataset.drag;
    if (event.dataTransfer.files.length > 1) showPipeError("Upload one pipe network file at a time.");
    else importPipeFile(event.dataTransfer.files[0]);
  });

  place.addEventListener("click", () => { setPicking(!state.picking); redraw(); });
  rain.addEventListener("input", inputsChanged);
  testRain.addEventListener("change", inputsChanged);
  clog.addEventListener("input", inputsChanged);
  run.addEventListener("click", () => runSimulation());
  optimize.addEventListener("click", () => runSimulation(true));
  id("reset-whatif").addEventListener("click", () => {
    uploadRevision += 1;
    customNetwork = null;
    customJunctions = [];
    pipeSummary.hidden = pipeError.hidden = true;
    clog.disabled = state.scenario === "baseline";
    state.pumps = [];
    state.junctionClogs = Object.create(null);
    junctionKey = "";
    for (const select of id("junction-controls").querySelectorAll("select")) select.value = "";
    rain.value = 1;
    boundary.reset();
    testRain.value = 0;
    clog.value = 0;
    rain.dispatchEvent(new Event("input"));
    status.textContent = "Showing the loaded scenario.";
  });

  id("view-dispatch").addEventListener("click", async () => {
    if (!frame) return;
    briefRequest?.abort();
    const request = new AbortController();
    briefRequest = request;
    text.value = "Loading dispatch brief…";
    id("copy-dispatch").disabled = true;
    id("print-dispatch").disabled = true;
    id("dispatch-copy-status").textContent = "";
    if (!brief.open) brief.showModal();
    const query = new URLSearchParams(frame);
    query.set("format", "text");
    try {
      const response = await fetch(apiBase + "dispatch?" + query, {signal: request.signal});
      if (!response.ok) throw new Error((await response.json()).message);
      text.value = await response.text();
      id("copy-dispatch").disabled = false;
      id("print-dispatch").disabled = false;
    } catch (error) {
      if (!request.signal.aborted) text.value = error.message || "Could not load the dispatch brief.";
    }
  });
  brief.addEventListener("close", () => briefRequest?.abort());
  id("print-dispatch").addEventListener("click", () => {
    id("dispatch-print").textContent = text.value;
    document.body.dataset.printing = "dispatch";
    window.print();
  });
  window.addEventListener("afterprint", () => { delete document.body.dataset.printing; });
  id("copy-dispatch").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text.value);
      id("dispatch-copy-status").textContent = "Copied.";
    } catch {
      text.focus();
      text.select();
      id("dispatch-copy-status").textContent = "Text selected. Use your device’s copy command.";
    }
  });

  return {
    state, refresh, placePump,
    showcasePumps(scenario) {
      id("reset-whatif").click();
      state.scenario = scenario;
      boundary.set(4.8);
      id("whatif-auto-count").value = "2";
      id("whatif-auto-objective").value = "balanced";
      return runSimulation(true);
    },
    invalidateTriage: () => { cancel("triage"); redraw(); },
    stopPicking: () => { if (state.picking) setPicking(false); },
    simulationFor: scenario => state.scenario === scenario ? state.simulation : null,
  };
}

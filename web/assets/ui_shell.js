/* Shared controls. Everything here also runs in a standalone file export. */
const uiIcons = {
  sun:'M12 4V2m0 20v-2m8-8h2M2 12h2m13.7-5.7 1.4-1.4M4.9 19.1l1.4-1.4m11.4 0 1.4 1.4M4.9 4.9l1.4 1.4M12 7a5 5 0 1 0 0 10 5 5 0 0 0 0-10Z',
  moon:'M20.9 14.4A9 9 0 0 1 9.6 3.1 9 9 0 1 0 20.9 14.4Z',
  droplet:'M12 2C8 8 5 11 5 15a7 7 0 0 0 14 0c0-4-3-7-7-13Z',
  layers:'m12 3 9 5-9 5-9-5 9-5ZM3 12l9 5 9-5M3 16l9 5 9-5',
  plus:'M12 5v14M5 12h14', minus:'M5 12h14',
  target:'M12 2v5m0 10v5M2 12h5m10 0h5M12 5a7 7 0 1 0 0 14 7 7 0 0 0 0-14Z',
  side:'M3 5h18v14H3zM14 5v14m4-10h1m-1 3h1',
  copy:'M8 8h12v12H8zM16 8V4H4v12h4',
  download:'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
  print:'M7 7V3h10v4M7 17H3V8h18v9h-4M7 13h10v8H7zm10-2h1',
  alert:'m12 3 10 17H2L12 3Zm0 6v4m0 3v.1',
  hospital:'M4 4h16v16H4zM12 8v8m-4-4h8',
  pump:'M3 17h18m-16 0v-5h5v5m4 0V8h5v9M8 12V7h8V4',
  walk:'M13 4a1 1 0 1 0 0 .1m-3 5 3-2 3 3 3 1m-6-4-1 6 4 3v4m-4-7-2 4-4 3m1-9 3-2',
  scooter:'M5 16a3 3 0 1 0 0 6 3 3 0 0 0 0-6Zm14 0a3 3 0 1 0 0 6 3 3 0 0 0 0-6Zm-14 3h8l4-7-2-7h-3m-6 8h5',
  car:'M3 13v5h2v-2h14v2h2v-5l-2-6H5l-2 6Zm0 0h18M7 14h1m8 0h1',
  ambulance:'M3 6h12v12H3zm12 5h4l3 3v4h-7M7 9h4m-2-2v4m-3 7v2m13-2v2',
  refresh:'M20 10a8 8 0 1 0-.7 6m.7-11v5h-5',
  check:'m5 12 4 4 10-10', arrow:'M4 12h15m-6-6 6 6-6 6', close:'m6 6 12 12M6 18 18 6',
};
const uiVehicles = [
  ["pedestrian", "Walk", 10, "walk"], ["two_wheeler", "2-Wheeler", 15, "scooter"],
  ["car", "Car", 25, "car"], ["emergency", "Ambulance", 40, "ambulance"],
];

function uiIcon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.classList.add("ui-icon");
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", uiIcons[name]);
  svg.append(path);
  return svg;
}

let uiToastTimer;
function uiToast(message, kind = "success") {
  let status = document.getElementById("ui-toast");
  if (!status) {
    status = document.createElement("div");
    status.id = "ui-toast";
    const text = document.createElement("span");
    text.setAttribute("role", "status");
    const close = uiButton("×");
    close.setAttribute("aria-label", "Dismiss notification");
    close.addEventListener("click", () => { status.hidden = true; clearTimeout(uiToastTimer); });
    status.append(text, close);
    document.body.append(status);
  }
  status.dataset.kind = kind;
  status.firstChild.replaceChildren(uiIcon(kind === "success" ? "check" : "alert"), document.createTextNode(message));
  status.hidden = false;
  clearTimeout(uiToastTimer);
  uiToastTimer = setTimeout(() => { status.hidden = true; }, 3500);
}

function uiButton(text, icon) {
  const button = document.createElement("button");
  button.type = "button";
  if (icon) button.append(uiIcon(icon));
  button.append(document.createTextNode(text));
  return button;
}

function uiTabs(wrapper, templates, prefix) {
  const tabs = document.createElement("div");
  tabs.className = "ui-tabs";
  tabs.setAttribute("role", "tablist");
  tabs.setAttribute("aria-label", "Workspace tools");
  const sets = templates.map(([label, selectors], index) => {
    const button = uiButton(label);
    const panel = document.createElement("div");
    panel.className = "ui-tab-panel";
    panel.id = prefix + "-panel-" + index;
    button.id = prefix + "-tab-" + index;
    panel.setAttribute("role", "tabpanel");
    panel.setAttribute("aria-labelledby", button.id);
    button.setAttribute("role", "tab");
    button.setAttribute("aria-controls", panel.id);
    for (const selector of selectors) {
      const node = document.querySelector(selector);
      if (node) panel.append(node);
    }
    tabs.append(button);
    wrapper.append(panel);
    return {button, panel};
  });
  wrapper.prepend(tabs);
  function activate(index, focus = false) {
    sets.forEach(({button, panel}, current) => {
      const active = index === current;
      panel.hidden = !active;
      button.setAttribute("aria-selected", String(active));
      button.tabIndex = active ? 0 : -1;
      if (active && focus) button.focus();
    });
  }
  sets.forEach(({button}, index) => {
    button.addEventListener("click", () => activate(index));
    button.addEventListener("keydown", event => {
      const next = {ArrowRight:(index + 1) % sets.length, ArrowLeft:(index + sets.length - 1) % sets.length,
        Home:0, End:sets.length - 1}[event.key];
      if (next === undefined) return;
      event.preventDefault();
      activate(next, true);
    });
  });
  activate(0);
  return activate;
}

function isDarkTheme() {
  return document.documentElement.dataset.theme === "dark";
}

function initTheme() {
  document.body.classList.add("flood-toolbar");
  const toolbar = document.querySelector(".run-toolbar");
  const header = document.querySelector(".masthead-inner");
  if (toolbar && toolbar.parentElement !== header) header.append(toolbar);
  const themeToggle = document.getElementById("theme-toggle");
  function showThemeToggle() {
    const dark = isDarkTheme();
    themeToggle.replaceChildren(uiIcon(dark ? "sun" : "moon"));
    themeToggle.setAttribute("aria-pressed", String(dark));
    themeToggle.title = dark ? "Switch to Light Mode" : "Switch to Dark Mode";
    themeToggle.hidden = false;
  }
  showThemeToggle();
  themeToggle.addEventListener("click", () => {
    const theme = isDarkTheme() ? "light" : "dark";
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem("ufn-theme", theme); } catch {}
    showThemeToggle();
    window.dispatchEvent(new Event("ufn-theme-change"));
  });
  const icons = {
    "#open-audit":"alert", "#fetch-live":"refresh", "#copy-advisory":"copy", "#copy-city-advice":"copy",
    "#pilot-geojson":"download", "#city-geojson":"download", "#print-city-sitrep":"print",
    "#print-dispatch":"print", "#copy-city-sitrep":"copy", "#copy-dispatch":"copy", "#city-evacuate":"hospital",
    "#find-refuge":"hospital", "#place-pump":"pump", "#city-place-pump":"pump", "#micro-place":"pump", "#open-micro":"target",
    "#zoom-in":"plus", "#zoom-out":"minus", "#zoom-reset":"target", ".overview-actions .primary":"arrow",
  };
  for (const [selector, icon] of Object.entries(icons)) {
    for (const node of document.querySelectorAll(selector)) {
      if (selector.startsWith("#zoom")) {
        node.setAttribute("aria-label", node.getAttribute("aria-label") || "Reset view");
        node.title = node.getAttribute("aria-label");
        node.replaceChildren(uiIcon(icon));
      } else {
        node.prepend(uiIcon(icon));
      }
    }
  }
  document.querySelector(".brand-mark")?.replaceChildren(uiIcon("droplet"));
  document.querySelectorAll("dialog").forEach(dialog => {
    let startedOnBackdrop = false;
    const outside = event => {
      const box = dialog.getBoundingClientRect();
      return event.target === dialog && (event.clientX < box.left || event.clientX > box.right ||
        event.clientY < box.top || event.clientY > box.bottom);
    };
    dialog.addEventListener("pointerdown", event => { startedOnBackdrop = outside(event); });
    dialog.addEventListener("click", event => { if (startedOnBackdrop && outside(event)) dialog.close(); });
  });
}

const uiRamp = [
  [.5, "#bcecff", [161,225,248,112]], [2, "#7fc9f4", [102,191,243,153]], [5, "#3a88e0", [46,126,224,177]],
  [10, "#5364d0", [65,76,203,192]], [20, "#83419b", [123,45,142,214]], [40, "#ba2351", [180,24,72,232]],
];

function mountSpatial({city, live}) {
  const id = name => document.getElementById(name);
  const q = selector => document.querySelector(selector);
  const body = document.body;
  body.classList.add("spatial", city ? "spatial-city" : "spatial-lab");
  if (!live) body.classList.add("spatial-offline");
  const viewport = q(city ? ".city-canvas-wrap" : ".map-viewport");
  viewport.classList.add("spatial-viewport");
  const stage = q(city ? ".city-map-stage" : ".map-workspace");
  stage.classList.add("spatial-stage");
  const rail = q(city ? ".city-sidebar" : ".workspace-rail");
  rail.id = "spatial-sidebar";
  rail.classList.add("spatial-sidebar");
  viewport.append(q(city ? ".city-map-title" : ".run-header"));

  const header = q(".masthead-inner");
  const toolbar = q(".run-toolbar");
  header.append(toolbar);
  const modes = id("workspace-mode");
  modes.querySelector('[data-mode="citizen"]').textContent = "Citizen";
  modes.querySelector('[data-mode="municipal"]').textContent = "Municipal";
  const collapse = uiButton("", "side");
  collapse.id = "sidebar-toggle";
  collapse.title = "Toggle workspace panel";
  collapse.setAttribute("aria-label", "Toggle workspace panel");
  collapse.setAttribute("aria-controls", rail.id);
  collapse.setAttribute("aria-expanded", "true");
  function expand(open) {
    body.classList.toggle("sidebar-collapsed", !open);
    collapse.setAttribute("aria-expanded", String(open));
    rail.hidden = !open;
  }
  collapse.addEventListener("click", () => expand(rail.hidden));
  viewport.append(collapse);

  const layers = document.createElement("details");
  layers.id = "spatial-layers";
  layers.className = "ui-layers";
  const handle = document.createElement("summary");
  handle.append(uiIcon("layers"), "Layers");
  const layerBody = document.createElement("div");
  layerBody.className = "ui-layer-body";
  const backdrop = id("map-backdrop");
  if (live) {
    const choices = [["liberty","Streets"],["osm","Classic OSM"],["satellite","Satellite"],
      ["positron","Minimal Light"],["dark","Dark Command"]];
    backdrop.prepend(...choices.map(([key,label]) => new Option(label,key)));
    backdrop.value = isDarkTheme() ? "dark" : "liberty";
  }
  for (const [idValue, endpoint] of [["pick-start","origin"],["pick-end","destination"]]) {
    const button = id(idValue);
    button.classList.add("map-pick-button");
    button.title = "Pick on map";
    button.setAttribute("aria-label","Pick " + endpoint + " on map");
    button.replaceChildren(uiIcon("target"));
  }
  const backdropLabel = backdrop.closest("label");
  layerBody.append(backdropLabel, q(city ? ".city-layers" : ".map-tools"));
  const zoom = q(city ? ".city-camera" : ".zoom-tools");
  zoom.classList.add("ui-zoom");
  const controls = document.createElement("div");
  controls.className = "ui-map-controls";
  layers.append(handle, layerBody);
  controls.append(zoom, layers);
  viewport.append(controls);
  document.addEventListener("pointerdown", event => { if (!layers.contains(event.target)) layers.open = false; });

  const layerState = {grid:false, delta:false, opacity:.72, changed:() => {}};
  window.addEventListener("ufn-theme-change", () => {
    const previous = backdrop.value;
    const next = isDarkTheme()
      ? (previous === "liberty" || previous === "positron" ? "dark" : previous)
      : (previous === "dark" ? "liberty" : previous);
    if (next !== previous) {
      backdrop.value = next;
      backdrop.dispatchEvent(new Event("change", {bubbles:true}));
    }
    layerState.changed();
  });
  const opacity = document.createElement("label");
  opacity.className = "ui-opacity";
  const slider = document.createElement("input");
  slider.id = "flood-opacity";
  slider.type = "range";
  slider.min = "0";
  slider.max = "100";
  slider.value = String(layerState.opacity * 100);
  slider.setAttribute("aria-label","Flood opacity");
  slider.addEventListener("input", () => {
    layerState.opacity = Number(slider.value) / 100;
    layerState.changed();
  });
  opacity.append("Flood opacity", slider);
  layerBody.append(opacity);
  function chooser(title, labels, change) {
    const group = document.createElement("div");
    group.className = "ui-choice";
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", title);
    const buttons = labels.map(label => uiButton(label));
    function select(index) {
      buttons.forEach((button, i) => button.setAttribute("aria-pressed", String(index === i)));
      change(Boolean(index));
    }
    buttons.forEach((button, index) => {
      button.addEventListener("click", () => select(index));
      group.append(button);
    });
    layerBody.prepend(group);
    select(0);
    return {group, select, buttons};
  }
  const render = chooser("Flood rendering", ["Smooth", "Grid"], grid => {
    layerState.grid = grid;
    layerState.changed();
  });
  render.group.id = "flood-render";
  const legend = document.createElement("div");
  const delta = chooser("Flood metric", ["Depth", "Δ Impact"], impact => {
    layerState.delta = impact;
    legend.replaceChildren(...legendItems());
    layerState.changed();
  });
  function legendItems() {
    const title = document.createElement("strong");
    title.textContent = layerState.delta ? "Δ Impact · cm" : "Flood depth · cm";
    const scale = document.createElement("div");
    scale.className = "ui-swatches";
    const colors = layerState.delta ? [["#15a172","≤ −1"], ["#eb5267","≥ +1"]] :
      uiRamp.map(([min,color]) => [color,min === 40 ? "40+" : String(min)]);
    for (const [color,label] of colors) {
      const band = document.createElement("span");
      band.style.setProperty("--band", color);
      band.textContent = label;
      scale.append(band);
    }
    return [title, scale];
  }
  function activeSimulation(active) {
    if (delta.group.hidden === !active) return;
    delta.group.hidden = !active;
    if (!active && layerState.delta) delta.select(0);
  }
  legend.className = "ui-map-legend";
  viewport.append(legend);
  delta.group.id = "flood-metric";
  delta.group.hidden = true;
  legend.replaceChildren(...legendItems());
  const impact = uiButton("Show Δ Impact", "layers");
  impact.id = "quick-impact";
  impact.hidden = true;
  impact.addEventListener("click", () => delta.select(layerState.delta ? 0 : 1));

  const bar = id("map-scale") || document.createElement("span");
  bar.className = "ui-map-scale";
  if (!bar.id) bar.id = "map-scale";
  id("tile-attribution").className = "ui-map-attribution";
  viewport.append(bar, id("tile-attribution"), id("tile-status"));
  const dock = q(city ? ".city-timeline" : ".time-panel");
  dock.classList.add("ui-timeline-dock");
  if (!city) {
    dock.querySelector(".controls").append(id("current-time"));
    dock.append(q(".scenario-bar"));
  }
  viewport.append(dock);

  const banner = document.createElement("div");
  banner.id = "active-map-pick";
  banner.className = "ui-pick";
  banner.hidden = true;
  const instruction = document.createElement("span");
  instruction.setAttribute("role", "status");
  const cancel = uiButton("Cancel", "close");
  banner.append(instruction, cancel);
  viewport.append(banner);
  let onCancel;
  function updatePick(message, callback) {
    banner.hidden = !message;
    if (instruction.textContent !== message) instruction.textContent = message;
    onCancel = callback;
  }
  cancel.addEventListener("click", () => onCancel?.());
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !document.querySelector("dialog[open]")) {
      if (!banner.hidden) {
        event.preventDefault();
        onCancel?.();
      }
      layers.open = false;
    }
  });

  let citizen, municipal;
  if (city) {
    const panels = id("city-citizen").querySelectorAll(":scope > section");
    ["city-advisory-panel","city-routing-panel","city-emergency-panel"].forEach((name, i) => { panels[i].id = name; });
    const ops = id("city-municipal").querySelectorAll(":scope > section");
    ["city-ops-panel","city-sim-panel","city-watch-panel","city-dispatch-panel"].forEach((name, i) => { ops[i].id = name; });
    id("city-sim-panel").append(impact);
    citizen = uiTabs(id("city-citizen"), [
      ["Routes & Safety", ["#city-routing-panel","#city-emergency-panel"]],
      ["Alerts & Street", ["#city-advisory-panel",".city-selection"]],
      ["Chokepoints", ["#city-citizen-watch"]],
    ], "citizen");
    municipal = uiTabs(id("city-municipal"), [
      ["Triage & Ops", ["#city-ops-panel","#city-watch-panel"]],
      ["What-If Lab", ["#city-sim-panel"]],
      ["Dispatch & GIS", ["#city-dispatch-panel"]],
    ], "municipal");
  } else {
    q(".intervention-card").append(impact);
    citizen = uiTabs(id("citizen-workspace"), [
      ["Routes & Safety", ["#route-panel","#pilot-phones","#offline-live-note"]],
      ["Alerts & Street", ["#advisory-card","#citizen-street-slot"]],
      ["Reports", ["#citizen-reports-slot"]],
    ], "citizen");
    municipal = uiTabs(id("municipal-workspace"), [
      ["Triage & Ops", [".operations-card",".triage-panel","#municipal-street-slot"]],
      ["What-If Lab", [".intervention-card","#offline-operations-note"]],
      ["Dispatch & GIS", ["#municipal-reports-slot","#view-dispatch","#pilot-geojson",".model-details","#forecast-status"]],
    ], "municipal");
    if (!live) {
      q(".intervention-card").hidden = true;
      q(".triage-panel").hidden = true;
      id("view-dispatch").hidden = true;
      citizen(1);
    }
  }
  function showPanel(mode, index) {
    expand(true);
    (mode === "municipal" ? municipal : citizen)(index);
  }
  initTheme();
  return {layerState, showImpact() { delta.select(1); }, activeSimulation(active) { activeSimulation(active); impact.hidden = !active; }, updatePick, showPanel, stage};
}

const departureStrips = new WeakMap();

function uiDepartures(container, departure, selected, jump, detour) {
  if (!departure?.frames.length) {
    container.hidden = true;
    return;
  }
  if (departureStrips.get(container) !== departure) {
    const clock = new Intl.DateTimeFormat("en-GB",
      {timeZone:"Asia/Kolkata", hour:"2-digit", minute:"2-digit", hourCycle:"h23"});
    const label = stamp => clock.format(new Date(stamp));
    const title = document.createElement("h3");
    title.textContent = "Best time to leave";
    const badge = document.createElement("p");
    badge.className = "departure-best";
    const best = departure.frames.find(frame => frame.time_utc === departure.recommended_time_utc);
    badge.textContent = best
      ? "Safest window: " + label(best.time_utc) + " IST · " + best.modelled_peak_cm.toFixed(1) + " cm"
      : "No screened departure in this window";
    badge.dataset.recommended = String(Boolean(best));
    const chips = document.createElement("div");
    chips.className = "departure-chips";
    const labels = {clear:"Clear", caution:"Slow", avoid:"Avoid", unknown:"Unknown"};
    for (const [index, frame] of departure.frames.entries()) {
      const offset = index ? "T+" + (Date.parse(frame.time_utc) - Date.parse(departure.frames[0].time_utc)) / 60000 + "m" : "T+0";
      const button = uiButton("");
      button.dataset.time = frame.time_utc;
      button.dataset.risk = frame.risk;
      button.dataset.best = String(frame === best);
      const parts = [label(frame.time_utc), offset, frame.modelled_peak_cm.toFixed(1) + " cm", labels[frame.risk]];
      for (const [index, part] of parts.entries()) {
        const text = document.createElement(index === 0 ? "strong" : "span");
        text.textContent = part;
        button.append(text);
      }
      const report = frame.verified_closure ? " · Verified closure" :
        frame.verified_depth_override ? " · Verified depth " + frame.effective_peak_cm.toFixed(1) + " cm" : "";
      button.title = parts[0] + " IST · " + parts[2] + " modelled · " + parts[3] + report;
      button.setAttribute("aria-label", button.title + (frame === best ? " · Recommended" : ""));
      button.addEventListener("click", () => jump(frame.time_utc));
      chips.append(button);
    }
    const scope = document.createElement("p");
    scope.className = "note";
    scope.textContent = "Peak depth on the displayed " + (detour ? "screened path" : "shortest path") +
      " · six frame times in IST";
    container.replaceChildren(title, badge, chips, scope);
    departureStrips.set(container, departure);
  }
  for (const button of container.querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(Date.parse(button.dataset.time) === Date.parse(selected)));
  }
  container.hidden = false;
}

function uiEngineeringReading(field, reading) {
  const token = document.querySelector('meta[name="flood-run-token"]').content;
  const key = "ufn-engineering/" + token;
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) || "{}");
    if (field) {
      saved[field] = reading;
      sessionStorage.setItem(key, JSON.stringify(saved));
    }
    return saved;
  } catch {
    return {};
  }
}

function uiRainBar(button, rain, maximum, label) {
  button.style.setProperty("--rain-fill", Math.max(0, rain / (maximum || 1)) * 86 + "%");
  button.title = label + " · " + rain.toFixed(2) + " mm";
}

function uiDepthChart(container, values, labels, index) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  const width = 300, height = 85;
  const high = Math.max(1, ...values.filter(Number.isFinite));
  const points = values.map((value,i) => [12 + 276 * i / Math.max(1,values.length - 1),
    value == null ? null : 58 - 48 * value / high]);
  svg.setAttribute("viewBox", "0 0 " + width + " " + height);
  svg.setAttribute("role","img");
  svg.setAttribute("aria-label","Depth over three hours. " + values.map((value,i) =>
    labels[i] + " " + (value == null ? "unavailable" : value.toFixed(2) + " cm")).join(". "));
  function add(tag, attrs, text) {
    const node = document.createElementNS(ns,tag);
    for (const [key,value] of Object.entries(attrs)) node.setAttribute(key,value);
    if (text) node.textContent = text;
    svg.append(node);
  }
  const line = points.reduce(({path, move}, [x,y]) => y == null ? {path, move:true} :
    {path:path + (move ? "M" : "L") + x + "," + y, move:false}, {path:"",move:true}).path;
  add("path", {d:"M12,58H288",stroke:"var(--chart-axis)",fill:"none"});
  add("path", {d:line,stroke:"var(--chart-series)","stroke-width":2,fill:"none"});
  points.forEach(([x,y],i) => { if (y != null) add("circle",{cx:x,cy:y,r:index === i ? 4 : 2.4, fill:"var(--chart-series)"}); });
  add("text",{x:12,y:77,fill:"var(--text-secondary)","font-size":10},labels[0]);
  add("text",{x:287,y:77,fill:"var(--text-secondary)","font-size":10,"text-anchor":"end"},labels.at(-1));
  container.replaceChildren(svg);
}

function uiPresets(input, existing) {
  const holder = document.createElement("div");
  holder.className = "ui-presets";
  const options = [[1,"1×"],[1.5,"1.5×"],[2,"2× Cloudburst"]];
  function sync() {
    [...holder.children].forEach((button,i) => button.setAttribute("aria-pressed",String(Number(input.value) === options[i][0])));
  }
  options.forEach(([value,label]) => {
    const button = value === 2 && existing ? existing : uiButton(label);
    button.addEventListener("click", () => {
      input.value = value;
      input.dispatchEvent(new Event("input",{bubbles:true}));
    });
    holder.append(button);
  });
  input.after(holder);
  input.addEventListener("input",sync);
  sync();
  return sync;
}

/* Controls describe planning inputs. Scenario values only change on a solve. */
function uiBoundaryForcing(container, area, changed = () => {}) {
  const key = area?.replace(/_city$/, "");
  const tide = key === "mumbai" || key === "kurla";
  const cityPresets = {
    pune: [["Normal", 0], ["Alert 25k", 25000], ["Flood 45k", 45000], ["Jul 2024 Peak scenario 55k", 55000]],
    pcmc: [["Normal", 0], ["Pavana Release 15k", 15000], ["Severe 35k", 35000]],
  };
  const field = tide ? "tide_level_m" : "dam_discharge_cusecs";
  const presets = tide ? [["Low Tide 2.0 m", 2], ["Spring Tide 4.2 m", 4.2], ["High-Tide Lock 4.8 m", 4.8]]
    : cityPresets[key];
  if (!presets || !container) return {read: () => ({}), reset: () => {}};
  const label = document.createElement("label");
  label.htmlFor = container.id + "-level";
  label.textContent = tide ? "Arabian Sea Tide Level (m)" :
    (key === "pune" ? "Khadakwasla Dam Release (cusecs)" : "Pavana / Mula Dam Release (cusecs)");
  const slider = document.createElement("input");
  slider.id = label.htmlFor;
  slider.type = "range";
  slider.min = tide ? "1.5" : "0";
  slider.max = tide ? "5.2" : (key === "pune" ? "55000" : "45000");
  slider.step = tide ? "0.1" : "1000";
  const reading = document.createElement("output");
  reading.setAttribute("for", slider.id);
  const warning = document.createElement("span");
  warning.className = "risk-badge";
  warning.dataset.risk = "severe";
  warning.setAttribute("role", "status");
  warning.textContent = "Tidal Lock: Gravity outfalls closed";
  const chips = document.createElement("div");
  chips.className = "ui-presets";
  const info = document.createElement("p");
  info.className = "note";
  info.textContent = "Parameterized planning scenario.";
  let active = false;
  function show() {
    const value = Number(slider.value);
    reading.textContent = tide ? (active ? value.toFixed(1) + " m" : "Normal tide") :
      value.toLocaleString("en-IN") + " cusecs";
    warning.hidden = !tide || !active || value < 4.5;
    buttons.forEach(([button, amount]) => button.setAttribute("aria-pressed", String(active && amount === value)));
  }
  const buttons = presets.map(([name, amount]) => {
    const button = uiButton(name);
    button.addEventListener("click", () => {
      slider.value = amount;
      slider.dispatchEvent(new Event("input"));
    });
    chips.append(button);
    return [button, amount];
  });
  slider.addEventListener("input", () => {
    active = true;
    show();
    changed();
  });
  const reset = () => {
    active = false;
    slider.value = tide ? "2" : "0";
    show();
  };
  container.append(label, reading, slider, chips, warning, info);
  container.hidden = false;
  reset();
  return {read: () => active ? {[field]: Number(slider.value)} : {}, reset, set(value) {
    slider.value = value;
    slider.dispatchEvent(new Event("input"));
  }};
}

function uiPumpResults(container, pumps) {
  container.replaceChildren(...pumps.map(pump => {
    const item = document.createElement("li");
    const place = pump.street_name || "Cell " + (pump.row + 1) + ", " + (pump.col + 1);
    item.textContent = place + " · " + pump.cell_depth_before_cm.toFixed(3) + " → " +
      pump.cell_depth_after_cm.toFixed(3) + " cm · " +
      pump.marginal_roads_reopened_m.toLocaleString("en-IN") + " m of road reopened in this trial";
    return item;
  }));
}

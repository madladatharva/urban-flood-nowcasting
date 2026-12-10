/* Accessible SVG charts rendered with the browser DOM, including in offline exports. */
function svgTag(name, attributes = {}, text) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  if (text !== undefined) element.textContent = text;
  return element;
}

function replayChart(description, height) {
  const svg = svgTag("svg", {viewBox: "0 0 360 " + height, role: "group", "aria-label": description,
    fill: "currentColor"});
  svg.append(svgTag("title", {}, description));
  return svg;
}

function rainfallChart(frames, selected, jump, clock) {
  const peak = Math.max(1, ...frames.map(frame => frame.rain_mm));
  const chart = replayChart("Rainfall over six half-hour intervals. Select a bar to change the time.", 104);
  chart.append(svgTag("path", {d: "M12 80H350", class: "chart-axis"}));
  frames.forEach((frame, index) => {
    const high = Math.max(2, frame.rain_mm / peak * 54);
    const x = 12 + 57 * index;
    const g = svgTag("g", {role: "button", tabindex: "0", "data-frame": index, "aria-pressed": index === selected,
      "aria-label": clock(frame.time) + " IST, " + frame.rain_mm.toFixed(2) + " millimetres"});
    g.append(svgTag("rect", {x, y: 5, width: 51, height: 92, fill: "transparent"}),
             svgTag("rect", {x: x + 9, y: 79 - high, width: 33, height: high, rx: 3,
               class: index === selected ? "rain-highlight" : "rain-bar"}),
             svgTag("text", {x: x + 25.5, y: 74 - high, "text-anchor": "middle"}, frame.rain_mm.toFixed(1)),
             svgTag("text", {x: x + 25.5, y: 96, "text-anchor": "middle"}, clock(frame.time)));
    g.addEventListener("click", () => jump(index));
    g.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        jump(index);
      }
    });
    chart.append(g);
  });
  return chart;
}

function depthChart(frames, cell, selected, jump) {
  const values = frames.map(frame => frame.depth_cm[cell]);
  const high = Math.max(42, Math.max(...values) * 1.06);
  const x = i => 22 + 48 * i;
  const y = depth => 126 - depth * 108 / high;
  const description = values.map((depth, i) => "T+" + (i + 1) * 30 + ": " + depth.toFixed(2) + " cm").join("; ");
  const chart = replayChart("Street depth in centimetres. " + description, 150);
  const points = values.map((value, i) => x(i) + "," + y(value)).join(" ");
  chart.append(svgTag("polygon", {points: "22,126 " + points + " 262,126", class: "depth-area"}));
  for (const [level, label] of [[10, "Walk"], [15, "2W"], [25, "Car"], [40, "Ambulance"]]) {
    chart.append(svgTag("line", {x1: 18, x2: 273, y1: y(level), y2: y(level), class: "chart-threshold"}),
      svgTag("text", {x: 278, y: y(level) + 3}, level + " cm · " + label));
  }
  chart.append(svgTag("path", {d: "M16 126H275", class: "chart-axis"}),
               svgTag("polyline", {points, class: "depth-line"}));
  values.forEach((depth, i) => {
    chart.append(svgTag("text", {x: x(i), y: 143, "text-anchor": "middle"}, "T+" + (i + 1) * 30));
    const point = svgTag("circle", {cx: x(i), cy: y(depth), r: i === selected ? 5 : 3.2,
                                   class: i === selected ? "depth-selected" : "depth-point"});
    point.append(svgTag("title", {}, depth.toFixed(2) + " cm at T+" + (i + 1) * 30));
    point.addEventListener("click", () => jump(i));
    chart.append(point);
  });
  return chart;
}

const DRIVER_SERIES = [
  ["rain_mm", "Rainfall", 1], ["net_runoff_mm", "Surface runoff", 1],
  ["infiltrated_mm", "Soil infiltration", -1], ["drain_intake_mm", "Drain intake", -1],
  ["drain_overflow_mm", "Drain surcharge", 1], ["pump_removed_mm", "Virtual pump", -1],
];

function driverChart(values) {
  const terms = DRIVER_SERIES.map(([key, label, sign]) => ({label, value: (values[key] || 0) * sign}));
  const highest = Math.max(1, ...terms.map(term => Math.abs(term.value)));
  const chart = replayChart("Water gained and lost this interval, in millimetres. "
    + terms.map(term => term.label + ": " + term.value.toFixed(2)).join("; "), 138);
  chart.append(svgTag("path", {d: "M206 3V134", class: "chart-axis"}));
  for (const {label, value} of terms) {
    const y = 12 + 22 * terms.findIndex(term => term.label === label);
    const width = Math.abs(value) / highest * 75;
    chart.append(svgTag("text", {x: 0, y: y + 3.5}, label),
      svgTag("rect", {x: value < 0 ? 206 - width : 206, y: y - 6, width: Math.max(1, width),
        height: 12, rx: 2, class: value < 0 ? "driver-loss" : "driver-gain"}),
      svgTag("text", {x: 356, y: y + 3.5, "text-anchor": "end"},
        (value > 0 ? "+" : "") + value.toFixed(2) + " mm"));
  }
  const mostly = [...terms].sort((a, b) => Math.abs(b.value) - Math.abs(a.value))[0];
  const descriptions = {
    "Rainfall": "Rain falling directly here made the largest contribution this interval.",
    "Surface runoff": mostly.value > 0 ? "Water flowing in from nearby cells or the pilot boundary added the most water."
      : "Surface flow carried the most water out of this spot.",
    "Soil infiltration": "Water soaking into the ground was the largest change this interval.",
    "Drain intake": "Nearby drains took in the most water at this spot.",
    "Drain surcharge": "Water backing up from the drainage network was the largest change this interval.",
    "Virtual pump": "The virtual pump removed the most water this interval.",
  };
  return {chart, takeaway: Math.abs(mostly.value) < 0.005
    ? "The model shows little water added or removed here in this interval." : descriptions[mostly.label]};
}

function connectReplayCharts({data, jump, clock}) {
  const rain = document.getElementById("rainfall-chart");
  const depth = document.getElementById("depth-chart");
  const drivers = document.getElementById("driver-chart");
  const note = document.getElementById("driver-takeaway");
  let rainKey = null;
  let depthKey = null;
  let driverKey = null;
  let request;

  function renderDrivers(values) {
    drivers.replaceChildren();
    if (!values) {
      note.textContent = "No cell breakdown was saved for this frame.";
      return;
    }
    const result = driverChart(values);
    drivers.append(result.chart);
    note.textContent = result.takeaway;
  }

  function update({frames, index, cell, scenario, simId}) {
    const nextRain = frames.map(frame => frame.rain_mm).join(",") + "/" + index;
    if (rainKey !== nextRain) {
      rainKey = nextRain;
      const focused = rain.contains(document.activeElement);
      rain.replaceChildren(rainfallChart(frames, index, jump, clock));
      if (focused) rain.querySelector('[data-frame="' + index + '"]')?.focus({preventScroll:true});
    }
    const nextDepth = [scenario, simId, cell, index].join("/");
    if (depthKey !== nextDepth) {
      depthKey = nextDepth;
      depth.replaceChildren(depthChart(frames, cell, index, jump));
    }
    if (driverKey === nextDepth) return;
    driverKey = nextDepth;
    request?.abort();
    const row = Math.floor(cell / data.columns);
    const column = cell % data.columns;
    if (!data.live_routes) {
      const frame = data.offline_drivers?.[scenario]?.[index];
      renderDrivers(frame ? Object.fromEntries(DRIVER_SERIES.map(([key]) =>
        [key, key === "rain_mm" ? frame[key] : frame[key]?.[cell]])) : null);
      return;
    }
    request = new AbortController();
    const active = request;
    const params = new URLSearchParams({row, column, scenario, time: frames[index].time,
                                       ...(simId ? {sim_id: simId} : {})});
    note.textContent = "Reading this interval’s water balance…";
    drivers.replaceChildren();
    fetch(data.route_api + "cell?" + params, {signal: active.signal}).then(async response => {
      if (request !== active) return;
      if (!response.ok) {
        renderDrivers(null);
        return;
      }
      const values = await response.json();
      if (request === active) renderDrivers(values);
    }).catch(() => { if (request === active && !active.signal.aborted) renderDrivers(null); });
  }
  return {update};
}

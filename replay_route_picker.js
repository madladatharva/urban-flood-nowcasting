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
  };
  let request = null;
  let requestKey = null;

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
    resetRoute();
    state.guidance = "Search a street or pick a point on the map.";
    redraw();
  }

  function resetRoute() {
    state.result = null;
    state.status = "";
    if (request) request.abort();
    request = null;
    requestKey = null;
  }

  function forget(endpoint) {
    if (state[endpoint] === null) return;
    state[endpoint] = null;
    state.labels[endpoint] = "";
    state.picking = null;
    state.guidance = "Choose a new " + (endpoint === "start" ? "start." : "destination.");
    resetRoute();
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
      metres: raw.distance_m,
      points: raw.node_ids.map(node => state.nodes.get(node).grid_point),
    };
  }

  function refresh(time, scenario) {
    if (state.start === null || state.end === null) return;
    const params = new URLSearchParams({ start: state.start, end: state.end, time, scenario });
    const key = params.toString();
    if (key === requestKey) return;
    requestKey = key;
    if (request) request.abort();
    const active = new AbortController();
    request = active;
    state.result = null;
    state.status = "Calculating routes…";
    fetch(apiBase + "routes?" + key, { signal: active.signal })
      .then(async response => {
        const body = await response.json();
        if (request !== active) return;
        if (!response.ok) {
          state.status = body.message || "The route could not be calculated.";
        } else {
          state.result = {
            shortest: path(body.shortest),
            alternative: path(body.alternative),
            shortest_flagged: body.shortest.intersects_flagged_cells,
            shortest_unassessed: body.shortest.includes_unassessed_levels,
            same_path: body.same_path,
          };
        }
        redraw();
      })
      .catch(() => {
        if (request !== active) return;
        state.status = "The local route request failed. Change the time or trip to try again.";
        redraw();
      });
  }

  return { state, load, useExample, begin, clear, forget, choose, findStreets, select, refresh };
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

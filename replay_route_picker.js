function createRoutePicker(redraw, apiBase) {
  const state = {
    nodes: new Map(),
    ready: false,
    start: null,
    end: null,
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
      state.guidance = state.ready ? "Pick a start, then select a point on the map." : "No eligible roads are available here.";
    } catch {
      state.guidance = "Road nodes could not be loaded. Reload to try again.";
    }
    useExample(example);
    redraw();
  }

  function useExample(example) {
    if (!example?.every(node => state.nodes.has(node))) return;
    [state.start, state.end] = example;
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
    state.result = null;
    state.status = "";
    state.guidance = "Pick a start, then select a point on the map.";
    if (request) request.abort();
    request = null;
    requestKey = null;
    redraw();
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
    const other = state.picking === "start" ? "end" : "start";
    if (nearest === null) {
      state.guidance = "Try a point closer to a road.";
    } else if (nearest === state[other]) {
      state.guidance = "Choose a different point for the " + (state.picking === "start" ? "start." : "destination.");
    } else {
      state[state.picking] = nearest;
      state.picking = state[other] === null ? other : null;
      state.guidance = state.picking ? guidanceFor(state.picking) : "Pick either endpoint to change the trip.";
    }
    redraw();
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

  return { state, load, useExample, begin, clear, select, refresh };
}

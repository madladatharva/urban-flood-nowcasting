/* Interactive 30 m patch, timeline and pump placement. */
function connectStreetZoom({api, request, units, time}) {
  const id = name => document.getElementById(name);
  const dialog = id("micro-dialog");
  const canvas = id("micro-canvas");
  const ctx = canvas.getContext("2d");
  const flood = createFloodLayer(30,30);
  const grid = id("micro-grid");
  const size = canvas.width;
  const status = id("micro-status");
  const slider = id("micro-time");
  const place = id("micro-place");
  const runPump = id("micro-run-pump");
  const autoPump = id("micro-auto-pump");
  let target, result, storm, terrain, controller, roadPaths, pumpVolumes;
  const camera = createPilotMap({canvas, redraw:renderMap, onHover:readCell, onPick(x, y) {
    if (x >= 0 && y >= 0 && x < size && y < size) {
      readCell(x, y);
      placeAtReading();
    }
  }, hoverTooltip:false, padding:false, controls:{in:id("micro-zoom-in"), out:id("micro-zoom-out"),
    reset:id("micro-zoom-reset"), output:id("micro-zoom-level"), backdrop:null}});
  window.addEventListener("ufn-theme-change", camera.paint);
  let inspecting = null;
  let pump = null;

  function cacheStaticLayers() {
    const side = size / result.cols;
    terrain = terrainPainter(result.elevation_m, result.sea_mask, result.rows, result.cols);
    roadPaths = [new Path2D(), new Path2D()];
    for (const road of result.clipped_roads) {
      for (const line of road.polylines) appendMapPath(roadPaths[Number(Boolean(road.unassessed_level))], line, side, side);
    }
  }

  function renderMap() {
    if (!result) return;
    const side = size / result.cols;
    const scale = camera.cssScale();
    const dark = isDarkTheme();
    const gridMode = grid.getAttribute("aria-pressed") === "true";
    camera.start(ctx);
    ctx.imageSmoothingEnabled = !gridMode;
    ctx.drawImage(terrain(), 0, 0, size, size);
    flood.draw(ctx, size, size, gridMode);
    ctx.lineJoin = ctx.lineCap = "round";
    for (const [index, path] of roadPaths.entries()) {
      ctx.setLineDash(index ? [6 / scale, 4 / scale] : []);
      ctx.strokeStyle = dark ? "#172435" : "#f9f6e4ea";
      ctx.lineWidth = 5 / scale;
      ctx.stroke(path);
      ctx.strokeStyle = dark ? "#aabbd0" : "#4b5854";
      ctx.lineWidth = 1.4 / scale;
      ctx.stroke(path);
    }
    ctx.setLineDash([]);
    for (const facility of result.nearby_facilities) {
      const [col, row] = facility.grid_point;
      const x = col * side, y = row * side;
      ctx.beginPath();
      ctx.arc(x, y, 8 / scale, 0, 2 * Math.PI);
      ctx.fillStyle = facility.category === "hospital" ? "#227551" : "#405b63";
      ctx.fill();
      ctx.lineWidth = 1.5 / scale;
      ctx.strokeStyle = "#ffffff";
      ctx.stroke();
      ctx.fillStyle = "#fff";
      ctx.font = "bold " + 13 / scale + "px system-ui";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(facility.category === "hospital" ? "+" : "•", x, y);
    }
    for (const [cell, color] of [[inspecting, dark ? "#f1f5f9" : "#192d2d"], [pump, "#f2ba31"]]) {
      if (!cell) continue;
      ctx.lineWidth = 4 / scale;
      ctx.strokeStyle = color;
      ctx.strokeRect(cell.col * side + 1, cell.row * side + 1, side - 2, side - 2);
    }
    for (const {row, col} of result.recommended_pumps || []) {
      ctx.strokeStyle = "#00c2d7";
      ctx.lineWidth = 4 / scale;
      ctx.strokeRect(col * side + 1, row * side + 1, side - 2, side - 2);
    }
    ctx.restore();
  }

  function updateFrame() {
    if (!result) return;
    const index = Number(slider.value);
    const frame = result.frames[index];
    const range = result.comparison_to_macro;
    const oldFrame = storm?.frames[index];
    flood.update(frame.depth_cm_row_major, null, result.sea_mask);
    id("micro-clock").textContent = time(frame.time_utc);
    slider.setAttribute("aria-valuetext", time(frame.time_utc) + ", frame " + (index + 1) + " of " + result.frames.length);
    id("micro-comparison").textContent = range.macro_cell_size_m + " m Macro Cell: " + units(frame.macro_cell_depth_cm, "cm")
      + " → 30 m Micro Peak: " + units(frame.peak_depth_cm, "cm") + " · Solved in " + units(result.compute_ms, "ms", 1);
    updateReading();
    if (pump && oldFrame && result !== storm) {
      const pumpIndex = pump.row * result.cols + pump.col;
      const volume = pumpVolumes[index];
      id("micro-pump-impact").textContent = "Pump cell " + units(oldFrame.depth_cm_row_major[pumpIndex], "cm") +
        " → " + units(frame.depth_cm_row_major[pumpIndex], "cm") + " · " + Math.round(volume).toLocaleString("en-IN") + " L pumped by this frame.";
    }
  }

  function updateReading() {
    const frame = result.frames[Number(slider.value)];
    const cell = inspecting && inspecting.row * result.cols + inspecting.col;
    const depth = inspecting && frame.depth_cm_row_major[cell];
    id("micro-reading").textContent = inspecting
      ? "Row " + (inspecting.row + 1) + ", column " + (inspecting.col + 1) + " · " +
        (result.sea_mask?.[cell] ? "Coastal outlet" : depth == null ? "Outside elevation coverage"
          : units(depth, "cm") + " water · " + units(result.elevation_m[cell], "m", 1) + " elevation")
      : "Hover, tap, or use the arrow keys to inspect a cell. Blue and purple show estimated water depth.";
    camera.paint();
  }

  async function run(pumped, automatic = false) {
    controller?.abort();
    const current = new AbortController();
    controller = current;
    place.disabled = true;
    runPump.disabled = autoPump.disabled = true;
    status.textContent = automatic ? "Evaluating local pump placements…" : pumped ? "Running with the virtual pump…" : "Solving the 30 m surface grid…";
    try {
      const body = {...target, ...(automatic ? {auto_optimize_pumps:1} : pumped ? {pumps:[{...pump, capacity_l_per_s:300}]} : {})};
      const value = await request(api, {body, signal:current.signal});
      if (current !== controller || !dialog.open) return;
      result = value;
      if (!pumped && !automatic) {
        storm = result;
        uiEngineeringReading("zoom", {ms:result.compute_ms, label:result.label});
        cacheStaticLayers();
      } else {
        let volume = 0;
        pumpVolumes = result.frames.map(frame => volume += frame.water_balance.pump_discharge_litres);
      }
      id("micro-location").textContent = result.label;
      id("micro-method").textContent = [result.methodology, ...result.warnings].join(" ");
      id("micro-content").hidden = false;
      status.textContent = "";
      if (automatic) {
        pump = null;
        setPicking(false);
        id("micro-pump-impact").textContent = result.recommended_pumps.length ?
          "Solved in " + units(result.compute_ms, "ms", 1) + " · " + result.evaluations_run + " simulations." :
          "No candidate improved this 900 m scenario.";
      }
      uiPumpResults(id("micro-pump-results"), result.recommended_pumps || []);
      updateFrame();
      if (pumped) uiToast("Street pump scenario solved in " + units(result.compute_ms,"ms",1));
      return result;
    } catch (error) {
      if (current === controller && error.name !== "AbortError") status.textContent = error.message;
    } finally {
      if (current === controller) {
        place.disabled = autoPump.disabled = !result;
        runPump.disabled = !pump;
      }
    }
  }

  function placeAtReading() {
    if (place.getAttribute("aria-pressed") !== "true" || place.disabled || !inspecting) return;
    const cell = inspecting.row * result.cols + inspecting.col;
    const frame = storm.frames[Number(slider.value)];
    if (!(frame.depth_cm_row_major[cell] >= .02) || result.sea_mask?.[cell]) {
      status.textContent = "Choose a flooded land cell in this frame.";
      return;
    }
    pump = {...inspecting};
    id("micro-pump-results").replaceChildren();
    result = storm;
    status.textContent = "";
    id("micro-pump-impact").textContent = "Pump placed. Re-run the zoom to compare depths.";
    setPicking(false);
    runPump.disabled = false;
    updateFrame();
  }

  function readCell(x, y) {
    if (!result || x < 0 || y < 0 || x >= size || y >= size) return;
    const col = Math.floor(x / size * result.cols), row = Math.floor(y / size * result.rows);
    if (col !== inspecting?.col || row !== inspecting?.row) {
      inspecting = {col, row};
      updateReading();
    }
  }

  function setPicking(active) {
    place.setAttribute("aria-pressed", String(active));
    canvas.classList.toggle("is-picking", active);
  }
  canvas.addEventListener("keydown", event => {
    if (!result) return;
    if (event.key === "Enter") {
      placeAtReading();
      return;
    }
    const offset = {ArrowLeft:[-1, 0], ArrowRight:[1, 0], ArrowUp:[0, -1], ArrowDown:[0, 1]}[event.key];
    if (!offset) return;
    event.preventDefault();
    const current = inspecting || {col:Math.floor(result.cols / 2), row:Math.floor(result.rows / 2)};
    inspecting = {col:Math.max(0, Math.min(result.cols - 1, current.col + offset[0])),
      row:Math.max(0, Math.min(result.rows - 1, current.row + offset[1]))};
    updateReading();
  });
  slider.addEventListener("input", updateFrame);
  grid.addEventListener("click",() => {
    grid.setAttribute("aria-pressed",String(grid.getAttribute("aria-pressed") !== "true"));
    camera.paint();
  });
  place.addEventListener("click", () => {
    const active = place.getAttribute("aria-pressed") !== "true";
    setPicking(active);
    status.textContent = active ? "Select a flooded cell on the grid." : "";
  });
  runPump.addEventListener("click", () => run(true));
  autoPump.addEventListener("click", () => run(false, true));
  dialog.addEventListener("close", () => {
    controller?.abort();
    camera.cancelGesture();
  });
  dialog.addEventListener("keydown", event => {
    if (event.key === "Escape" && place.getAttribute("aria-pressed") === "true") {
      event.preventDefault();
      setPicking(false);
      status.textContent = "";
    }
  });
  return {open(body, frame) {
    target = body;
    result = storm = pump = inspecting = null;
    slider.value = frame;
    setPicking(false);
    camera.reset();
    id("micro-content").hidden = true;
    id("micro-pump-impact").textContent = "";
    id("micro-pump-results").replaceChildren();
    if (!dialog.open) dialog.showModal();
    return run(false);
  }};
}

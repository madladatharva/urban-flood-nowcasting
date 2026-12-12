/* One projected camera and animation scheduler for city, lab and modal maps. */
function createPilotMap({canvas, bounds, redraw, prepare, onPick, onHover, controls = {},
    hoverTooltip = true, padding = true, cellSize = 30, columns = 30, maxZoom = 4, nativeMap}) {
  const byId = name => document.getElementById(name);
  const root = canvas.parentElement;
  const zoomOutput = controls.output ?? byId("zoom-level");
  const zoomIn = controls.in ?? byId("zoom-in");
  const zoomOut = controls.out ?? byId("zoom-out");
  const zoomReset = controls.reset ?? byId("zoom-reset");
  const tilt = nativeMap ? byId("zoom-3d") : null;
  const backdrop = controls.backdrop === undefined ? byId("map-backdrop") : controls.backdrop;
  const attribution = backdrop && byId("tile-attribution");
  const scaleBar = backdrop && byId("map-scale");
  const reduce = matchMedia("(prefers-reduced-motion: reduce)");
  const w = canvas.width, h = canvas.height;
  const dpi = fitCanvas(canvas);
  const fit = {scale:1, x:0, y:0, cssWidth:w, cssHeight:h};
  const view = {scale:1, x:0, y:0};
  let target = {...view};
  let rect, tween, hoverPoint, recentTap, lastChrome;
  let visible = false;
  let drawPending = true;
  let updatePending = false;
  let rafId = 0;
  let drag = null;
  let dragging = false;
  let pinch = null;
  const pointers = new Map();
  let native, pendingNative;
  const testing = window.__benchmarkMap === true;

  function scheduleRender() {
    if (!rafId) rafId = requestAnimationFrame(renderNow);
  }
  function paint() {
    drawPending = true;
    scheduleRender();
  }
  function invalidate() {
    updatePending = true;
    paint();
  }
  function renderNow(now) {
    rafId = 0;
    if (!visible) return;
    if (updatePending) {
      updatePending = false;
      prepare?.();
    }
    const motion = dragging ? (pinch ? "pinch" : "drag") : tween?.kind;
    const started = testing && motion ? performance.now() : 0;
    if (tween) {
      const t = Math.max(0, Math.min(1, (now - tween.start) / 115));
      const easing = 1 - (1 - t) ** 3;
      for (const key of ["scale", "x", "y"]) view[key] = tween.from[key] + (target[key] - tween.from[key]) * easing;
      if (t === 1) tween = null;
      drawPending = true;
    }
    if (hoverPoint && !drag && !tween) {
      // The dialog can move as its status text changes, even without a resize.
      rect = null;
      const point = local(hoverPoint);
      hoverPoint = null;
      const world = worldPoint(point);
      const value = onHover?.(world.x, world.y);
      tooltip?.show(point, value);
    }
    if (drawPending) {
      drawPending = false;
      if (native) native.sync();
      else {
        pendingNative?.sync();
        updateChrome();
        redraw();
      }
      if (started) performance.measure("flood-map:" + canvas.id, {start:started, end:performance.now(), detail:motion});
    }
    if (tween) scheduleRender();
  }

  function measure() {
    dpi.resize();
    rect = null;
    const cssWidth = canvas.clientWidth, cssHeight = canvas.clientHeight;
    visible = Boolean(cssWidth && cssHeight);
    if (!visible) return;
    fit.cssWidth = cssWidth;
    fit.cssHeight = cssHeight;
    const reserve = padding ? (cssWidth < 600 ? .93 : .87) : 1;
    fit.scale = Math.min(fit.cssWidth / w, fit.cssHeight / h) * reserve;
    fit.x = (fit.cssWidth - w * fit.scale) / 2;
    fit.y = (fit.cssHeight - h * fit.scale) / 2;
  }
  function local(event) {
    rect ??= canvas.getBoundingClientRect();
    return {x:event.clientX - rect.left, y:event.clientY - rect.top};
  }
  function worldPoint(point) {
    return {x:((point.x - fit.x) / fit.scale - view.x) / view.scale,
      y:((point.y - fit.y) / fit.scale - view.y) / view.scale};
  }
  function clamp(next) {
    return {scale:next.scale, x:Math.min(0, Math.max(w * (1 - next.scale), next.x)),
      y:Math.min(0, Math.max(h * (1 - next.scale), next.y))};
  }
  function set(next, kind) {
    target = clamp(next);
    hideHover();
    if (kind && !reduce.matches) tween = {from:{...view}, start:performance.now(), kind};
    else {
      tween = null;
      Object.assign(view, target);
    }
    paint();
  }
  function zoom(factor, point = {x:fit.cssWidth / 2, y:fit.cssHeight / 2}, kind = "zoom") {
    const scale = Math.min(maxZoom, Math.max(1, target.scale * factor));
    if (scale === target.scale) return;
    const ratio = scale / target.scale;
    const x = (point.x - fit.x) / fit.scale, y = (point.y - fit.y) / fit.scale;
    set({scale, x:x - (x - target.x) * ratio, y:y - (y - target.y) * ratio}, kind);
  }
  function hideHover() {
    hoverPoint = null;
    tooltip?.hide();
  }
  function setDragging(active) {
    dragging = active;
    root.classList.toggle("is-dragging", active);
    if (active) {
      hideHover();
      recentTap = null;
    }
  }
  function capture(pointerId) {
    if (canvas.hasPointerCapture(pointerId)) return;
    // The pointer may end before a move dispatched by the platform is handled.
    try { canvas.setPointerCapture(pointerId); } catch (error) {
      if (error.name !== "NotFoundError" && error.name !== "InvalidStateError") throw error;
    }
  }
  function dragFrom(pointerId, point) {
    return {id:pointerId, at:point, x:view.x, y:view.y};
  }
  function pinchSample() {
    const [a, b] = pointers.values();
    return {distance:Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)),
      midpoint:{x:(a.x + b.x) / 2, y:(a.y + b.y) / 2}};
  }
  canvas.addEventListener("wheel", event => {
    event.preventDefault();
    if (drag) return;
    const mode = event.deltaMode;
    const pixels = event.deltaY * (mode === 1 ? 16 : mode === 2 ? fit.cssHeight : 1);
    zoom(Math.exp(-Math.max(-110, Math.min(110, pixels)) * .003), local(event), "wheel");
  }, {passive:false});
  canvas.addEventListener("pointerdown", event => {
    if (event.pointerType !== "touch" && (!event.isPrimary || event.button !== 0)) return;
    if (pointers.size && (event.pointerType !== "touch" || pointers.size >= 2)) return;
    rect = canvas.getBoundingClientRect();
    const point = local(event);
    pointers.set(event.pointerId, point);
    if (!drag) {
      tween = null;
      target = {...view};
        hideHover();
      drag = dragFrom(event.pointerId, point);
    } else {
      pinch = pinchSample();
      setDragging(true);
      for (const pointerId of pointers.keys()) capture(pointerId);
    }
  });
  window.addEventListener("pointermove", event => {
    if (!pointers.has(event.pointerId)) return;
    // A mouse release outside the window may only be visible on re-entry.
    if (event.pointerType === "mouse" && !(event.buttons & 1)) {
      cancelGesture();
      return;
    }
    const point = local(event);
    pointers.set(event.pointerId, point);
    if (pinch) {
      const sample = pinchSample();
      const before = worldPoint(pinch.midpoint);
      const scale = Math.min(maxZoom, Math.max(1, view.scale * sample.distance / pinch.distance));
      const x = (sample.midpoint.x - fit.x) / fit.scale;
      const y = (sample.midpoint.y - fit.y) / fit.scale;
      set({scale, x:x - before.x * scale, y:y - before.y * scale});
      pinch = sample;
      return;
    }
    const dx = point.x - drag.at.x, dy = point.y - drag.at.y;
    if (!dragging && Math.hypot(dx, dy) <= 4) return;
    if (!dragging) {
      setDragging(true);
      capture(event.pointerId);
    }
    set({scale:view.scale, x:drag.x + dx / fit.scale, y:drag.y + dy / fit.scale});
  });
  canvas.addEventListener("pointermove", event => {
    if (drag || event.pointerType === "touch" || !onHover) return;
    hoverPoint = {clientX:event.clientX, clientY:event.clientY};
    scheduleRender();
  });
  canvas.addEventListener("pointerenter", () => { rect = null; });
  canvas.addEventListener("pointerleave", hideHover);
  function cancelGesture() {
    const captures = [...pointers.keys()];
    pointers.clear();
    drag = pinch = recentTap = null;
    setDragging(false);
    hideHover();
    for (const pointerId of captures) {
      if (canvas.hasPointerCapture(pointerId)) canvas.releasePointerCapture(pointerId);
    }
  }
  function finish(event) {
    if (!pointers.has(event.pointerId)) return;
    if (event.type !== "pointerup") {
      cancelGesture();
      return;
    }
    const point = local(event);
    pointers.delete(event.pointerId);
    if (pointers.size) {
      pinch = null;
      const [remaining, at] = pointers.entries().next().value;
      drag = dragFrom(remaining, at);
      return;
    }
    const tap = !dragging && point.x >= 0 && point.y >= 0 && point.x < fit.cssWidth && point.y < fit.cssHeight;
    drag = pinch = null;
    setDragging(false);
    if (!tap) {
      recentTap = null;
      return;
    }
    if (recentTap && recentTap.type === event.pointerType && event.timeStamp - recentTap.time < 360 &&
        Math.hypot(point.x - recentTap.x, point.y - recentTap.y) < 10) {
      recentTap = null;
      zoom(1.6, point);
      return;
    }
    recentTap = {...point, type:event.pointerType, time:event.timeStamp};
    const world = worldPoint(point);
    onPick?.(world.x, world.y);
  }
  window.addEventListener("pointerup", finish);
  window.addEventListener("pointercancel", finish);
  canvas.addEventListener("lostpointercapture", finish);
  window.addEventListener("blur", cancelGesture);
  window.addEventListener("scroll", () => { rect = null; }, {capture:true, passive:true});
  zoomIn.addEventListener("click", () => native ? native.zoom(1.4) : zoom(1.4));
  zoomOut.addEventListener("click", () => native ? native.zoom(1 / 1.4) : zoom(1 / 1.4));
  zoomReset.addEventListener("click", () => {
    if (native) {
      native.reset();
      tilt?.setAttribute("aria-pressed", "false");
    } else set({scale:1, x:0, y:0}, "zoom");
  });
  tilt?.addEventListener("click", () => {
    if (native) tilt.setAttribute("aria-pressed", String(native.toggleTilt()));
  });

  const tooltip = onHover && hoverTooltip ? mapTooltip(canvas, fit) : null;
  if (attribution) attribution.hidden = true;
  if (nativeMap && bounds?.corners && /^https?:$/.test(location.protocol)) {
    const stage = canvas.closest(".spatial-viewport");
    stage.dataset.mapEngine = "canvas";
    (window.floodMapRequests ??= []).push({canvas, corners:bounds.corners, width:w, height:h, ...nativeMap,
      pick:onPick, hideHover,
      hover(position, x, y) { tooltip?.show(position,onHover?.(x,y)); },
      prepareEngine(engine) {
        pendingNative = engine;
        paint();
      },
      activate(engine) {
        native = engine;
        pendingNative = null;
        if (tilt) {
          tilt.hidden = false;
          tilt.setAttribute("aria-pressed", String(engine.isTilted()));
        }
        cancelGesture();
        stage.dataset.mapEngine = "maplibre";
        engine.sync();
      },
      onFallback() {
        native = pendingNative = null;
        if (tilt) {
          tilt.hidden = true;
          tilt.setAttribute("aria-pressed", "false");
        }
        stage.dataset.mapEngine = "canvas";
        if (scaleBar) scaleBar.hidden = false;
        lastChrome = null;
        if (visible) {
          updateChrome();
          redraw();
        }
        paint();
      },
    });
  }
  function updateChrome() {
    if (lastChrome?.scale === view.scale && lastChrome.fit === fit.scale) return;
    lastChrome = {scale:view.scale, fit:fit.scale};
    const label = view.scale.toFixed(1) + "×";
    if (zoomOutput.textContent !== label) zoomOutput.textContent = label;
    zoomIn.disabled = view.scale >= maxZoom - .005;
    zoomOut.disabled = view.scale <= 1.005;
    if (scaleBar) {
      const metresPerPixel = columns * cellSize / (w * fit.scale * view.scale);
      const approximate = 75 * metresPerPixel;
      const power = 10 ** Math.floor(Math.log10(approximate));
      const distance = ([5, 2, 1].find(step => step * power <= approximate) || 1) * power;
      scaleBar.style.width = (distance / metresPerPixel) + "px";
      const text = distance >= 1000 ? (distance / 1000) + " km" : distance + " m";
      if (scaleBar.textContent !== text) scaleBar.textContent = text;
    }
  }
  function start(ctx) {
    ctx.save();
    ctx.setTransform(dpi.x, 0, 0, dpi.y, 0, 0);
    ctx.clearRect(0, 0, fit.cssWidth, fit.cssHeight);
    ctx.setTransform(dpi.x * fit.scale * view.scale, 0, 0, dpi.y * fit.scale * view.scale,
      dpi.x * (fit.x + fit.scale * view.x), dpi.y * (fit.y + fit.scale * view.y));
  }
  const labelWidths = new Map();
  function labelScreen(ctx, labels, cellW, cellH) {
    const boxes = [];
    const font = 11;
    ctx.save();
    ctx.setTransform(dpi.x, 0, 0, dpi.y, 0, 0);
    ctx.font = "600 " + font + "px system-ui, sans-serif";
    ctx.textBaseline = "middle";
    ctx.lineJoin = "round";
    ctx.textAlign = "center";
    const dark = isDarkTheme();
    ctx.strokeStyle = dark ? "#0b111b" : "#fffffff2";
    ctx.lineWidth = 3;
    for (const {name, point, kind, offsetY = 0} of labels) {
      const [px, py] = point;
      const x = fit.x + (px * cellW * view.scale + view.x) * fit.scale;
      const y = fit.y + (py * cellH * view.scale + view.y) * fit.scale + offsetY;
      if (x < 5 || x > fit.cssWidth - 5 || y < font || y > fit.cssHeight - font) continue;
      if (!labelWidths.has(name)) {
        const text = name.length > 28 ? name.slice(0, 26).trimEnd() + "…" : name;
        labelWidths.set(name, {text, half:ctx.measureText(text).width / 2 + 5});
      }
      const {text,half} = labelWidths.get(name);
      const box = {left:x - half, top:y - font, right:x + half, bottom:y + font};
      if (box.left < 5 || box.right > fit.cssWidth - 5) continue;
      if (boxes.some(other => box.left < other.right && box.right > other.left &&
                              box.top < other.bottom && box.bottom > other.top)) continue;
      boxes.push(box);
      ctx.fillStyle = dark ? (kind === "street" ? "#f1f5f9" : "#ffd7ae") : (kind === "street" ? "#263d35" : "#713c28");
      ctx.strokeText(text, x, y);
      ctx.fillText(text, x, y);
    }
    ctx.restore();
  }
  function resize() {
    measure();
    paint();
  }
  measure();
  new ResizeObserver(resize).observe(canvas);
  window.addEventListener("resize", resize);
  return {start, labelScreen, paint, invalidate, cancelGesture, cssScale:() => native?.cssScale() ?? fit.scale * view.scale,
    reset:() => set({scale:1,x:0,y:0}),
    focus(x, y) {
      if (native) { native.focus(x,y); return; }
      const scale = Math.max(view.scale, 1.65);
      set({scale, x:w / 2 - x * scale, y:h / 2 - y * scale}, "zoom");
    }};
}

function mapTooltip(canvas, fit) {
  const tip = document.createElement("div");
  tip.className = "ui-map-tip";
  tip.hidden = true;
  canvas.closest(".spatial-viewport").append(tip);
  const title = document.createElement("strong");
  const reading = document.createElement("span");
  const tiers = document.createElement("div");
  tiers.className = "ui-clearances";
  const vehicles = uiVehicles.map(([, label, limit, icon]) => {
    const marker = document.createElement("span");
    const value = document.createTextNode("");
    marker.append(uiIcon(icon), value);
    tiers.append(marker);
    return {marker, value, label, limit};
  });
  tip.append(title, reading, tiers);
  let width = 190, height = 65, previous;
  let at;
  function position(point) {
    const x = Math.max(7, Math.min(fit.cssWidth - width - 7, point.x + 13));
    const y = Math.max(7, point.y + height + 18 > fit.cssHeight ? point.y - height - 12 : point.y + 13);
    tip.style.transform = "translate3d(" + x + "px," + y + "px,0)";
  }
  new ResizeObserver(([entry]) => {
    const size = entry.borderBoxSize?.[0];
    if (!size || !size.inlineSize) return;
    width = size.inlineSize; height = size.blockSize;
    if (at && !tip.hidden) position(at);
  }).observe(tip);
  return {hide() { tip.hidden = true; }, show(point, value) {
    if (value?.depth == null) {
      tip.hidden = true;
      return;
    }
    if (value.name !== previous?.name || value.depth !== previous?.depth ||
        value.elevation !== previous?.elevation || value.blocked !== previous?.blocked) {
      title.textContent = value.name;
      reading.textContent = value.depth.toFixed(2) + " cm · " + value.elevation.toFixed(1) + " m elevation";
      for (const {marker,value:node,label,limit} of vehicles) {
        const clear = value.depth < limit && !value.blocked;
        marker.dataset.clear = String(clear);
        marker.title = label + " · " + limit + " cm · " + (clear ? "below model threshold" : "screened out");
        marker.setAttribute("aria-label", marker.title);
        node.data = clear ? "✓" : "×";
      }
      previous = value;
    }
    at = point;
    position(point);
    tip.hidden = false;
  }};
}
/* A canvas keeps logical drawing coordinates independent of its CSS size and pixel density. */
function fitCanvas(canvas) {
  const size = {x:1, y:1, resize};
  function resize() {
    const ratio = window.devicePixelRatio || 1;
    const cssWidth = canvas.clientWidth;
    const cssHeight = canvas.clientHeight;
    if (!cssWidth || !cssHeight) return;
    const width = Math.round(cssWidth * ratio);
    const height = Math.round(cssHeight * ratio);
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
    size.x = width / cssWidth;
    size.y = height / cssHeight;
  }
  return size;
}

function terrainPainter(elevation, sea, rows, cols) {
  let light, dark;
  return () => isDarkTheme()
    ? (dark ??= floodSurface(elevation,sea,rows,cols,true))
    : (light ??= floodSurface(elevation,sea,rows,cols,false));
}

function floodSurface(elevation, sea, rows, cols, dark) {
  const image = document.createElement("canvas");
  image.width = cols;
  image.height = rows;
  const context = image.getContext("2d");
  const pixels = context.createImageData(cols, rows);
  const high = elevation.reduce((maximum, value) => value == null ? maximum : Math.max(maximum, value), 1);
  const rgba = pixels.data;
  const water = dark ? [32,58,81] : [191,220,233];
  const noData = dark ? [21,31,46] : [233,234,229];
  const earth = dark ? [47,65,67] : [226,229,212];
  const relief = dark ? .55 : 1;
  for (let index = 0; index < elevation.length; index++) {
    const height = elevation[index];
    const byte = index * 4;
    rgba[byte + 3] = 255;
    if (sea?.[index]) {
      rgba.set(water, byte);
    } else if (height == null) {
      rgba.set(noData, byte);
    } else {
      const col = index % cols;
      const east = col < cols - 1 ? elevation[index + 1] ?? height : height;
      const west = col > 0 ? elevation[index - 1] ?? height : height;
      const north = index >= cols ? elevation[index - cols] ?? height : height;
      const south = index < (rows - 1) * cols ? elevation[index + cols] ?? height : height;
      const slope = Math.atan(((east - west) + (south - north)) * .065);
      const shadow = slope * 36 - Math.min(38, Math.max(0, height / high * 38));
      rgba[byte] = earth[0] + shadow * relief;
      rgba[byte + 1] = earth[1] + shadow * relief * .9;
      rgba[byte + 2] = earth[2] + shadow * relief * .94;
    }
  }
  context.putImageData(pixels, 0, 0);
  return image;
}

function createFloodLayer(rows, cols) {
  const image = document.createElement("canvas");
  image.width = cols;
  image.height = rows;
  const context = image.getContext("2d");
  const pixels = context.createImageData(cols, rows);
  const gridPath = new Path2D();
  for (let x = 1; x < cols; x++) {
    gridPath.moveTo(x, 0);
    gridPath.lineTo(x, rows);
  }
  for (let y = 1; y < rows; y++) {
    gridPath.moveTo(0, y);
    gridPath.lineTo(cols, y);
  }
  let previous, reference, mask, version = 0;
  function update(depths, base, sea) {
    if (previous === depths && reference === base && mask === sea) return;
    previous = depths;
    reference = base;
    mask = sea;
    const rgba = pixels.data;
    for (let index = 0; index < rows * cols; index++) {
      const value = depths?.[index];
      const byte = index * 4;
      rgba[byte + 3] = 0;
      if (value == null || sea?.[index] || (base && base[index] == null)) continue;
      const amount = base ? value - base[index] : value;
      if (base) {
        if (Math.abs(amount) < 1) continue;
        rgba[byte] = amount < 0 ? 12 : 226;
        rgba[byte + 1] = amount < 0 ? 155 : 48;
        rgba[byte + 2] = amount < 0 ? 101 : 74;
        rgba[byte + 3] = Math.min(222, 130 + 12 * Math.abs(amount));
      } else {
        for (let ramp = uiRamp.length - 1; ramp >= 0; ramp--) {
          const [min,,color] = uiRamp[ramp];
          if (amount >= min) {
            rgba.set(color, byte);
            break;
          }
        }
      }
    }
    context.putImageData(pixels, 0, 0);
    version++;
  }
  function draw(ctx, width, height, grid, opacity = 1) {
    ctx.imageSmoothingEnabled = !grid;
    ctx.save();
    ctx.globalAlpha *= opacity;
    ctx.drawImage(image, 0, 0, width, height);
    ctx.restore();
    if (!grid) return;
    ctx.save();
    ctx.scale(width / cols, height / rows);
    ctx.strokeStyle = isDarkTheme() ? "#cbd5e155" : "#24344743";
    ctx.lineWidth = .09;
    ctx.stroke(gridPath);
    ctx.restore();
  }
  return {update, draw, image, get version() { return version; }};
}

function appendMapPath(path, points, sx, sy) {
  for (const [index, [x,y]] of points.entries()) {
    if (index === 0) path.moveTo(x * sx, y * sy);
    else path.lineTo(x * sx, y * sy);
  }
}

function mapRoute(ctx, path, color, width, dashed, cssScale) {
  if (!path) return;
  ctx.save();
  ctx.lineJoin = ctx.lineCap = "round";
  ctx.strokeStyle = "#ffffffef";
  ctx.lineWidth = (width + 2.5) / cssScale;
  ctx.stroke(path);
  ctx.strokeStyle = color;
  ctx.lineWidth = width / cssScale;
  if (dashed) ctx.setLineDash([width * 2 / cssScale, width * 1.75 / cssScale]);
  ctx.stroke(path);
  ctx.restore();
}

function nearestMapLabels(rows, cols, labels) {
  const names = new Array(rows * cols);
  for (let index = 0; index < names.length; index++) {
    const x = index % cols + .5, y = Math.floor(index / cols) + .5;
    let closest = Infinity;
    for (const {name, point} of labels) {
      const squared = (point[0] - x) ** 2 + (point[1] - y) ** 2;
      if (squared >= closest) continue;
      names[index] = name;
      closest = squared;
    }
  }
  return names;
}

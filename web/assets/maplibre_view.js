/* Online-only entry point. The Canvas map stays usable while this module starts. */
const distribution = "https://cdn.jsdelivr.net/npm/maplibre-gl@6.21.0/dist/";
const provider = "https://tiles.openfreemap.org";
const vectorStyles = new Set(["liberty","positron","dark"]);
const localFallbackDelay = 3000;
const connectionDeadline = 15000;
const osmAttribution = '<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>';
const rasterStyles = {
  osm:{url:"https://tile.openstreetmap.org/{z}/{x}/{y}.png", attribution:osmAttribution},
  satellite:{url:"https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    attribution:"Imagery © Esri, Vantor, Earthstar Geographics and the GIS User Community"},
};
const glyphs = provider + "/fonts/{fontstack}/{range}.pbf";
const attribution = '<a href="https://openfreemap.org/">OpenFreeMap</a> · <a href="https://openmaptiles.org/">© OpenMapTiles</a> · <a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>';
const collection = features => ({type:"FeatureCollection", features});
const visibility = visible => visible ? "visible" : "none";
let library;

function loadLibrary() {
  // Dynamic namespace import lets the already-running terrain map recover on failure.
  return library ??= Promise.all([
    import(distribution + "maplibre-gl.mjs"),
    new Promise((resolve,reject) => {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = distribution + "maplibre-gl.css";
      link.onload = resolve;
      link.onerror = reject;
      document.head.append(link);
    }),
  ]).then(([maplibregl]) => maplibregl).catch(error => {
    library = undefined;
    throw error;
  });
}

async function baseStyle(choice, signal) {
  if (vectorStyles.has(choice)) {
    const response = await fetch(provider + "/styles/" + choice, {signal});
    if (!response.ok) throw new Error("Street style is unavailable");
    const style = await response.json();
    style.sources.openmaptiles.attribution = attribution;
    return style;
  }
  const raster = rasterStyles[choice];
  return {version:8, ...(raster ? {glyphs} : {}),
    sources:raster ? {basemap:{type:"raster", tileSize:256, maxzoom:19,
      tiles:[raster.url], attribution:raster.attribution}} : {},
    layers:raster ? [{id:"basemap",type:"raster",source:"basemap"}] :
      [{id:"terrain-background",type:"background",paint:{"background-color":"#e9ebdf"}}],
  };
}

function connect({canvas, corners, width, height, rows, cols, overlay, pick, hover, hideHover, prepareEngine, activate, onFallback}) {
  const stage = canvas.closest(".spatial-viewport");
  const selector = document.getElementById("map-backdrop");
  const status = document.getElementById("tile-status");
  const scale = document.getElementById("map-scale");
  const out = document.getElementById("zoom-level");
  const plus = document.getElementById("zoom-in");
  const minus = document.getElementById("zoom-out");
  const reduce = matchMedia("(prefers-reduced-motion: reduce)");
  const host = document.createElement("div");
  host.className = "native-map";
  host.inert = true;
  stage.prepend(host);
  const coords = ["nw","ne","se","sw"].map(key => [corners[key][1],corners[key][0]]);
  const viewBounds = [[Math.min(...coords.map(p=>p[0])), Math.min(...coords.map(p=>p[1]))],
    [Math.max(...coords.map(p=>p[0])), Math.max(...coords.map(p=>p[1]))]];
  let map, initialZoom, styleRequest, currentStyle, lastVersion, lastFeatures, attributionControl;
  let terrainImage, lastTerrain;
  let hoverFrame = 0, lastHover;
  let nativeActive = false, fitted = false, styleMounted = false, rasterTileLoaded = false;
  let slowNotice, watchdog, rejectTiles, tilted = false, stylePending = false;
  const styleCache = new Map();
  let point, unproject;

  function initProjection(MercatorCoordinate) {
    const [nw,ne,,sw] = coords.map(position => MercatorCoordinate.fromLngLat(position));
    const a = (ne.x-nw.x)/width, b = (ne.y-nw.y)/width;
    const c = (sw.x-nw.x)/height, d = (sw.y-nw.y)/height;
    const det = a*d-b*c;
    point = ([x,y]) => new MercatorCoordinate(nw.x+a*x+c*y,nw.y+b*x+d*y).toLngLat().toArray();
    unproject = lnglat => {
      const p = MercatorCoordinate.fromLngLat(lnglat);
      const dx = p.x - nw.x, dy = p.y - nw.y;
      return [(d*dx-c*dy)/det,(a*dy-b*dx)/det];
    };
  }

  function featuresOf(items) {
    return collection(items.map(({kind, points, position, coordinates, name = "", tag = "", color = "#27654e"}) => ({
      type:"Feature", properties:{kind,name,tag,color},
      geometry:points ? {type:"LineString", coordinates:coordinates || points.map(point)} :
        {type:"Point", coordinates:coordinates || point(position)},
    })));
  }

  const kind = (...values) => ["in",["get","kind"],["literal",values]];
  const lineKinds = ["shortest","detour","evac"];
  let gridGeometry;
  function installLayers() {
    if (!map || map.getSource("flood-depth")) return;
    const snapshot = overlay();
    const addRaster = (id, canvas, before) => {
      map.addSource(id,{type:"canvas",canvas,coordinates:coords,animate:false});
      map.addLayer({id,type:"raster",source:id,paint:{"raster-fade-duration":0}},before);
    };
    const basemapLabels = map.getStyle().layers.find(layer => layer.type === "symbol" && map.getLayer(layer.id))?.id;
    if (currentStyle === "terrain") {
      terrainImage = document.createElement("canvas");
      terrainImage.width = cols;
      terrainImage.height = rows;
      lastTerrain = null;
      addRaster("local-terrain",terrainImage);
    }
    addRaster("flood-depth",snapshot.flood,basemapLabels);
    if (!gridGeometry) {
      const lines = [];
      for (let x = 1; x < cols; x++) lines.push([point([x*width/cols,0]),point([x*width/cols,height])]);
      for (let y = 1; y < rows; y++) lines.push([point([0,y*height/rows]),point([width,y*height/rows])]);
      gridGeometry = {type:"Feature",properties:{},geometry:{type:"MultiLineString",coordinates:lines}};
    }
    map.addSource("flood-grid",{type:"geojson",data:gridGeometry});
    map.addLayer({id:"flood-grid",source:"flood-grid",type:"line",paint:{"line-color":"#283b4d","line-opacity":.25,"line-width":.65}},basemapLabels);
    map.addSource("flood-features",{type:"geojson",data:featuresOf(snapshot.features)});
    const add = (id,type,filter,paint,layout) =>
      map.addLayer({id,source:"flood-features",type,filter,paint,...(layout ? {layout} : {})});
    const joins = {"line-cap":"round","line-join":"round"};
    add("flood-roads","line",kind("road","separate","flagged","pipe"),{
      "line-color":["get","color"],"line-width":["match",["get","kind"],"flagged",3.8,1.6],"line-opacity":.78},joins);
    add("flood-route-case","line",kind(...lineKinds),{"line-color":"#ffffff","line-width":7.5,"line-opacity":.98},joins);
    add("flood-shortest","line",kind("shortest"),{"line-color":"#425674","line-width":3.2,"line-dasharray":[2,1.5]},joins);
    add("flood-detour","line",kind("detour","evac"),{"line-color":["match",["get","kind"],"evac","#00805b","#2447dc"],"line-width":4.4},joins);
    const radius = ["match",["get","kind"],"junction",3,"pin",5,"selected",7,8];
    add("flood-pin-shadow","circle",kind("pin","refuge","endpoint","pump","report"),{
      "circle-color":"#071629","circle-radius":["+",radius,2.5],"circle-blur":.55,"circle-opacity":.43,
    });
    add("flood-points","circle",["==",["geometry-type"],"Point"],{
      "circle-color":["get","color"],"circle-radius":radius,"circle-stroke-color":"#ffffff","circle-stroke-width":1.8,
    });
    if (map.getStyle().glyphs) {
      const label = (text, extra) => ({"text-field":["get",text],"text-font":["Noto Sans Regular"],
        "text-allow-overlap":false,"text-optional":true,...extra});
      add("flood-badges","symbol",["!=",["get","tag"],""],
        {"text-color":"#fff"},label("tag",{"text-size":11,"text-ignore-placement":true}));
      add("flood-labels","symbol",["!=",["get","name"],""],
        {"text-color":currentStyle === "dark" ? "#f5fafb" : "#19353d",
          "text-halo-color":currentStyle === "dark" ? "#152933" : "#fff","text-halo-width":1.4},
        label("name",{"text-size":12,"text-anchor":"bottom","text-offset":[0,-.63],"text-padding":4}));
    }
    lastVersion = snapshot.version;
    lastFeatures = snapshot.features;
    sync(snapshot);
  }

  function refreshRaster(id) {
    const raster = map.getSource(id);
    raster.play();
    map.once("render", () => { if (map?.getSource(id) === raster) raster.pause(); });
  }

  function sync(snapshot = overlay()) {
    const source = map?.getSource("flood-depth");
    const features = map?.getSource("flood-features");
    if (!source || !features || !map.getLayer("flood-grid")) return;
    if (map.getSource("local-terrain") && lastTerrain !== snapshot.terrain) {
      lastTerrain = snapshot.terrain;
      terrainImage.getContext("2d").drawImage(lastTerrain,0,0);
      map.setPaintProperty("terrain-background","background-color",document.documentElement.dataset.theme === "dark" ? "#0b111b" : "#e9ebdf");
      refreshRaster("local-terrain");
    }
    if (lastVersion !== snapshot.version) {
      lastVersion = snapshot.version;
      refreshRaster("flood-depth");
    }
    if (lastFeatures !== snapshot.features) {
      lastFeatures = snapshot.features;
      features.setData(featuresOf(snapshot.features)).catch(error => {
        if (map?.getSource("flood-features") === features) window.__auditMapError?.(error);
      });
    }
    map.setPaintProperty("flood-depth","raster-opacity",snapshot.opacity);
    map.setPaintProperty("flood-depth","raster-resampling",snapshot.grid ? "nearest" : "linear");
    map.setLayoutProperty("flood-depth","visibility",visibility(snapshot.depth));
    map.setLayoutProperty("flood-grid","visibility",visibility(snapshot.depth && snapshot.grid));
  }

  function setTilt(active) {
    tilted = active;
    map.easeTo({pitch:active ? 48 : 0, bearing:active ? -18 : 0, duration:reduce.matches ? 0 : 550});
    return tilted;
  }

  function reset(animate = true) {
    const bounds = map.cameraForBounds(viewBounds, {bearing:0, pitch:0,
      padding:Math.min(host.clientWidth,host.clientHeight) > 470 ? 33 : 23});
    if (!bounds) return;
    initialZoom = bounds.zoom;
    map.setMinZoom(Math.max(0,initialZoom-.65));
    tilted = false;
    const camera = {...bounds, pitch:0, bearing:0};
    if (animate && !reduce.matches) map.easeTo({...camera, duration:380});
    else map.jumpTo(camera);
    updateZoom();
  }
  function updateZoom() {
    if (initialZoom == null) return;
    out.textContent = (2 ** (map.getZoom()-initialZoom)).toFixed(1) + "×";
    plus.disabled = map.getZoom() >= map.getMaxZoom()-.01;
    minus.disabled = map.getZoom() <= map.getMinZoom()+.01;
  }

  const controller = {sync, zoom(factor) { map.easeTo({zoom:map.getZoom()+Math.log2(factor),duration:reduce.matches ? 0 : 170}); },
    reset, toggleTilt:() => setTilt(!tilted), isTilted:() => tilted, cssScale() {
      return Math.abs(map.project(point([width/2+1,height/2])).x - map.project(point([width/2,height/2])).x);
    }, focus(x,y) {
      map.easeTo({center:point([x,y]),zoom:Math.max(map.getZoom(),initialZoom+.65),duration:reduce.matches ? 0 : 220});
    }};

  function fallback(message) {
    clearTimeout(slowNotice);
    clearTimeout(watchdog);
    styleRequest?.abort();
    styleMounted = stylePending = false;
    host.inert = true;
    map?.remove();
    map = null;
    attributionControl = null;
    nativeActive = false;
    fitted = false;
    tilted = false;
    selector.value = "terrain";
    stage.dataset.mapStyle = "terrain";
    stage.dataset.mapTiles = "terrain";
    window.__auditMap?.(null);
    status.textContent = message;
    onFallback();
  }

  function moveHover() {
    hoverFrame = 0;
    if (!lastHover || !map || map.isMoving()) return;
    const e = lastHover;
    hover(e.point, ...unproject(e.lngLat));
  }

  function bind(instance, AttributionControl) {
    function mountStyle() {
      if (map !== instance || styleMounted || stylePending) return;
      try { installLayers(); }
      catch (error) {
        window.__auditMapError?.(error);
        fallback("Map layers unavailable. Showing offline terrain.");
        return;
      }
      styleMounted = true;
      prepareEngine(controller);
      if (!fitted) {
        instance.resize();
        reset(false);
        fitted = true;
      }
      if (attributionControl) instance.removeControl(attributionControl);
      attributionControl = new AttributionControl({compact:currentStyle !== "osm"});
      instance.addControl(attributionControl,"bottom-right");
      window.__auditMapLoading?.(instance);
    }

    instance.on("style.load", mountStyle);
    instance.on("load", mountStyle);
    if (instance.isStyleLoaded()) mountStyle();

    instance.on("sourcedata", event => {
      if (styleMounted && event.sourceId === "basemap" && event.tile?.state === "loaded") rasterTileLoaded = true;
    });
    instance.on("render", () => {
      if (!styleMounted || nativeActive || map !== instance) return;
      const usableBase = currentStyle === "terrain" || (rasterStyles[currentStyle] ? rasterTileLoaded :
        instance.queryRenderedFeatures().some(feature => feature.source === "openmaptiles"));
      if (!usableBase || !instance.isSourceLoaded("flood-depth") || !instance.isSourceLoaded("flood-features")) return;
      clearTimeout(slowNotice);
      clearTimeout(watchdog);
      nativeActive = true;
      stage.dataset.mapStyle = currentStyle;
      stage.dataset.mapTiles = currentStyle === "terrain" ? "terrain" : "ready";
      status.textContent = "";
      scale.hidden = true;
      host.inert = false;
      activate(controller);
      updateZoom();
      window.__auditMap?.(instance);
    });
    instance.on("error", event => {
      if (!nativeActive && !stylePending) rejectTiles = event.error;
    });
    instance.on("idle", () => {
      if (instance.isStyleLoaded()) mountStyle();
      if (!nativeActive && !stylePending && rejectTiles) {
        window.__auditMapError?.(rejectTiles);
        fallback("Basemap unavailable. Showing offline terrain.");
      }
    });
    instance.on("webglcontextlost", () => fallback("WebGL unavailable. Showing offline terrain."));
    instance.on("click", e => pick(...unproject(e.lngLat)));
    instance.on("zoom", updateZoom);
    instance.on("movestart", () => { lastHover = null; hideHover(); });
    instance.on("mouseout", () => { lastHover = null; hideHover(); });
    instance.on("mousemove", e => {
      if (instance.isMoving()) return;
      lastHover = e;
      if (!hoverFrame) hoverFrame = requestAnimationFrame(moveHover);
    });
    const surface = instance.getCanvas();
    surface.setAttribute("aria-label",canvas.getAttribute("aria-label"));
    surface.addEventListener("keydown", e => {
      if (!["ArrowUp","ArrowDown","ArrowLeft","ArrowRight","Enter"].includes(e.key)) return;
      e.preventDefault();
      canvas.dispatchEvent(new KeyboardEvent("keydown",{key:e.key,cancelable:true}));
    });
    const updateCursor = () => { instance.getCanvas().style.cursor = canvas.classList.contains("is-picking") ? "crosshair" : ""; };
    const picking = new MutationObserver(updateCursor);
    picking.observe(canvas,{attributes:true,attributeFilter:["class"]});
    updateCursor();
    const observer = new ResizeObserver(() => { if (map === instance) instance.resize(); });
    observer.observe(host);
    instance.once("remove", () => { observer.disconnect(); picking.disconnect(); });
  }

  async function open(choice) {
    styleRequest?.abort();
    const request = styleRequest = new AbortController();
    clearTimeout(slowNotice);
    clearTimeout(watchdog);
    if (choice === "terrain" && !map) {
      fallback("");
      return;
    }
    if (!map && (navigator.onLine === false || !document.createElement("canvas").getContext("webgl2"))) {
      fallback("Online map unavailable. Showing offline terrain.");
      return;
    }
    // Keep the local renderer in view while the hidden map loads its first usable frame.
    if (map) onFallback();
    host.inert = true;
    nativeActive = styleMounted = rasterTileLoaded = false;
    stylePending = true;
    rejectTiles = null;
    stage.dataset.mapStyle = "terrain";
    stage.dataset.mapTiles = "loading";
    status.textContent = "Connecting to basemap…";
    slowNotice = setTimeout(() => {
      if (request === styleRequest && !nativeActive) {
        stage.dataset.mapTiles = "terrain";
        status.textContent = "Basemap slow. Showing local terrain.";
      }
    }, localFallbackDelay);
    watchdog = setTimeout(() => {
      if (request === styleRequest && !nativeActive) fallback("Basemap unavailable. Showing offline terrain.");
    }, connectionDeadline);
    try {
      const [maplibregl,style] = await Promise.all([
        loadLibrary(), styleCache.get(choice) || baseStyle(choice,request.signal),
      ]);
      if (request.signal.aborted) return;
      styleCache.set(choice,style);
      currentStyle = choice;
      stylePending = false;
      if (map) {
        map.setStyle(structuredClone(style),{diff:false});
        return;
      }
      initProjection(maplibregl.MercatorCoordinate);
      const [low,high] = viewBounds;
      const dx = high[0]-low[0], dy = high[1]-low[1];
      try {
        map = new maplibregl.Map({container:host,style:structuredClone(style),center:[(low[0]+high[0])/2,(low[1]+high[1])/2],
          bounds:viewBounds, fitBoundsOptions:{padding:23}, maxZoom:19,maxBounds:[[low[0]-dx,low[1]-dy],[high[0]+dx,high[1]+dy]],
          attributionControl:false,dragRotate:false,pitchWithRotate:false,
          touchPitch:false,maxPitch:60,keyboard:false,renderWorldCopies:false,
        });
      } catch (error) {
        if (!(error instanceof maplibregl.GPUInitializationError)) throw error;
        fallback("WebGL unavailable. Showing offline terrain.");
        return;
      }
      map.touchZoomRotate.disableRotation();
      map.addControl(new maplibregl.ScaleControl({maxWidth:78,unit:"metric"}),"bottom-left");
      bind(map,maplibregl.AttributionControl);
    } catch (error) {
      if (!request.signal.aborted) {
        window.__auditMapError?.(error);
        fallback("Basemap unavailable. Showing offline terrain.");
      }
    }
  }

  selector.addEventListener("change", () => open(selector.value));
  window.addEventListener("offline", () => { if (selector.value !== "terrain") fallback("Offline. Showing local terrain."); });
  window.addEventListener("online", () => { if (!map && selector.value === "terrain") status.textContent = ""; });
  open(selector.value);
}

for (const pending of window.floodMapRequests || []) connect(pending);

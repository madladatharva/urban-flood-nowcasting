#!/usr/bin/env python3
"""Headless Chrome audit for the demo. Requires Node.js, Chrome, and Puppeteer."""
import argparse
import json
import os
import re
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


BROWSER_TEST = r"""
const assert = require("node:assert/strict");
const {pathToFileURL} = require("node:url");
const puppeteer = require("puppeteer");
const {addr, file, only, widthOnly} = JSON.parse(process.env.FLOOD_LAYOUT_AUDIT);
const failures = [];
const osmTile = "iVBORw0KGgoAAAANSUhEUgAAABgAAAAYCAYAAADgdz34AAAAXElEQVR4nGNgQALLrh//Tw3MgA1Qy3CsllDbcBRLaGU43JJBa4GAvQ0YU90CmMHomGgLcGnAZxg+Oaw+INWVyPpICiJiDR6N5NFIHo3k0UimENO+yqRLpU/LZgsAOwqHoNiZ8ZcAAAAASUVORK5CYII=";
const baseName = theme => theme==="dark" ? "dark" : "liberty";
let passes = 0;
const sleep = ms => new Promise(resolve => setTimeout(resolve,ms));
const show = (page, q) => page.waitForSelector(q,{visible:true});
async function click(page,q) { await show(page,q); await page.click(q); }
const until = (page, condition, ...args) => page.waitForFunction(condition,{timeout:26000},...args);
const transit = (page,path,action) => Promise.all([
  page.waitForResponse(r=>r.request().method()==="POST" && new URL(r.url()).pathname.endsWith(path) && r.ok()),
  action(),
]);

async function layout(page,label) {
  const defects = await page.evaluate(() => {
    const issues = [];
    const asArray = selector => [...document.querySelectorAll(selector)];
    const rect = node => node.getBoundingClientRect();
    const onscreen = node => node.checkVisibility({checkVisibilityCSS:true}) && rect(node).width > 0 &&
      rect(node).height > 0 && rect(node).bottom > 0 && rect(node).top < innerHeight;
    const overlap = (a,b) => Math.min(a.right,b.right)-Math.max(a.left,b.left) > 1 &&
      Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top) > 1;
    const name = node => node.id || node.getAttribute("aria-label") || node.textContent.trim().slice(0,90);
    const toolbar = asArray(".masthead :is(.brand,button,select,a,#alert-tier)").filter(onscreen);
    const tabs = asArray(".ui-tabs button").filter(onscreen);
    const targets = [...toolbar,...tabs];
    const floats = asArray("#ui-toast,.dry-forecast-note,.city-notice,.city-map-title,.run-header,#sidebar-toggle,.ui-map-controls,.ui-map-legend,.ui-map-scale,.ui-timeline-dock,.ui-pick,#tile-status:not(:empty)").filter(onscreen);
    if (document.documentElement.scrollWidth > innerWidth) issues.push("document overflow: "+document.documentElement.scrollWidth);
    for (const node of toolbar) {
      if (rect(node).left < 0 || rect(node).right > innerWidth-4) issues.push("toolbar clipping: "+name(node)+" at "+rect(node).right);
    }
    for (let i=0;i<targets.length;i++) {
      const node=targets[i];
      for (const other of targets.slice(i+1)) {
        if (overlap(rect(node),rect(other))) issues.push("control overlap: "+name(node)+" / "+name(other));
      }
      for (const other of floats) {
        if (overlap(rect(node),rect(other))) issues.push("overlay overlap: "+name(node)+" / "+name(other));
      }
    }
    const textCanvas=document.createElement("canvas").getContext("2d");
    const fields = asArray("#start-locality,#end-locality,#search-start,#search-end").filter(onscreen);
    for (const node of [...targets,...fields]) {
      if (node.scrollWidth > node.clientWidth+4) issues.push("text scrolls horizontally: "+name(node));
      const font=getComputedStyle(node);
      const width=node.clientWidth-parseFloat(font.paddingLeft)-parseFloat(font.paddingRight);
      textCanvas.font=[font.fontStyle,font.fontWeight,font.fontSize,font.fontFamily].join(" ");
      let text="";
      if (node instanceof HTMLSelectElement) {
        const candidates = node.id==="run-switcher" ? [node.selectedOptions[0]] : [...node.options];
        text=candidates.filter(Boolean).map(o=>o.text).sort((a,b)=>textCanvas.measureText(b).width-textCanvas.measureText(a).width)[0]||"";
      } else if (node instanceof HTMLInputElement) text=node.value||node.placeholder;
      else if (parseFloat(font.fontSize) > 0) text=node.innerText.trim();
      if (textCanvas.measureText(text).width > width+4) issues.push("truncated text: "+name(node)+" (“"+text+"”) width "+width);
    }
    const dataRun = document.getElementById("run-switcher");
    if (!dataRun?.value) issues.push("data run missing");
    const labels=[...dataRun.options].map(o=>o.text.trim());
    if (new Set(labels).size!==labels.length) issues.push("duplicate data run labels: "+labels.join(" / "));
    if (document.getElementById("active-run-label")) issues.push("duplicate active run pill");
    if (fields.some(n=>n.id==="end-locality") && document.querySelector("#end-locality option").textContent!=="Choose destination") {
      issues.push("destination placeholder missing");
    }
    return issues;
  });
  assert.deepEqual(defects,[],label);
}

async function waitMap(page, choice) {
  try {
    await until(page, choice => {
      const stage=document.querySelector(".spatial-viewport");
      return stage?.dataset.mapEngine==="maplibre" && stage.dataset.mapStyle===choice &&
        stage.dataset.mapTiles==="ready" && Boolean(window.verifiedMap?.getSource("flood-depth"));
    }, choice);
  } catch (error) {
    const details=await page.evaluate(()=>{
      const stage=document.querySelector(".spatial-viewport"), map=window.verifiedMap;
      return {current:{...stage.dataset},select:document.getElementById("map-backdrop").value,
        note:document.getElementById("tile-status").textContent,loaded:map?.loaded(),hasDepth:!!map?.getSource("flood-depth"),
        diagnostics:window.mapDiagnostics};
    });
    throw Error("basemap "+choice+" "+JSON.stringify(details),{cause:error});
  }
  const health = await page.evaluate(choice => {
    const map=window.verifiedMap;
    const vector=["liberty","positron","dark"].includes(choice);
    const style=map.getStyle();
    const layers=style.layers.map(layer=>layer.id);
    const depth=layers.indexOf("flood-depth");
    const firstLabel=style.layers.find(layer=>layer.type==="symbol" && !layer.id.startsWith("flood-"));
    return {type:map.getSource(vector ? "openmaptiles" : "basemap")?.type,
      basemapLabelsAbove:!vector || (firstLabel && depth>=0 && depth<layers.indexOf(firstLabel.id)),
      nativeFeaturesAbove:["flood-route-case","flood-shortest","flood-detour","flood-points","flood-pin-shadow","flood-badges"]
        .every(id=>layers.indexOf(id)>depth),
      casing:map.getPaintProperty("flood-route-case","line-color"),
      visibleAttribution:choice!=="osm" || document.querySelector(".native-map .maplibregl-ctrl-attrib-inner")?.checkVisibility(),
      building:choice!=="liberty" || style.layers.some(layer=>layer.type==="fill-extrusion" && layer.source==="openmaptiles"),
      collision:map.getLayoutProperty("flood-labels","text-allow-overlap"), width:map.getCanvas().width,
    };
  },choice);
  assert.equal(health.type,["satellite","osm"].includes(choice)?"raster":"vector");
  assert.ok(health.basemapLabelsAbove && health.nativeFeaturesAbove,"flood and symbol layer order");
  assert.equal(health.casing,"#ffffff");
  assert.equal(health.collision,false);
  assert.ok(health.building && health.visibleAttribution && health.width>0,"map canvas, building layer, or attribution is missing");
}

async function setTheme(page, theme) {
  const actual=await page.$eval("html",node=>node.dataset.theme);
  if (actual!==theme) await click(page,"#theme-toggle");
  await until(page,theme=>document.documentElement.dataset.theme===theme &&
    document.getElementById("theme-toggle").getAttribute("aria-pressed")===String(theme==="dark"),theme);
  if (actual!==theme) {
    assert.equal(await page.evaluate(()=>localStorage.getItem("ufn-theme")),theme);
  }
}

async function selectBasemap(page, mode) {
  await page.select("#map-backdrop",mode);
  if(mode==="terrain") {
    await until(page,()=>document.querySelector(".spatial-viewport").dataset.mapStyle==="terrain" &&
      window.verifiedMap?.getSource("local-terrain") && window.verifiedMap.getSource("flood-depth"));
  } else await waitMap(page,mode);
}

async function basemapChecks(page, theme, osmHits) {
  const other=theme==="dark" ? "light" : "dark";
  await click(page,"#spatial-layers summary");
  assert.deepEqual(await page.$eval("#map-backdrop",s=>Array.from(s.options).map(o=>[o.value,o.text])),[
    ["liberty","Streets"],["osm","Classic OSM"],["satellite","Satellite"],
    ["positron","Minimal Light"],["dark","Dark Command"],["terrain","Offline Terrain"],
  ]);
  assert.equal(await page.$eval("#flood-opacity",s=>s.value),"72");
  assert.equal(await page.evaluate(()=>window.verifiedMap.getPaintProperty("flood-depth","raster-opacity")),.72);
  const before=osmHits();
  for (const option of ["osm","satellite","terrain"]) {
    await selectBasemap(page,option);
    const sample=()=>page.evaluate(()=>{
      const canvas=window.verifiedMap.getSource("local-terrain").getCanvas();
      return Array.from(canvas.getContext("2d").getImageData(0,0,1,1).data);
    });
    const terrainBefore=option==="terrain" ? await sample() : null;
    await setTheme(page,other);
    assert.equal(await page.$eval("#map-backdrop",s=>s.value),option,"explicit basemap choice changed");
    if (terrainBefore) { await sleep(200); assert.notDeepEqual(await sample(),terrainBefore,"terrain palette stayed unchanged"); }
    await setTheme(page,theme);
    assert.equal(await page.$eval("#map-backdrop",s=>s.value),option);
  }
  assert.ok(osmHits()>before,"Classic OSM did not request a raster tile");
  await setTheme(page,"light");
  await selectBasemap(page,"positron");
  await setTheme(page,"dark");
  await waitMap(page,"dark");
  await setTheme(page,"light");
  await waitMap(page,"liberty");
  await setTheme(page,theme);
  await waitMap(page,baseName(theme));
  if (await page.$eval("#spatial-layers",d=>d.open)) await click(page,"#spatial-layers summary");
}

async function chartCheck(page, city, theme) {
  await click(page,"#citizen-tab-1");
  const chart = city ? "#city-depth-chart" : "#depth-chart";
  if (city) {
    const place = await page.$eval("#location-picker",s=>s.options[1]?.value);
    assert.ok(place,"no named city location");
    await page.select("#location-picker",place);
  }
  await show(page,chart+" svg");
  const colors=await page.evaluate(({chart,city})=>{
    const svg=document.querySelector(chart+" svg");
    const rgb=css=>css.match(/[\d.]+/g).slice(0,3).map(Number);
    const luminance=rgb=>rgb.map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4)
      .reduce((sum,x,i)=>sum+x*[.2126,.7152,.0722][i],0);
    const ratio=(a,b)=>{
      const [x,y]=[luminance(rgb(a)),luminance(rgb(b))].sort((m,n)=>n-m);
      return (x+.05)/(y+.05);
    };
    const bg=getComputedStyle(svg.closest(".city-selection,.workspace-card")).backgroundColor;
    const text=getComputedStyle(svg.querySelector("text")).fill;
    const axis=getComputedStyle(svg.querySelector(city?"path":".chart-axis")).stroke;
    const line=getComputedStyle(svg.querySelector(city?"path + path":".depth-line")).stroke;
    const threshold=city?axis:getComputedStyle(svg.querySelector(".chart-threshold")).stroke;
    return {bg,text,contrast:[ratio(text,bg),ratio(axis,bg),ratio(line,bg),ratio(threshold,bg)]};
  },{chart,city});
  assert.ok(colors.contrast[0]>=4.5 && colors.contrast.slice(1).every(x=>x>=3),"low chart contrast in "+theme+" "+JSON.stringify(colors));
  await click(page,"#citizen-tab-0");
}

async function microThemeCheck(page) {
  await click(page,"#citizen-tab-1");
  await click(page,"#open-micro");
  await show(page,"#micro-canvas");
  await until(page,()=>document.getElementById("micro-comparison").textContent.includes("Micro Peak"));
  await sleep(80);
  const dark=await page.$eval("#micro-canvas",canvas=>canvas.toDataURL());
  // The theme control is outside the modal. Invoke it here to exercise repainting while open.
  await page.$eval("#theme-toggle",button=>button.click());
  await until(page,dark=>document.getElementById("micro-canvas").toDataURL()!==dark,dark);
  assert.equal(await page.$eval("html",node=>node.dataset.theme),"light");
  await page.$eval("#theme-toggle",button=>button.click());
  await page.keyboard.press("Escape");
  await page.waitForSelector("#micro-dialog",{hidden:true});
  await waitMap(page,"dark");
  await click(page,"#citizen-tab-0");
}

async function printCheck(page, city) {
  await click(page,"[data-mode=municipal]");
  await click(page,"#municipal-tab-2");
  await click(page,city?"#city-sitrep":"#view-dispatch");
  const dialog=city?"#city-sitrep-dialog":"#dispatch-dialog";
  await show(page,dialog);
  await page.emulateMediaType("print");
  try {
    const paper=await page.$eval(dialog,d=>[getComputedStyle(d).backgroundColor,getComputedStyle(d).color]);
    assert.equal(paper[0],"rgb(255, 255, 255)");
    assert.match(paper[1],/^rgb\((?:0|17), (?:0|17), (?:0|17)\)$/);
  } finally { await page.emulateMediaType("screen"); }
  await page.keyboard.press("Escape");
  await click(page,"[data-mode=citizen]");
}

async function layerChange(page,id,city) {
  const digest = () => page.evaluate(() => {
    const canvas=window.verifiedMap.getSource("flood-depth").getCanvas();
    const data=canvas.getContext("2d").getImageData(0,0,canvas.width,canvas.height).data;
    let hash=2166136261;
    for (const byte of data) hash=Math.imul(hash^byte,16777619);
    return String(hash);
  });
  const first=await digest();
  const frame=city ? "#city-time" : "#timeline";
  await page.$eval(frame,node=>{
    node.value=Number(node.value)===0 ? node.max : node.min;
    node.dispatchEvent(new Event("input",{bubbles:true}));
  });
  const deadline=Date.now()+6000;
  while (Date.now()<deadline && await digest()===first) await sleep(55);
  assert.notEqual(await digest(),first,id+" did not send a new flood frame to the canvas source");
  await page.$eval(frame,node=>{node.value=node.max;node.dispatchEvent(new Event("input",{bubbles:true}));});
  if (city) await until(page,()=>!document.getElementById("city-map-status").textContent);
  await click(page,"#spatial-layers summary");
  await click(page,"#flood-render button:last-child");
  await page.$eval("#flood-opacity",node=>{node.value="65";node.dispatchEvent(new Event("input",{bubbles:true}));});
  await until(page,()=>window.verifiedMap.getPaintProperty("flood-depth","raster-resampling")==="nearest" &&
    window.verifiedMap.getPaintProperty("flood-depth","raster-opacity")===.65);
  await click(page,"#spatial-layers summary");
  await click(page,"[data-mode=municipal]");
  await layout(page,"Municipal workspace");
  await click(page,"#municipal-tab-1");
  await click(page,city?"#cloudburst":"#whatif-rain + .ui-presets button:last-child");
  const [response] = await transit(page,"/simulate",()=>click(page,city?"#run-city-sim":"#run-whatif"));
  const sim = await response.json();
  assert.equal(sim.rainfall_multiplier ?? sim.parameters?.rainfall_multiplier,2);
  await show(page,"#quick-impact");
  if (city) await until(page,()=>!document.getElementById("city-map-status").textContent && !document.getElementById("city-sim-comparison").hidden);
  const before = await digest();
  await click(page,"#quick-impact");
  await until(page,()=>document.querySelector(".ui-map-legend").textContent.includes("Δ Impact"));
  const deadline2=Date.now()+6000;
  while (Date.now()<deadline2 && await digest()===before) await sleep(55);
  assert.notEqual(await digest(),before,"What-if delta did not update the flood canvas");
}

async function checkScenarioControls(page, route) {
  const city = route.startsWith("/cities/");
  const tide = /\/(mumbai|kurla)\/$/.test(route);
  const controls = city ? "#city-boundary-forcing" : "#pilot-boundary-forcing";
  await show(page, controls + " input[type=range]");
  const highPreset = controls + (tide ? " .ui-presets button:last-child" : " .ui-presets button:nth-child(3)");
  await click(page, highPreset);
  assert.match(await page.$eval(controls + " output", node=>node.textContent),
    tide ? /4\.8 m/ : /45,000 cusecs|35,000 cusecs/);
  if (tide) await show(page, controls + " .risk-badge");
  if (city) return;
  await show(page, "#find-optimal-pumps");
  if (route === "/pilots/kurla/") {
    await page.select("#whatif-auto-count", "1");
    const [response] = await transit(page,"/optimize-pumps",()=>click(page,"#find-optimal-pumps"));
    const plan = await response.json();
    assert.equal(plan.requested_pump_count,1);
    assert.equal(plan.boundary_forcing.tidal_lock,true);
  }
  const box = await page.$eval(".pipe-import", region=>{
    const rect=region.getBoundingClientRect();
    const items=Array.from(region.querySelectorAll("a,button")).map(node=>node.getBoundingClientRect());
    return {
      outside:items.some(item=>item.left < rect.left-1 || item.right > rect.right+1 || item.width<=0),
      overlap:items.some((a,i)=>items.slice(i+1).some(b=>Math.min(a.right,b.right)-Math.max(a.left,b.left)>1 &&
        Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)>1)),
    };
  });
  assert.deepEqual(box,{outside:false,overlap:false},"pipe import controls overlap or clip");
  const drop = async (text, name) => {
    await page.evaluate(({text,name})=>{
      const payload=new DataTransfer();
      payload.items.add(new File([text],name,{type:"application/json"}));
      document.querySelector("#pipe-drop").dispatchEvent(new DragEvent("drop",{bubbles:true,dataTransfer:payload}));
    }, {text,name});
  };
  await drop("{","invalid.json");
  await show(page,"#pipe-error");
  const template = await page.$eval("#pipe-template-geojson",async anchor=>{
    const response=await fetch(anchor.href);
    if (!response.ok) throw new Error("Pipe template was unavailable.");
    const document=await response.json();
    document.features.find(feature=>feature.geometry.type==="Point").properties.inlet_l_per_s=1;
    return {document, header:response.headers.get("Content-Disposition")};
  });
  assert.match(template.header,/^attachment; filename=".+_pipe_template\.geojson"$/);
  const [response] = await transit(page,"/simulate",()=>drop(JSON.stringify(template.document),"modified.geojson"));
  const sim = await response.json();
  assert.equal(sim.custom_network_summary.source_format,"geojson");
  assert.equal(sim.custom_network_overlay.inlets[0].inlet_lps,1);
  assert.ok(sim.sim_id && sim.water_balance.max_abs_frame_error_litres < 1e-6);
  assert.ok(Object.hasOwn(sim.impact,"peak_depth_delta_cm"));
  await until(page,()=>document.querySelector("#pipe-summary:not([hidden])")?.textContent.includes("Custom GIS network loaded"));
  assert.ok(await page.$eval("#show-drains",item=>item.checked));
  await show(page,"#quick-impact");
  await layout(page,"Municipal GIS with the imported network");
}

async function checkImergReplay(page, route) {
  await Promise.all([page.waitForNavigation({waitUntil:"domcontentloaded"}),page.select("#run-switcher","imerg_monsoon")]);
  try {
    await until(page,()=>document.querySelector("#run-switcher:not(:disabled)")?.value==="imerg_monsoon");
    await layout(page,"IMERG Monsoon Deluge");
    const result = await page.evaluate(async route=>{
      if (route==="/") {
        const response=await fetch("/api/v1/cities");
        return (await response.json()).cities;
      }
      const pilot = route.startsWith("/pilots/");
      if (pilot) {
        const state = JSON.parse(document.getElementById("replay-data").textContent);
        return {source:state.rainfall_source, time:state.start};
      }
      const response=await fetch(route+"api/v1/overview");
      if (!response.ok) throw new Error("Could not load the Whole-City IMERG frame.");
      const state=await response.json();
      return {source:state.rainfall_source?.name, time:state.valid_time_utc};
    }, route);
    if (route==="/") {
      assert.match(result.mumbai.valid_time_utc,/^2024-07-07T/);
      assert.match(result.pune.valid_time_utc,/^2024-07-25T/);
      assert.match(result.pcmc.valid_time_utc,/^2024-07-25T/);
    } else {
      assert.match(result.source ?? "",/NASA GPM IMERG Final V07/);
      const expected = /\/(mumbai|kurla)\/$/.test(route) ? "2024-07-07" :
        route.startsWith("/pilots/") ? "2024-07-24" : "2024-07-25";
      assert.match(result.time ?? "",new RegExp("^" + expected + "T"));
      if (route.startsWith("/cities/")) {
        await until(page,()=>document.getElementById("city-provenance").textContent.includes("NASA GPM IMERG Final V07"));
      }
    }
    await click(page,"#open-audit");
    await until(page,()=>[...document.querySelectorAll("#audit-content h3")]
      .some(node=>node.textContent==="Live Ensemble Summary"));
    const overflow = await page.$eval("#audit-dialog",dialog=>dialog.scrollWidth > dialog.clientWidth + 1);
    assert.equal(overflow,false,"audit dialog clips horizontally");
    await page.keyboard.press("Escape");
  } finally {
    await Promise.all([page.waitForNavigation({waitUntil:"domcontentloaded"}),page.select("#run-switcher","archive")]);
    await until(page,()=>document.querySelector("#run-switcher:not(:disabled)")?.value==="archive");
  }
}

async function run() {
  let browser;
  try {
    browser=await puppeteer.launch({
      headless:true, ...(process.env.CHROME_PATH ? {executablePath:process.env.CHROME_PATH} : {}),
      args:["--enable-unsafe-swiftshader","--disable-background-networking","--disable-sync","--no-first-run"]
    });
    const pages=[["Overview","/"], ["Mumbai","/cities/mumbai/"], ["Pune","/cities/pune/"], ["PCMC","/cities/pcmc/"],
      ["Kurla Lab","/pilots/kurla/"], ["Pune Lab","/pilots/pune/"], ["PCMC Lab","/pilots/pcmc/"]];
    for (const [width,height] of [[1280,800],[1440,900],[390,844]]) {
      if (widthOnly && width!==widthOnly) continue;
      const page=await browser.newPage();
      const errors=[], failedAssets=[], tileResponses=[];
      await page.setViewport({width,height,deviceScaleFactor:width===390 ? 3 : 1,isMobile:width===390,hasTouch:width===390});
      await page.evaluateOnNewDocument(()=>{
        window.__auditMap=map=>{window.verifiedMap=map;};
        window.mapDiagnostics=[];
        window.__auditMapError=error=>window.mapDiagnostics.push(String(error?.stack || error));
        const realFetch=window.fetch.bind(window);
        window.fetch=async(input, init)=>{
          const path = new URL(input.url ?? input, location.href).pathname;
          if (window.__auditSimulateRefresh && path==="/api/v1/runs/fetch-live") {
            window.__auditFetchRequested=true;
            return Response.json({live_fetch:{state:"fetching",message:"Fetching…"}});
          }
          const response=await realFetch(input,init);
          if (window.__auditFetchRequested && path==="/api/v1/runs" && response.ok) {
            const status=await response.json();
            return Response.json({...status,live_fetch:{state:"ready",message:"Live NOAA GFS is ready.",
              finished_at_utc:new Date().toISOString()}});
          }
          return response;
        };
      });
      let interceptedOsm=0;
      const network=await page.createCDPSession();
      await network.send("Fetch.enable",{patterns:[{urlPattern:"https://tile.openstreetmap.org/*",requestStage:"Request"}]});
      network.on("Fetch.requestPaused",event=>{
        ++interceptedOsm;
        network.send("Fetch.fulfillRequest",{requestId:event.requestId,responseCode:200,
          responseHeaders:[{name:"Content-Type",value:"image/png"},{name:"Access-Control-Allow-Origin",value:"*"},
            {name:"Cache-Control",value:"public, max-age=604800"}],body:osmTile}).catch(()=>{});
      });
      let tileBase=0, expectedTheme;
      page.on("response", response=>{
        const u=new URL(response.url());
        if (/\.(pbf|mvt|png|json)$/.test(u.pathname) || ["tiles.openfreemap.org","server.arcgisonline.com","cdn.jsdelivr.net"].includes(u.hostname)) {
          if (response.status()>=400) failedAssets.push(response.status()+" "+response.url());
          if (response.ok() && (/\/(planet\/|tile\/)/.test(u.pathname))) tileResponses.push(u.href);
        }
      });
      page.on("requestfailed",req=>{
        if (req.failure()?.errorText !== "net::ERR_ABORTED") failedAssets.push(req.url()+" "+req.failure()?.errorText);
      });
      page.on("pageerror",e=>errors.push(e.message));
      page.on("console",msg=>{if (msg.type()==="error") errors.push(msg.text());});
      for (const theme of ["light","dark"]) for (const [name,route] of pages) {
        if (only && route!==only) continue;
        const label=width+"×"+height+" "+theme+" "+name;
        try {
          errors.length=failedAssets.length=0;
          tileBase=tileResponses.length;
          await page.goto(addr+route,{waitUntil:"domcontentloaded",timeout:20000});
          await until(page,()=>document.querySelector("#run-switcher:not(:disabled)")?.options[0]?.text === "Jul 2024 Forecast (NOAA GFS)");
          if (expectedTheme) assert.equal(await page.$eval("html",node=>node.dataset.theme),expectedTheme,"theme lost during navigation");
          await setTheme(page,theme);
          expectedTheme=theme;
          await layout(page,label);
          if (route!=="/") {
            try { await waitMap(page,baseName(theme)); } catch (error) {
              const details = await page.evaluate(() => {
                const stage=document.querySelector(".spatial-viewport");
                const map=window.verifiedMap;
                return {stage:{...stage.dataset}, status:document.getElementById("tile-status").textContent,
                  source:!!map?.getSource("flood-depth"), loaded:map?.loaded(), styleLoaded:map?.isStyleLoaded(),
                  zoom:map?.getZoom(), diagnostics:window.mapDiagnostics};
              });
              throw Error("default basemap: "+JSON.stringify({error:error.message,details,tiles:tileResponses.slice(-10)}),{cause:error});
            }
            assert.ok(tileResponses.length>tileBase,"no confirmed basemap tile response");
            const frame=await page.$(".spatial-viewport");
            const box=await frame.boundingBox();
            const cursor={x:box.x+box.width*.47,y:box.y+box.height*.45};
            assert.ok(await page.evaluate(({x,y})=>document.elementFromPoint(x,y)?.closest(".native-map")?.className,cursor),
              "map canvas is blocked at the pan test point");
            await page.mouse.move(cursor.x,cursor.y);
            const zoom=await page.evaluate(()=>window.verifiedMap.getZoom());
            await page.mouse.wheel({deltaY:-140});
            await until(page,zoom=>window.verifiedMap.getZoom()>zoom+.03 && !window.verifiedMap.isMoving(),zoom);
            const origin=await page.evaluate(()=>window.verifiedMap.getCenter().toArray());
            await page.mouse.down();
            await page.mouse.move(box.x+box.width*.64,box.y+box.height*.50,{steps:18});
            await page.mouse.up();
            await until(page,origin=>!window.verifiedMap.isMoving() &&
              window.verifiedMap.getCenter().toArray().some((n,i)=>Math.abs(n-origin[i])>1e-5),origin);
            assert.equal(await page.evaluate(()=>window.verifiedMap.dragPan.isActive()),false,"pan stayed active");
            await click(page,"#zoom-reset");
            const city=route.startsWith("/cities/");
            if (route==="/cities/mumbai/") await basemapChecks(page,theme,()=>interceptedOsm);
            await chartCheck(page,city,theme);
            if (width===1280 && route==="/cities/mumbai/" && theme==="dark") await microThemeCheck(page);
            await layerChange(page,name,city);
            await checkScenarioControls(page,route);
            if (theme==="dark" && (route==="/cities/mumbai/" || route==="/pilots/kurla/")) await printCheck(page,city);
            await click(page,"[data-mode=citizen]");
            await page.evaluate(()=>window.scrollTo(0,0));
          }
          await until(page,()=>document.querySelector("#fetch-live:not(:disabled)"));
          await page.evaluate(()=>{window.__auditSimulateRefresh=true;});
          await click(page,"#fetch-live");
          await until(page,()=>document.querySelector("#ui-toast:not([hidden])")?.textContent.includes("Live NOAA GFS is ready."));
          assert.equal(await page.evaluate(()=>window.__auditFetchRequested),true,"simulated fetch never started");
          await layout(page,label+" after live refresh");
          if (route==="/") {
            await page.waitForSelector("#ui-toast",{hidden:true,timeout:4500});
          } else {
            await click(page,"#ui-toast button");
            assert.equal(await page.$eval("#ui-toast",n=>n.hidden),true);
          }
          if ((route==="/cities/mumbai/" || route==="/pilots/kurla/") &&
              await page.$eval("#run-switcher",s=>Array.from(s.options).some(o=>o.value==="live"))) {
            await Promise.all([page.waitForNavigation({waitUntil:"domcontentloaded"}),page.select("#run-switcher","live")]);
            await until(page,()=>document.querySelector("#run-switcher").selectedOptions[0]?.text.startsWith("Live GFS"));
            await layout(page,label+" with live forecast selected");
            const savedEnsemble = await page.evaluate(async()=>{
              const audit = await (await fetch("/api/v1/validation")).json();
              return audit.ensemble_for_active_run && audit.ensemble_summary;
            });
            if (savedEnsemble) {
              await click(page,"#open-audit");
              await until(page, count=>[...document.querySelectorAll("#audit-content section")].some(section=>
                section.querySelector("h3")?.textContent==="Live Ensemble Summary" &&
                section.querySelectorAll("tbody tr").length===count), Object.keys(savedEnsemble.locations).length);
              await page.keyboard.press("Escape");
            }
            await Promise.all([page.waitForNavigation({waitUntil:"domcontentloaded"}),page.select("#run-switcher","archive")]);
            await until(page,()=>document.querySelector("#run-switcher:not(:disabled)")?.value==="archive");
          }
          await checkImergReplay(page,route);
          assert.deepEqual(errors,[],"console/JS errors");
          assert.deepEqual(failedAssets,[],"failed assets");
          ++passes;
          console.log("PASS "+label);
        } catch (error) {
          failures.push(label);
          expectedTheme=undefined;
          console.error("FAIL "+label+"\n"+(error.stack||error)+"\n"+JSON.stringify({errors,failedAssets}));
        }
      }
      await page.close();
    }
    if (!only) {
      const fallback=await browser.newPage();
      const errors=[];
      fallback.on("pageerror",e=>errors.push(e.message));
      fallback.on("console",m=>{if(m.type()==="error")errors.push(m.text());});
      await fallback.evaluateOnNewDocument(()=>{
        const get=HTMLCanvasElement.prototype.getContext;
        HTMLCanvasElement.prototype.getContext=function(type,...rest){return type.startsWith("webgl") ? null : get.call(this,type,...rest);};
      });
      await fallback.goto(addr+"/pilots/kurla/");
      await until(fallback,()=>document.querySelector(".spatial-viewport")?.dataset.mapEngine==="canvas" &&
        document.getElementById("map-backdrop").value==="terrain");
      await click(fallback,"#zoom-in");
      await until(fallback,()=>parseFloat(document.getElementById("zoom-level").textContent)>1.2);
      assert.deepEqual(errors,[]);
      console.log("PASS WebGL2-disabled terrain fallback");
      await fallback.close();

      const offline=await browser.newPage();
      const requests=[], offlineErrors=[];
      offline.on("request",r=>{if(/^https?:/.test(r.url()))requests.push(r.url());});
      offline.on("pageerror",e=>offlineErrors.push(e.message));
      offline.on("console",m=>{if(m.type()==="error")offlineErrors.push(m.text());});
      await offline.setOfflineMode(true);
      await offline.goto(pathToFileURL(file).href);
      await show(offline,"#map");
      await click(offline,'#timeline-ticks [data-frame="5"]');
      const screenshot=()=>offline.$eval("#map",canvas=>canvas.toDataURL());
      const light=await screenshot();
      await setTheme(offline,"dark");
      await until(offline,light=>document.getElementById("map").toDataURL()!==light,light);
      await setTheme(offline,"light");
      assert.deepEqual(requests,[]);
      assert.deepEqual(offlineErrors,[]);
      console.log("PASS standalone offline export in Light and Dark, zero network requests");
    }
  } finally { await browser?.close(); }
  console.log(passes+" viewport/page checks passed; "+failures.length+" failed");
  if (failures.length) process.exitCode=1;
}
run().catch(error=>{console.error(error);process.exitCode=1;});
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", help="Run one page path, such as /cities/mumbai/")
    parser.add_argument("--width", type=int, choices=(1280, 1440, 390))
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    os.chdir(root)
    env = os.environ.copy()
    mac = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    if mac.is_file():
        env.setdefault("CHROME_PATH", str(mac))
    with TemporaryDirectory(prefix="flood-layout-") as temporary:
        scratch = Path(temporary)
        export = scratch / "offline.html"
        subprocess.run([sys.executable, "-m", "pravah.server.replay_map", "--output", export], check=True)
        with (scratch / "demo.log").open("w", encoding="utf8") as log, subprocess.Popen(
            [sys.executable, "demo.py", "--default-run", "archive", "--fresh-db",
             "--reports-db", scratch / "reports.sqlite3", "--port", "0"],
            stdout=subprocess.PIPE, stderr=log, text=True,
        ) as demo:
            try:
                for line in demo.stdout:
                    match = re.search(r"http://127\.0\.0\.1:\d+", line)
                    if match:
                        env["FLOOD_LAYOUT_AUDIT"] = json.dumps(
                            {"addr": match[0], "file": str(export), "only": args.only, "widthOnly": args.width})
                        break
                else:
                    raise RuntimeError(scratch.joinpath("demo.log").read_text())
                return subprocess.run(["node", "-"], input=BROWSER_TEST, text=True, env=env).returncode
            finally:
                demo.terminate()


if __name__ == "__main__":
    sys.exit(main())

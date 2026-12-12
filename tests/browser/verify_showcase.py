#!/usr/bin/env python3
"""Run the focused Sprint 13 Chrome checks with an isolated demo database."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory


BROWSER_TEST = r"""
const assert = require("node:assert/strict");
const {pathToFileURL} = require("node:url");
const puppeteer = require("puppeteer");
const {origin, offline} = JSON.parse(process.env.FLOOD_SHOWCASE_AUDIT);
const wait = (page,condition,...args) => page.waitForFunction(condition,{timeout:30000},...args);
const visible = (page,selector) => page.waitForSelector(selector,{visible:true});
async function click(page,selector) {
  await visible(page,selector);
  await page.click(selector);
}

function errorsOn(page) {
  const errors = [];
  page.on("pageerror", error=>errors.push(error.message));
  page.on("console", message=>{ if (message.type()==="error") errors.push(message.text()); });
  return errors;
}

async function noOverlap(page) {
  const issues = await page.evaluate(()=>{
    const shown = selector => [...document.querySelectorAll(selector)].filter(node=>node.checkVisibility());
    const rect = node => node.getBoundingClientRect();
    const intersects = (a,b) => Math.min(a.right,b.right)-Math.max(a.left,b.left) > 1 &&
      Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top) > 1;
    const labels = node=>node.id || node.textContent.trim();
    const toolbar = shown(".masthead :is(.brand,nav a,button,select)");
    const card = document.getElementById("presenter-card");
    const tests = [];
    for (const [index,node] of toolbar.entries()) {
      if (rect(node).right > innerWidth + 1 || rect(node).left < -1 || node.scrollWidth > node.clientWidth + 4)
        tests.push("Clipped toolbar control " + labels(node));
      for (const other of toolbar.slice(index+1)) {
        if (intersects(rect(node),rect(other))) tests.push(labels(node)+" overlaps "+labels(other));
      }
    }
    if (document.documentElement.scrollWidth > innerWidth + 1) tests.push("Page clips horizontally");
    if (card) {
      const box = rect(card);
      if (box.left < -1 || box.right > innerWidth + 1 || card.scrollWidth > card.clientWidth + 2)
        tests.push("Presenter card clips horizontally");
      const avoid = card.closest("dialog") ? "#audit-tabs .ui-tabs" :
        ".ui-timeline-dock,.spatial-sidebar,.ui-map-controls,#sidebar-toggle";
      for (const other of shown(avoid)) {
        if (intersects(box,rect(other))) tests.push("Presenter card overlaps "+labels(other));
      }
      const controls = shown("#presenter-card button");
      for (const [index,node] of controls.entries()) {
        for (const other of controls.slice(index+1)) {
          if (intersects(rect(node),rect(other))) tests.push(labels(node)+" overlaps "+labels(other));
        }
      }
    }
    const dock=document.querySelector(".ui-timeline-dock");
    if (dock?.checkVisibility()) {
      for (const attribution of shown(".maplibregl-ctrl-attrib,.ui-map-attribution")) {
        if (intersects(rect(dock),rect(attribution))) tests.push("Timeline dock overlaps map attribution");
      }
    }
    const chips=shown(".departure-chips button");
    if (chips.some(node=>node.scrollWidth > node.clientWidth + 2)) tests.push("A departure chip clips");
    return tests;
  });
  assert.deepEqual(issues,[]);
}

async function checkOverview(page) {
  const {layout, fits, flooded, run} = await page.evaluate(()=>{
    const headerRect = document.querySelector("body > header").getBoundingClientRect();
    const mainRect = document.querySelector("body > main").getBoundingClientRect();
    const cards = [...document.querySelectorAll("#regional-metrics .kpi")];
    return {
      layout:{headerWidth:headerRect.width, headerBottom:headerRect.bottom, mainTop:mainRect.top,
        mainWidth:mainRect.width, viewport:window.innerWidth},
      fits:cards.map(card=>{
        const el = card.querySelector(".kpi-value");
        const text = document.createRange();
        text.selectNodeContents(el);
        const right = card.getBoundingClientRect().right + 1;
        return el.getBoundingClientRect().right <= right && text.getBoundingClientRect().right <= right;
      }),
      flooded:Number.parseFloat(cards[1]?.querySelector(".kpi-value").textContent),
      run:document.querySelector("#run-switcher").value,
    };
  });
  assert.ok(layout.headerWidth >= layout.viewport - 2 && layout.mainTop >= layout.headerBottom - 2 &&
    layout.mainWidth >= 960, "Overview navbar and main should stack at full width: " + JSON.stringify(layout));
  assert.deepEqual(fits,[true,true,true,true],"All four KPI values should fit inside their cards");
  assert.equal(run,"imerg_monsoon");
  assert.ok(flooded > 0,"The IMERG overview should show non-zero flooded area");
}

async function checkForStep(page, step) {
  await wait(page,n=>document.querySelector(".presenter-count")?.textContent==="Step "+n+" / 5",step);
}

const advance = async (page,navigate) => {
  const next = ".presenter-actions button:nth-child(3):not(:disabled)";
  await visible(page,next);
  if (navigate) await Promise.all([page.waitForNavigation({waitUntil:"domcontentloaded"}),click(page,next)]);
  else await click(page,next);
};

async function camera(page, expectedStyle) {
  await wait(page,style=>window.testMap?.getSource("flood-depth") &&
    document.querySelector(".spatial-viewport").dataset.mapStyle===style &&
    document.querySelector(".spatial-viewport").dataset.mapTiles==="ready", expectedStyle);
}

async function pitch(page, value) {
  await wait(page, expected=>window.testMap && !window.testMap.isMoving() &&
    Math.abs(window.testMap.getPitch()-expected)<.1 &&
    Math.abs(window.testMap.getBearing()-(expected ? -18 : 0))<.1, value);
}

async function pixelsOnMap(page, label) {
  const clip = await page.$eval(".spatial-viewport",node=>{
    const {left,top,width,height} = node.getBoundingClientRect();
    return {x:Math.floor(left+width*.24),y:Math.floor(top+height*.30),
      width:Math.floor(width*.52),height:Math.floor(height*.36)};
  });
  const png = await page.screenshot({encoding:"base64",clip});
  const pixels = await page.evaluate(async png=>{
    const image = new Image();
    image.src = "data:image/png;base64," + png;
    await image.decode();
    const canvas = document.createElement("canvas");
    canvas.width = 128;
    canvas.height = 96;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(image,0,0,canvas.width,canvas.height);
    const bytes = ctx.getImageData(0,0,canvas.width,canvas.height).data;
    const colors = new Set(), sums = [0,0,0], squares = [0,0,0];
    for (let i=0;i<bytes.length;i+=4) {
      colors.add(((bytes[i]>>3)<<10) | ((bytes[i+1]>>3)<<5) | (bytes[i+2]>>3));
      for (let channel=0;channel<3;channel++) {
        const value=bytes[i+channel];
        sums[channel]+=value;
        squares[channel]+=value*value;
      }
    }
    const count = bytes.length/4;
    const variance = squares.reduce((total, square, channel)=>total+square/count-(sums[channel]/count)**2,0)/3;
    return {colors:colors.size, variance:Number(variance.toFixed(2))};
  }, png);
  assert.ok(pixels.colors >= 15 && pixels.variance >= 9,
    label+" looks blank in the center of the viewport: "+JSON.stringify(pixels));
  console.log("PASS "+label+" map pixels · "+pixels.colors+" quantized colors · variance "+pixels.variance);
}

async function checkPeakFrame(page) {
  const result = await page.evaluate(()=>{
    const data = JSON.parse(document.querySelector("#replay-data").textContent);
    const peaks = data.frames.map(frame=>Math.max(...frame.depth_cm));
    const index = Number(document.querySelector("#timeline").value);
    return {index, lastPeak:peaks.lastIndexOf(Math.max(...peaks)), depth:peaks[index], label:document.querySelector("#current-time").textContent};
  });
  assert.equal(result.index,result.lastPeak,"Street Lab should open at peak flooding");
  assert.ok(result.depth > 0);
  return result;
}

async function waitForTourAction(page, text) {
  await wait(page,text=>document.querySelector(".presenter-replay:not(:disabled)") &&
    document.querySelector("#presenter-status")?.textContent.includes(text),text);
}


// Read real provider tile bodies once per audit. Chromium sometimes stalls these
// responses after receiving HTTP 200. The delayed-tile case below leaves them stalled on purpose.
const tileBodies = new Map();
async function forwardVectorTiles(page) {
  const network = await page.createCDPSession();
  await network.send("Fetch.enable",{patterns:[{
    urlPattern:"https://tiles.openfreemap.org/planet/*.pbf",requestStage:"Request",
  }]});
  network.on("Fetch.requestPaused",async ({requestId,request})=>{
    if (!tileBodies.has(request.url)) tileBodies.set(request.url,(async ()=>{
      const response = await fetch(request.url,{signal:AbortSignal.timeout(7000)});
      if (!response.ok) throw new Error("OpenFreeMap tile HTTP "+response.status);
      return Buffer.from(await response.arrayBuffer()).toString("base64");
    })());
    try {
      const body = await tileBodies.get(request.url);
      await network.send("Fetch.fulfillRequest",{requestId,responseCode:200,body,responseHeaders:[
        {name:"Content-Type",value:"application/vnd.mapbox-vector-tile"},
        {name:"Access-Control-Allow-Origin",value:"*"},
      ]});
    } catch {
      tileBodies.delete(request.url);
      await network.send("Fetch.continueRequest",{requestId}).catch(()=>{});
    }
  });
}

async function run() {
  const browser = await puppeteer.launch({headless:true, ...(process.env.CHROME_PATH ? {executablePath:process.env.CHROME_PATH} : {}),
    args:["--enable-unsafe-swiftshader","--disable-background-networking","--disable-sync","--no-first-run"]});
  try {
    for (const [width,height] of [[1280,800],[1440,900]]) {
      const context = await browser.createBrowserContext();
      const page = await context.newPage();
      const errors = errorsOn(page);
      await forwardVectorTiles(page);
      await page.setViewport({width,height});
      await page.evaluateOnNewDocument(()=>{ window.__auditMap = map => { window.testMap = map; }; });
      await page.goto(origin+(width===1280 ? "/" : "/?tour=1"),{waitUntil:"domcontentloaded"});
      await wait(page,()=>document.querySelector("#run-switcher:not(:disabled)")?.value==="imerg_monsoon");
      await wait(page,()=>document.querySelectorAll(".overview-card[data-tier] .overview-area-bar").length===3);
      const runs = await page.$$eval("#run-switcher option",options=>options.map(option=>option.value));
      assert.ok(runs.includes("archive"));
      if (width===1280) {
        await checkOverview(page);
        await click(page,"#demo-tour");
      }
      await checkForStep(page,1);
      if (width===1280) await checkOverview(page);
      await wait(page,()=>document.querySelector("#city-command-cards").classList.contains("showcase-highlight"));
      assert.equal(await page.$eval(".presenter-replay",node=>node.textContent),"Replay Step");
      await noOverlap(page);
      console.log("PASS "+width+"×"+height+" IMERG overview and Step 1");

      const [route] = await Promise.all([
        page.waitForResponse(response=>response.ok() &&
          new URL(response.url()).pathname==="/cities/pune/api/v1/routes"), advance(page,true),
      ]);
      await checkForStep(page,2);
      assert.equal(new URL(page.url()).pathname,"/cities/pune/");
      await camera(page,"liberty");
      await pixelsOnMap(page,"Pune Whole-City");
      await click(page,"#zoom-3d");
      await pitch(page,48);
      assert.equal(await page.$eval("#zoom-3d",node=>node.ariaPressed),"true");
      await click(page,"#zoom-3d");
      await pitch(page,0);
      await click(page,"#zoom-3d");
      await pitch(page,48);
      await click(page,"#zoom-reset");
      await pitch(page,0);

      const trip = await route.json();
      assert.equal(trip.shortest.vehicle,"two_wheeler");
      assert.ok(trip.alternative && !trip.same_path);
      await visible(page,"#route-departures button:nth-child(6)");
      assert.equal(await page.$$eval("#route-departures button",buttons=>buttons.length),6);
      assert.ok(await page.$eval("#route-departures .departure-best",node=>node.textContent.includes("IST")));
      await click(page,"#route-departures button:nth-child(2)");
      await wait(page,()=>document.getElementById("city-time").value==="1");
      await noOverlap(page);
      console.log("PASS Pune 3D/reset, Deccan → Aundh detour and six departure chips");

      const [zoom] = await Promise.all([
        page.waitForResponse(response=>response.ok() &&
          new URL(response.url()).pathname.endsWith("/micro-zoom")), advance(page,false),
      ]);
      await checkForStep(page,3);
      const patch = await zoom.json();
      assert.equal(patch.rows,30);
      assert.match(patch.label,/Baner/i);
      await visible(page,"#micro-dialog[open] #micro-content");
      await visible(page,"#micro-dialog[open] #presenter-card");
      await noOverlap(page);
      console.log("PASS Baner 30 m zoom · "+patch.compute_ms.toFixed(1)+" ms");

      const [pumps] = await Promise.all([
        page.waitForResponse(response=>response.ok() &&
          new URL(response.url()).pathname.endsWith("/optimize-pumps")), advance(page,true),
      ]);
      await checkForStep(page,4);
      assert.equal(new URL(page.url()).pathname,"/pilots/kurla/");
      await camera(page,"liberty");
      await pixelsOnMap(page,"Kurla Street Lab");
      await wait(page,()=>document.querySelector('[data-mode="municipal"]').getAttribute("aria-pressed")==="true" &&
        document.getElementById("municipal-tab-1").getAttribute("aria-selected")==="true");
      assert.equal(await page.$eval("#zoom-level",node=>node.textContent),"1.0×");
      assert.match((await checkPeakFrame(page)).label,/05:00/);
      await noOverlap(page);
      await click(page,".maplibregl-ctrl-attrib-button");
      await noOverlap(page);
      await click(page,".maplibregl-ctrl-attrib-button");
      const plan = await pumps.json();
      assert.equal(plan.boundary_forcing.tidal_lock,true);
      assert.equal(plan.parameters.tide_level_m,4.8);
      assert.equal(plan.requested_pump_count,2);
      assert.equal(plan.recommended_pumps.length,2);
      assert.ok(plan.parameters.pumps.every(pump=>pump.capacity_l_per_s===300));
      await wait(page,()=>document.querySelector(".ui-map-legend")?.textContent.includes("Δ Impact"));
      await waitForTourAction(page,"2 pumps placed");
      await click(page,".presenter-actions button:nth-child(5)");
      await pitch(page,48);
      await camera(page,"dark");
      const layers = await page.evaluate(()=>{
        const layers=window.testMap.getStyle().layers;
        const flood=layers.findIndex(layer=>layer.id==="flood-depth");
        const labels=layers.findIndex(layer=>layer.type==="symbol" && !layer.id.startsWith("flood-"));
        return {order:flood>=0 && labels>flood,casing:window.testMap.getPaintProperty("flood-route-case","line-color")};
      });
      assert.deepEqual(layers,{order:true,casing:"#ffffff"});
      await noOverlap(page);
      console.log("PASS Kurla High-Tide Lock, "+plan.recommended_pumps.length+" pumps, Δ Impact and Dark + 3D · "+
        plan.compute_ms.toFixed(1)+" ms · "+plan.evaluations_run+" evaluations");

      await advance(page,false);
      await checkForStep(page,5);
      await visible(page,"#audit-dialog[open] #audit-architecture .architecture-diagram");
      await wait(page,()=>document.querySelectorAll("#audit-scorecard dd").length===8);
      assert.equal(await page.$eval("#audit-tab-1",node=>node.ariaSelected),"true");
      const score = await page.$$eval("#audit-scorecard dd",items=>items.map(item=>item.textContent));
      assert.match(score[0],/nodes/);
      assert.match(score[2],/ ms$/);
      assert.match(score[3],/ ms$/);
      assert.match(score[4],/ L$/);
      assert.match(score[7],/WGS84 GeoJSON/);
      await noOverlap(page);
      await click(page,"#audit-tab-0");
      await visible(page,"#audit-content .audit-section");
      await click(page,"#audit-tab-1");
      await click(page,".presenter-actions button:nth-child(4)");
      assert.equal(await page.$("#presenter-card"),null);
      await page.keyboard.press("Escape");
      await click(page,"#zoom-reset");
      await pitch(page,0);
      await click(page,"[data-mode=citizen]");
      const shortcuts = await page.$$eval(".route-shortcuts button",buttons=>buttons.map(button=>({
        underline:getComputedStyle(button).textDecorationLine,
        radius:parseFloat(getComputedStyle(button).borderTopLeftRadius),
      })));
      assert.ok(shortcuts.length===2 && shortcuts.every(button=>button.underline==="none" && button.radius>12));
      await Promise.all([
        page.waitForResponse(response=>response.ok() &&
          new URL(response.url()).pathname==="/pilots/kurla/api/v1/routes"), click(page,"#example-route"),
      ]);
      await visible(page,"#route-departures button:nth-child(6)");
      await click(page,"#route-departures button:nth-child(3)");
      await wait(page,()=>document.getElementById("timeline").value==="2");
      assert.deepEqual(errors,[]);
      console.log("PASS engineering audit, Kurla departure strip and zero console errors");
      const edges = await page.$eval("#audit-scorecard > div:first-child small",node=>node.textContent);
      console.log("Verified scorecard: "+score.slice(0,7).join(" | ")+" | "+edges);
      await context.close();
    }
    const slow = await browser.newPage();
    await slow.setViewport({width:1280,height:800});
    const network = await slow.createCDPSession();
    let delayed = 0;
    await network.send("Fetch.enable",{patterns:[{
      urlPattern:"https://tiles.openfreemap.org/planet/*.pbf",requestStage:"Request",
    }]});
    network.on("Fetch.requestPaused",()=>{ delayed++; });
    for (const [pilot,time] of [["kurla","05:00"],["pune","06:30"],["pcmc","06:30"]]) {
      const previous = delayed;
      await slow.goto(origin+"/pilots/"+pilot+"/",{waitUntil:"domcontentloaded"});
      await wait(slow,()=>document.querySelector(".spatial-viewport")?.dataset.mapEngine==="canvas" &&
        document.getElementById("tile-status").textContent.includes("Basemap slow"));
      const deadline=Date.now()+5000;
      while (delayed===previous && Date.now()<deadline) await new Promise(resolve=>setTimeout(resolve,40));
      assert.ok(delayed > previous,"Expected to hold vector tiles for "+pilot);
      assert.match((await checkPeakFrame(slow)).label,new RegExp(time));
      await pixelsOnMap(slow,pilot+" with delayed vector tiles");
    }
    await network.send("Fetch.disable");
    await slow.close();

    const page = await browser.newPage();
    const errors = errorsOn(page);
    const requests = [];
    page.on("request", request=>{if (/^(?:https?|wss?):/.test(request.url())) requests.push(request.url());});
    await page.goto(pathToFileURL(offline).href,{waitUntil:"load"});
    assert.ok(await page.$eval("#zoom-3d",node=>node.hidden));
    assert.ok(await page.$eval("#demo-tour",node=>node.hidden));
    await click(page,"#open-audit");
    await click(page,"#audit-tab-1");
    await visible(page,"#audit-architecture .architecture-diagram");
    await wait(page,()=>document.querySelectorAll("#audit-scorecard dd").length===8);
    assert.deepEqual(requests,[]);
    assert.deepEqual(errors,[]);
    console.log("PASS standalone export, local architecture audit, zero external requests");
  } finally {
    await browser.close();
  }
}
run().catch(error=>{console.error(error.stack);process.exitCode=1;});
"""


def main():
    root = Path(__file__).resolve().parents[2]
    os.chdir(root)
    env = os.environ.copy()
    chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    if chrome.is_file():
        env.setdefault("CHROME_PATH", str(chrome))
    with TemporaryDirectory(prefix="flood-showcase-") as temporary:
        scratch = Path(temporary)
        offline = scratch / "offline.html"
        subprocess.run([sys.executable, "-m", "pravah.server.replay_map", "--output", offline], check=True)
        log_path = scratch / "demo.log"
        with log_path.open("w") as log, subprocess.Popen(
            [sys.executable, "demo.py", "--fresh-db", "--reports-db", scratch / "reports.sqlite3", "--port", "0"],
            stdout=subprocess.PIPE, stderr=log, text=True,
        ) as demo:
            try:
                for line in demo.stdout:
                    match = re.search(r"http://127\.0\.0\.1:\d+", line)
                    if match:
                        env["FLOOD_SHOWCASE_AUDIT"] = json.dumps({"origin": match[0], "offline": str(offline)})
                        return subprocess.run(["node", "-"], input=BROWSER_TEST, text=True, env=env).returncode
                raise RuntimeError(log_path.read_text())
            finally:
                demo.terminate()


if __name__ == "__main__":
    sys.exit(main())

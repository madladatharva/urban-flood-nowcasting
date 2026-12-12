/* Connect the run toolbar and render the live or embedded audit without external assets. */
function connectRunControls(data, reload) {
  const id = name => document.getElementById(name);
  const dialog = id("audit-dialog");
  const content = id("audit-content");
  const switchAuditTab = uiTabs(id("audit-tabs"), [
    ["Validation & Data", ["#audit-content"]],
    ["Architecture & Benchmarks", ["#audit-architecture"]],
  ], "audit");
  id("audit-tabs").querySelector('[role="tablist"]').setAttribute("aria-label", "Audit views");
  const auditStatus = id("audit-status");
  const status = id("live-run-status");
  const picker = id("run-switcher");
  const getLive = id("fetch-live");
  const spinner = getLive.querySelector(".fetch-spinner");
  const timezone = "Asia/Kolkata";
  const dateTime = new Intl.DateTimeFormat("en-GB", {
    day:"numeric", month:"short", hour:"2-digit", minute:"2-digit", hourCycle:"h23", timeZone:timezone,
  });
  const runToken = document.querySelector('meta[name="flood-run-token"]').content;
  const scenarioNames = {baseline:"No drains", network:"Open drains", blocked:"Blocked outfalls"};
  let poll;
  let busy = false;
  let request;

  async function json(url, body, signal) {
    const options = body === undefined ? {signal} : {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body), signal,
    };
    const response = await fetch(url, options);
    const value = await response.json();
    if (!response.ok) throw new Error(value.message || "The request could not be completed.");
    return value;
  }

  function showStatus(message, error = false) {
    status.textContent = message;
    status.dataset.error = String(error);
    status.hidden = !message;
  }

  let previousFetch, lastNotification;
  function updateFetch(job) {
    const fetching = job.state === "fetching";
    getLive.disabled = fetching || busy;
    spinner.hidden = !fetching;
    const error = job.state === "error";
    showStatus(job.state === "idle" ? "" : job.message, error);
    if ((error || job.state === "partial") && previousFetch === "fetching") uiToast(job.message, "warning");
    if (job.state === "ready" && job.finished_at_utc && job.finished_at_utc !== lastNotification) {
      lastNotification = job.finished_at_utc;
      let seen = false;
      try {
        seen = sessionStorage.getItem("flood-live-notification") === lastNotification;
        sessionStorage.setItem("flood-live-notification", lastNotification);
      } catch {}
      if (!seen) uiToast(job.message);
    }
    previousFetch = job.state;
  }

  function showRuns(result) {
    const active = result.runs.find(run => run.id === result.active_run_id);
    if (!active) return;
    if (runToken !== "__ACTIVE_RUN_TOKEN__" && result.active_run_token !== runToken) {
      reload();
      return;
    }
    const expired = Date.parse(active.window_end_utc) <= Date.now();
    const labels = new Map(result.runs.map(run => [run.label, run]));
    labels.set(active.label, active);
    const options = [...labels.values()].map(run => new Option(run.label, run.id));
    picker.replaceChildren(...options);
    picker.value = active.id;
    picker.title = active.label;
    picker.disabled = busy;
    const dry = id("dry-forecast-note");
    const runRain = data.city_id ? data.city_rain_mm : active.pilots[data.pilot_id]?.total_rain_mm;
    dry.hidden = active.kind !== "live" || runRain !== 0;
    if (!dry.hidden) {
      dry.textContent = (expired ? "This saved NOAA GFS run forecast dry conditions (0.0 mm) for this three-hour window."
                                : "Live NOAA GFS currently forecasts dry conditions (0.0 mm) for this three-hour window.")
        + (data.city_id ? " Switch to the Monsoon Deluge replay for a wet case."
                        : " Switch to the Monsoon Deluge replay or choose test rainfall in Municipal Command.")
        + " A multiplier leaves zero rainfall at zero.";
    }
    updateFetch(result.live_fetch);
    if (result.live_fetch.state === "fetching") poll = window.setTimeout(refresh, 1200);
  }

  async function refresh() {
    window.clearTimeout(poll);
    try {
      showRuns(await json(data.runs_url));
    } catch {
      getLive.disabled = busy || !spinner.hidden;
      if (!spinner.hidden) poll = window.setTimeout(refresh, 2400);
      showStatus("Run status is temporarily unavailable. The current map is still loaded.", true);
    }
  }

  if (data.runs_url && runToken !== "__ACTIVE_RUN_TOKEN__") {
    id("run-controls").hidden = false;
    picker.addEventListener("change", async () => {
      busy = true;
      picker.disabled = true;
      getLive.disabled = true;
      window.clearTimeout(poll);
      showStatus("Opening the selected run…");
      try {
        const result = await json(data.runs_url + "/activate", {run_id:picker.value});
        showRuns(result);
      } catch (error) {
        await refresh();
        showStatus(error.message, true);
      } finally {
        busy = false;
        picker.disabled = false;
      }
    });
    getLive.addEventListener("click", async () => {
      busy = true;
      getLive.disabled = true;
      try {
        const result = await json(data.runs_url + "/fetch-live", {});
        updateFetch(result.live_fetch);
        poll = window.setTimeout(refresh, 500);
      } catch {
        getLive.disabled = false;
        spinner.hidden = true;
        showStatus("Could not start NOAA GFS refresh. The current run is still available.", true);
        uiToast("Live GFS fetch failed — current run stays available", "warning");
      } finally {
        busy = false;
      }
    });
    refresh();
  }

  const element = (tag, value, className) => {
    const node = document.createElement(tag);
    if (value !== undefined) node.textContent = value;
    if (className) node.className = className;
    return node;
  };
  const decimal = (n, digits = 2) => n == null ? "—" : n.toFixed(digits);
  const residual = n => n == null ? "—" : n === 0 ? "0" : n.toExponential(4);
  const percent = fraction => fraction == null ? "—" : decimal(100 * fraction, 1) + "%";

  function table(headers, rows) {
    const wrapper = element("div", undefined, "audit-table-wrap");
    const node = element("table", undefined, "audit-table");
    wrapper.tabIndex = 0;
    wrapper.setAttribute("role", "region");
    wrapper.setAttribute("aria-label", headers.join(", "));
    const header = node.createTHead().insertRow();
    for (const label of headers) {
      const cell = element("th", label);
      cell.scope = "col";
      header.append(cell);
    }
    const body = node.createTBody();
    for (const values of rows) {
      const row = body.insertRow();
      values.forEach((value, index) => {
        const cell = element(index === 0 ? "th" : "td", value);
        if (index === 0) cell.scope = "row";
        row.append(cell);
      });
    }
    wrapper.append(node);
    return wrapper;
  }

  function section(title, ...children) {
    const group = element("section", undefined, "audit-section");
    group.append(element("h3", title), ...children);
    content.append(group);
  }

  function drawEngineering(audit) {
    const metrics = audit.engineering;
    if (!metrics) return;
    const integer = value => Number(value).toLocaleString("en-IN");
    const timings = Object.values(metrics.whole_city_solves).map(row => row.compute_ms);
    const min = Math.min(...timings), max = Math.max(...timings);
    const frames = Object.values(metrics.whole_city_solves)[0]?.frames;
    const readings = uiEngineeringReading();
    const graph = metrics.road_graph;
    const comparison = audit.ensemble_summary;
    const coverage = comparison ? Object.values(comparison.locations).filter(row => row.model_count === 2).length : 0;
    const score = [
      ["Multi-city road graph", graph.city_count ? integer(graph.nodes) + " nodes" : "City graphs unavailable",
        graph.city_count ? integer(graph.directed_edges) + " directed edges · " + graph.city_count + " cities" : "Available in the online three-city demo."],
      ["Whole-city vectorized solve", timings.length
        ? decimal(min, 1) + (min === max ? "" : "–" + decimal(max, 1)) + " ms" : "Timing unavailable",
        timings.length ? frames + " frames · recorded for the displayed city grids" : ""],
      ["On-demand 30 m street zoom", readings.zoom ? decimal(readings.zoom.ms, 1) + " ms" : "No timing for this run",
        readings.zoom ? readings.zoom.label + " · 900 m × 900 m" : "Run a street zoom to measure."],
      ["Greedy pump auto-optimizer", readings.pumps ? decimal(readings.pumps.ms, 1) + " ms" : "No timing for this run",
        readings.pumps ? readings.pumps.evaluations + " evaluations · " + readings.pumps.count + " pumps placed" :
          "Run Find Optimal Pumps to measure."],
      ["Maximum water-balance residual", metrics.max_absolute_water_balance_error_l == null
        ? "Residual unavailable" : residual(metrics.max_absolute_water_balance_error_l) + " L",
        "Largest recorded absolute frame residual across available runs shown here."],
      ["Runtime dependencies", metrics.dependencies.join(" · "), metrics.standalone_html],
      ["Live forecast agreement", comparison ? coverage + " of " + Object.keys(comparison.locations).length + " centres paired" :
        "No live comparison available", comparison ? "NOAA GFS and " + (comparison.open_meteo_model || "Open-Meteo") +
        " · see Validation & Data for the window." : "Fetch a live forecast to compare models."],
      ["Municipal pipe import", metrics.pipe_import_formats.join(" · "), "Editable templates and coupled what-if simulations in Street Labs."],
    ];
    id("audit-scorecard").replaceChildren(...score.map(([title, value, note]) => {
      const card = element("div");
      card.append(element("dt", title), element("dd", value),
        ...(note ? [element("small", note)] : []));
      return card;
    }));
    id("audit-engineering-note").textContent = audit.city_run_note ||
      "Timings depend on the loaded run and this machine. Water balance measures numerical accounting.";
  }

  function drawAudit(audit) {
    drawEngineering(audit);
    id("audit-run").textContent = audit.run?.label ||
      (data.live_routes ? data.study_area : data.study_area + " · Embedded export");
    const entries = Object.values(audit.pilots);
    const physics = entries.flatMap(pilot => Object.entries(pilot.physics.scenarios).map(([key, row]) => [
      pilot.study_area, scenarioNames[key] ?? key, row.solver_version ?? "Unrecorded",
      row.substep_seconds ?? "—", decimal(row.peak_depth_cm), residual(row.max_absolute_water_balance_error_l),
      row.recorded_residual_count + " / " + row.frame_count,
    ]));
    const reductions = entries.filter(pilot => pilot.physics.open_drain_peak_reduction_pct != null)
      .map(pilot => pilot.study_area + " " + decimal(pilot.physics.open_drain_peak_reduction_pct, 1) + "%");
    const methods = element("details", undefined, "audit-method");
    methods.append(element("summary", "Solver and balance equations"),
      ...Object.values(audit.method).map(line => element("p", line, "note")));
    section("1D–2D physics and water balance",
      element("p", "Maximum absolute residual " + residual(audit.max_absolute_water_balance_error_l)
        + " L across " + audit.recorded_residual_count + " of " + audit.frame_count + " frames.", "audit-metric"),
      table(["Pilot", "Scenario", "Solver", "Max step (s)", "Peak (cm)", "Max residual (L)", "Frames"], physics),
      element("p", reductions.length ? "Peak reduction with open drains · " + reductions.join(" · ")
                                    : "Peak reduction requires an open-drain comparison and a nonzero baseline.", "note"),
      methods);
    const rainStatus = {not_applicable_live:"No matching offline reference for this live window",
      no_matching_reference:"Matching local IMERG file unavailable", reference_incomplete:"Local reference is incomplete or invalid",
      imerg_replay:"IMERG replay input", not_gfs_input:"The input for this run is outside the GFS comparison"};
    section("GFS vs. IMERG rainfall",
      table(["Pilot", "GFS (mm)", "IMERG (mm)", "Bias (mm)", "Interval MAE (mm)", "Reference"],
        entries.map(({study_area, rainfall:r}) => [study_area,
          ["not_gfs_input", "imerg_replay"].includes(r.status) ? "—" : decimal(r.forecast_total_mm), decimal(r.imerg_total_mm),
          decimal(r.total_difference_mm), decimal(r.mean_absolute_interval_error_mm),
          r.reference_file ?? rainStatus[r.status]])),
      element("p", "Bias is GFS minus IMERG. MAE averages six half-hour absolute differences. IMERG is a satellite estimate of rainfall.", "note"));
    function ensembleSection(title, summary, active) {
      const window = dateTime.format(new Date(summary.window_start_utc)) + " → " +
        dateTime.format(new Date(summary.window_end_utc)) + " IST";
      const coverage = {complete:"Both forecasts available", partial:"Partial forecast coverage",
        unavailable:"Forecasts unavailable"}[summary.status];
      section(title, element("p", coverage + " · " + window +
        (active ? " · Active forecast" : " · Latest live refresh"), "note"),
        table(["Location", "NOAA GFS (mm)", "Open-Meteo (mm)", "Spread (mm)", "Mean (mm)", "Max (mm)", "Agreement"],
          Object.values(summary.locations).map(row => [row.label, decimal(row.gfs_total_mm),
            decimal(row.open_meteo_total_mm), decimal(row.spread_mm), decimal(row.ensemble_mean_mm),
            decimal(row.ensemble_max_mm), row.agreement ?? (row.model_count === 1 ? "One forecast" : "—")])),
        element("p", summary.method, "note"));
    }
    if (audit.ensemble_summary) {
      ensembleSection("Live Ensemble Summary", audit.ensemble_summary, audit.ensemble_for_active_run);
      if (audit.ensemble_for_active_run && audit.latest_live_ensemble &&
          JSON.stringify(audit.latest_live_ensemble) !== JSON.stringify(audit.ensemble_summary)) {
        ensembleSection("Latest Live Refresh", audit.latest_live_ensemble, false);
      }
    } else {
      section("Live Ensemble Summary", element("p", "Refresh the live forecast to compare NOAA GFS and Open-Meteo.", "note"));
    }
    section("Field and citizen validation",
      table(["Pilot", "Public evidence", "Matched", "Context only", "Measured depth matches"],
        entries.map(({study_area, field_evidence:e}) => [study_area, e.observations_checked ?? "Unavailable",
          e.observations_matched ?? "—", e.context_only ?? "—", e.measured_depth_matched ?? "—"])),
      ...(audit.citizen_report_totals ? [
        table(["Pilot", "Reports", "Verified", "Depth evaluated", "Wet hit rate", "Depth MAE (cm)"],
          [...entries.map(pilot => [pilot.study_area, pilot.citizen_reports]), ["All pilots", audit.citizen_report_totals]]
            .map(([name, r]) => [name, r?.total_reports ?? "—", r?.verified_count ?? "—", r?.depth_evaluated_count ?? "—",
              percent(r?.hit_rate), decimal(r?.mean_absolute_error_cm)])),
        element("p", audit.citizen_method, "note"),
      ] : [element("p", "Live citizen metrics are available in the server viewer.", "note")]));
    section("Data provenance", table(["Layer", "Status", "Use and limitations"],
      audit.provenance.map(row => [row.layer, row.status, row.limitations])));
    if (audit.city_surfaces) {
      section("Whole-city surface water balance",
        table(["City", "Rainfall input", "First frame (IST)", "Last frame (IST)", "Max residual (L)"],
          Object.values(audit.city_surfaces).map(city => [city.label, city.rainfall,
            dateTime.format(new Date(city.first_frame)), dateTime.format(new Date(city.last_frame)), residual(city.residual_l)])),
        element("p", audit.city_run_note || "Six 30-minute frames per city. City grids model surface runoff, with tides, surveyed storm drains and upstream flows outside the model.", "note"));
    }
  }

  async function openAudit(tab = 0) {
    switchAuditTab(tab);
    id("audit-scorecard").replaceChildren();
    id("audit-engineering-note").textContent = "";
    content.replaceChildren();
    id("audit-run").textContent = "";
    auditStatus.textContent = "Loading evidence…";
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = 0;
    request?.abort();
    const current = new AbortController();
    request = current;
    try {
      const value = data.validation_url ? await json(data.validation_url, undefined, current.signal) : data.offline_validation;
      if (request !== current || current.signal.aborted) return;
      if (!value) throw new Error("This export has no embedded audit.");
      drawAudit(value);
      auditStatus.textContent = "";
      return true;
    } catch (error) {
      if (!current.signal.aborted) auditStatus.textContent = error.message;
    }
    return false;
  }
  id("open-audit").addEventListener("click", () => openAudit());
  dialog.addEventListener("close", () => request?.abort());
  return {openAudit};
}

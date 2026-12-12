/* Presenter controls coordinate the same actions used by the live viewer. */
function mountShowcaseTour(data, actions) {
  const toggle = document.getElementById("demo-tour");
  if (!data.runs_url || document.querySelector('meta[name="flood-run-token"]').content === "__ACTIVE_RUN_TOKEN__") return;
  const steps = [
    {path:"/", action:"overview", title:"Maharashtra Monsoon Deluge",
      point:"Compare the July IMERG replay across Mumbai, Pune and PCMC, each on its own event date."},
    {path:"/cities/pune/", action:"puneRoute", title:"Deccan → Aundh",
      point:"Screen a two-wheeler trip across Pune and compare six departure times on the displayed path."},
    {path:"/cities/pune/", action:"banerZoom", title:"30 m Street Zoom · Baner",
      point:"Use the 30 m terrain model to see local low spots within the 200 m city grid."},
    {path:"/pilots/kurla/", action:"kurlaPumps", title:"High-tide response · Kurla",
      point:"Close gravity outfalls at 4.8 m, then test two 300 L/s pumps and show their depth impact."},
    {path:"/pilots/kurla/", action:"engineering", title:"Engineering proof",
      point:"Show the modelling pipeline, measured solve times, water balance, forecast comparison and GIS import."},
  ];
  const key = "ufn-showcase-step";
  let index = null;
  try {
    const saved = sessionStorage.getItem(key);
    if (saved != null && /^\d$/.test(saved) && steps[Number(saved)]) index = Number(saved);
  } catch {}
  const url = new URL(location.href);
  if (url.searchParams.get("tour") === "1") {
    index ??= 0;
    url.searchParams.delete("tour");
    history.replaceState(history.state, "", url);
  }
  let busy = false;
  const card = document.createElement("aside");
  card.id = "presenter-card";
  card.setAttribute("aria-labelledby", "presenter-title");
  const stepLabel = document.createElement("p");
  stepLabel.className = "presenter-count";
  const title = document.createElement("h2");
  title.id = "presenter-title";
  const talkingPoint = document.createElement("p");
  const status = document.createElement("p");
  status.id = "presenter-status";
  status.setAttribute("role", "status");
  status.hidden = true;
  const controls = document.createElement("div");
  controls.className = "presenter-actions";
  const prev = uiButton("Prev"), run = uiButton("Replay Step"), next = uiButton("Next"), exit = uiButton("Exit");
  const contrast = uiButton("Dark + 3D");
  contrast.setAttribute("aria-pressed", "false");
  run.classList.add("presenter-replay");
  controls.append(prev,run,next,exit,contrast);
  card.append(stepLabel,title,talkingPoint,controls,status);
  const dock = document.querySelector(".spatial-viewport") || document.body;
  const dialogs = Array.from(document.querySelectorAll("#micro-dialog, #audit-dialog"));
  const modalObserver = new MutationObserver(place);

  function place() {
    if (index == null) return;
    const dialog = dialogs.find(dialog => dialog.open);
    const parent = dialog || dock;
    if (card.parentElement === parent) return;
    if (dialog) dialog.querySelector("header").after(card);
    else dock.append(card);
  }

  function updateContrast() {
    const tilt = document.getElementById("zoom-3d");
    contrast.hidden = index !== 3 || !tilt || tilt.hidden;
    contrast.setAttribute("aria-pressed", String(isDarkTheme() && tilt?.getAttribute("aria-pressed") === "true"));
  }
  const tilt = document.getElementById("zoom-3d");
  if (tilt) new MutationObserver(updateContrast).observe(tilt, {attributes:true, attributeFilter:["aria-pressed","hidden"]});
  window.addEventListener("ufn-theme-change", updateContrast);

  function save() {
    try {
      if (index === null) sessionStorage.removeItem(key);
      else sessionStorage.setItem(key, String(index));
    } catch {}
  }

  function show() {
    toggle.hidden = false;
    toggle.setAttribute("aria-pressed", String(index !== null));
    if (index == null) {
      modalObserver.disconnect();
      card.remove();
      document.querySelector("#city-command-cards")?.classList.remove("showcase-highlight");
      return;
    }
    const step = steps[index];
    stepLabel.textContent = "Step " + (index + 1) + " / " + steps.length;
    title.textContent = step.title;
    talkingPoint.textContent = step.point;
    prev.disabled = busy || index === 0;
    next.disabled = busy || index === steps.length - 1;
    run.disabled = busy || !actions[step.action];
    exit.disabled = busy;
    updateContrast();
    for (const dialog of dialogs) modalObserver.observe(dialog, {attributes:true, attributeFilter:["open"]});
    place();
  }

  function choose(step) {
    index = step;
    save();
    const expected = steps[index].path;
    const current = location.pathname.replace(/\/?$/, "/");
    if (current !== expected && !(current === "/overview/" && expected === "/")) {
      location.assign(expected + "?tour=1");
      return;
    }
    for (const dialog of dialogs) if (dialog.open) dialog.close();
    status.hidden = true;
    runStep();
  }

  function finish() {
    index = null;
    save();
    show();
    const open = dialogs.find(dialog => dialog.open);
    if (open) open.querySelector("header button")?.focus();
    else toggle.focus();
  }

  toggle.addEventListener("click", () => {
    if (busy) return;
    if (index == null) choose(0);
    else finish();
  });
  prev.addEventListener("click", () => choose(index - 1));
  next.addEventListener("click", () => choose(index + 1));
  exit.addEventListener("click", finish);
  contrast.addEventListener("click", () => {
    if (!tilt || tilt.hidden) return;
    const active = contrast.getAttribute("aria-pressed") === "true";
    if ((tilt.getAttribute("aria-pressed") === "true") === active) tilt.click();
    if (isDarkTheme() === active) document.getElementById("theme-toggle").click();
    updateContrast();
  });
  async function runStep() {
    if (busy || index == null) return;
    const action = actions[steps[index].action];
    if (!action) {
      status.textContent = "This step needs the three-city demo data.";
      status.hidden = false;
      show();
      return;
    }
    busy = true;
    status.textContent = "Running this step…";
    status.hidden = false;
    show();
    try {
      // Let the page mount its local map and panels. Online tiles can arrive later.
      await new Promise(resolve => requestAnimationFrame(resolve));
      status.textContent = await action() || "";
    } catch (error) {
      status.textContent = error.message || "This step could not run.";
    } finally {
      status.hidden = !status.textContent;
      busy = false;
      show();
    }
  }
  run.addEventListener("click", runStep);
  if (index == null) show();
  else choose(index);
}

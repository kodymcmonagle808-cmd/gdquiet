// GD Quiet page script: OBS: auto-clips settings, and the overlay look with its live preview.

// ---- Settings: OBS auto-clips ----
let lastClipState = null;
function renderClips(state) {
  const c = state.obs_clips || {};
  const on = Boolean(c.enabled);
  $("clip-opts").classList.toggle("off", !on);
  $("clip-badge").classList.toggle("off", !on);
  $("clip-badge-txt").textContent = on ? "On" : "Off";
  const pass = $("clip-pass");
  if (document.activeElement !== pass) pass.placeholder = c.has_password ? "Saved (type to change)" : "Not set";
  const st = c.status || {};
  const msg = $("clip-status");
  msg.textContent = st.message ? `${st.message} (${timeAgo(st.at)})` : "";
  msg.classList.toggle("ok", st.ok === true);
  msg.classList.toggle("bad", st.ok === false);
  lastClipState = c;
  // Clips from the recording (beta): the Replay Buffer is only a backup, and Test leaves it alone.
  const fromRec = Boolean(c.from_recording);
  $("clip-test-title").textContent = fromRec ? "Check GD Quiet can reach OBS" : "Also turn on OBS's Replay Buffer";
  $("clip-test-desc").textContent = fromRec
    ? "Test connects to OBS. Clips come from your recording, which GD Quiet starts when you enter a level."
    : "OBS: Settings › Output › Replay Buffer. Test connects to OBS and starts the Replay Buffer if it's off.";
  renderClipChecklist(c);
}

// OBS tab: everything that has to be set up for auto-clips. `auto` items are
// ticked from what GD Quiet saw the last time it talked to OBS (true/false/null);
// the rest are ticked by hand and remembered in this browser's storage.
const CLIPCHECK_KEY = "gdq-clipcheck";
function clipManualTicks() {
  try {
    return JSON.parse(localStorage.getItem(CLIPCHECK_KEY) || "{}") || {};
  } catch {
    return {};
  }
}
function clipChecklistItems(c) {
  const k = c.checks || {};
  const st = c.status || {};
  return [
    { id: "obs28", title: "Use OBS 28 or newer",
      desc: "Its WebSocket server is built in from OBS 28. Older versions need the obs-websocket 5 plugin.",
      auto: k.connected ? true : null, extra: k.version ? `You have OBS ${k.version}.` : "" },
    { id: "ws", title: "Turn on OBS's WebSocket server",
      desc: "OBS: Tools › WebSocket Server Settings › tick Enable WebSocket server, then Apply.",
      auto: k.connected ?? null, bad: "GD Quiet couldn't reach OBS. Is OBS open with the server on?" },
    { id: "port", title: "Enter the port above",
      desc: "Shown in the same window as Server Port (4455 unless you changed it).",
      auto: k.connected ? true : null },
    { id: "pass", title: "Copy the password into GD Quiet",
      desc: "Same window › Show Connect Info › copy Server Password, paste it above and press Save. Skip this if Enable Authentication is off.",
      auto: k.auth === false ? false : (k.auth ? true : null), bad: "OBS refused the password, or it needs one." },
    c.from_recording
      ? { id: "rb", title: "Replay Buffer (optional)",
          desc: "With Clip attempts from your recording on, clips come from your recording. The Replay Buffer is only a backup for when OBS isn't recording, so you can leave it off.",
          auto: k.replay ? true : null }
      : { id: "rb", title: "Turn on the Replay Buffer",
          desc: "OBS: Settings › Output › Replay Buffer › tick Enable Replay Buffer. (In Advanced output mode it's on the Replay Buffer tab.)",
          auto: k.replay ?? null, bad: "The Replay Buffer was off. GD Quiet starts it when it can; test again." },
    c.from_recording
      ? { id: "recfmt", title: "Record as MKV or Hybrid MP4",
          desc: "OBS: Settings › Output › Recording › Recording Format. If OBS crashes, those keep what was recorded, so the clip can still be cut." }
      : { id: "rblen", title: "Set the Replay Buffer's length",
          desc: "Maximum Replay Time is the longest attempt the Replay Buffer can clip. 5 minutes covers most levels; it's kept in memory, so don't go much higher. GD Quiet cuts each clip down to the attempt." },
    { id: "recpath", title: "Check where OBS saves recordings",
      desc: "OBS: Settings › Output › Recording Path. Clips are saved there. With Clip attempts from your recording (beta) it needs room for one level's worth of recording while you play; GD Quiet deletes its own recording when you leave the level." },
    { id: "capture", title: "Capture Geometry Dash in your scene",
      desc: "Add a Game Capture (or Window Capture) source for Geometry Dash to the scene you play in. The Replay Buffer and the recording both record whatever OBS shows." },
    c.from_recording
      ? { id: "open", title: "Keep OBS open while you play",
          desc: "GD Quiet starts recording when you enter a level and cuts the clips when you leave it. Clips are only cut while OBS is open." }
      : { id: "open", title: "Keep OBS open with the Replay Buffer running",
          desc: "It only keeps footage while it's running (Controls › Start Replay Buffer). GD Quiet starts it if it's off, but the clip it missed can't be saved." },
    { id: "gdq", title: "Turn on Save a clip automatically",
      desc: "And pick On a new best and/or When you complete a level. Clips are only saved for runs from 0%: practice mode and start positions never clip.",
      auto: c.enabled && (c.on_best || c.on_complete) ? true : false },
    { id: "test", title: "Press Test connection",
      desc: c.from_recording ? "It connects to OBS." : "It connects to OBS and checks the Replay Buffer.",
      auto: st.ok === true ? true : (st.ok === false ? false : null), bad: st.message || "" },
  ];
}
let clipCheckSig = "";
function renderClipChecklist(c) {
  const list = $("clipcheck");
  if (!list) return;
  const manual = clipManualTicks();
  const items = clipChecklistItems(c);
  // Only rebuild when something shown changed.
  const sig = JSON.stringify([items, manual]);
  if (sig === clipCheckSig) return;
  clipCheckSig = sig;
  let done = 0;
  list.replaceChildren(...items.map((it, i) => {
    const isAuto = "auto" in it;
    const state = isAuto ? it.auto : Boolean(manual[it.id]);
    if (state === true) done += 1;
    const li = document.createElement("li");
    li.className = `cc-item ${state === true ? "done" : state === false && isAuto ? "bad" : ""}${isAuto ? "" : " manual"}`;
    li.dataset.id = it.id;
    const box = document.createElement(isAuto ? "span" : "button");
    box.className = "cc-box";
    if (!isAuto) {
      box.type = "button";
      box.setAttribute("aria-pressed", String(state === true));
      box.setAttribute("aria-label", `${it.title}: ${state ? "done" : "not done"}`);
    }
    box.textContent = state === true ? "✓" : state === false && isAuto ? "!" : String(i + 1);
    const text = document.createElement("div");
    const title = document.createElement("span");
    title.className = "cc-title";
    title.textContent = it.title;
    if (isAuto) {
      const tag = document.createElement("span");
      tag.className = "cc-tag";
      tag.textContent = "auto";
      title.append(" ", tag);
    }
    const desc = document.createElement("span");
    desc.className = "sub-desc";
    desc.textContent = it.desc;
    text.append(title, desc);
    const note = state === false && isAuto ? it.bad : state === true ? it.extra : "";
    if (note) {
      const n = document.createElement("span");
      n.className = "sub-desc cc-note";
      n.textContent = note;
      text.append(n);
    }
    li.append(box, text);
    return li;
  }));
  const all = done === items.length;
  $("clipcheck-badge").classList.toggle("off", !all);
  $("clipcheck-badge-txt").textContent = `${done} of ${items.length} done`;
}

function clipBind() {
  const savePass = async () => {
    const pass = $("clip-pass");
    const value = pass.value;
    pass.value = "";
    await mutate((a) => a.set_obs_password(value));
    flashSaved();
  };
  $("clip-pass-btn").addEventListener("click", savePass);
  $("clipcheck").addEventListener("click", (e) => {
    const box = e.target.closest(".cc-item.manual .cc-box");
    if (!box) return;
    const id = box.closest(".cc-item").dataset.id;
    const ticks = clipManualTicks();
    ticks[id] = !ticks[id];
    try {
      localStorage.setItem(CLIPCHECK_KEY, JSON.stringify(ticks));
    } catch {
      /* storage off: the tick just won't be remembered */
    }
    if (lastClipState) renderClipChecklist(lastClipState);
  });
  $("clip-pass").addEventListener("keydown", (e) => {
    if (e.key === "Enter") savePass();
  });
  $("clip-test-btn").addEventListener("click", async () => {
    const btn = $("clip-test-btn");
    btn.disabled = true;
    btn.textContent = "Testing...";
    try {
      await mutate((a) => a.test_obs_clips());
    } finally {
      btn.disabled = false;
      btn.textContent = "Test connection";
    }
  });
}

// ---- OBS tab: overlay look + live preview ----
const OV_PARTS = ["show_percent", "show_bar", "show_level", "show_difficulty", "show_best", "show_attempts",
  "show_state", "show_threshold", "show_controls"];
let ovBgDragging = false;

function ovScale() {
  const stage = $("ov-stage");
  const frame = $("ov-frame");
  if (!stage || !frame) return;
  const compact = latestState && latestState.overlay_style && latestState.overlay_style.size === "compact";
  const natural = compact ? 364 : 584;
  const scale = Math.min(1, (stage.clientWidth - 16) / natural);
  frame.style.transform = `translate(8px, 8px) scale(${scale.toFixed(3)})`;
}

function renderOverlay(state) {
  const st = state.overlay_style || {};
  const obs = state.obs || {};
  document.querySelectorAll("#ov-size button").forEach((b) => b.classList.toggle("on", b.dataset.size === (st.size || "full")));
  const accent = String(st.accent || "#82d1e0").toLowerCase();
  let matched = false;
  document.querySelectorAll(".ov-swatch[data-accent]").forEach((b) => {
    const on = b.dataset.accent === accent;
    matched = matched || on;
    b.classList.toggle("on", on);
  });
  document.querySelector(".ov-swatch.custom").classList.toggle("on", !matched);
  if (document.activeElement !== $("ov-accent")) $("ov-accent").value = accent;
  if (!ovBgDragging) {
    $("ov-bg").value = String(st.background ?? 100);
    $("ov-bg-val").textContent = `${st.background ?? 100}%`;
    $("ov-bg").style.setProperty("--fill", `${st.background ?? 100}%`);
  }
  document.querySelectorAll("[data-ov-part]").forEach((box) => (box.checked = st[box.dataset.ovPart] !== false));

  const frame = $("ov-frame");
  const running = Boolean(obs.running && obs.url);
  $("ov-off").hidden = running;
  frame.hidden = !running;
  $("ov-preview-hint").textContent = running ? "Live: this is what OBS shows" : "";
  // Only load the preview while the OBS tab is open (it polls the overlay twice a second).
  const visible = $("view-obs").classList.contains("on");
  const want = running && visible ? `${obs.url}?preview=1` : "";
  if (frame.dataset.src !== want) {
    frame.dataset.src = want;
    frame.src = want || "about:blank";
  }
  ovScale();

  const c = state.cfg || {};
  $("clip-folders-row").classList.toggle("off", !c.obs_clip_rename);
}

function ovSave(change) {
  return mutate((a) => a.set_overlay_style(change)).then(flashSaved);
}

function ovBind() {
  $("ov-size").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-size]");
    if (b) ovSave({ size: b.dataset.size });
  });
  document.querySelectorAll(".ov-swatch[data-accent]").forEach((b) =>
    b.addEventListener("click", () => ovSave({ accent: b.dataset.accent }))
  );
  $("ov-accent").addEventListener("change", (e) => ovSave({ accent: e.target.value }));
  $("ov-bg").addEventListener("input", (e) => {
    ovBgDragging = true;
    $("ov-bg-val").textContent = `${e.target.value}%`;
    e.target.style.setProperty("--fill", `${e.target.value}%`);
  });
  $("ov-bg").addEventListener("change", async (e) => {
    await ovSave({ background: Number(e.target.value) });
    ovBgDragging = false;
  });
  document.querySelectorAll("[data-ov-part]").forEach((box) =>
    box.addEventListener("change", () => ovSave({ [box.dataset.ovPart]: box.checked }))
  );
  $("ov-reset-btn").addEventListener("click", () => {
    const all = { size: "full", accent: "#82d1e0", background: 100 };
    OV_PARTS.forEach((k) => (all[k] = true));
    ovSave(all);
  });
  $("ov-start-btn").addEventListener("click", async () => {
    await mutate((a) => a.toggle_obs_overlay());
    flashSaved();
  });
  window.addEventListener("resize", ovScale);
}

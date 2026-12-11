// GD Quiet page script: Audio mixer tab and the steps before the mute %.

// ---- Audio mixer tab ----
// One channel strip per selected app, plus the Default strip (Settings > Audio
// action). A fader is how loud that app plays while GD Quiet is muting:
// 0 mutes it, 100 leaves it alone.
const MIX_DEFAULT = "__default__";
const MIX_SCALE = [0, 25, 50, 75, 100];
const MIX_TICKS = [0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100];
const MIX_DEFAULT_ICON =
  '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"><rect x="2" y="2.5" width="5" height="4.5" rx="1"/><rect x="9" y="2.5" width="5" height="4.5" rx="1"/><rect x="2" y="9" width="5" height="4.5" rx="1"/><rect x="9" y="9" width="5" height="4.5" rx="1"/></svg>';
let mixDrag = null; // the fader being dragged: { key, strip, fader, offset }
let mixSig = "";
let mixTimer = null;
let mixLiveAt = 0;
const mixPending = {}; // key -> timer for a commit that's waiting (keyboard / wheel)
const mixLastOn = {}; // key -> the last level above 0, for the M button
const mixHold = {}; // key -> peak-hold height of its meter (0..1)

let mixScope = ""; // "" = every level, else the key of the saved level being set

function mixScopeLevel(state) {
  if (!mixScope) return null;
  return ((state && state.levels) || []).find((l) => l.key === mixScope) || null;
}

function mixChannels(state) {
  const m = (state && state.mixer) || null;
  if (!m || !(m.channels || []).length) return [];
  // For one level: its own level where it has one, else the overall one.
  const level = mixScopeLevel(state);
  const own = (level && level.mix) || {};
  return [
    {
      key: MIX_DEFAULT, isDefault: true, name: "Default", exe: "Other apps", level: Number(m.default) || 0,
      custom: false, open: true, icon: null, locked: Boolean(level),
    },
    ...m.channels.map((c) => {
      const mine = own[c.process_name];
      return {
        key: c.process_name,
        isDefault: false,
        name: c.display_name || c.process_name,
        exe: c.process_name,
        level: mine !== undefined ? Number(mine) || 0 : Number(c.level) || 0,
        custom: level ? mine !== undefined : Boolean(c.custom),
        pause: Boolean(c.pause),
        open: Boolean(c.open),
        icon: c.icon_data_url || null,
        locked: false,
      };
    }),
  ];
}

function mixFind(key) {
  return mixChannels(latestState).find((c) => c.key === key) || null;
}

function mixStrip(key) {
  return document.querySelector(`#mix-console .ch[data-ch="${CSS.escape(key)}"]`);
}

function mixStripHtml(c) {
  const meta = c.isDefault ? { cls: "", svg: MIX_DEFAULT_ICON } : tileMeta(c.key, c.name, c.icon);
  const ticks = MIX_TICKS.map((v) => `<i class="${v % 25 === 0 ? "major" : ""}" style="--v:${v}"></i>`).join("");
  const scale = MIX_SCALE.map((v) => `<span style="--v:${v}">${v}</span>`).join("");
  const label = c.isDefault ? "Default volume while muted" : `${c.name} volume while muted`;
  const foot = c.isDefault
    ? '<span class="ch-tag" title="Apps you haven\'t moved follow this level">All others</span>'
    : '<button type="button" class="ch-btn icon pause" data-mix-pause aria-pressed="false"><svg viewBox="0 0 12 12" fill="currentColor" aria-hidden="true"><rect x="2.5" y="2" width="2.4" height="8" rx=".6"/><rect x="7.1" y="2" width="2.4" height="8" rx=".6"/></svg></button>' +
      '<button type="button" class="ch-btn icon reset" data-mix-reset aria-label="Back to default"><svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 6a3.5 3.5 0 1 0 1-2.45"/><path d="M2.5 1.8v2.2h2.2"/></svg></button>';
  return `<div class="ch${c.isDefault ? " is-default" : ""}" data-ch="${escapeHtml(c.key)}">
      <div class="ch-head">
        <span class="tile ${meta.cls}">${meta.svg}</span>
        <div class="ch-name" title="${escapeHtml(c.name)}">${escapeHtml(c.name)}</div>
        <div class="ch-exe" title="${escapeHtml(c.exe)}">${escapeHtml(c.exe)}</div>
      </div>
      <div class="ch-read"><b class="ch-val">--</b><span class="ch-mode">&nbsp;</span></div>
      <div class="ch-body">
        <div class="ch-scale" aria-hidden="true">${scale}</div>
        <div class="fader" role="slider" tabindex="0" aria-orientation="vertical" aria-valuemin="0" aria-valuemax="100" aria-label="${escapeHtml(label)}">
          <div class="fader-ticks" aria-hidden="true">${ticks}</div>
          <div class="fader-track"><div class="fader-fill"></div></div>
          ${c.isDefault ? "" : '<div class="fader-default" title="Default level"></div>'}
          <div class="fader-cap" aria-hidden="true"><i></i><i></i><i></i></div>
        </div>
        <div class="meter" title="How loud it's playing right now"><div class="meter-fill"></div><div class="meter-peak"></div></div>
      </div>
      <div class="ch-foot">
        <button type="button" class="ch-btn mute" data-mix-mute aria-pressed="false">M</button>
        ${foot}
      </div>
    </div>`;
}

// Show `level` on a strip (no saving). `c` is the channel's data, when known.
function mixShow(strip, level, c) {
  if (!strip) return;
  const lvl = Math.max(0, Math.min(100, Math.round(Number(level) || 0)));
  const m = (latestState && latestState.mixer) || {};
  strip.style.setProperty("--lvl", lvl);
  strip.style.setProperty("--def", Number(m.default) || 0);
  strip.classList.toggle("lvl-mute", lvl <= 0);
  strip.classList.toggle("lvl-full", lvl >= 100);
  if (c) {
    strip.classList.toggle("locked", Boolean(c.locked));
    if (c.locked) strip.title = "Default is the same for every level. Switch to Every level to change it.";
    else strip.removeAttribute("title");
    strip.classList.toggle("is-custom", c.custom);
    strip.classList.toggle("closed", !c.isDefault && !c.open);
  }
  strip.querySelector(".ch-val").textContent = lvl <= 0 ? "MUTE" : `${lvl}%`;
  const mode = strip.querySelector(".ch-mode");
  const rec = lvl <= 0 && Boolean(m.keep_recordings);
  const pausing = Boolean(c && c.pause);
  mode.textContent = pausing
    ? "Pauses music"
    : lvl <= 0 ? (rec ? "Still recorded" : "Silent") : lvl >= 100 ? "Untouched" : "Turned down";
  mode.classList.toggle("rec", rec && !pausing);
  mode.classList.toggle("pause", pausing);
  mode.title = pausing
    ? "Its music is paused past your %, then plays again. If it can't be paused, it goes to this level instead."
    : rec ? "Silent for you, still recorded in OBS (Keep audio in recordings)" : "";
  const pauseBtn = strip.querySelector("[data-mix-pause]");
  if (pauseBtn && c) {
    pauseBtn.classList.toggle("on", pausing);
    pauseBtn.setAttribute("aria-pressed", pausing ? "true" : "false");
    pauseBtn.title = pausing ? "Stop pausing its music (just use the level)" : "Pause its music instead (Spotify, YouTube...), then play it again after the run";
    pauseBtn.setAttribute("aria-label", pauseBtn.title);
  }
  const fader = strip.querySelector(".fader");
  fader.setAttribute("aria-valuenow", String(lvl));
  fader.setAttribute("aria-valuetext", lvl <= 0 ? "Muted" : lvl >= 100 ? "Untouched, 100%" : `${lvl}%`);
  const isDefault = strip.dataset.ch === MIX_DEFAULT;
  const muteBtn = strip.querySelector("[data-mix-mute]");
  muteBtn.classList.toggle("on", lvl <= 0);
  muteBtn.setAttribute("aria-pressed", lvl <= 0 ? "true" : "false");
  muteBtn.title = lvl <= 0 ? "Unmute: turn it back up" : isDefault ? "Mute every app that follows Default" : "Mute this app";
  const reset = strip.querySelector("[data-mix-reset]");
  if (reset && c) {
    reset.disabled = !c.custom;
    reset.title = mixScope ? "Use your overall level for this app again" : "Follow the Default level again (or double-click the fader)";
  }
  const defMark = strip.querySelector(".fader-default");
  if (defMark && c) defMark.hidden = !c.custom;
}

function renderMixScope(state) {
  const sel = $("mix-scope");
  const m = state.mixer || {};
  const levels = (state.levels || []).slice().sort((a, b) =>
    (b.key === m.playing_level) - (a.key === m.playing_level) || a.name.localeCompare(b.name, undefined, { sensitivity: "base" })
  );
  if (mixScope && !levels.some((l) => l.key === mixScope)) mixScope = ""; // that level was removed
  $("mix-scope-wrap").hidden = !levels.length;
  const sig = JSON.stringify(levels.map((l) => [l.key, l.name, l.key === m.playing_level, Object.keys(l.mix || {}).length]));
  if (sel.dataset.sig !== sig && document.activeElement !== sel) {
    sel.dataset.sig = sig;
    sel.innerHTML =
      '<option value="">Every level</option>' +
      levels
        .map((l) => {
          const tags = [l.key === m.playing_level ? "playing" : "", Object.keys(l.mix || {}).length ? "own levels" : ""].filter(Boolean);
          return `<option value="${escapeHtml(l.key)}">${escapeHtml(l.name)}${tags.length ? ` (${tags.join(", ")})` : ""}</option>`;
        })
        .join("");
  }
  if (document.activeElement !== sel) sel.value = mixScope;
  $("mix-scope-wrap").classList.toggle("level", Boolean(mixScope));
}

function renderMixer(state) {
  const m = state.mixer;
  if (!m) return;
  const cfg = state.cfg || {};
  renderMixScope(state);
  renderStages(state);
  const chans = mixChannels(state);
  const scoped = mixScopeLevel(state);

  const live = $("nav-mixer-live");
  live.hidden = !(m.engaged || m.previewing);
  live.classList.toggle("preview", !m.engaged && Boolean(m.previewing));

  let cls = "";
  let txt = "Standing by";
  let hint = "Drag a fader. 0% mutes the app, 100% leaves it alone.";
  if (m.engaged) {
    cls = "live";
    txt = "Muting now";
    hint = "These levels are in use right now. Changes apply instantly.";
  } else if (m.previewing) {
    cls = "preview";
    txt = "Previewing";
    hint = "Listen: this is how your apps sound while GD Quiet mutes. Move a fader to hear it change.";
  } else if (m.fading) {
    cls = "fading";
    txt = "Fading in";
    hint = "Apps are fading toward these levels as you near your %.";
  } else if (!cfg.watch_enabled) {
    cls = "paused";
    txt = "Watching paused";
  }
  if (scoped && !m.engaged && !m.previewing) {
    hint = `Only used while you play ${scoped.name}. Apps you don't move here use your overall levels.`;
  }
  const st = $("mix-state");
  const wantCls = "mix-state" + (cls ? " " + cls : "");
  if (st.className !== wantCls) st.className = wantCls;
  $("mix-state-txt").textContent = txt;
  $("mix-hint").textContent = chans.length ? hint : "Choose some apps first, then set how loud each one gets.";
  $("mixer").classList.toggle("live", Boolean(m.engaged));
  $("mixer").classList.toggle("preview", !m.engaged && Boolean(m.previewing));
  $("mix-preview-txt").textContent = m.previewing ? "Stop" : "Preview";
  $("mix-preview-btn").disabled = Boolean(m.engaged) || !chans.length;
  if (!mixResetArmed) $("mix-reset-btn").disabled = !chans.some((c) => c.custom);
  $("mix-reset-btn").title = scoped ? "This level uses your overall levels again" : "Every app follows the default level again";
  $("mix-empty").hidden = chans.length > 0;

  const box = $("mix-console");
  const sig = JSON.stringify(chans.map((c) => [c.key, c.name, c.exe, Boolean(c.icon)]));
  if (sig !== mixSig && !mixDrag) {
    mixSig = sig;
    box.innerHTML = chans.length
      ? mixStripHtml(chans[0]) + '<div class="mix-sep" aria-hidden="true"></div>' + chans.slice(1).map(mixStripHtml).join("")
      : "";
  }
  chans.forEach((c) => {
    if (mixDrag && mixDrag.key === c.key) return;
    if (mixPending[c.key]) return; // a keyboard/wheel change is about to be saved
    if (c.level > 0) mixLastOn[c.key] = c.level;
    mixShow(mixStrip(c.key), c.level, c);
  });

  const custom = (m.channels || []).filter((c) => c.custom).length;
  $("ov-setup-mixer").textContent =
    `Default: ${m.default_mode === "mute" ? "Mute" : `${m.default}%`}` + (custom ? ` · ${custom} custom` : "");
}

function mixSave(key, level, scope = mixScope) {
  const lvl = Math.max(0, Math.min(100, Math.round(level)));
  if (lvl > 0) mixLastOn[key] = lvl;
  return mutate((a) =>
    key === MIX_DEFAULT ? a.set_default_mute_volume(lvl) : a.set_app_mute_volume(key, lvl, scope)
  ).then(flashSaved);
}

// Keyboard and wheel changes come in bursts: show each step, save once it settles.
function mixNudge(key, level) {
  const lvl = Math.max(0, Math.min(100, Math.round(level)));
  mixShow(mixStrip(key), lvl, mixFind(key));
  clearTimeout(mixPending[key]);
  // Saved to the level picked when the change was made: switching "Set for" in
  // the 320 ms before saving put it on the newly picked level instead.
  const scope = mixScope;
  mixPending[key] = setTimeout(async () => {
    try {
      await mixSave(key, lvl, scope);
    } finally {
      delete mixPending[key];
    }
  }, 320);
}

function mixLevelOf(key) {
  const strip = mixStrip(key);
  const v = strip ? Number(strip.style.getPropertyValue("--lvl")) : NaN;
  if (!Number.isNaN(v)) return v;
  const c = mixFind(key);
  return c ? c.level : 0;
}

function mixLevelAt(fader, clientY) {
  const r = fader.getBoundingClientRect();
  const usable = Math.max(1, r.height - 20);
  return Math.max(0, Math.min(100, ((r.bottom - 10 - clientY) / usable) * 100));
}

function mixToggleMute(key) {
  const now = mixLevelOf(key);
  if (now > 0) {
    mixLastOn[key] = now;
    mixSave(key, 0);
    return;
  }
  const cfg = (latestState && latestState.cfg) || {};
  const back = mixLastOn[key] || (key === MIX_DEFAULT ? Number(cfg.ducking_volume) || 20 : 50);
  mixSave(key, back);
}

async function mixResetOne(key) {
  if (key === MIX_DEFAULT) return;
  clearTimeout(mixPending[key]);
  delete mixPending[key];
  await mutate((a) => a.set_app_mute_volume(key, null, mixScope));
  flashSaved();
}

function mixBind() {
  const box = $("mix-console");

  box.addEventListener("pointerdown", (e) => {
    const fader = e.target.closest(".fader");
    if (!fader || e.button !== 0 || fader.closest(".ch.locked")) return;
    const strip = fader.closest(".ch");
    const key = strip.dataset.ch;
    e.preventDefault();
    fader.focus({ preventScroll: true });
    const current = mixLevelOf(key);
    // Grabbing the cap moves it from where it is; clicking the track jumps there.
    const onCap = Boolean(e.target.closest(".fader-cap"));
    const offset = onCap ? current - mixLevelAt(fader, e.clientY) : 0;
    mixDrag = { key, strip, fader, offset, level: current, moved: false };
    fader.classList.add("dragging");
    fader.setPointerCapture(e.pointerId);
    if (!onCap) {
      mixDrag.level = Math.round(mixLevelAt(fader, e.clientY));
      mixDrag.moved = true;
      mixShow(strip, mixDrag.level, mixFind(key));
    }
  });

  box.addEventListener("pointermove", (e) => {
    if (!mixDrag) return;
    let lvl = Math.round(mixLevelAt(mixDrag.fader, e.clientY) + mixDrag.offset);
    if (lvl <= 1) lvl = 0; // easy to land exactly on mute / full
    if (lvl >= 99) lvl = 100;
    if (lvl === mixDrag.level) return;
    mixDrag.level = lvl;
    mixDrag.moved = true;
    mixShow(mixDrag.strip, lvl, mixFind(mixDrag.key));
    // While muting or previewing, let the player hear it change as they drag.
    const m = (latestState && latestState.mixer) || {};
    if ((m.engaged || m.previewing) && Date.now() - mixLiveAt > 150 && api()) {
      mixLiveAt = Date.now();
      const key = mixDrag.key;
      (key === MIX_DEFAULT ? api().set_default_mute_volume(lvl) : api().set_app_mute_volume(key, lvl, mixScope)).catch(() => {});
    }
  });

  const endDrag = (e) => {
    if (!mixDrag) return;
    const { key, fader, level, moved } = mixDrag;
    mixDrag = null;
    fader.classList.remove("dragging");
    try {
      fader.releasePointerCapture(e.pointerId);
    } catch (_) {}
    if (moved) mixSave(key, level);
  };
  box.addEventListener("pointerup", endDrag);
  box.addEventListener("pointercancel", endDrag);

  box.addEventListener("dblclick", (e) => {
    const fader = e.target.closest(".fader");
    if (fader && !fader.closest(".ch.locked")) mixResetOne(fader.closest(".ch").dataset.ch);
  });

  $("mix-scope").addEventListener("change", (e) => {
    mixScope = e.target.value;
    if (latestState) renderMixer(latestState);
  });

  stageBind();
  clipBind();
  ovBind();

  box.addEventListener(
    "wheel",
    (e) => {
      const fader = e.target.closest(".fader");
      if (!fader || fader.closest(".ch.locked")) return;
      e.preventDefault();
      const key = fader.closest(".ch").dataset.ch;
      const step = e.shiftKey ? 10 : 2;
      mixNudge(key, mixLevelOf(key) + (e.deltaY < 0 ? step : -step));
    },
    { passive: false }
  );

  box.addEventListener("keydown", (e) => {
    const fader = e.target.closest(".fader");
    if (!fader || fader.closest(".ch.locked")) return;
    const key = fader.closest(".ch").dataset.ch;
    const now = mixLevelOf(key);
    const big = e.shiftKey ? 10 : 1;
    const moves = {
      ArrowUp: now + big, ArrowRight: now + big, ArrowDown: now - big, ArrowLeft: now - big,
      PageUp: now + 10, PageDown: now - 10, Home: 0, End: 100,
    };
    if (e.key in moves) {
      e.preventDefault();
      mixNudge(key, moves[e.key]);
    } else if (e.key === "m" || e.key === "M") {
      e.preventDefault();
      mixToggleMute(key);
    } else if (e.key === "Delete" || e.key === "Backspace") {
      e.preventDefault();
      mixResetOne(key);
    }
  });

  box.addEventListener("click", (e) => {
    const strip = e.target.closest(".ch");
    if (!strip) return;
    if (e.target.closest("[data-mix-mute]")) mixToggleMute(strip.dataset.ch);
    else if (e.target.closest("[data-mix-reset]")) mixResetOne(strip.dataset.ch);
    else if (e.target.closest("[data-mix-pause]")) {
      const c = mixFind(strip.dataset.ch);
      mutate((a) => a.set_app_pause(strip.dataset.ch, !(c && c.pause))).then(flashSaved);
    }
  });

  $("mix-preview-btn").addEventListener("click", async () => {
    const previewing = Boolean(latestState && latestState.mixer && latestState.mixer.previewing);
    await mutate((a) => (previewing ? a.stop_mixer_preview() : a.preview_mixer(mixScope)));
  });

  $("mix-reset-btn").addEventListener("click", async () => {
    const btn = $("mix-reset-btn");
    if (!mixResetArmed) {
      mixResetArmed = true;
      btn.textContent = "Click again to reset";
      clearTimeout(mixResetTimer);
      mixResetTimer = setTimeout(() => {
        mixResetArmed = false;
        btn.textContent = "Reset all";
      }, 3000);
      return;
    }
    mixResetArmed = false;
    clearTimeout(mixResetTimer);
    btn.textContent = "Reset all";
    await mutate((a) => a.reset_app_mute_volumes(mixScope));
    flashSaved();
  });
}
let mixResetArmed = false;
let mixResetTimer = null;

function renderMeters(data) {
  const peaks = (data && data.peaks) || {};
  const m = (latestState && latestState.mixer) || { channels: [] };
  // The Default strip shows the loudest app that follows it.
  let defaultPeak = 0;
  (m.channels || []).forEach((c) => {
    if (!c.custom) defaultPeak = Math.max(defaultPeak, Number(peaks[c.process_name]) || 0);
  });
  document.querySelectorAll("#mix-console .ch").forEach((strip) => {
    const key = strip.dataset.ch;
    const peak = key === MIX_DEFAULT ? defaultPeak : Number(peaks[key]) || 0;
    // Square root: closer to how loud it sounds than the raw sample peak.
    const shown = Math.sqrt(Math.max(0, Math.min(1, peak)));
    const hold = Math.max(shown, (mixHold[key] || 0) - 0.015);
    mixHold[key] = hold;
    strip.querySelector(".meter-fill").style.transform = `scaleY(${shown.toFixed(3)})`;
    const mark = strip.querySelector(".meter-peak");
    mark.style.bottom = `calc(${(hold * 100).toFixed(1)}% - 2px)`;
    mark.style.opacity = hold > 0.03 ? "0.85" : "0";
  });
}

async function mixerLoop() {
  clearTimeout(mixTimer);
  if (!$("view-mixer").classList.contains("on")) return;
  try {
    // Minimized or in the tray: no meters (each reads every app's audio level).
    if (api() && api().get_mixer_meters && !pageHidden() && document.querySelector("#mix-console .ch")) {
      renderMeters(await api().get_mixer_meters());
    }
  } catch (_) {}
  mixTimer = setTimeout(mixerLoop, pageHidden() ? 1000 : 110);
}

// ---- Mixer: steps before the mute % ----
let stageSig = "";
let stageSaveTimer = null;

function stageThreshold() {
  return Number((latestState && latestState.cfg && latestState.cfg.mute_at_percent) ?? 50);
}

function stageRead() {
  return [...document.querySelectorAll("#stage-rows .stage-row")]
    .map((row) => ({
      at: parseFloat(row.querySelector("[data-stage-at]").value),
      volume: parseFloat(row.querySelector("[data-stage-vol]").value),
    }))
    .filter((st) => !Number.isNaN(st.at) && !Number.isNaN(st.volume));
}

function stageTrack(stages, threshold) {
  const t = Math.max(0, Math.min(100, threshold));
  const m = (latestState && latestState.mixer) || {};
  const parts = [];
  let from = 0;
  let vol = 100;
  stages
    .filter((st) => st.at < t)
    .forEach((st) => {
      if (st.at > from) parts.push([from, st.at, vol]);
      from = st.at;
      vol = st.volume;
    });
  if (t > from) parts.push([from, t, vol]);
  const seg = ([a, b, v]) =>
    `<div class="stage-seg${v >= 100 ? " full" : ""}" style="left:${a}%;width:${b - a}%;height:${Math.max(4, v)}%">${
        b - a >= 7 && v < 100 ? `<span>${Math.round(v)}%</span>` : ""
      }</div>`;
  const end = m.default_mode === "duck" ? `${m.default}%` : "mute";
  return (
    parts.map(seg).join("") +
    (t < 100
      ? `<div class="stage-seg mute" style="left:${t}%;width:${100 - t}%;height:100%">${100 - t >= 9 ? `<span>${end}</span>` : ""}</div>`
      : "") +
    `<div class="stage-mark" style="left:${t}%" title="Your mute %"></div>`
  );
}

function renderStages(state, force) {
  const stages = ((state.mixer && state.mixer.stages) || []).map((st) => ({ at: Number(st.at), volume: Number(st.volume) }));
  const threshold = stageThreshold();
  const box = $("stage-rows");
  const editing = box.contains(document.activeElement);
  const shown = editing ? stageRead() : stages;
  $("stage-track").innerHTML = stageTrack(shown, threshold);
  $("stage-add-btn").disabled = stages.length >= 4;
  $("stage-empty").hidden = stages.length > 0;
  const sig = JSON.stringify([stages, threshold]);
  if (!force && (editing || sig === stageSig)) return;
  stageSig = sig;
  box.innerHTML = stages
    .map((st, i) => {
      const late = st.at >= threshold;
      return `<div class="stage-row${late ? " late" : ""}">
          <span class="n">${i + 1}</span>
          <span>At</span>
          <span class="val"><input class="inp" data-stage-at value="${st.at}" inputmode="decimal" aria-label="Step ${i + 1} starts at" /><span class="unit">%</span></span>
          <span>turn apps down to</span>
          <span class="val"><input class="inp" data-stage-vol value="${st.volume}" inputmode="decimal" aria-label="Step ${i + 1} volume" /><span class="unit">%</span></span>
          ${late ? `<span class="stage-warn">After your mute % (${threshold}%), so it won't be used</span>` : ""}
          <button type="button" class="stage-del" data-stage-del="${i}">Remove</button>
        </div>`;
    })
    .join("");
}

async function stageSave(stages) {
  clearTimeout(stageSaveTimer);
  await mutate((a) => a.set_mute_stages(stages));
  if (latestState) renderStages(latestState, true);
  flashSaved();
}

function stageBind() {
  const box = $("stage-rows");
  box.addEventListener("input", () => {
    if (latestState) $("stage-track").innerHTML = stageTrack(stageRead(), stageThreshold());
  });
  box.addEventListener("change", () => {
    clearTimeout(stageSaveTimer);
    stageSaveTimer = setTimeout(() => stageSave(stageRead()), 150);
  });
  box.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.matches("input")) e.target.blur();
  });
  box.addEventListener("click", (e) => {
    const del = e.target.closest("[data-stage-del]");
    if (!del) return;
    const stages = stageRead();
    stages.splice(Number(del.dataset.stageDel), 1);
    stageSave(stages);
  });
  $("stage-add-btn").addEventListener("click", () => {
    const stages = ((latestState && latestState.mixer && latestState.mixer.stages) || []).map((st) => ({ ...st }));
    if (stages.length >= 4) return;
    const threshold = stageThreshold();
    const last = stages.length ? stages[stages.length - 1] : null;
    const at = last ? Math.min(threshold - 1, Number(last.at) + 10) : Math.max(0, threshold - 20);
    const volume = last ? Math.max(0, Number(last.volume) - 20) : 60;
    stages.push({ at: Math.max(0, Math.round(at)), volume });
    stageSave(stages);
  });
}

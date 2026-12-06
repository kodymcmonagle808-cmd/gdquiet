(function () {
  const api = () => (window.pywebview && window.pywebview.api ? window.pywebview.api : null);

  let latestState = null;
  let recordingTarget = null; // 'watch' | 'deafen' | null
  let resetArmed = false;
  let resetTimer = null;
  let pollTimer = null;
  let mutationEpoch = 0;
  let activeMutations = 0;
  let activeSlider = null;

  const $ = (id) => document.getElementById(id);

  function setSliderFill(el, value) {
    if (!el || activeSlider === el) return;
    const pct = Math.max(0, Math.min(100, Number(value) || 0));
    if (Number(el.value) !== pct) {
      el.value = pct;
    }
    el.style.setProperty("--fill", pct + "%");
  }

  let savedHideTimer = null;

  function flashSaved() {
    document.querySelectorAll(".saved").forEach((el) => el.classList.add("show"));
    clearTimeout(savedHideTimer);
    savedHideTimer = setTimeout(() => {
      document.querySelectorAll(".saved").forEach((el) => el.classList.remove("show"));
    }, 1800);
  }

  // GD Quiet minimized or in the tray (from get_live, the window's real state: a
  // hidden WebView2 can still report "visible"). Every refresh loop slows right down.
  let windowHidden = false;
  function pageHidden() {
    return windowHidden || document.visibilityState === "hidden";
  }

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // Minimal, safe Markdown for release notes: headings, "-"/"*" bullet lists,
  // **bold** and `code`. Text is HTML-escaped before any formatting is added.
  function renderNotesMarkdown(md) {
    const inline = (text) =>
      escapeHtml(text)
        .replace(/`([^`]+)`/g, "<code>$1</code>")
        .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    const out = [];
    let inList = false;
    const closeList = () => {
      if (inList) {
        out.push("</ul>");
        inList = false;
      }
    };
    for (const rawLine of String(md || "").split(/\r?\n/)) {
      const line = rawLine.trim();
      if (!line || /^(-{3,}|\*{3,}|_{3,})$/.test(line)) {
        closeList();
        continue;
      }
      const heading = line.match(/^#{1,6}\s+(.*)$/);
      const bullet = line.match(/^[-*•]\s+(.*)$/);
      if (heading) {
        closeList();
        out.push(`<div class="pn-head">${inline(heading[1])}</div>`);
      } else if (bullet) {
        if (!inList) {
          out.push("<ul>");
          inList = true;
        }
        out.push(`<li>${inline(bullet[1])}</li>`);
      } else {
        closeList();
        out.push(`<p>${inline(line)}</p>`);
      }
    }
    closeList();
    return out.join("");
  }

  async function mutate(fn) {
    if (!api()) return null;
    mutationEpoch += 1;
    const myEpoch = mutationEpoch;
    activeMutations += 1;
    try {
      const st = await fn(api());
      if (st && myEpoch === mutationEpoch) {
        applyState(st);
      }
      return st;
    } finally {
      activeMutations = Math.max(0, activeMutations - 1);
    }
  }

  function tileMeta(procName, displayName, iconDataUrl) {
    if (iconDataUrl) {
      return {
        cls: "has-img",
        svg: `<img class="tile-img" src="${iconDataUrl}" alt="" />`,
      };
    }
    const p = (procName || "").toLowerCase();
    if (p.includes("discord")) {
      return {
        cls: "t-discord",
        svg: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M19.54 5.33A16.5 16.5 0 0 0 15.42 4a11.3 11.3 0 0 0-.52 1.07 15.2 15.2 0 0 0-5.8 0A11.3 11.3 0 0 0 8.58 4a16.5 16.5 0 0 0-4.12 1.33C1.86 9.35 1.15 13.27 1.5 17.13a16.6 16.6 0 0 0 5.04 2.57c.41-.56.77-1.15 1.08-1.78-.59-.22-1.16-.5-1.7-.82.14-.11.28-.22.42-.33 3.28 1.53 6.84 1.53 10.08 0 .14.11.28.22.42.33-.54.32-1.11.6-1.7.82.31.63.67 1.22 1.08 1.78a16.6 16.6 0 0 0 5.04-2.57c.41-4.47-.7-8.35-2.72-11.8ZM8.98 14.77c-.98 0-1.78-.91-1.78-2.02s.78-2.02 1.78-2.02c1 0 1.8.91 1.78 2.02 0 1.11-.78 2.02-1.78 2.02Zm6.04 0c-.98 0-1.78-.91-1.78-2.02s.78-2.02 1.78-2.02c1 0 1.8.91 1.78 2.02 0 1.11-.78 2.02-1.78 2.02Z"/></svg>',
      };
    }
    if (p.includes("chrome")) {
      return {
        cls: "t-chrome",
        svg: '<svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="9" stroke="#60a5fa" stroke-width="1.8"/><circle cx="12" cy="12" r="3.5" fill="#60a5fa"/><path d="M12 8.5h8.29M15.03 13.75l-4.15 7.18M8.97 13.75L4.82 6.57" stroke="#60a5fa" stroke-width="1.7" stroke-linecap="round"/></svg>',
      };
    }
    if (p.includes("obs")) {
      return {
        cls: "t-obs",
        svg: '<svg viewBox="0 0 24 24" fill="none" stroke="#e5e5e7" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 6.5a3.5 3.5 0 0 1 3.03 5.25M7.24 14.75a3.5 3.5 0 0 1 6.06 0M16.76 14.75a3.5 3.5 0 0 1-3.03-5.25"/></svg>',
      };
    }
    if (p.includes("explorer")) {
      return {
        cls: "t-explorer",
        svg: '<svg viewBox="0 0 24 24" fill="none" stroke="#e5b93b" stroke-width="1.7" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>',
      };
    }
    if (p.includes("spotify")) {
      return {
        cls: "t-spotify",
        svg: '<svg viewBox="0 0 24 24" fill="none" stroke="#3fb950" stroke-width="1.9" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M7.5 9.8c3.2-.9 6.6-.6 9.2.7M8.3 12.8c2.6-.7 5.2-.4 7.4.6M9.2 15.7c1.9-.5 3.8-.3 5.4.4"/></svg>',
      };
    }
    const letter = escapeHtml((displayName || procName || "?").charAt(0).toUpperCase());
    return { cls: "", svg: `<span>${letter}</span>` };
  }

  // ---- Processing tab ----
  let perfTimer = null;
  const perfTip = () => $("perf-tip");

  function showPerfTip(evt, strong, rest) {
    const tip = perfTip();
    tip.textContent = "";
    const b = document.createElement("b");
    b.textContent = strong;
    tip.appendChild(b);
    if (rest) tip.appendChild(document.createTextNode(rest));
    tip.hidden = false;
    const x = Math.min(window.innerWidth - tip.offsetWidth - 8, evt.clientX + 14);
    const y = Math.max(8, evt.clientY - tip.offsetHeight - 10);
    tip.style.left = `${x}px`;
    tip.style.top = `${y}px`;
  }
  function hidePerfTip() {
    perfTip().hidden = true;
  }

  function niceMax(v) {
    const steps = [10, 30, 60, 90, 120, 150, 180, 240, 300, 360, 480, 600, 1000, 2000, 5000];
    return steps.find((s) => s >= v) || Math.ceil(v / 1000) * 1000;
  }

  // One series over time: 2px line, 10% area wash, hairline grid, crosshair + tooltip.
  function drawLineChart(box, points, opts) {
    const W = Math.max(240, box.clientWidth || 560);
    const H = Math.max(100, box.clientHeight || 200);
    const L = 40, R = 8, T = 8, B = 20;
    const pw = W - L - R, ph = H - T - B;
    const span = opts.span;
    const good = points.filter((p) => p[1] !== null && p[1] !== undefined);
    if (!good.length) {
      box.innerHTML = `<svg viewBox="0 0 ${W} ${H}"><text class="empty" x="${W / 2}" y="${H / 2}" text-anchor="middle">${escapeHtml(opts.empty)}</text></svg>`;
      box.onpointermove = null;
      return;
    }
    const maxY = niceMax(Math.max(opts.minMax || 0, ...good.map((p) => p[1])) * 1.05);
    const x = (t) => L + pw * (1 + Math.max(-span, Math.min(0, t)) / span);
    const y = (v) => T + ph * (1 - v / maxY);
    let svg = `<svg viewBox="0 0 ${W} ${H}">`;
    // in-level bands
    if (opts.bands) {
      let start = null;
      points.forEach((p, i) => {
        if (p[2] && start === null) start = p[0];
        const end = !p[2] || i === points.length - 1;
        if (start !== null && end) {
          const stop = p[2] ? p[0] : points[Math.max(0, i - 1)][0];
          svg += `<rect class="band" x="${x(start)}" y="${T}" width="${Math.max(1, x(stop) - x(start))}" height="${ph}" />`;
          start = null;
        }
      });
    }
    svg += '<g class="grid">';
    const ticks = [0, maxY / 2, maxY];
    ticks.forEach((v) => (svg += `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" />`));
    svg += '</g><g class="axis">';
    ticks.forEach((v) => (svg += `<text x="${L - 6}" y="${y(v) + 3}" text-anchor="end">${Math.round(v)}${opts.unit}</text>`));
    opts.xTicks.forEach(([t, label]) => (svg += `<text x="${x(t)}" y="${H - 5}" text-anchor="${t === 0 ? "end" : "middle"}">${label}</text>`));
    svg += "</g>";
    if (opts.target) {
      svg += `<line class="target" x1="${L}" x2="${W - R}" y1="${y(opts.target)}" y2="${y(opts.target)}" />`;
    }
    // line segments, broken where there's no value
    let seg = [];
    const flush = () => {
      if (seg.length > 1) {
        const d = seg.map((p) => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(" ");
        svg += `<polygon class="area" points="${x(seg[0][0]).toFixed(1)},${y(0)} ${d} ${x(seg[seg.length - 1][0]).toFixed(1)},${y(0)}" />`;
        svg += `<polyline class="line" points="${d}" />`;
      } else if (seg.length === 1) {
        svg += `<circle class="dot" cx="${x(seg[0][0])}" cy="${y(seg[0][1])}" r="4" />`;
      }
      seg = [];
    };
    points.forEach((p) => (p[1] === null || p[1] === undefined ? flush() : seg.push(p)));
    flush();
    svg += `<line class="cross" id="${box.id}-cross" x1="0" x2="0" y1="${T}" y2="${T + ph}" visibility="hidden" />`;
    svg += `<circle class="dot" id="${box.id}-dot" r="4" visibility="hidden" />`;
    svg += "</svg>";
    box.innerHTML = svg;
    const cross = $(`${box.id}-cross`);
    const dot = $(`${box.id}-dot`);
    box.onpointermove = (evt) => {
      const rect = box.getBoundingClientRect();
      const px = ((evt.clientX - rect.left) / rect.width) * W;
      if (px < L || px > W - R) return box.onpointerleave();
      const t = ((px - L) / pw - 1) * span;
      let near = good[0];
      good.forEach((p) => {
        if (Math.abs(p[0] - t) < Math.abs(near[0] - t)) near = p;
      });
      cross.setAttribute("x1", x(near[0]));
      cross.setAttribute("x2", x(near[0]));
      cross.setAttribute("visibility", "visible");
      dot.setAttribute("cx", x(near[0]));
      dot.setAttribute("cy", y(near[1]));
      dot.setAttribute("visibility", "visible");
      showPerfTip(evt, opts.format(near[1]), ` · ${opts.ago(near[0])}${near[2] ? " · in a level" : ""}`);
    };
    box.onpointerleave = () => {
      cross.setAttribute("visibility", "hidden");
      dot.setAttribute("visibility", "hidden");
      hidePerfTip();
    };
  }

  function agoText(t) {
    const s = Math.round(-t);
    return s < 60 ? `${s}s ago` : `${Math.floor(s / 60)}m ${s % 60}s ago`;
  }

  function renderPerformance(p) {
    const locked = !p.accepted;
    $("perf-locked").hidden = !locked;
    $("perf-body").classList.toggle("locked", locked);
    const fmt = (v, unit = "") => (v === null || v === undefined ? "--" : `${Math.round(v)}${unit}`);
    const s = p.session || {};
    $("perf-now").textContent = fmt(p.current_fps);
    $("perf-avg").textContent = fmt(s.avg_fps);
    $("perf-low").textContent = fmt(s.low_fps);
    $("perf-lag").textContent = s.lag_pct === null || s.lag_pct === undefined ? "--" : `${Number(s.lag_pct).toFixed(1)}%`;
    const ping = p.ping || {};
    $("perf-ping").textContent = !ping.on ? "Off" : ping.current_ms === null || ping.current_ms === undefined ? (ping.history || []).length ? "No reply" : "--" : `${Math.round(ping.current_ms)} ms`;
    let status = "";
    if (!p.enabled) status = "FPS and lag tracking is off (turn it on below).";
    else if (p.status === "waiting" || p.status === "error") status = p.message || "Waiting for Geometry Dash...";
    else if (p.target_fps) status = `Geometry Dash normally runs at about ${Math.round(p.target_fps)} FPS here. The session numbers count time in levels only.`;
    $("perf-status").textContent = status;

    drawLineChart($("perf-fps-chart"), p.history || [], {
      span: 180, unit: "", minMax: (p.target_fps || 60) * 1.0, target: p.target_fps, bands: true,
      empty: p.accepted ? "Waiting for Geometry Dash..." : "Needs game memory reading",
      xTicks: [[-180, "3m ago"], [-120, "2m"], [-60, "1m"], [0, "now"]],
      format: (v) => `${Math.round(v)} FPS`, ago: agoText,
    });
    drawLineChart($("perf-ping-chart"), (ping.history || []).map((h) => [h[0], h[1], false]), {
      span: 1800, unit: "ms", minMax: 60, bands: false,
      empty: ping.on ? "Measuring..." : "Turn on pinging to see it here",
      xTicks: [[-1800, "30m ago"], [-900, "15m"], [0, "now"]],
      format: (v) => `${Math.round(v)} ms`, ago: agoText,
    });

    const levels = p.levels || [];
    const bars = $("perf-bars");
    const top = levels.slice(0, 8);
    const maxLag = Math.max(1, ...top.map((l) => l.lag_pct || 0));
    bars.innerHTML = top.length
      ? top
          .map(
            (l, i) => `<div class="perf-bar" data-i="${i}"><span class="name" title="${escapeHtml(l.name)}">${escapeHtml(l.name)}</span><span class="track"><span class="fill" style="width:${Math.max(0.5, (100 * (l.lag_pct || 0)) / maxLag) * 0.82}%"></span><span class="val">${Number(l.lag_pct || 0).toFixed(1)}%</span></span></div>`
          )
          .join("")
      : '<div class="perf-empty">Play some levels with game memory on to see which ones lag the most.</div>';
    bars.querySelectorAll(".perf-bar").forEach((row) => {
      const l = top[Number(row.dataset.i)];
      row.onpointermove = (evt) =>
        showPerfTip(evt, `${Number(l.lag_pct || 0).toFixed(1)}% lagging`, ` · ${l.name} · avg ${fmt(l.avg_fps)} FPS · lowest ${fmt(l.low_fps)} · ${l.spikes} lag spikes`);
      row.onpointerleave = hidePerfTip;
    });

    const mins = (sec) => (sec >= 60 ? `${Math.floor(sec / 60)}m ${Math.round(sec % 60)}s` : `${Math.round(sec)}s`);
    $("perf-table").innerHTML =
      `<thead><tr><th>Level</th><th>Avg FPS</th><th>Lowest</th><th>Lagging</th><th>Spikes</th><th>Played</th></tr></thead><tbody>` +
      (levels.length
        ? levels
            .map(
              (l) => `<tr><td title="${escapeHtml(l.name)}">${escapeHtml(l.name)}</td><td>${fmt(l.avg_fps)}</td><td>${fmt(l.low_fps)}</td><td>${Number(l.lag_pct || 0).toFixed(1)}%</td><td>${l.spikes}</td><td>${mins(l.seconds)}</td></tr>`
            )
            .join("")
        : '<tr><td colspan="6" class="perf-empty">No levels yet.</td></tr>') +
      "</tbody>";
  }

  // ---- Levels tab: where you die ----
  let deathTimer = null;
  let deathKey = "";
  let deathData = null;

  function renderDeaths(d) {
    deathData = d;
    const sel = $("death-level");
    const levels = d.levels || [];
    const sig = levels.map((l) => `${l.key}:${l.deaths}`).join("|");
    if (sel.dataset.sig !== sig && document.activeElement !== sel) {
      sel.dataset.sig = sig;
      sel.innerHTML = levels
        .map((l) => `<option value="${escapeHtml(l.key)}">${escapeHtml(l.name)} (${l.deaths})</option>`)
        .join("");
    }
    if (document.activeElement !== sel && d.key) sel.value = d.key;
    sel.parentElement.hidden = !levels.length;
    const s = d.summary;
    $("death-empty").hidden = Boolean(s && s.total);
    $("death-body").hidden = !(s && s.total);
    if (!s || !s.total) return;
    const max = Math.max(1, ...s.groups);
    const chart = $("death-chart");
    chart.innerHTML =
      s.groups
        .map((n, i) => `<div class="col${n ? "" : " zero"}" data-i="${i}" style="height:${n ? Math.max(3, (100 * n) / max) : 0}%"></div>`)
        .join("") +
      (d.threshold !== null && d.threshold !== undefined
        ? `<div class="mark" style="left:${Math.max(0, Math.min(100, d.threshold))}%"><span>mute ${Number(d.threshold).toFixed(0)}%</span></div>`
        : "");
    chart.querySelectorAll(".col").forEach((col) => {
      const i = Number(col.dataset.i);
      col.onpointermove = (evt) =>
        showPerfTip(evt, `${s.groups[i]} ${s.groups[i] === 1 ? "death" : "deaths"}`, ` · ${i * 2}-${i * 2 + 2}%`);
      col.onpointerleave = hidePerfTip;
    });
    const worst = s.spots[0];
    let summary = `<b>${s.total}</b> ${s.total === 1 ? "death" : "deaths"} recorded.`;
    if (worst) summary += ` You die most at <b>${worst.from}-${worst.to}%</b>.`;
    if (s.suggested !== null && s.suggested !== undefined) {
      summary += ` Suggested mute %: <b>${s.suggested}%</b> (only about 1 in 4 of your runs get past it).`;
    } else {
      summary += " A suggested mute % shows after 20 deaths.";
    }
    $("death-summary").innerHTML = summary;
    $("death-spots").innerHTML = s.spots
      .map((sp) => `<li>${sp.from}-${sp.to}%: ${sp.deaths} ${sp.deaths === 1 ? "death" : "deaths"}</li>`)
      .join("");
    const use = $("death-use-btn");
    use.hidden = !(d.saved_level && s.suggested !== null && s.suggested !== undefined);
    if (!use.hidden) use.textContent = `Use ${s.suggested}% for this level`;
  }

  async function deathLoop() {
    clearTimeout(deathTimer);
    if (!$("view-levels").classList.contains("on")) return;
    try {
      if (api() && api().get_deaths && !pageHidden()) renderDeaths(await api().get_deaths(deathKey));
    } catch (_) {}
    deathTimer = setTimeout(deathLoop, 5000);
  }

  async function perfLoop() {
    clearTimeout(perfTimer);
    if (!$("view-processing").classList.contains("on")) return;
    try {
      if (api() && api().get_performance && !pageHidden()) renderPerformance(await api().get_performance());
    } catch (_) {}
    perfTimer = setTimeout(perfLoop, 1000);
  }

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

  function mixSave(key, level) {
    const lvl = Math.max(0, Math.min(100, Math.round(level)));
    if (lvl > 0) mixLastOn[key] = lvl;
    return mutate((a) =>
      key === MIX_DEFAULT ? a.set_default_mute_volume(lvl) : a.set_app_mute_volume(key, lvl, mixScope)
    ).then(flashSaved);
  }

  // Keyboard and wheel changes come in bursts: show each step, save once it settles.
  function mixNudge(key, level) {
    const lvl = Math.max(0, Math.min(100, Math.round(level)));
    mixShow(mixStrip(key), lvl, mixFind(key));
    clearTimeout(mixPending[key]);
    mixPending[key] = setTimeout(async () => {
      try {
        await mixSave(key, lvl);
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

  // ---- Apps list refreshes itself while you look at it ----
  let appsRefreshTimer = null;
  async function appsRefreshLoop() {
    clearTimeout(appsRefreshTimer);
    const visible = ["view-apps", "view-mixer"].some((id) => $(id).classList.contains("on"));
    if (!visible) return;
    if (!pageHidden() && activeMutations === 0 && api() && api().refresh_windows) {
      try {
        const epoch = mutationEpoch;
        const st = await api().refresh_windows();
        if (activeMutations === 0 && epoch === mutationEpoch) applyState(st);
      } catch (_) {}
    }
    appsRefreshTimer = setTimeout(appsRefreshLoop, 4000);
  }

  function showPage(page) {
    document.querySelectorAll("nav button[data-page]").forEach((btn) => {
      btn.classList.toggle("on", btn.dataset.page === page);
    });
    document.querySelectorAll(".view").forEach((v) => {
      v.classList.toggle("on", v.id === "view-" + page);
    });
    if (page === "processing") perfLoop();
    if (page === "heart") heartLoop();
    if (page === "mixer") mixerLoop();
    if (page === "obs") requestAnimationFrame(ovScale);
    if (latestState) renderOverlay(latestState); // load or unload the preview right away
    clearTimeout(appsRefreshTimer);
    if (page === "apps" || page === "mixer") appsRefreshTimer = setTimeout(appsRefreshLoop, 1500);

    if (page === "levels") deathLoop();
    hidePerfTip();
  }

  function renderTestChart(testData, threshold) {
    const svg = $("test-svg");
    const empty = $("test-empty");
    const threshLine = $("test-thresh-line");
    const threshLbl = $("test-thresh-lbl");
    const thresh = Math.max(0, Math.min(100, Number(threshold) || 0));

    if (!activeSlider) {
      threshLine.style.bottom = thresh + "%";
      threshLbl.textContent = `${Math.round(thresh)}% threshold`;
    }

    const samples = (testData && testData.samples) || [];
    const duration = Math.max(1, Number((testData && testData.duration_s) || 30));
    const lastSample = samples.length ? samples[samples.length - 1] : null;
    const sig = `${samples.length}:${duration}:${lastSample ? lastSample[0] + "," + lastSample[1] : ""}`;
    if (svg.dataset.sig === sig) return;
    svg.dataset.sig = sig;

    if (!samples.length) {
      svg.innerHTML = "";
      empty.style.display = "grid";
      return;
    }
    empty.style.display = "none";

    const W = 600;
    const H = 210;
    let html = `<defs><linearGradient id="chartFill" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#82d1e0" stop-opacity="0.18"/><stop offset="100%" stop-color="#82d1e0" stop-opacity="0.01"/></linearGradient></defs>`;
    let pts = [];
    const flush = () => {
      if (pts.length >= 2) {
        const d = pts.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
        const firstX = pts[0][0].toFixed(1);
        const lastX = pts[pts.length - 1][0].toFixed(1);
        html += `<polygon fill="url(#chartFill)" points="${firstX},${H} ${d} ${lastX},${H}" />`;
        html += `<polyline fill="none" stroke="#82d1e0" stroke-width="1.9" stroke-linejoin="round" stroke-linecap="round" points="${d}" />`;
      } else if (pts.length === 1) {
        html += `<circle cx="${pts[0][0].toFixed(1)}" cy="${pts[0][1].toFixed(1)}" r="2.4" fill="#82d1e0" />`;
      }
      pts = [];
    };

    for (const pair of samples) {
      const elapsed = pair[0];
      const pct = pair[1];
      if (pct === null || pct === undefined) {
        flush();
        continue;
      }
      const x = Math.max(0, Math.min(W, (elapsed / duration) * W));
      const y = Math.max(2, Math.min(H - 2, H - (pct / 100) * H));
      pts.push([x, y]);
    }
    flush();
    svg.innerHTML = html;
  }

  function renderApps(state) {
    const cfg = state.cfg || {};
    const selected = new Set((cfg.selected_apps || []).map((s) => s.toLowerCase()));
    const query = ($("apps-search").value || "").trim().toLowerCase();
    const audioMode = cfg.audio_mode === "duck" ? "duck" : "mute";
    const pct = Math.round(Number(cfg.mute_at_percent ?? 50));

    $("apps-heading").textContent = audioMode === "duck" ? "Apps to duck" : "Apps to mute";
    if ($("apps-lead")) {
      $("apps-lead").textContent = "Geometry Dash is always excluded and will never be muted.";
    }
    const nSel = selected.size;
    $("apps-sum-count").textContent = `${nSel} ${nSel === 1 ? "app" : "apps"} selected`;
    $("apps-sum-desc").textContent = `${audioMode === "duck" ? "Ducked" : "Muted"} past ${pct}% and restored when the attempt ends.`;
    $("apps-sum-thresh").textContent = `${pct}%`;
    $("apps-sum-label").textContent = "Threshold";
    if (document.activeElement !== $("apps-bg-check")) {
      $("apps-bg-check").checked = Boolean(cfg.show_background_audio);
    }

    const targets = (state.targets || []).filter((t) => {
      if (!query) return true;
      return (
        (t.display_name || "").toLowerCase().includes(query) ||
        (t.process_name || "").toLowerCase().includes(query) ||
        (t.window_titles || []).some((w) => w.toLowerCase().includes(query))
      );
    });

    const body = $("apps-list-body");
    $("apps-count-foot").textContent = `${targets.length} ${targets.length === 1 ? "window" : "windows"} found`;

    const mixLevels = {};
    ((state.mixer && state.mixer.channels) || []).forEach((c) => (mixLevels[c.process_name] = c.level));
    const mixPauses = new Set(((state.mixer && state.mixer.channels) || []).filter((c) => c.pause).map((c) => c.process_name));
    const sig = JSON.stringify({
      q: query,
      mode: audioMode,
      mix: mixLevels,
      pause: [...mixPauses].sort(),
      sel: Array.from(selected).sort(),
      rows: targets.map((t) => [t.process_name, t.display_name, t.window_titles, t.has_audio, t.currently_muted, Boolean(t.icon_data_url)]),
    });
    if (body.dataset.sig === sig) {
      return;
    }
    body.dataset.sig = sig;

    if (!targets.length) {
      body.innerHTML = `<div class="list-empty">${
        query
          ? "No open windows match your search."
          : "No open windows detected. Open an app and click Refresh windows."
      }</div>`;
      return;
    }

    body.innerHTML = targets
      .map((t) => {
        const isSel = selected.has((t.process_name || "").toLowerCase());
        const meta = tileMeta(t.process_name, t.display_name, t.icon_data_url);
        const winTxt =
          t.window_titles && t.window_titles.length
            ? t.window_titles.slice(0, 2).join(" · ")
            : "Background audio session";

        let pillCls = "window";
        let pillTxt = "Window only";
        if (t.currently_muted) {
          pillCls = "muted";
          pillTxt = "Muted";
        } else if (t.has_audio) {
          pillCls = "active";
          pillTxt = "Audio active";
        }

        const lvl = mixLevels[(t.process_name || "").toLowerCase()];
        const pauses = mixPauses.has((t.process_name || "").toLowerCase());
        const actTxt = !isSel
          ? "Select"
          : pauses
          ? "Will pause"
          : lvl === undefined
          ? audioMode === "duck" ? "Will duck" : "Will mute"
          : lvl <= 0
          ? "Will mute"
          : lvl >= 100
          ? "Untouched"
          : `To ${lvl}%`;
        return `
          <div class="trow ${isSel ? "is-selected" : ""}" data-proc="${escapeHtml(t.process_name)}">
            <div class="app-cell">
              <span class="tile ${meta.cls}">${meta.svg}</span>
              <div style="min-width:0">
                <div class="app-title-line">
                  <span class="app-name">${escapeHtml(t.display_name)}</span>
                  <span class="app-exe">${escapeHtml(t.process_name)}</span>
                </div>
                <div class="app-win">${escapeHtml(winTxt)}</div>
              </div>
            </div>
            <div><span class="pill ${pillCls}"><span class="dot"></span>${pillTxt}</span></div>
            <button type="button" class="act ${isSel ? "on" : ""}">${actTxt}</button>
          </div>
        `;
      })
      .join("");
  }

  function applyRegionBoxPosition(cfg) {
    const box = $("cap-region-box");
    const lbl = $("cap-region-box-lbl");
    const mode = cfg.watch_mode;
    const reg = cfg.custom_region;

    if (mode === "custom_region" && reg) {
      if (reg.kind === "window_rel") {
        const x = Math.max(0, Math.min(85, Number(reg.rx || 0) * 100));
        const y = Math.max(0, Math.min(85, Number(reg.ry || 0) * 100));
        const w = Math.max(8, Math.min(100 - x, Number(reg.rw || 0.3) * 100));
        const h = Math.max(8, Math.min(100 - y, Number(reg.rh || 0.12) * 100));
        box.style.left = x + "%";
        box.style.right = "auto";
        box.style.width = w + "%";
        box.style.top = y + "%";
        box.style.height = h + "%";
        lbl.textContent = reg.preset || "Custom region";
      } else {
        box.style.left = "20%";
        box.style.right = "20%";
        box.style.width = "auto";
        box.style.top = "18%";
        box.style.height = "18%";
        lbl.textContent = "Custom screen";
      }
    } else {
      box.style.left = "24%";
      box.style.right = "24%";
      box.style.width = "auto";
      box.style.top = "8%";
      box.style.height = "15%";
      lbl.textContent = "Auto · Top 10%";
    }
  }

  function renderAccount(account) {
    const acct = account || { configured: false, status: "signed_out", message: "", user: null };
    const signedIn = acct.status === "signed_in" && acct.user;
    const waiting = acct.status === "waiting";

    $("acct-in").hidden = !signedIn;
    const btn = $("acct-signin-btn");
    btn.hidden = Boolean(signedIn);
    btn.disabled = !acct.configured;
    btn.classList.toggle("waiting", waiting);
    $("acct-signin-txt").textContent = waiting
      ? "Waiting for browser · Cancel"
      : acct.configured
      ? "Sign in with Discord"
      : "Discord sign-in unavailable";

    if (signedIn) {
      const u = acct.user;
      $("acct-name").textContent = u.display_name || "Discord user";
      $("acct-handle").textContent = u.username && u.username !== u.display_name ? "@" + u.username : "";
      const img = $("acct-avatar");
      if (u.avatar_url) {
        if (img.dataset.src !== u.avatar_url) {
          img.dataset.src = u.avatar_url;
          img.src = u.avatar_url;
        }
        img.hidden = false;
      } else {
        img.hidden = true;
      }
      $("acct-initial").textContent = (u.display_name || "?").trim().charAt(0).toUpperCase();
    }

    const msg = $("acct-msg");
    const text = !acct.configured && !signedIn ? "This build has no Supabase settings." : acct.message || "";
    msg.textContent = text;
    msg.hidden = !text || (signedIn && !waiting && text.startsWith("Signed in"));
  }

  let levelsSignature = "";
  // Difficulty faces from the player's own Geometry Dash ({} until found).
  let diffIcons = {};
  let diffIconsWait = 5000;
  async function loadDifficultyIcons() {
    try {
      if (api() && api().get_difficulty_icons) {
        const icons = (await api().get_difficulty_icons()) || {};
        if (Object.keys(icons).length > Object.keys(diffIcons).length) {
          diffIcons = icons;
          levelsSignature = "";  // redraw the Levels list with the faces
          const box = $("set-diff-pcts");
          if (box) box.dataset.sig = "";
        }
      }
    } catch (_) {}
    // Until all 12 faces are in (the game wasn't open yet): ask again, less and less often.
    if (Object.keys(diffIcons).length < 12) {
      diffIconsWait = Math.min(diffIconsWait * 2, 60000);
      setTimeout(loadDifficultyIcons, diffIconsWait);
    }
  }
  function faceImg(difficulty, cls, label) {
    const src = diffIcons[difficulty];
    return src ? `<img class="${cls}" src="${escapeHtml(src)}" alt="${escapeHtml(label || "")}" title="${escapeHtml(label || "")}" />` : "";
  }
  let openGroups = new Set(); // levels whose startpos copies are shown
  try {
    openGroups = new Set(JSON.parse(localStorage.getItem("gdq-open-startpos") || "[]"));
  } catch (_) {}
  let editingAppsKey = null; // level whose app picker is open
  let appsDraft = new Set(); // apps ticked in the open picker
  let armedDeleteKey = null;
  let armedResetKey = null;
  let armedResetTimer = null;
  let armedDeleteTimer = null;

  function renderLevelLabel(state) {
    const cfg = state.cfg || {};
    const info = state.level_label || {};
    const on = Boolean(cfg.level_label_enabled);

    // The Levels tab (and its settings) only exist while the beta setting is on.
    $("nav-levels").hidden = !on;
    $("set-auto-add-row").hidden = !on;
    $("set-level-only-row").hidden = !on;
    $("set-demons-only-row").hidden = !on;
    $("set-diff-start-row").hidden = !on;
    $("set-online-lookup-row").hidden = !on;
    renderDifficultyPercents(state, on);
    const gate = info.mute_gate || "";
    $("lvl-gate").hidden = !gate;
    $("lvl-gate").textContent = gate;
    $("lvl-gate").classList.toggle("bad", gate.startsWith("Not muting"));
    if (!on && $("view-levels").classList.contains("on")) showPage("overview");

    $("lvl-region-desc").textContent = info.region_description || "Default · left 30% of the game window";
    $("lvl-active").textContent = info.active_level || "None yet";
    const scan = info.scan_status || "Off";
    $("lvl-status-txt").textContent = scan;
    $("lvl-status-dot").className =
      "dot " + (scan.startsWith("Scanning") ? "ok" : scan.startsWith("Scan error") ? "bad" : "wait");
    renderLevelTest(info.test);
    const find = info.find;
    const findMsg = $("lvl-find-msg");
    const showFind = Boolean(find && Date.now() / 1000 - find.at < 30);
    findMsg.hidden = !showFind;
    if (showFind) {
      findMsg.textContent = find.message;
      findMsg.classList.toggle("bad", !find.ok);
    }
    const raw = (info.last_raw || "").replace(/\s+/g, " ").trim();
    $("lvl-raw").textContent = "Raw OCR: " + (raw ? raw.slice(0, 120) : on ? "(nothing read yet)" : "(off)");
    renderLevels(state.levels || []);
    renderLevelSync(state);
  }

  // Copy text: Windows' own clipboard through GD Quiet first (the web view's can
  // fail without saying so), then the web view's. True if it was copied.
  async function copyText(text) {
    try {
      if (api() && (await api().copy_text(text))) return true;
    } catch (_) {
      /* fall through to the web view's clipboard */
    }
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (_) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      return ok;
    }
  }

  function timeAgo(unixSeconds) {
    const s = Math.max(0, Math.round(Date.now() / 1000 - unixSeconds));
    if (s < 10) return "just now";
    if (s < 60) return `${s}s ago`;
    if (s < 3600) return `${Math.floor(s / 60)}m ago`;
    return `${Math.floor(s / 3600)}h ago`;
  }

  function renderLevelSync(state) {
    const sync = state.level_sync || {};
    const account = state.account || {};
    const signedIn = account.status === "signed_in" || (account.status === "waiting" && account.user);
    let text;
    let dot = "wait";
    if (!signedIn) {
      text = "Sign in with Discord to sync your levels between PCs.";
    } else if (sync.status === "error") {
      text = "Sync problem: " + (sync.message || "unknown error");
      dot = "bad";
    } else if (sync.status === "syncing" && !sync.last_sync_at) {
      text = "Syncing your levels…";
    } else if (sync.last_sync_at) {
      text = `Synced to your Discord account · ${timeAgo(sync.last_sync_at)}`;
      dot = "ok";
    } else {
      text = "Waiting to sync your levels…";
    }
    $("lvl-sync-txt").textContent = text;
    $("lvl-sync-dot").className = "dot " + dot;
    $("lvl-sync-btn").hidden = !signedIn;
  }

  function renderLevelTest(test) {
    const box = $("lvl-test");
    if (!test) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    box.classList.toggle("ok", Boolean(test.ok));
    box.classList.toggle("bad", !test.ok);
    let head;
    if (!test.ok) head = test.problem || "Nothing detected.";
    else if (test.matched_name && test.matched_enabled === false)
      head = `Detected — matches "${test.matched_name}", but that level is switched off.`;
    else if (test.matched_name) head = `Detected — this will load your "${test.matched_name}" settings.`;
    else head = "Detected — not in your levels yet. It'll be added when you play it, or add it on the left.";
    $("lvl-test-head").textContent = head;

    const img = $("lvl-test-img");
    if (test.preview) {
      if (img.dataset.src !== test.preview) {
        img.dataset.src = test.preview;
        img.src = test.preview;
      }
      img.hidden = false;
    } else {
      img.hidden = true;
    }
    $("lvl-test-read").textContent = test.name
      ? test.level_id
        ? `${test.name} · ID ${test.level_id}`
        : `${test.name} · no ID in label (matching by name)`
      : test.level_id
      ? `ID ${test.level_id}`
      : "—";
    $("lvl-test-match-row").hidden = !test.ok;
    $("lvl-test-match").textContent = test.matched_name || "No saved level";
    $("lvl-test-raw").textContent = "Raw OCR: " + (test.raw || "(no text)");
  }

  // Levels tab order. Favorites always come first, then the chosen order, then the name.
  const DIFFICULTY_ORDER = ["auto", "easy", "normal", "hard", "harder", "insane",
    "easy_demon", "medium_demon", "hard_demon", "insane_demon", "extreme_demon"];
  const LEVEL_SORTS = {
    name: () => 0,
    recent: (a, b) => (b.last_played || 0) - (a.last_played || 0),
    best: (a, b) => (b.best || 0) - (a.best || 0),
    attempts: (a, b) => (b.attempts || 0) - (a.attempts || 0),
    difficulty: (a, b) => DIFFICULTY_ORDER.indexOf(b.difficulty) - DIFFICULTY_ORDER.indexOf(a.difficulty),
    threshold: (a, b) => {
      const av = a.threshold === null || a.threshold === undefined ? Infinity : Number(a.threshold);
      const bv = b.threshold === null || b.threshold === undefined ? Infinity : Number(b.threshold);
      return av === bv ? 0 : av < bv ? -1 : 1;
    },
  };
  // Filter chips above the list. Counts show how many levels each one keeps.
  const LEVEL_FILTERS = [
    ["all", "All", () => true],
    ["favorites", "Favorites", (l) => l.favorite],
    ["demons", "Demons", (l) => (l.difficulty || "").endsWith("_demon")],
    ["on", "Switched on", (l) => l.enabled],
    ["off", "Switched off", (l) => !l.enabled],
    ["zone", "Mute zone", (l) => l.until !== null && l.until !== undefined],
  ];
  let levelFilter = null; // set from settings on first render
  let savedLevelFilter = null; // the saved setting last seen (follows Reset to defaults)
  function renderLevelChips(allLevels) {
    const box = $("lvl-chips");
    const sig = levelFilter + "|" + LEVEL_FILTERS.map(([id, , fn]) => allLevels.filter(fn).length).join(",");
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    box.hidden = allLevels.length === 0;
    box.innerHTML = LEVEL_FILTERS.map(([id, label, fn]) => {
      const n = allLevels.filter(fn).length;
      if (id !== "all" && id !== levelFilter && n === 0) return "";
      return `<button type="button" class="lvl-chip${id === levelFilter ? " on" : ""}" data-level-filter="${id}" aria-pressed="${id === levelFilter}">${label}<span class="n">${n}</span></button>`;
    }).join("");
  }

  function sortLevels(levels, how) {
    const by = LEVEL_SORTS[how] || LEVEL_SORTS.name;
    return [...levels].sort(
      (a, b) =>
        (b.favorite ? 1 : 0) - (a.favorite ? 1 : 0) ||
        by(a, b) ||
        a.name.localeCompare(b.name, undefined, { sensitivity: "base" })
    );
  }

  function renderLevels(allLevels) {
    const list = $("lvl-list");
    const query = ($("lvl-search").value || "").trim().toLowerCase();
    const sortSel = $("lvl-sort");
    const how = (latestState && latestState.cfg && latestState.cfg.levels_sort) || "name";
    if (document.activeElement !== sortSel && sortSel.value !== how) sortSel.value = how;
    const savedFilter = (latestState && latestState.cfg && latestState.cfg.levels_filter) || "all";
    if (levelFilter === null || savedFilter !== savedLevelFilter) levelFilter = savedFilter;
    savedLevelFilter = savedFilter;
    const chip = (LEVEL_FILTERS.find(([id]) => id === levelFilter) || LEVEL_FILTERS[0])[2];
    renderLevelChips(allLevels);
    const filtered = allLevels.filter(
      (l) => chip(l) && (!query || l.name.toLowerCase().includes(query) || String(l.level_id || "").includes(query))
    );
    const levels = sortLevels(filtered, sortSel.value || how);
    // Startpos copies go under the level they're a copy of (when it's in the list too).
    const shownKeys = new Set(levels.map((l) => l.key));
    const kids = {};
    const top = [];
    const parentOf = {};
    levels.forEach((l) => (parentOf[l.key] = l.parent));
    levels.forEach((l) => {
      // One level of grouping: a copy whose level is itself under another stays at the top (never hidden).
      if (l.parent && shownKeys.has(l.parent) && !parentOf[l.parent]) (kids[l.parent] = kids[l.parent] || []).push(l);
      else top.push(l);
    });
    const rows = [];
    top.forEach((l) => {
      const mine = kids[l.key] || [];
      // Open when you chose to, while searching, or while you're playing one of them.
      const open = mine.length > 0 && (openGroups.has(l.key) || Boolean(query) || mine.some((c) => c.active));
      rows.push({ l, child: false, count: mine.length, open });
      if (open) mine.forEach((c) => rows.push({ l: c, child: true, count: 0, open: false }));
    });
    $("lvl-empty").hidden = allLevels.length > 0;
    $("lvl-nomatch").hidden = !(allLevels.length > 0 && levels.length === 0);
    // Only rebuild when something changed, and never while the user is typing in a row.
    const targets = (latestState && latestState.targets) || [];
    const sig =
      JSON.stringify(levels) +
      "|" + armedDeleteKey + "|" + armedResetKey + "|" + query + "|" + levelFilter + "|" + (sortSel.value || how) + "|" + editingAppsKey + "|" + [...appsDraft].sort().join(",") +
      "|" + targets.map((t) => t.process_name).join(",") + "|" + [...openGroups].sort().join(",");
    const typing =
      document.activeElement && list.contains(document.activeElement) && document.activeElement.matches("input[data-level-threshold], input[data-level-until]");
    if (sig === levelsSignature || typing) return;
    levelsSignature = sig;
    // Levels a startpos copy can go under: every level that isn't a copy itself.
    const parentChoices = allLevels
      .filter((p) => !p.startpos)
      .sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" }));
    list.innerHTML = rows
      .map(({ l, child, count, open }) => {
        const key = escapeHtml(l.key);
        const group = count
          ? `<button type="button" class="lvl-group-btn${open ? " open" : ""}" data-level-group aria-expanded="${open}" title="${open ? "Hide" : "Show"} its startpos copies"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 4l4 4-4 4"/></svg>${count} startpos</button>`
          : "";
        const spTag = l.startpos ? '<span class="lvl-sp-tag" title="A startpos copy of a level">Startpos</span>' : "";
        // "Group under": on startpos copies (and anything put under a level by hand).
        let groupPick = "";
        if (l.startpos || l.parent_choice) {
          const choice = l.parent_choice || "";
          const opts = parentChoices
            .filter((p) => p.key !== l.key)
            .map((p) => `<option value="${escapeHtml(p.key)}"${choice === p.key ? " selected" : ""}>${escapeHtml(p.name)}</option>`)
            .join("");
          const autoName = !choice && l.parent ? (allLevels.find((p) => p.key === l.parent) || {}).name : "";
          // Its own line: inline, a long level name pushed the list out of the row.
          groupPick = `<label class="lvl-under" title="Which level this startpos copy is listed under"><span>Under</span><select data-level-parent aria-label="Group ${escapeHtml(l.name)} under">
            <option value=""${choice ? "" : " selected"}>${autoName ? `${escapeHtml(autoName)} (auto)` : "Automatic"}</option>
            <option value="none"${choice === "none" ? " selected" : ""}>Nothing (on its own)</option>${opts}</select></label>`;
        }
        const armed = armedDeleteKey === l.key;
        const apps = !l.has_apps ? "Current apps" : l.app_count === 1 ? "1 app" : `${l.app_count} apps`;
        // A line of details: each item stays in one piece, lines only break between
        // items, and the CSS hides the dot in front of whichever item starts a line.
        const bits = (items, cls = "") =>
          `<span class="lvl-line${cls ? " " + cls : ""}"><span class="lvl-bits">${items
            .filter(Boolean)
            .map((html) => `<span class="bit">${html}</span>`)
            .join("")}</span></span>`;
        const idTxt = l.level_id ? `ID ${escapeHtml(l.level_id)}` : "No ID";
        const isDemon = (l.difficulty || "").endsWith("_demon");
        const diffBits = [
          l.stars !== null && l.stars !== undefined && l.stars > 0 ? `★${Number(l.stars)}` : "",
          l.difficulty_name ? escapeHtml(l.difficulty_name) : "",
        ].filter(Boolean);
        const diffTxt = diffBits.length
          ? `<span class="lvl-diff${isDemon ? " demon" : ""}" title="Read from game memory">${diffBits.join(" ")}</span>`
          : "";
        const bestTxt = (v) => `${Number(v).toFixed(v >= 99.95 || Number.isInteger(Number(v)) ? 0 : 2)}%`;
        const statsTxt =
          l.best || l.attempts || l.practice_best
            ? bits(
                [
                  `<span${l.stats_from_game ? ' title="From Geometry Dash"' : ""}>Best ${bestTxt(l.best)}</span>`,
                  l.attempts ? `${l.attempts} ${l.attempts === 1 ? "attempt" : "attempts"}` : "",
                  l.practice_best ? `Practice ${bestTxt(l.practice_best)}` : "",
                  `<button type="button" class="lvl-reset${armedResetKey === l.key ? " armed" : ""}" data-level-reset title="Clear this level's best % and attempts">${
                    armedResetKey === l.key ? "Click again to reset" : "Reset stats"
                  }</button>`,
                ],
                "lvl-stats",
              )
            : "";
        const face = l.difficulty ? faceImg(l.difficulty, "lvl-face", l.difficulty_name) : "";
        const fav = `<button type="button" class="lvl-fav${l.favorite ? " on" : ""}" data-level-fav aria-pressed="${l.favorite ? "true" : "false"}" title="${l.favorite ? "Remove from favorites" : "Favorite: keep at the top"}" aria-label="${l.favorite ? "Remove" : "Add"} ${escapeHtml(l.name)} ${l.favorite ? "from" : "to"} favorites"><svg viewBox="0 0 16 16" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round" fill="none"><path d="M8 1.8l1.9 3.9 4.3.6-3.1 3 .7 4.3L8 11.6l-3.8 2 .7-4.3-3.1-3 4.3-.6z"/></svg></button>`;
        return `<div class="lvl-row${l.enabled ? "" : " off"}${l.active ? " active" : ""}${l.favorite ? " fav" : ""}${child ? " child" : ""}${open ? " group-open" : ""}" data-key="${key}">
          ${fav}${face}<div class="lvl-main">
            <b title="${escapeHtml(l.name)}">${spTag}<span class="lvl-name">${escapeHtml(l.name)}</span>${group}</b>
            ${bits([
              l.active ? "<em>Playing now</em>" : "",
              diffTxt,
              idTxt,
              `<button type="button" class="lvl-apps-btn" data-level-apps title="Choose which apps this level mutes">${apps}</button>`,
            ])}
            ${statsTxt}${groupPick}
          </div>
          <div class="lvl-zone" title="Mute from the first % until the second. Leave the second empty to stay muted to the end.">
            <div class="val lvl-pct"><input class="inp" data-level-threshold value="${l.threshold === null || l.threshold === undefined ? "" : Number(l.threshold)}" placeholder="—" aria-label="Threshold for ${escapeHtml(l.name)}" /><span class="unit">%</span></div>
            <span class="to">to</span>
            <div class="val lvl-pct"><input class="inp" data-level-until value="${l.until === null || l.until === undefined ? "" : Number(l.until)}" placeholder="end" aria-label="Unmute again at, for ${escapeHtml(l.name)}" /><span class="unit">%</span></div>
          </div>
          <button type="button" class="toggle${l.enabled ? " on" : ""}" data-level-toggle aria-label="Use settings for ${escapeHtml(l.name)}"></button>
          <button type="button" class="lvl-del${armed ? " armed" : ""}" data-level-delete>${armed ? "Confirm" : "Remove"}</button>
        </div>${editingAppsKey === l.key ? renderAppsPicker(l, targets) : ""}`;
      })
      .join("");
  }

  // Game memory tab: what's being read right now.
  function renderMemoryLive(mem) {
    const live = mem.accepted ? mem.live : null;
    $("mem-live").classList.toggle("locked", !mem.accepted);
    $("mem-live-empty").hidden = Boolean(live);
    $("mem-live-body").hidden = !live;
    if (!live) return;
    const sig = JSON.stringify(live) + "|" + Object.keys(diffIcons).length;
    if ($("mem-live-body").dataset.sig === sig) return;
    $("mem-live-body").dataset.sig = sig;
    $("mem-live-name").textContent = live.name || "(no name)";
    const sub = [];
    if (live.level_id) sub.push(`ID ${live.level_id}`);
    if (live.difficulty_name) sub.push(live.difficulty_name);
    if (live.stars) sub.push(`★${live.stars}`);
    $("mem-live-sub").textContent = sub.join(" · ");
    const src = live.difficulty ? diffIcons[live.difficulty] : "";
    $("mem-live-face").hidden = !src;
    if (src) $("mem-live-face").src = src;
    const cell = (label, value) =>
      `<div class="mem-live-cell"><span>${escapeHtml(label)}</span><b>${value === null || value === undefined ? "—" : escapeHtml(String(value))}</b></div>`;
    const pct = (v) => (v === null || v === undefined ? null : `${v}%`);
    $("mem-live-grid").innerHTML = [
      cell("Now", live.percent === null || live.percent === undefined ? null : `${Number(live.percent).toFixed(2)}%`),
      cell("Best", pct(live.best)),
      cell("Practice best", pct(live.practice_best)),
      cell("Attempts", live.attempts),
      cell("Stars", live.stars),
      cell("Difficulty", live.difficulty_name || null),
    ].join("");
  }

  // Starting % for each difficulty (Settings), used when a level is auto-added.
  function renderDifficultyPercents(state, levelsOn) {
    const box = $("set-diff-pcts");
    const cfg = state.cfg || {};
    box.hidden = !levelsOn;
    box.classList.toggle("off", !cfg.level_difficulty_start);
    if (box.contains(document.activeElement)) return;  // don't overwrite what's being typed
    const rows = state.difficulties || [];
    const sig = JSON.stringify(rows);
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    box.innerHTML = rows
      .map((d) => {
        const v = d.start_pct === null || d.start_pct === undefined ? "" : Number(d.start_pct);
        return `<label class="diff-pct"><span>${faceImg(d.id, "diff-face", d.name)}${escapeHtml(d.name)}</span><span class="val"><input class="inp" data-diff-key="${escapeHtml(d.id)}" value="${v}" placeholder="—" inputmode="decimal" aria-label="Starting % for ${escapeHtml(d.name)}" /><span class="unit">%</span></span></label>`;
      })
      .join("");
  }

  function renderAppsPicker(level, targets) {
    const names = new Map();
    targets.forEach((t) => names.set(t.process_name.toLowerCase(), t.display_name || t.process_name));
    // Keep apps the level already has even if they aren't open right now.
    (level.apps || []).forEach((a) => {
      if (!names.has(a)) names.set(a, a + " (not open)");
    });
    const items = [...names.entries()].sort((a, b) => a[1].localeCompare(b[1]));
    const rows = items.length
      ? items
          .map(
            ([proc, label]) =>
              `<label class="lvl-app"><input type="checkbox" data-app-proc="${escapeHtml(proc)}"${
                appsDraft.has(proc) ? " checked" : ""
              } /><span>${escapeHtml(label)}</span></label>`
          )
          .join("")
      : '<div class="lvl-apps-empty">No apps with open windows found. Open the apps you want muted, then try again.</div>';
    return `<div class="lvl-apps" data-key="${escapeHtml(level.key)}">
      <div class="lvl-apps-head">Apps muted for <b>${escapeHtml(level.name)}</b></div>
      <div class="lvl-apps-list">${rows}</div>
      <div class="lvl-apps-actions">
        <button type="button" class="btn primary sm" data-apps-save>Save apps</button>
        <button type="button" class="btn ghost sm" data-apps-clear title="This level won't change which apps are selected">Use my current apps</button>
        <button type="button" class="btn ghost sm" data-apps-cancel>Cancel</button>
      </div>
    </div>`;
  }

  function renderBetaNotice(state) {
    const note = $("settings-beta-note");
    if (!note || state.is_beta_build) return;
    if (state.beta_updates_notice) {
      note.style.display = "block";
      note.textContent = state.beta_updates_notice;
    } else {
      note.style.display = "none";
    }
  }

  function applyState(state) {
    if (!state) return;
    latestState = state;
    const cfg = state.cfg || {};
    const status = state.status || {};
    const reading = state.reading || {};
    const test = state.test || {};
    const obs = state.obs || {};
    const audioMode = cfg.audio_mode === "duck" ? "duck" : "mute";
    const threshold = Math.round(Number(cfg.mute_at_percent ?? 50));
    const nApps = (cfg.selected_apps || []).length;

    // Sidebar
    $("app-version").textContent = "v" + (state.app_version || "");
    $("nav-apps-label").textContent = audioMode === "duck" ? "Apps to duck" : "Apps to mute";
    $("nav-apps-badge").textContent = String(nApps);

    const wHead = $("watcher-head");
    const wantHeadCls = "watcher-head " + (status.code || "watching");
    if (wHead.className !== wantHeadCls) wHead.className = wantHeadCls;
    const rawHead = status.headline || "Watching";
    $("watcher-state-txt").textContent = rawHead.charAt(0).toUpperCase() + rawHead.slice(1).toLowerCase();
    if (Date.now() - liveAt > 600) renderLivePct(reading.percent);
    $("watcher-sub").textContent = status.sub || "Waiting for a run";

    $("watcher-thresh").textContent = `${audioMode === "duck" ? "Ducks at" : "Mutes past"} ${threshold}%`;

    $("sidebar-watch-txt").textContent = cfg.watch_enabled ? "Pause watching" : "Resume watching";
    const whk = cfg.watch_toggle_hotkey;
    const hkKbd = $("sidebar-hk-kbd");
    if (whk && whk.label) {
      hkKbd.textContent = whk.label;
      hkKbd.style.display = "inline-block";
    } else {
      hkKbd.style.display = "none";
    }
    $("sidebar-restore-btn").textContent =
      audioMode === "duck" ? "Restore audio & undeafen" : "Unmute & undeafen all";

    const isBusy = Boolean(state.updating || state.checking_updates);
    const updBtn = $("sidebar-update-btn");
    const setUpdBtn = $("settings-check-updates-btn");
    const bannerInstallBtn = $("update-banner-install");
    updBtn.disabled = isBusy;
    if (setUpdBtn) setUpdBtn.disabled = isBusy;
    if (bannerInstallBtn) {
      bannerInstallBtn.disabled = Boolean(state.updating);
      bannerInstallBtn.textContent = state.updating ? state.update_btn_text || "Updating..." : "Update now";
    }

    const downBanner = $("downgrade-banner");
    const downBannerBtn = $("downgrade-banner-btn");
    const setDownBtn = $("settings-downgrade-btn");
    const betaNote = $("settings-beta-note");
    if (state.is_beta_build) {
      const stableVer = state.latest_stable && state.latest_stable.version;
      if (setDownBtn) {
        setDownBtn.style.display = "inline-flex";
        setDownBtn.disabled = isBusy;
        setDownBtn.textContent = stableVer ? `Downgrade to v${stableVer}` : "Downgrade to latest stable";
      }
      if (betaNote) {
        betaNote.style.display = "block";
        betaNote.textContent = stableVer
          ? `Running beta v${state.app_version}. You can downgrade to stable v${stableVer} anytime.`
          : `Running beta v${state.app_version}. You can downgrade to the latest stable release anytime.`;
      }
      if (downBanner && downBannerBtn) {
        if (state.show_downgrade_banner && state.latest_stable) {
          $("downgrade-banner-txt").textContent = `You opted out of beta updates (currently on v${state.app_version}). Downgrade to latest stable v${state.latest_stable.version}?`;
          downBannerBtn.disabled = Boolean(state.updating);
          downBannerBtn.textContent = state.updating ? state.update_btn_text || "Downgrading..." : `Downgrade to v${state.latest_stable.version}`;
          downBanner.classList.add("show");
        } else {
          downBanner.classList.remove("show");
        }
      }
    } else {
      if (setDownBtn) setDownBtn.style.display = "none";
      if (betaNote) betaNote.style.display = "none";
      if (downBanner) downBanner.classList.remove("show");
    }

    if (state.updating || state.checking_updates) {
      $("sidebar-update-txt").textContent = state.update_btn_text || (state.updating ? "Updating..." : "Checking...");
      updBtn.classList.remove("has-update");
      if (setUpdBtn) setUpdBtn.textContent = state.update_btn_text || "Checking...";
    } else if (state.pending_update && state.pending_update.latest_version) {
      $("sidebar-update-txt").textContent = `Install v${state.pending_update.latest_version} update`;
      updBtn.classList.add("has-update");
      if (setUpdBtn) {
        setUpdBtn.textContent = `Install v${state.pending_update.latest_version} update`;
      }
    } else {
      $("sidebar-update-txt").textContent = state.update_btn_text || "Check for updates";
      updBtn.classList.remove("has-update");
      if (setUpdBtn) {
        setUpdBtn.textContent = "Check for updates now";
      }
    }
    $("footer-msg").textContent = state.footer_message || "";

    // Update banner
    const uBanner = $("update-banner");
    if (state.show_update_banner && state.pending_update) {
      $("update-banner-txt").textContent = `New version v${state.pending_update.latest_version} is available (current: v${state.app_version}).`;
      const notesEl = $("update-banner-notes");
      if (notesEl) {
        let notes = (state.pending_update.release_notes || "").trim();
        // Strip the generic install instructions section so only real patch notes show
        const installIdx = notes.indexOf("### Install GD Quiet");
        if (installIdx > 0) {
          notes = notes.substring(0, installIdx).replace(/\n---\s*$/, "").trim();
        } else if (installIdx === 0) {
          notes = "";  // entire body is install instructions, no patch notes
        }
        if (notes) {
          // Only re-render when the notes change, so polling doesn't reset the scroll position.
          if (notesEl.dataset.raw !== notes) {
            notesEl.dataset.raw = notes;
            notesEl.innerHTML = renderNotesMarkdown(notes);
          }
          notesEl.style.display = "block";
        } else {
          notesEl.dataset.raw = "";
          notesEl.innerHTML = "";
          notesEl.style.display = "none";
        }
      }
      uBanner.classList.add("show");
    } else {
      uBanner.classList.remove("show");
    }

    renderAccount(state.account);
    renderLevelLabel(state);
    renderBetaNotice(state);

    // Overview
    $("ov-threshold-title").textContent = audioMode === "duck" ? "Duck threshold" : "Mute threshold";
    const levelOnly = Boolean(cfg.level_only_mute && cfg.level_label_enabled);
    const gateText = (state.level_label && state.level_label.mute_gate) || "";
    $("ov-threshold-desc").textContent = levelOnly
      ? "Only each level's own % is used (Levels tab). " + (gateText ? gateText + "." : "")
      : audioMode === "duck"
      ? "Lower selected app volume when your progress passes the threshold."
      : "Mute selected apps when your progress passes the threshold.";
    if (document.activeElement !== $("ov-pct-input") && !activeSlider) {
      $("ov-pct-input").value = String(threshold);
    }
    setSliderFill($("ov-threshold"), threshold);
    $("ov-unmute100-tog").classList.toggle("on", Boolean(cfg.unmute_at_100));

    if (recordingTarget !== "watch") {
      $("ov-hk-kbd").textContent = whk && whk.label ? whk.label : "Not set";
    }
    const hkStatusEl = $("ov-hk-status");
    hkStatusEl.textContent = state.watch_hotkey_status || "Inactive";
    hkStatusEl.classList.toggle("ok", (state.watch_hotkey_status || "").toLowerCase().includes("active"));

    $("ov-setup-apps").textContent = `${nApps} selected`;
    const dhk = cfg.deafen_hotkey;
    const deafenSetup = $("ov-setup-deafen");
    deafenSetup.classList.remove("ok", "warn");
    if (cfg.auto_deafen && dhk && dhk.label) {
      deafenSetup.textContent = `${dhk.label} · Ready`;
      deafenSetup.classList.add("ok");
    } else if (cfg.auto_deafen) {
      deafenSetup.textContent = "Set hotkey";
      deafenSetup.classList.add("warn");
    } else {
      deafenSetup.textContent = "Off";
    }
    $("ov-setup-capture").textContent = `${state.capture_short || "Auto"} · ${cfg.target_process || "geometrydash.exe"}`;
    $("ov-level-profile").textContent = state.active_level_profile || "No level detected yet";
    $("ov-level-status").textContent = state.level_detection_status || "";

    // 30s test
    $("test-toggle-btn").textContent = test.active ? "Stop test" : "Start 30s test";
    $("test-progress-fill").style.width = `${Math.max(0, Math.min(100, (test.ratio || 0) * 100))}%`;
    $("test-status").textContent = test.status_text || "Ready to test";
    $("test-live").textContent =
      test.last_percent !== null && test.last_percent !== undefined ? `${test.last_percent.toFixed(2)}%` : "--%";
    $("test-peak").textContent =
      test.peak_percent !== null && test.peak_percent !== undefined ? `${test.peak_percent.toFixed(2)}%` : "--%";
    $("test-reads").textContent = String(test.valid_reads || 0);
    $("test-duration").textContent = `${Math.round(Number(cfg.test_duration_s ?? 30))} seconds`;
    renderTestChart(test, threshold);

    const milestones = test.milestones || [];
    const seenList = $("test-seen-list");
    const mSig = milestones.length ? `${milestones.length}:${milestones[milestones.length - 1]}` : "0";
    if (seenList.dataset.sig !== mSig) {
      seenList.dataset.sig = mSig;
      if (milestones.length) {
        $("test-seen-empty").style.display = "none";
        seenList.innerHTML = milestones.map((m) => `<li>${escapeHtml(m)}</li>`).join("");
        seenList.scrollTop = seenList.scrollHeight;
      } else {
        $("test-seen-empty").style.display = "block";
        seenList.innerHTML = "";
      }
    }

    const note = $("test-note");
    note.classList.remove("pass", "warn");
    if (test.verdict) {
      $("test-note-txt").textContent = test.verdict;
      if (test.completed) {
        note.classList.add(test.passed ? "pass" : "warn");
      }
    }

    // Apps
    renderApps(state);
    renderMixer(state);
    renderClips(state);
    renderOverlay(state);

    // Discord auto-deafen
    $("deafen-desc").textContent = `Automatically toggle Discord deafen past ${threshold}%, then undeafen on death, 100%, or exit.`;
    $("deafen-toggle").classList.toggle("on", Boolean(cfg.auto_deafen));
    if (recordingTarget !== "deafen") {
      $("deafen-hk-input").value = dhk && dhk.label ? dhk.label : "Not set";
      const hkWarn = (state.hotkey_warnings || {}).deafen || "";
      $("deafen-hk-warn").hidden = !hkWarn;
      $("deafen-hk-warn").textContent = hkWarn ? `${hkWarn} Record a new one.` : "";
    }

    const dPill = $("deafen-status-pill");
    let dCls = "ready";
    let dTxt = "Disabled";
    if (status.deafened_by_us) {
      dCls = "ready bad";
      dTxt = "Deafened by GD Quiet";
    } else if (cfg.auto_deafen && dhk && dhk.label) {
      dCls = "ready ok";
      dTxt = "Auto-undeafen ready";
    } else if (cfg.auto_deafen) {
      dCls = "ready warn";
      dTxt = "Set hotkey";
    }
    if (dPill.className !== dCls) dPill.className = dCls;
    $("deafen-status-txt").textContent = dTxt;

    const step3 = $("deafen-step3-badge");
    if (cfg.auto_deafen && dhk && dhk.label) {
      step3.className = "step-badge ok";
      step3.textContent = `Ready (${dhk.label})`;
    } else if (dhk && dhk.label) {
      step3.className = "step-badge warn";
      step3.textContent = "Enable toggle above";
    } else {
      step3.className = "step-badge warn";
      step3.textContent = "Needs hotkey";
    }

    // Screen capture
    const sel = $("cap-target-select");
    const rawProcs = state.open_processes || [];
    const procItems = [];
    const seenProcs = new Set();
    for (const item of rawProcs) {
      const val = typeof item === "string" ? item : item && item.value;
      const lbl = typeof item === "string" ? item : (item && item.label) || val;
      if (val && !seenProcs.has(val)) {
        seenProcs.add(val);
        procItems.push({ value: val, label: lbl });
      }
    }
    const wantTarget = cfg.target_process || "geometrydash.exe";
    if (wantTarget && !seenProcs.has(wantTarget)) {
      procItems.unshift({ value: wantTarget, label: wantTarget });
    }
    const procsKey = JSON.stringify(procItems);
    if (sel.dataset.procsKey !== procsKey) {
      sel.dataset.procsKey = procsKey;
      sel.innerHTML = procItems
        .map((p) => `<option value="${escapeHtml(p.value)}">${escapeHtml(p.label)}</option>`)
        .join("");
    }
    if (document.activeElement !== sel && sel.value !== wantTarget) {
      sel.value = wantTarget;
    }

    const wBanner = $("cap-watch-banner");
    const watchingOn = Boolean(cfg.watch_enabled);
    wBanner.classList.toggle("ok", watchingOn);
    $("cap-watch-banner-txt").textContent = watchingOn
      ? reading.status_text || "Watching screen..."
      : "Screen watcher paused · No screen data is being read.";

    applyRegionBoxPosition(cfg);

    const prevImg = $("cap-preview-img");
    const prevPh = $("cap-preview-placeholder");
    const regionBox = $("cap-region-box");
    if (reading.preview_data_url && watchingOn) {
      if (prevImg.dataset.lastSrc !== reading.preview_data_url) {
        prevImg.dataset.lastSrc = reading.preview_data_url;
        prevImg.src = reading.preview_data_url;
      }
      prevImg.classList.add("show");
      prevPh.classList.add("hide");
      regionBox.classList.add("hide");
    } else if (!watchingOn || !prevImg.dataset.lastSrc) {
      // Only show placeholder when watcher is off or no preview was ever received.
      // Keep the last preview visible between preview_interval updates to avoid flicker.
      prevImg.classList.remove("show");
      prevPh.classList.remove("hide");
      regionBox.classList.remove("hide");
      $("cap-ph-title").textContent = watchingOn ? "Waiting for capture" : "Capture is paused";
      $("cap-ph-sub").textContent = watchingOn
        ? "Open Geometry Dash to see live screen data."
        : "Resume watching to see live screen data.";
    }


    $("cap-status-txt").textContent = reading.status_text || (watchingOn ? "Waiting for Geometry Dash..." : "Screen watcher paused");
    $("cap-ocr-diag").textContent = reading.diagnostic || "Raw OCR: (waiting)";
    const pillCls = "pill " + (watchingOn ? "active" : "paused");
    if ($("cap-pill").className !== pillCls) $("cap-pill").className = pillCls;
    $("cap-pill-txt").textContent = watchingOn ? status.headline || "Watching" : "Paused";

    const activePreset =
      cfg.watch_mode === "custom_region" && cfg.custom_region && cfg.custom_region.preset
        ? cfg.custom_region.preset
        : cfg.watch_mode === "auto_window"
        ? "auto"
        : "";
    document.querySelectorAll("#cap-opts .opt").forEach((b) => {
      b.classList.toggle("on", b.dataset.preset === activePreset);
    });
    $("cap-region-desc").textContent = state.region_description || "Auto top 10%";

    // Settings
    document.querySelectorAll(".view input[data-num-key]").forEach((inp) => {
      if (document.activeElement === inp) return;
      const key = inp.dataset.numKey;
      const val = cfg[key];
      if (val !== undefined && val !== null && inp.value !== String(val)) {
        inp.value = String(val);
      }
    });
    document.querySelectorAll("button.toggle[data-bool-key]").forEach((tog) => {
      const key = tog.dataset.boolKey;
      tog.classList.toggle("on", Boolean(cfg[key]));
    });
    if (document.activeElement !== $("set-audio-mode") && $("set-audio-mode").value !== audioMode) {
      $("set-audio-mode").value = audioMode;
    }
    const fadeMode = cfg.fade_in_mode || "off";
    if (document.activeElement !== $("set-fade-mode") && $("set-fade-mode").value !== fadeMode) {
      $("set-fade-mode").value = fadeMode;
    }
    const rec = state.recording || { outputs: [], status: "" };
    const recSel = $("set-recording-output");
    if (document.activeElement !== recSel) {
      const wanted = cfg.recording_output_id || "";
      const sig = JSON.stringify(rec.outputs) + "|" + wanted;
      if (recSel.dataset.sig !== sig) {
        recSel.dataset.sig = sig;
        recSel.innerHTML =
          '<option value="">Choose...</option>' +
          rec.outputs
            .filter((o) => !o.default || o.id === wanted)
            .map((o) => `<option value="${escapeHtml(o.id)}">${escapeHtml(o.name)}</option>`)
            .join("");
        recSel.value = wanted;
      }
    }
    const mem = state.memory_reading || {};
    $("mem-warn").hidden = Boolean(mem.accepted);
    $("mem-accepted").hidden = !mem.accepted;
    $("mem-reads").classList.toggle("locked", !mem.accepted);
    document.querySelectorAll("#mem-reads button.toggle").forEach((tog) => { tog.disabled = !mem.accepted; });
    const verSel = $("mem-gd-version");
    const versions = mem.gd_versions || [];
    const verSig = versions.map((v) => v.id).join("|");
    if (verSel.dataset.sig !== verSig) {
      verSel.dataset.sig = verSig;
      verSel.innerHTML = versions
        .map((v) => `<option value="${escapeHtml(v.id)}">${escapeHtml(v.label)}</option>`)
        .join("");
    }
    if (document.activeElement !== verSel && mem.gd_version && verSel.value !== mem.gd_version) {
      verSel.value = mem.gd_version;
    }
    verSel.disabled = !mem.accepted;
    $("mem-detected").textContent = mem.detected || "";
    $("mem-pct-status").textContent = mem.percent_text || "";
    $("mem-level-status").textContent = mem.level_text || "";
    $("mem-opts").classList.toggle("locked", !mem.accepted);
    document.querySelectorAll("#mem-opts button.toggle").forEach((tog) => { tog.disabled = !mem.accepted; });
    document.querySelectorAll("#mem-opts select[data-select-key]").forEach((sel) => {
      sel.disabled = !mem.accepted;
      const want = String((state.cfg || {})[sel.dataset.selectKey] || "normal");
      if (document.activeElement !== sel && sel.value !== want) sel.value = want;
    });
    // Settings > Where GD Quiet reads from: the same settings as the Game memory tab.
    $("src-lock").hidden = Boolean(mem.accepted);
    document.querySelectorAll("#src-panel select[data-source-key]").forEach((sel) => {
      sel.disabled = !mem.accepted;
      // The fallback is its own setting; the others are only in use once memory is unlocked.
      const gated = sel.dataset.sourceKey !== "memory_screen_fallback";
      const on = (!gated || Boolean(mem.accepted)) && Boolean(cfg[sel.dataset.sourceKey]);
      const want = on ? sel.dataset.on : sel.dataset.off;
      if (document.activeElement !== sel && sel.value !== want) sel.value = want;
    });
    $("mem-rescan-btn").disabled = !mem.accepted;
    $("mem-report-btn").disabled = !mem.accepted;
    renderMemoryLive(mem);
    const listenSel = $("set-listening-output");
    if (document.activeElement !== listenSel) {
      const recId = cfg.recording_output_id || "";
      const current = (rec.outputs.find((o) => o.default) || {}).id || "";
      const lsig = JSON.stringify(rec.outputs) + "|" + recId;
      if (listenSel.dataset.sig !== lsig) {
        listenSel.dataset.sig = lsig;
        listenSel.innerHTML = rec.outputs
          .filter((o) => o.id !== recId || o.default)
          .map((o) => `<option value="${escapeHtml(o.id)}">${escapeHtml(o.name)}</option>`)
          .join("");
        listenSel.value = current;
      }
    }
    $("recording-status").textContent = rec.status || "";
    const gameMsg = $("game-audio-status");
    gameMsg.textContent = cfg.hide_game_audio
      ? (rec.game_status || (rec.game_hidden ? "On: Geometry Dash plays on your recording output." : ""))
      : "";
    gameMsg.classList.toggle("warn", Boolean(cfg.hide_game_audio && rec.game_status));
    $("recording-status").classList.toggle("warn", Boolean(rec.status) && !rec.status.startsWith("Ready"));
    $("rec-restore-name-btn").hidden = !rec.renamed;
    const recTest = state.recording_test;
    const recMsg = $("recording-test-msg");
    recMsg.textContent = recTest ? recTest.message : "";
    // The steps set up the recording output, which "Hear Geometry Dash only in recordings" uses too.
    $("rec-steps").hidden = !cfg.keep_audio_in_recordings && !cfg.hide_game_audio;
    recMsg.style.color =
      recTest && recTest.result === "pass" ? "var(--green)" : recTest && recTest.result === "fail" ? "var(--red, #ef4444)" : "";
    $("recording-test-btn").disabled = Boolean(recTest && recTest.result === "running");

    const obsBadge = $("obs-status-badge");
    obsBadge.classList.toggle("off", !obs.running);
    $("obs-status-txt").textContent = obs.status_text || (obs.running ? "Running locally" : "Stopped");
    if ($("obs-url-input").value !== (obs.url || "")) {
      $("obs-url-input").value = obs.url || "";
    }
    $("obs-toggle-btn").textContent = obs.running ? "Stop OBS overlay" : "Enable OBS overlay";
    $("config-path-box").textContent = state.config_path || "";
  }

  function jsKeyEventToSpec(e) {
    const modKeys = new Set(["Control", "Shift", "Alt", "Meta"]);
    if (modKeys.has(e.key)) return null;

    const mods = [];
    if (e.ctrlKey) mods.push("ctrl");
    if (e.shiftKey) mods.push("shift");
    if (e.altKey) mods.push("alt");

    const vk = e.keyCode || 0;
    if (!vk) return null;

    let keyLabel = e.key;
    if (keyLabel === " ") keyLabel = "Space";
    else if (keyLabel.length === 1) keyLabel = keyLabel.toUpperCase();
    else if (/^F\d{1,2}$/i.test(keyLabel)) keyLabel = keyLabel.toUpperCase();

    const parts = [];
    if (mods.includes("ctrl")) parts.push("Ctrl");
    if (mods.includes("shift")) parts.push("Shift");
    if (mods.includes("alt")) parts.push("Alt");
    parts.push(keyLabel);

    return { modifiers: mods, vk: vk, label: parts.join("+") };
  }

  function startRecording(target) {
    recordingTarget = target;
    if (document.activeElement && typeof document.activeElement.blur === "function") {
      document.activeElement.blur();
    }
    if (target === "watch") {
      $("ov-record-hk").textContent = "Press keys...";
      $("ov-hk-kbd").textContent = "Press a key or combo...";
    } else if (target === "deafen") {
      $("deafen-record-btn").textContent = "Press keys...";
      $("deafen-hk-input").value = "Key or combo...";
    }
  }

  function stopRecording(restore) {
    recordingTarget = null;
    $("ov-record-hk").textContent = "Record";
    $("deafen-record-btn").textContent = "Record";
    if (restore && latestState) applyState(latestState);
  }

  function bindEvents() {
    mixBind();

    // Titlebar controls
    $("win-min").addEventListener("click", () => api() && api().window_minimize());
    $("win-max").addEventListener("click", () => api() && api().window_toggle_maximize());
    $("win-close").addEventListener("click", () => api() && api().window_close());

    // Sidebar nav & Overview quick links
    document.querySelectorAll("nav button[data-page]").forEach((btn) => {
      btn.addEventListener("click", () => showPage(btn.dataset.page));
    });
    document.querySelectorAll("[data-nav]").forEach((btn) => {
      btn.addEventListener("click", () => showPage(btn.dataset.nav));
    });

    // Slider drag tracking so polls never snap the thumb back while dragging
    const releaseSlider = () => {
      activeSlider = null;
    };
    window.addEventListener("pointerup", releaseSlider);
    window.addEventListener("mouseup", releaseSlider);
    window.addEventListener("touchend", releaseSlider);

    [$("ov-threshold")].forEach((slider) => {
      if (!slider) return;
      const startDrag = () => {
        activeSlider = slider;
      };
      slider.addEventListener("pointerdown", startDrag);
      slider.addEventListener("mousedown", startDrag);
      slider.addEventListener("touchstart", startDrag);
    });

    // Sidebar controls
    $("sidebar-watch-btn").addEventListener("click", async () => {
      await mutate((a) => a.toggle_watching());
      flashSaved();
    });
    $("sidebar-restore-btn").addEventListener("click", async () => {
      await mutate((a) => a.force_restore_all());
    });
    $("sidebar-update-btn").addEventListener("click", async () => {
      await mutate((a) => a.check_or_install_update());
    });

    // Banners
    $("update-banner-install").addEventListener("click", async () => {
      await mutate((a) => a.install_pending_update());
    });
    $("update-banner-later").addEventListener("click", async () => {
      await mutate((a) => a.dismiss_update_banner());
    });
    $("downgrade-banner-btn").addEventListener("click", async () => {
      await mutate((a) => a.downgrade_to_stable());
    });
    $("downgrade-banner-later").addEventListener("click", async () => {
      await mutate((a) => a.dismiss_downgrade_banner());
    });
    // Discord account
    $("acct-signin-btn").addEventListener("click", async () => {
      const waiting = latestState && latestState.account && latestState.account.status === "waiting";
      await mutate((a) => (waiting ? a.discord_cancel_sign_in() : a.discord_sign_in()));
    });
    $("acct-signout-btn").addEventListener("click", async () => {
      await mutate((a) => a.discord_sign_out());
    });
    $("acct-avatar").addEventListener("error", () => {
      $("acct-avatar").hidden = true;
    });

    // Eclipse level-name label box
    $("lvl-drag-btn").addEventListener("click", async () => {
      await mutate((a) => a.pick_region_now("level"));
      flashSaved();
    });
    $("lvl-delay-btn").addEventListener("click", async () => {
      const btn = $("lvl-delay-btn");
      btn.disabled = true;
      for (let s = 3; s >= 1; s--) {
        btn.textContent = `Picking in ${s}s...`;
        await new Promise((r) => setTimeout(r, 1000));
      }
      btn.textContent = "Pick with 3s delay";
      btn.disabled = false;
      await mutate((a) => a.pick_region_now("level"));
      flashSaved();
    });
    $("lvl-find-btn").addEventListener("click", async () => {
      // Give the user time to switch to Geometry Dash and start playing.
      const btn = $("lvl-find-btn");
      btn.disabled = true;
      for (let s = 5; s >= 1; s--) {
        btn.textContent = `Switch to GD and play... ${s}`;
        await new Promise((r) => setTimeout(r, 1000));
      }
      btn.textContent = "Looking...";
      try {
        await mutate((a) => a.find_label_box());
        flashSaved();
      } finally {
        btn.textContent = "Find automatically";
        btn.disabled = false;
      }
    });
    $("lvl-reset-btn").addEventListener("click", async () => {
      await mutate((a) => a.reset_level_region());
      flashSaved();
    });

    $("copy-diag-btn").addEventListener("click", async () => {
      const btn = $("copy-diag-btn");
      if (!api()) return;
      btn.disabled = true;
      try {
        const text = await api().get_diagnostics();
        const copied = await copyText(text);
        btn.textContent = copied ? "Copied - paste it to report a problem" : "Couldn't copy";
      } finally {
        btn.disabled = false;
        setTimeout(() => (btn.textContent = "Copy diagnostics"), 2600);
      }
    });
    $("send-report-btn").addEventListener("click", async () => {
      const btn = $("send-report-btn");
      const status = $("report-status");
      if (!api() || !api().send_report) return;
      btn.disabled = true;
      status.classList.remove("ok");
      status.textContent = "Sending...";
      try {
        const res = await api().send_report($("report-kind").value, $("report-note").value);
        status.textContent = res.message || "";
        status.classList.toggle("ok", Boolean(res.ok));
        if (res.ok) $("report-note").value = "";
      } catch (_) {
        status.textContent = "Couldn't send the report. Use Copy diagnostics instead.";
      } finally {
        btn.disabled = false;
      }
    });
    $("lvl-dedupe-btn").addEventListener("click", async () => {
      await mutate((a) => a.clean_up_duplicate_levels());
      flashSaved();
    });
    $("lvl-sync-btn").addEventListener("click", async () => {
      await mutate((a) => a.sync_levels_now());
    });
    $("lvl-test-btn").addEventListener("click", async () => {
      const btn = $("lvl-test-btn");
      btn.disabled = true;
      btn.textContent = "Testing…";
      try {
        await mutate((a) => a.test_level_detection());
      } finally {
        btn.disabled = false;
        btn.textContent = "Test detection";
      }
    });

    // Levels list
    $("lvl-add-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const name = $("lvl-add-name").value.trim();
      if (!name) {
        $("lvl-add-name").focus();
        return;
      }
      const pct = $("lvl-add-threshold").value.trim();
      const levelId = $("lvl-add-id").value.trim();
      await mutate((a) => a.add_level(name, pct === "" ? null : pct, levelId === "" ? null : levelId));
      $("lvl-add-name").value = "";
      $("lvl-add-id").value = "";
      $("lvl-add-threshold").value = "";
      flashSaved();
    });
    $("lvl-search").addEventListener("input", () => {
      if (latestState) renderLevels(latestState.levels || []);
    });
    $("lvl-sort").addEventListener("change", async (e) => {
      if (latestState) renderLevels(latestState.levels || []);
      await mutate((a) => a.set_setting("levels_sort", e.target.value));
    });
    const levelList = $("lvl-list");
    levelList.addEventListener("click", async (e) => {
      const picker = e.target.closest(".lvl-apps");
      if (picker) {
        const key = picker.dataset.key;
        if (e.target.closest("[data-apps-save]")) {
          const apps = [...appsDraft];
          editingAppsKey = null;
          await mutate((a) => a.set_level_apps(key, apps));
          flashSaved();
        } else if (e.target.closest("[data-apps-clear]")) {
          editingAppsKey = null;
          await mutate((a) => a.set_level_apps(key, null));
          flashSaved();
        } else if (e.target.closest("[data-apps-cancel]")) {
          editingAppsKey = null;
          if (latestState) renderLevels(latestState.levels || []);
        }
        return;
      }
      const row = e.target.closest(".lvl-row");
      if (!row) return;
      const key = row.dataset.key;
      if (e.target.closest("[data-level-group]")) {
        if (openGroups.has(key)) openGroups.delete(key);
        else openGroups.add(key);
        try {
          localStorage.setItem("gdq-open-startpos", JSON.stringify([...openGroups]));
        } catch (_) {}
        if (latestState) renderLevels(latestState.levels || []);
        return;
      }
      if (e.target.closest("[data-level-apps]")) {
        if (editingAppsKey === key) {
          editingAppsKey = null;
        } else {
          const level = ((latestState && latestState.levels) || []).find((l) => l.key === key);
          editingAppsKey = key;
          appsDraft = new Set(((level && level.apps) || []).map((a) => a.toLowerCase()));
        }
        document.activeElement && document.activeElement.blur();
        if (latestState) renderLevels(latestState.levels || []);
        return;
      }
      if (e.target.closest("[data-level-fav]")) {
        const btn = e.target.closest("[data-level-fav]");
        const next = !btn.classList.contains("on");
        btn.classList.toggle("on", next);
        await mutate((a) => a.set_level_favorite(key, next));
        flashSaved();
        return;
      }
      if (e.target.closest("[data-level-toggle]")) {
        const tog = e.target.closest("[data-level-toggle]");
        const next = !tog.classList.contains("on");
        tog.classList.toggle("on", next);
        await mutate((a) => a.set_level_enabled(key, next));
        flashSaved();
      } else if (e.target.closest("[data-level-reset]")) {
        if (armedResetKey === key) {
          armedResetKey = null;
          clearTimeout(armedResetTimer);
          await mutate((a) => a.reset_level_stats(key));
          flashSaved();
        } else {
          armedResetKey = key;
          clearTimeout(armedResetTimer);
          armedResetTimer = setTimeout(() => {
            armedResetKey = null;
            if (latestState) renderLevels(latestState.levels || []);
          }, 3000);
          if (latestState) renderLevels(latestState.levels || []);
        }
      } else if (e.target.closest("[data-level-delete]")) {
        if (armedDeleteKey === key) {
          armedDeleteKey = null;
          clearTimeout(armedDeleteTimer);
          await mutate((a) => a.delete_level(key));
          flashSaved();
        } else {
          armedDeleteKey = key;
          clearTimeout(armedDeleteTimer);
          armedDeleteTimer = setTimeout(() => {
            armedDeleteKey = null;
            if (latestState) renderLevels(latestState.levels || []);
          }, 3000);
          if (latestState) renderLevels(latestState.levels || []);
        }
      }
    });
    const saveLevelThreshold = async (inp) => {
      const row = inp.closest(".lvl-row");
      if (!row) return;
      await mutate((a) => a.set_level_threshold(row.dataset.key, inp.value));
      flashSaved();
    };
    levelList.addEventListener("change", (e) => {
      if (e.target.matches("[data-app-proc]")) {
        const proc = e.target.dataset.appProc;
        if (e.target.checked) appsDraft.add(proc);
        else appsDraft.delete(proc);
        return;
      }
      if (e.target.matches("[data-level-parent]")) {
        const row = e.target.closest(".lvl-row");
        if (row) mutate((a) => a.set_level_parent(row.dataset.key, e.target.value)).then(flashSaved);
        return;
      }
      if (e.target.matches("[data-level-threshold]")) saveLevelThreshold(e.target);
      if (e.target.matches("[data-level-until]")) {
        const row = e.target.closest(".lvl-row");
        if (row) mutate((a) => a.set_level_mute_until(row.dataset.key, e.target.value)).then(flashSaved);
      }
    });
    levelList.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && e.target.matches("[data-level-threshold], [data-level-until]")) e.target.blur();
    });
    $("lvl-chips").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-level-filter]");
      if (!btn) return;
      levelFilter = savedLevelFilter = btn.dataset.levelFilter;
      if (latestState) renderLevels(latestState.levels || []);
      await mutate((a) => a.set_setting("levels_filter", levelFilter));
    });

    // Overview threshold & controls
    $("ov-threshold").addEventListener("input", (e) => {
      const val = e.target.value;
      e.target.style.setProperty("--fill", val + "%");
      $("ov-pct-input").value = val;
      $("watcher-thresh").textContent = `${
        latestState && latestState.cfg && latestState.cfg.audio_mode === "duck" ? "Ducks at" : "Mutes past"
      } ${val}%`;
      $("test-thresh-line").style.bottom = val + "%";
      $("test-thresh-lbl").textContent = `${val}% threshold`;
    });
    $("ov-threshold").addEventListener("change", async (e) => {
      activeSlider = null;
      await mutate((a) => a.set_threshold(Number(e.target.value)));
      flashSaved();
    });
    const commitOvPct = async () => {
      const val = parseFloat($("ov-pct-input").value);
      if (Number.isNaN(val)) return;
      await mutate((a) => a.set_threshold(val));
      flashSaved();
    };
    $("ov-apply-btn").addEventListener("click", commitOvPct);
    $("ov-pct-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") commitOvPct();
    });

    $("ov-unmute100-tog").addEventListener("click", async () => {
      const next = !$("ov-unmute100-tog").classList.contains("on");
      $("ov-unmute100-tog").classList.toggle("on", next);
      await mutate((a) => a.set_setting("unmute_at_100", next));
      flashSaved();
    });
    $("ov-record-hk").addEventListener("click", () => {
      if (recordingTarget === "watch") stopRecording(true);
      else startRecording("watch");
    });
    $("ov-clear-hk").addEventListener("click", async () => {
      stopRecording(false);
      await mutate((a) => a.clear_watch_hotkey());
      flashSaved();
    });
    $("ov-save-setup").addEventListener("click", async () => {
      await mutate((a) => a.save_setup());
      flashSaved();
    });
    $("ov-pick-spot").addEventListener("click", async () => {
      await mutate((a) => a.pick_region_now());
    });
    $("test-toggle-btn").addEventListener("click", async () => {
      await mutate((a) => a.toggle_screen_test());
    });

    // Apps (delegated click listener so rows never drop clicks!)
    $("apps-list-body").addEventListener("click", async (e) => {
      const row = e.target.closest(".trow");
      if (!row) return;
      const proc = row.dataset.proc;
      if (!proc) return;
      const actBtn = row.querySelector(".act");
      const nextOn = !row.classList.contains("is-selected");
      row.classList.toggle("is-selected", nextOn);
      if (actBtn) {
        actBtn.classList.toggle("on", nextOn);
        const mode = latestState && latestState.cfg && latestState.cfg.audio_mode === "duck" ? "duck" : "mute";
        actBtn.textContent = nextOn ? (mode === "duck" ? "Will duck" : "Will mute") : "Select";
      }
      await mutate((a) => a.toggle_app(proc));
      flashSaved();
    });

    $("apps-search").addEventListener("input", () => latestState && renderApps(latestState));
    $("apps-bg-check").addEventListener("change", async (e) => {
      const checked = e.target.checked;
      await mutate((a) => a.set_setting("show_background_audio", checked));
      flashSaved();
    });
    $("apps-refresh-btn").addEventListener("click", async () => {
      await mutate((a) => a.refresh_windows());
    });
    $("apps-clear-btn").addEventListener("click", async () => {
      await mutate((a) => a.clear_selected_apps());
      flashSaved();
    });

    // Discord auto-deafen
    $("deafen-toggle").addEventListener("click", async () => {
      const next = !$("deafen-toggle").classList.contains("on");
      $("deafen-toggle").classList.toggle("on", next);
      await mutate((a) => a.set_setting("auto_deafen", next));
      flashSaved();
    });
    $("deafen-record-btn").addEventListener("click", () => {
      if (recordingTarget === "deafen") stopRecording(true);
      else startRecording("deafen");
    });
    $("deafen-test-btn").addEventListener("click", async () => {
      await mutate((a) => a.test_deafen_hotkey());
    });
    $("deafen-clear-btn").addEventListener("click", async () => {
      stopRecording(false);
      await mutate((a) => a.clear_deafen_hotkey());
      flashSaved();
    });

    const showGuideTab = (tab) => {
      const isFixes = tab === "fixes";
      $("guide-tab-steps").classList.toggle("on", !isFixes);
      $("guide-tab-fixes").classList.toggle("on", isFixes);
      $("guide-steps").classList.toggle("off", isFixes);
      $("guide-fixes").classList.toggle("on", isFixes);
    };
    $("guide-tab-steps").addEventListener("click", () => showGuideTab("steps"));
    $("guide-tab-fixes").addEventListener("click", () => showGuideTab("fixes"));
    $("deafen-trouble-btn").addEventListener("click", () => showGuideTab("fixes"));

    // Screen capture
    $("cap-target-select").addEventListener("change", async (e) => {
      const val = e.target.value;
      await mutate((a) => a.set_target_process(val));
      flashSaved();
    });
    $("cap-refresh-btn").addEventListener("click", async () => {
      await mutate((a) => a.refresh_target_windows());
    });
    document.querySelectorAll("#cap-opts .opt").forEach((btn) => {
      btn.addEventListener("click", async () => {
        document.querySelectorAll("#cap-opts .opt").forEach((o) => o.classList.remove("on"));
        btn.classList.add("on");
        await mutate((a) => a.set_region_preset(btn.dataset.preset));
        flashSaved();
      });
    });
    $("cap-drag-btn").addEventListener("click", async () => {
      await mutate((a) => a.pick_region_now());
    });
    $("cap-delay-btn").addEventListener("click", async () => {
      const btn = $("cap-delay-btn");
      btn.disabled = true;
      for (let s = 3; s >= 1; s--) {
        btn.textContent = `Picking in ${s}s...`;
        await new Promise((r) => setTimeout(r, 1000));
      }
      btn.textContent = "Pick with 3s delay";
      btn.disabled = false;
      await mutate((a) => a.pick_region_now());
    });

    // Settings
    document.querySelectorAll(".view button.apply[data-apply-key]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const key = btn.dataset.applyKey;
        const inp = document.querySelector(`.view input[data-num-key="${key}"]`);
        if (!inp) return;
        const val = parseFloat(inp.value);
        // Not a number: send it anyway, so GD Quiet says "That needs to be a number."
        await mutate((a) => a.set_setting(key, Number.isNaN(val) ? inp.value : val));
        if (!Number.isNaN(val)) flashSaved();
      });
    });
    document.querySelectorAll(".view input[data-num-key]").forEach((inp) => {
      inp.addEventListener("keydown", async (e) => {
        if (e.key !== "Enter") return;
        const val = parseFloat(inp.value);
        await mutate((a) => a.set_setting(inp.dataset.numKey, Number.isNaN(val) ? inp.value : val));
        if (!Number.isNaN(val)) flashSaved();
      });
    });
    document.querySelectorAll("button.toggle[data-bool-key]").forEach((tog) => {
      tog.addEventListener("click", async () => {
        const key = tog.dataset.boolKey;
        const next = !tog.classList.contains("on");
        tog.classList.toggle("on", next);
        await mutate((a) => a.set_setting(key, next));
        flashSaved();
      });
    });
    // Starting % by difficulty: save when a box loses focus or Enter is pressed.
    const saveDiffPct = async (inp) => {
      await mutate((a) => a.set_difficulty_start_pct(inp.dataset.diffKey, inp.value.trim()));
      flashSaved();
    };
    $("set-diff-pcts").addEventListener("change", (e) => {
      if (e.target.matches("input[data-diff-key]")) saveDiffPct(e.target);
    });
    $("set-diff-pcts").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && e.target.matches("input[data-diff-key]")) e.target.blur();
    });
    $("death-level").addEventListener("change", (e) => {
      deathKey = e.target.value;
      deathLoop();
    });
    $("death-use-btn").addEventListener("click", async () => {
      if (!deathData || !deathData.summary || deathData.summary.suggested === null) return;
      await mutate((a) => a.set_level_threshold(deathData.key, deathData.summary.suggested));
      flashSaved();
      deathLoop();
    });
    let deathClearArmed = false;
    $("death-clear-btn").addEventListener("click", async () => {
      const btn = $("death-clear-btn");
      if (!deathClearArmed) {
        deathClearArmed = true;
        btn.textContent = "Click again to clear";
        setTimeout(() => {
          deathClearArmed = false;
          btn.textContent = "Clear deaths";
        }, 3000);
        return;
      }
      deathClearArmed = false;
      btn.textContent = "Clear deaths";
      if (deathData && deathData.key) {
        try {
          renderDeaths(await api().reset_deaths(deathData.key));
        } catch (_) {}
      }
    });
    let perfResetArmed = false;
    $("perf-reset-btn").addEventListener("click", async () => {
      const btn = $("perf-reset-btn");
      if (!perfResetArmed) {
        perfResetArmed = true;
        btn.textContent = "Click again to reset";
        setTimeout(() => {
          perfResetArmed = false;
          btn.textContent = "Reset stats";
        }, 3000);
        return;
      }
      perfResetArmed = false;
      btn.textContent = "Reset stats";
      try {
        renderPerformance(await api().reset_performance());
      } catch (_) {}
    });
    $("mem-gd-version").addEventListener("change", async (e) => {
      await mutate((a) => a.set_setting("memory_gd_version", e.target.value));
      flashSaved();
    });
    document.querySelectorAll("#mem-opts select[data-select-key]").forEach((sel) => {
      sel.addEventListener("change", async () => {
        await mutate((a) => a.set_setting(sel.dataset.selectKey, sel.value));
        flashSaved();
      });
    });
    document.querySelectorAll("#src-panel select[data-source-key]").forEach((sel) => {
      sel.addEventListener("change", async () => {
        await mutate((a) => a.set_setting(sel.dataset.sourceKey, sel.value === sel.dataset.on));
        flashSaved();
      });
    });
    $("src-open-memory").addEventListener("click", () => showPage("memory"));
    $("release-stuck-btn").addEventListener("click", async () => {
      await mutate((a) => a.release_stuck_apps());
    });
    $("mem-rescan-btn").addEventListener("click", async () => {
      await mutate((a) => a.rescan_memory());
    });
    $("mem-report-btn").addEventListener("click", async () => {
      const btn = $("mem-report-btn");
      if (!api()) return;
      btn.disabled = true;
      try {
        const text = await api().get_memory_report();
        const copied = await copyText(text);
        btn.textContent = copied ? "Copied" : "Couldn't copy";
      } finally {
        btn.disabled = false;
        setTimeout(() => (btn.textContent = "Copy memory report"), 2600);
      }
    });
    $("mem-ack").addEventListener("change", () => {
      $("mem-accept-btn").disabled = !$("mem-ack").checked;
    });
    $("mem-accept-btn").addEventListener("click", async () => {
      if (!$("mem-ack").checked) return;
      await mutate((a) => a.accept_memory_reading());
      flashSaved();
    });
    $("mem-withdraw-btn").addEventListener("click", async () => {
      $("mem-ack").checked = false;
      $("mem-accept-btn").disabled = true;
      await mutate((a) => a.withdraw_memory_reading());
      flashSaved();
    });
    $("set-apply-listening-output").addEventListener("click", async () => {
      await mutate((a) => a.set_listening_output($("set-listening-output").value));
      flashSaved();
    });
    $("rec-name-btn").addEventListener("click", async () => {
      const id = $("set-recording-output").value;
      await mutate((a) => a.name_recording_output(id));
      flashSaved();
    });
    $("rec-restore-name-btn").addEventListener("click", async () => {
      await mutate((a) => a.restore_recording_output_name());
      flashSaved();
    });
    $("set-apply-recording-output").addEventListener("click", async () => {
      await mutate((a) => a.set_setting("recording_output_id", $("set-recording-output").value || null));
      flashSaved();
    });
    $("recording-test-btn").addEventListener("click", async () => {
      await mutate((a) => a.run_recording_test());
    });
    $("set-apply-audio-mode").addEventListener("click", async () => {
      await mutate((a) => a.set_setting("audio_mode", $("set-audio-mode").value));
      flashSaved();
    });
    $("set-audio-mode").addEventListener("change", async (e) => {
      await mutate((a) => a.set_setting("audio_mode", e.target.value));
      flashSaved();
    });
    $("set-apply-fade-mode").addEventListener("click", async () => {
      await mutate((a) => a.set_setting("fade_in_mode", $("set-fade-mode").value));
      flashSaved();
    });
    $("set-fade-mode").addEventListener("change", async (e) => {
      await mutate((a) => a.set_setting("fade_in_mode", e.target.value));
      flashSaved();
    });

    $("obs-copy-btn").addEventListener("click", async () => {
      const inp = $("obs-url-input");
      const copied = Boolean(inp.value) && (await copyText(inp.value));
      if (copied) await mutate((a) => a.copy_obs_url());
      $("obs-copy-btn").textContent = copied ? "Copied" : "Couldn't copy";
      setTimeout(() => ($("obs-copy-btn").textContent = "Copy URL"), 1400);
    });
    $("obs-toggle-btn").addEventListener("click", async () => {
      await mutate((a) => a.toggle_obs_overlay());
      flashSaved();
    });
    $("obs-preview-btn").addEventListener("click", () => {
      api() && api().preview_obs_overlay();
    });
    $("settings-check-updates-btn").addEventListener("click", async () => {
      await mutate((a) => a.check_or_install_update());
    });
    $("settings-downgrade-btn").addEventListener("click", async () => {
      await mutate((a) => a.downgrade_to_stable());
    });
    $("open-config-btn").addEventListener("click", () => {
      api() && api().open_config_folder();
    });
    $("reset-defaults-btn").addEventListener("click", async () => {
      const btn = $("reset-defaults-btn");
      if (!resetArmed) {
        resetArmed = true;
        btn.textContent = "Confirm reset?";
        clearTimeout(resetTimer);
        resetTimer = setTimeout(() => {
          resetArmed = false;
          btn.textContent = "Reset to defaults";
        }, 4000);
        return;
      }
      resetArmed = false;
      clearTimeout(resetTimer);
      btn.textContent = "Reset to defaults";
      await mutate((a) => a.reset_defaults());
      flashSaved();
    });

    // Global hotkey capture listener (capture phase so focused buttons or F5 never interfere)
    window.addEventListener(
      "keydown",
      async (e) => {
        if (recordingTarget) {
          e.preventDefault();
          e.stopPropagation();
          if (e.key === "Escape") {
            stopRecording(true);
            return;
          }
          const spec = jsKeyEventToSpec(e);
          if (!spec) return;
          const target = recordingTarget;
          stopRecording(false);
          if (target === "watch") {
            await mutate((a) => a.set_watch_hotkey(spec));
          } else {
            await mutate((a) => a.set_deafen_hotkey(spec));
          }
          flashSaved();
          return;
        }
        if (e.key === "F5" || (e.ctrlKey && (e.key === "r" || e.key === "R"))) {
          e.preventDefault();
        }
      },
      true
    );
  }

  // Live %: a tiny call every 50 ms so the number keeps up with the game.
  // While GD Quiet is minimized or in the tray nobody sees the page, so both
  // refreshes slow right down (they used to run 25 times a second regardless).
  let liveAt = 0;
  // The capture preview is only shown on the Screen capture page; elsewhere skip encoding it.
  const wantPreview = () => $("view-capture").classList.contains("on");
  function renderLivePct(pct) {
    const txt = pct !== null && pct !== undefined ? `${Number(pct).toFixed(2)} %` : "-- %";
    if ($("watcher-pct").textContent !== txt) $("watcher-pct").textContent = txt;
    if ($("cap-detected-pct").textContent !== txt) $("cap-detected-pct").textContent = txt;
  }
  async function liveLoop() {
    try {
      if (api() && api().get_live) {
        const live = await api().get_live();
        liveAt = Date.now();
        windowHidden = Boolean(live.hidden);
        if (!pageHidden()) renderLivePct(live.percent);
      }
    } catch (_) {}
    setTimeout(liveLoop, pageHidden() ? 1000 : 50);
  }

  async function pollLoop() {
    try {
      if (api() && activeMutations === 0 && !pageHidden()) {
        const epochAtStart = mutationEpoch;
        const st = await api().get_state(wantPreview(), true);
        if (activeMutations === 0 && epochAtStart === mutationEpoch) {
          applyState(st);
        }
      }
    } catch (_) {}
    pollTimer = setTimeout(pollLoop, pageHidden() ? 1000 : 220);
  }


  // ---- Heart rate (beta, Pulsoid) ----
  let heartTimer = null;
  let heartLevel = "";          // the level picked in "By level" ("" = the latest)
  let heartDeleteArmed = false;
  let heartLast = null;

  function hrEl(tag, text, cls) {
    const e = document.createElement(tag);
    if (text !== undefined && text !== null) e.textContent = String(text);
    if (cls) e.className = cls;
    return e;
  }
  const hrNum = (v, d = 0) => (v === null || v === undefined ? "-" : Number(v).toFixed(d));

  async function heartCall(fn) {
    try {
      if (!api()) return;
      const h = await fn(api());
      if (h) renderHeart(h);
      if (api().get_state) applyState(await api().get_state(wantPreview(), true));   // footer messages
    } catch (_) {}
  }

  async function heartLoop() {
    clearTimeout(heartTimer);
    if (!$("view-heart").classList.contains("on")) return;
    try {
      if (api() && api().get_heart && !pageHidden()) renderHeart(await api().get_heart(heartLevel));
    } catch (_) {}
    heartTimer = setTimeout(heartLoop, pageHidden() ? 2000 : 1000);
  }

  function hrChart(points) {
    const box = $("hr-chart");
    box.textContent = "";
    if (!points || points.length < 2) {
      box.appendChild(hrEl("div", "Your heart rate shows here once Pulsoid is sending it.", "hr-empty"));
      return;
    }
    const W = box.clientWidth || 480, H = box.clientHeight || 150, L = 30, R = 6, T = 6, B = 18;
    const bpms = points.map((p) => p[1]);
    const lo = Math.max(30, Math.min(...bpms) - 8), hi = Math.max(...bpms) + 8;
    const X = (t) => L + (W - L - R) * (t + 600) / 600, Y = (v) => T + (H - T - B) * (1 - (v - lo) / Math.max(1, hi - lo));
    const NS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    const add = (tag, attrs, text) => {
      const n = document.createElementNS(NS, tag);
      for (const k in attrs) n.setAttribute(k, attrs[k]);
      if (text !== undefined) n.textContent = text;
      svg.appendChild(n);
      return n;
    };
    // In-level stretches, shaded (the legend names them).
    let runStart = null;
    points.forEach((p, i) => {
      const playing = p[2] === 1;
      if (playing && runStart === null) runStart = p[0];
      const last = i === points.length - 1;
      if (runStart !== null && (!playing || last)) {
        add("rect", { x: X(runStart), y: T, width: Math.max(1, X(playing ? p[0] : points[i - 1][0]) - X(runStart)), height: H - T - B,
          fill: "rgba(236,111,105,.10)" });
        runStart = null;
      }
    });
    [lo, (lo + hi) / 2, hi].forEach((v) => {
      add("line", { x1: L, x2: W - R, y1: Y(v), y2: Y(v), stroke: "#2a2d33", "stroke-width": 1 });
      add("text", { x: L - 5, y: Y(v) + 3, "text-anchor": "end", fill: "#8d94a2", "font-size": 10 }, Math.round(v));
    });
    [["10 min ago", -600, "start"], ["5 min", -300, "middle"], ["now", 0, "end"]].forEach(([t, x, a]) =>
      add("text", { x: X(x), y: H - 4, "text-anchor": a, fill: "#8d94a2", "font-size": 10 }, t));
    // Gaps over 10 s (no readings) break the line instead of joining across them.
    let d = "";
    points.forEach((p, i) => {
      const gap = i === 0 || p[0] - points[i - 1][0] > 10;
      d += `${gap ? "M" : "L"}${X(p[0]).toFixed(1)} ${Y(p[1]).toFixed(1)} `;
    });
    add("path", { d, fill: "none", stroke: "#ec6f69", "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" });
    const dot = add("circle", { r: 4, fill: "#ec6f69", stroke: "#1f2125", "stroke-width": 2, visibility: "hidden" });
    box.appendChild(svg);
    const tip = hrEl("div", "", "tip");
    box.appendChild(tip);
    svg.addEventListener("pointermove", (e) => {
      const r = svg.getBoundingClientRect(), px = (e.clientX - r.left) * W / r.width;
      let best = points[0];
      for (const p of points) if (Math.abs(X(p[0]) - px) < Math.abs(X(best[0]) - px)) best = p;
      dot.setAttribute("cx", X(best[0])); dot.setAttribute("cy", Y(best[1])); dot.setAttribute("visibility", "visible");
      const ago = Math.round(-best[0]);
      tip.textContent = `${best[1]} BPM · ${ago < 60 ? ago + " s" : Math.round(ago / 60) + " min"} ago${best[2] === 1 ? " · in a level" : ""}`;
      tip.style.display = "block";
      tip.style.left = Math.min(r.width - tip.offsetWidth - 4, X(best[0]) * r.width / W + 8) + "px";
      tip.style.top = "2px";
    });
    svg.addEventListener("pointerleave", () => { tip.style.display = "none"; dot.setAttribute("visibility", "hidden"); });
  }

  let heartScanning = false;

  function hrButton(text, cls, onClick) {
    const b = hrEl("button", text, cls);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }

  function hrConnect(h) {
    const box = $("hr-connect");
    const sig = JSON.stringify([h.source, h.device, h.widget, h.scan, heartScanning, h.connected, h.can_oauth, h.login]);
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    box.textContent = "";
    // Where the heart rate comes from: Bluetooth (free), an OBS widget link (free), or Pulsoid (its BRO plan).
    const pick = hrEl("div", undefined, "hr-source");
    [["bluetooth", "Bluetooth (free)"], ["widget", "OBS widget link (free)"], ["pulsoid", "Pulsoid (BRO)"]].forEach(([id, label]) =>
      pick.appendChild(hrButton(label, "hr-src" + (h.source === id ? " on" : ""), () => heartCall((a) => a.heart_set_source(id)))));
    box.appendChild(pick);
    if (h.source === "pulsoid") return hrPulsoid(h, box);
    if (h.source === "widget") return hrWidget(h, box);
    const dev = h.device || {};
    if (dev.address) {
      box.appendChild(hrEl("span", `Using ${dev.name || "your heart-rate monitor"}.`, "sub-desc"));
      box.appendChild(hrButton("Use another monitor", "btn ghost sm", () => heartCall((a) => a.heart_forget_device())));
      return;
    }
    box.appendChild(hrEl("span", "Wear your heart-rate monitor and turn it on. Chest straps and watches that broadcast heart rate over Bluetooth work (on a watch, turn on its heart-rate broadcast). Many monitors only allow one connection: close other apps using it first.", "sub-desc"));
    const search = hrButton(heartScanning ? "Searching..." : "Search for monitors", "btn primary sm", async () => {
      heartScanning = true;
      hrConnect(heartLast || h);
      await heartCall((a) => a.heart_scan());
      heartScanning = false;
      if (heartLast) hrConnect(heartLast);
    });
    search.disabled = heartScanning;
    box.appendChild(search);
    const scan = h.scan;
    if (scan && !heartScanning) {
      if (scan.error) box.appendChild(hrEl("span", scan.error, "sub-desc"));
      else if (!scan.devices.length) box.appendChild(hrEl("span", "No heart-rate monitor found. Make sure it's on, worn, close to the PC, and not connected to another app or phone.", "sub-desc"));
      const list = hrEl("div", undefined, "hr-devices");
      scan.devices.forEach((d) => list.appendChild(hrButton(`${d.name}${d.rssi ? ` (${d.rssi} dBm)` : ""}`, "hr-device",
        () => heartCall((a) => a.heart_use_device(d.address, d.name)))));
      box.appendChild(list);
    }
  }

  function hrWidget(h, box) {
    const w = h.widget || {};
    if (w.set) {
      box.appendChild(hrEl("span", `Reading the heart rate your widget shows${w.host ? ` (${w.host})` : ""}, the same way OBS does. The link is kept encrypted on this PC.`, "sub-desc"));
      box.appendChild(hrButton("Use another link", "btn ghost sm", () => heartCall((a) => a.heart_forget_widget())));
      return;
    }
    box.appendChild(hrEl("span", "Paste the heart-rate widget link you add to OBS as a browser source (Pulsoid, HypeRate, Stromno and others; free plans work). GD Quiet opens it in the background and reads the number it shows. Your phone or watch app must be sending your heart rate.", "sub-desc"));
    const row = hrEl("div", undefined, "hr-token");
    const input = hrEl("input", undefined, "inp");
    input.type = "password";
    input.placeholder = "https://pulsoid.net/widget/view/...";
    input.setAttribute("aria-label", "Heart-rate widget link");
    row.appendChild(input);
    row.appendChild(hrButton("Use link", "btn sm", () => { const v = input.value; input.value = ""; heartCall((a) => a.heart_set_widget(v)); }));
    box.appendChild(row);
  }

  function hrPulsoid(h, box) {
    box.appendChild(hrEl("span", "Pulsoid only lets other apps connect directly on its BRO plan (it has a free trial). Without BRO, use your Pulsoid widget link or Bluetooth.", "sub-desc"));
    if (h.connected) {
      box.appendChild(hrEl("span", "Connected to Pulsoid. Your token is kept encrypted on this PC.", "sub-desc"));
      box.appendChild(hrButton("Disconnect", "btn ghost sm", () => heartCall((a) => a.heart_disconnect())));
      return;
    }
    if (h.login && h.login.status === "waiting") {
      box.appendChild(hrEl("span", "Approve GD Quiet on Pulsoid's page (it opened in your browser). If it asks for a code:", "sub-desc"));
      box.appendChild(hrEl("div", h.login.code || "", "hr-code"));
      return;
    }
    if (h.login && h.login.message) box.appendChild(hrEl("span", h.login.message, "sub-desc"));
    if (h.can_oauth) {
      box.appendChild(hrButton("Connect with Pulsoid", "btn primary sm", () => heartCall((a) => a.heart_connect())));
      box.appendChild(hrEl("span", "Or paste a Pulsoid token (pulsoid.net, Keys):", "sub-desc"));
    } else {
      box.appendChild(hrEl("span", "Paste a Pulsoid token: on pulsoid.net open Keys, create one that can read heart rate, and paste it here.", "sub-desc"));
    }
    const row = hrEl("div", undefined, "hr-token");
    const input = hrEl("input", undefined, "inp");
    input.type = "password";
    input.placeholder = "Pulsoid token";
    input.setAttribute("aria-label", "Pulsoid token");
    row.appendChild(input);
    row.appendChild(hrButton("Connect", "btn sm", () => { const v = input.value; input.value = ""; heartCall((a) => a.heart_set_token(v)); }));
    box.appendChild(row);
    box.appendChild(hrButton("Open Pulsoid's Keys page", "lvl-apps-btn", () => api() && api().open_url && api().open_url(h.keys_page)));
  }

  function hrLevels(h) {
    const box = $("hr-levels");
    const levels = h.levels || [];
    const chosen = h.level ? h.level.key : "";
    const sig = JSON.stringify([levels, chosen]);
    if (box.dataset.sig !== sig) {
      box.dataset.sig = sig;
      box.textContent = "";
      if (!levels.length) {
        box.appendChild(hrEl("div", "Play a level with your heart rate connected: each attempt's heart rate shows here.", "hr-empty"));
      } else {
        const head = hrEl("div", undefined, "hr-level head");
        ["Level", "Average", "Peak", "At deaths"].forEach((t, i) => head.appendChild(hrEl("span", t, i ? "v" : "n")));
        box.appendChild(head);
        levels.forEach((l) => {
          const row = hrEl("button", undefined, "hr-level" + (l.key === chosen ? " on" : ""));
          row.type = "button";
          row.appendChild(hrEl("span", `${l.name} (${l.attempts} ${l.attempts === 1 ? "attempt" : "attempts"})`, "n"));
          row.appendChild(hrEl("span", hrNum(l.avg_bpm), "v"));
          row.appendChild(hrEl("span", hrNum(l.max_bpm), "v"));
          row.appendChild(hrEl("span", hrNum(l.death_bpm), "v"));
          row.addEventListener("click", () => { heartLevel = l.key; heartLoop(); });
          box.appendChild(row);
        });
      }
    }
    const detail = h.level;
    $("hr-detail").hidden = !detail;
    if (!detail) return;
    const dsig = JSON.stringify(detail);
    if ($("hr-detail").dataset.sig === dsig) return;
    $("hr-detail").dataset.sig = dsig;
    const info = levels.find((l) => l.key === detail.key);
    $("hr-detail-head").textContent = info ? info.name : "";
    const bars = $("hr-bars");
    bars.textContent = "";
    const by = detail.by_pct || [];
    const vals = by.map((b) => b.avg);
    const lo = vals.length ? Math.min(...vals) - 5 : 0, hi = vals.length ? Math.max(...vals) : 1;
    for (let i = 0; i < 20; i++) {
      const b = by.find((x) => Math.round(x.from / 5) === i);
      const bar = hrEl("div", undefined, "b" + (b ? "" : " none"));
      if (b) {
        bar.style.height = `${8 + 82 * (b.avg - lo) / Math.max(1, hi - lo)}px`;
        bar.title = `${b.from}-${b.to}%: ${b.avg} BPM average, ${b.max} peak (${b.readings} readings)`;
      }
      bars.appendChild(bar);
    }
    if (!by.length) bars.appendChild(hrEl("div", "", ""));
    const axis = $("hr-axis") || hrEl("div", undefined, "hr-axis");
    axis.id = "hr-axis";
    axis.textContent = "";
    ["0%", "25%", "50%", "75%", "100%"].forEach((t) => axis.appendChild(hrEl("span", t)));
    bars.after(axis);
    const list = $("hr-attempts");
    list.textContent = "";
    (detail.attempts || []).forEach((a) => {
      const row = hrEl("div", undefined, "hr-attempt");
      row.appendChild(hrEl("span", new Date(a.ended * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })));
      const what = hrEl("span");
      what.appendChild(hrEl("b", a.completed ? "Completed" : `Died at ${hrNum(a.peak_pct, a.peak_pct % 1 ? 1 : 0)}%`));
      if (a.start_pct !== null && a.start_pct > 3) what.appendChild(document.createTextNode(` (from ${hrNum(a.start_pct)}%)`));
      row.appendChild(what);
      row.appendChild(hrEl("span", `avg ${hrNum(a.avg_bpm)}`));
      row.appendChild(hrEl("span", `peak ${hrNum(a.max_bpm)}`));
      list.appendChild(row);
    });
    if (!(detail.attempts || []).length) list.appendChild(hrEl("div", "No attempts with heart rate yet.", "hr-empty"));
  }

  function renderHeart(h) {
    heartLast = h;
    $("hr-terms").hidden = !!h.accepted;
    $("hr-body").hidden = !h.accepted;
    if (!h.accepted) return;
    $("hr-enabled").classList.toggle("on", !!h.enabled);
    const live = h.bpm !== null && h.bpm !== undefined;
    $("hr-bpm").textContent = live ? String(h.bpm) : "--";
    const heart = $("hr-heart");
    heart.classList.toggle("live", live && h.enabled);
    if (live) heart.style.setProperty("--beat", `${(60 / Math.max(30, h.bpm)).toFixed(2)}s`);
    // Each source in its own words (a widget link said "Live over Bluetooth").
    const src = h.source === "pulsoid" ? "pulsoid" : h.source === "widget" ? "widget" : "bluetooth";
    const ready = src === "bluetooth" ? !!(h.device && h.device.address) : src === "widget" ? !!(h.widget && h.widget.set) : h.connected;
    const words = { off: ready ? "Switched off" : ({ bluetooth: "Pick your monitor", widget: "Paste your widget link", pulsoid: "Not connected" })[src],
                    connecting: src === "pulsoid" ? "Connecting to Pulsoid..." : (h.message || (src === "widget" ? "Opening your widget link..." : "Connecting to your monitor...")),
                    live: ({ bluetooth: "Live over Bluetooth", widget: "Live from your widget link", pulsoid: "Live from Pulsoid" })[src],
                    lost: h.message || (src === "widget" ? "Your widget isn't showing a heart rate" : "Monitor disconnected"),
                    no_data: h.message || "No heart rate right now", error: h.message || "Can't reach Pulsoid", auth: h.message || "Connect again" };
    const st = $("hr-status");
    st.textContent = h.enabled || h.status !== "off" ? words[h.status] || "" : words.off;
    st.classList.toggle("bad", ["error", "auth", "no_data", "lost"].includes(h.status));
    hrConnect(h);
    hrChart(h.recent || []);
    const s = h.session || {};
    const tiles = $("hr-session");
    tiles.textContent = "";
    [["Average", s.avg], ["Peak", s.max], ["In levels", s.playing_avg], ["In menus", s.menus_avg]].forEach(([k, v]) => {
      const t = hrEl("div", undefined, "hr-tile");
      t.appendChild(hrEl("div", k, "k"));
      const val = hrEl("div", hrNum(v), "v");
      if (v !== null && v !== undefined) val.appendChild(hrEl("small", "BPM"));
      t.appendChild(val);
      tiles.appendChild(t);
    });
    hrLevels(h);
    const online = h.online || {};
    $("hr-open-online").hidden = !online.url;
    $("hr-delete-online").hidden = !online.url;
    $("hr-save-online").textContent = online.url ? "Update online copy" : "Save online";
    $("hr-online").textContent = online.url ? `Online copy: ${online.url}` : "";
  }

  function heartBind() {
    $("hr-agree").addEventListener("change", (e) => { $("hr-accept").disabled = !e.target.checked; });
    $("hr-accept").addEventListener("click", () => heartCall((a) => a.heart_accept(true)));
    $("hr-enabled").addEventListener("click", () => heartCall((a) => a.heart_set_enabled(!(heartLast && heartLast.enabled))));
    $("hr-save-online").addEventListener("click", () => heartCall((a) => a.heart_save_online()));
    $("hr-open-online").addEventListener("click", () => heartLast && heartLast.online && heartLast.online.url && api().open_url && api().open_url(heartLast.online.url));
    $("hr-delete-online").addEventListener("click", () => heartCall((a) => a.heart_delete_online()));
    $("hr-delete-local").addEventListener("click", () => {
      const b = $("hr-delete-local");
      if (!heartDeleteArmed) {
        heartDeleteArmed = true;
        b.textContent = "Click again to delete everything";
        setTimeout(() => { heartDeleteArmed = false; b.textContent = "Delete all heart-rate data on this PC"; }, 4000);
        return;
      }
      heartDeleteArmed = false;
      b.textContent = "Delete all heart-rate data on this PC";
      heartCall((a) => a.heart_delete_local());
    });
    $("hr-withdraw").addEventListener("click", () => heartCall((a) => a.heart_accept(false)));
  }

  window.addEventListener("pywebviewready", async () => {
    bindEvents();
    heartBind();
    try {
      if (api()) {
        applyState(await api().get_state(wantPreview(), true));
      }
    } catch (_) {}
    // Shown and filled in: the window takes its real title, which is what the
    // launcher waits for before its progress bar finishes.
    try {
      if (api() && api().ui_ready) api().ui_ready();
    } catch (_) {}
    pollLoop();
    liveLoop();
    loadDifficultyIcons();
  });
})();

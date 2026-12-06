// GD Quiet page script: Processing tab (lag numbers) and where you die on the Levels tab.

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

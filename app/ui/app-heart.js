// GD Quiet page script: Heart rate tab (beta).

// ---- Heart rate (beta, Pulsoid) ----
let heartTimer = null;
let heartLevel = "";          // the level picked in "By level" ("" = the latest)
let heartDeleteArmed = false;
let heartDeleteTimer = null;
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
    if (api() && api().get_heart && !pageHidden()) {
      renderHeart(await api().get_heart(heartLevel));
      if (heartLast && heartLast.accepted) heartHistoryTick();
    }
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
    clearTimeout(heartDeleteTimer);   // an earlier arm's timer disarmed this one early
    if (!heartDeleteArmed) {
      heartDeleteArmed = true;
      b.textContent = "Click again to delete everything";
      heartDeleteTimer = setTimeout(() => { heartDeleteArmed = false; b.textContent = "Delete all heart-rate data on this PC"; }, 4000);
      return;
    }
    heartDeleteArmed = false;
    b.textContent = "Delete all heart-rate data on this PC";
    heartCall((a) => a.heart_delete_local());
  });
  $("hr-withdraw").addEventListener("click", () => heartCall((a) => a.heart_accept(false)));
  heartHistoryBind();
}

// ---- Heart rate: History and the picked level's charts (charts in app-charts.js) ----
let heartSpan = "24h";
let heartHistAt = 0;          // when the history was last asked for
let heartHistAsked = "";      // and for what (level + range), to ask again on a change
const hrTables = new Set();   // charts switched to their table
const HR_SPAN_S = { "1h": 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400 };

function hrMinutes(m) {
  if (m === null || m === undefined) return "-";
  if (m < 60) return `${Math.round(m)} min`;
  const h = Math.floor(m / 60), r = Math.round(m % 60);
  return r ? `${h} h ${r} min` : `${h} h`;
}

function hrTiles(id, tiles) {
  const box = $(id);
  box.textContent = "";
  tiles.forEach(([k, v, unit, sub]) => {
    const t = hrEl("div", undefined, "hr-tile");
    t.appendChild(hrEl("div", k, "k"));
    const val = hrEl("div", v === null || v === undefined ? "-" : String(v), "v");
    if (unit && v !== null && v !== undefined && v !== "-") val.appendChild(hrEl("small", unit));
    t.appendChild(val);
    if (sub) t.appendChild(hrEl("div", sub, "s"));
    box.appendChild(t);
  });
}

// Draws a chart card, or its table when "Table" is on. Skips it when nothing changed.
function hrCard(id, data, draw, table) {
  const box = $(id);
  const sig = JSON.stringify([data, hrTables.has(id), box.clientWidth]);
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  if (hrTables.has(id)) table(box);
  else draw(box);
}

function hrDayLabel(day) {   // "2026-12-06" -> "Dec 6"
  const [y, m, d] = day.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function hrLast30Days(daily) {
  const by = new Map(daily.map((d) => [d.day, d]));
  const out = [];
  const now = new Date();
  for (let i = 29; i >= 0; i--) {
    const t = new Date(now.getFullYear(), now.getMonth(), now.getDate() - i);
    const key = `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, "0")}-${String(t.getDate()).padStart(2, "0")}`;
    out.push(by.get(key) || { day: key, avg: null, max: null, level_minutes: 0, menu_minutes: 0, attempts: 0 });
  }
  return out;
}

function renderHeartHistory(hh) {
  if (!hh || !hh.accepted) return;
  document.querySelectorAll("#hr-spans button").forEach((b) => b.classList.toggle("on", b.dataset.span === hh.span));
  const o = hh.overview || {};
  const top = o.top || null;
  hrTiles("hrh-tiles", [
    ["Time tracked", hrMinutes(o.minutes), "", `${hrMinutes(o.level_minutes)} in levels`],
    ["Attempts", o.attempts ?? "-", "", `in ${o.levels ?? 0} ${o.levels === 1 ? "level" : "levels"}`],
    ["Levels beaten", o.levels_beaten ?? "-", "", `${o.completions ?? 0} ${o.completions === 1 ? "completion" : "completions"}`],
    ["Highest BPM", top ? top.bpm : null, "BPM", top ? (top.level || "in menus") : ""],
    ["Average in levels", o.playing_avg !== null && o.playing_avg !== undefined ? hrNum(o.playing_avg) : null, "BPM", ""],
    ["Average in menus", o.menus_avg !== null && o.menus_avg !== undefined ? hrNum(o.menus_avg) : null, "BPM", ""],
  ]);

  // Heart rate over time: the line is red in levels and blue in menus.
  const span = HR_SPAN_S[hh.span] || 86400;
  const tl = hh.timeline || [];
  const fmtAgo = (x) => new Date(Date.now() + x * 1000).toLocaleString(undefined,
    span > 86400 ? { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" } : { hour: "2-digit", minute: "2-digit" });
  chLegend($("hrh-timeline-legend"), [[CH_LEVEL, "In a level"], [CH_MENU, "Menus"]]);
  hrCard("hrh-timeline", tl, (box) => {
    const lvl = tl.map((p) => [p[0], p[1]]);
    const menu = tl.map((p) => [p[0], p[2]]);
    const ticks = { "1h": [[-3600, "1 hour ago", "start"], [-1800, "30 min"], [0, "now", "end"]],
      "24h": [[-86400, "24 hours ago", "start"], [-43200, "12 hours"], [0, "now", "end"]],
      "7d": [[-7 * 86400, "7 days ago", "start"], [-3.5 * 86400, "3.5 days"], [0, "now", "end"]],
      "30d": [[-30 * 86400, "30 days ago", "start"], [-15 * 86400, "15 days"], [0, "now", "end"]] }[hh.span];
    chLine(box, { label: "Heart rate over time", empty: "No heart rate in this time range yet.", xmin: -span, xmax: 0,
      xTicks: ticks, gap: Math.max(30, span / 360 * 3), valueFmt: (v) => `${hrNum(v)} BPM`, xLabel: fmtAgo,
      series: [{ name: "In a level", color: CH_LEVEL, points: lvl }, { name: "Menus", color: CH_MENU, points: menu }],
      extra: (x) => { const p = tl.find((q) => q[0] === x); return p ? [`Peak: ${p[3]} BPM`] : []; } });
  }, (box) => chTable(box, ["Time", "In a level (BPM)", "Menus (BPM)", "Peak BPM"],
    tl.map((p) => [fmtAgo(p[0]), p[1] === null ? "-" : hrNum(p[1]), p[2] === null ? "-" : hrNum(p[2]), p[3]]), "No heart rate in this time range yet."));

  const days = hrLast30Days(hh.daily || []);
  const dayTicks = [[0, hrDayLabel(days[0].day), "start"], [15, hrDayLabel(days[15].day)], [29, hrDayLabel(days[29].day), "end"]];
  chLegend($("hrh-daily-legend"), [[CH_LEVEL, "Average (line)"], [CH_LEVEL, "Peak (open dots)", true]]);
  hrCard("hrh-daily", days, (box) => chLine(box, { label: "Average and peak BPM each day", empty: "No days with levels played yet.",
    xmin: -0.5, xmax: 29.5, xTicks: dayTicks.map(([x, l, a]) => [x, l, a]), valueFmt: (v) => `${hrNum(v)} BPM`,
    xLabel: (i) => hrDayLabel(days[i].day),
    series: [{ name: "Average", color: CH_LEVEL, points: days.map((d, i) => [i, d.avg]) },
      { name: "Peak", color: CH_LEVEL, points: days.map((d, i) => [i, d.max]), dots: true, hollow: true, line: false }],
    extra: (i) => [`${days[i].attempts} ${days[i].attempts === 1 ? "attempt" : "attempts"}`] }),
  (box) => chTable(box, ["Day", "Average BPM", "Peak BPM", "Attempts"],
    days.filter((d) => d.avg !== null).map((d) => [hrDayLabel(d.day), hrNum(d.avg), d.max, d.attempts]), "No days with levels played yet."));

  chLegend($("hrh-minutes-legend"), [[CH_LEVEL, "In a level"], [CH_MENU, "Menus"]]);
  hrCard("hrh-minutes", days, (box) => chBars(box, { label: "Minutes played each day", empty: "Nothing recorded in the last 30 days.",
    yFmt: (v) => `${v}`, xTicks: dayTicks.map(([x, l, a]) => [x + 0.5, l, a]),
    series: [{ color: CH_LEVEL }, { color: CH_MENU }],
    rows: days.map((d) => ({ values: [d.level_minutes, d.menu_minutes], tip: [hrDayLabel(d.day),
      [CH_LEVEL, `In a level: ${hrMinutes(d.level_minutes)}`], [CH_MENU, `Menus: ${hrMinutes(d.menu_minutes)}`]] })) }),
  (box) => chTable(box, ["Day", "In a level", "Menus"],
    days.filter((d) => d.level_minutes || d.menu_minutes).map((d) => [hrDayLabel(d.day), hrMinutes(d.level_minutes), hrMinutes(d.menu_minutes)]),
    "Nothing recorded in the last 30 days."));

  const hist = hh.histogram || [];
  chLegend($("hrh-hist-legend"), [[CH_LEVEL, "In a level"], [CH_MENU, "Menus"]]);
  hrCard("hrh-hist", hist, (box) => {
    const every = Math.max(1, Math.ceil(hist.length / 6));
    chBars(box, { label: "Minutes at each heart rate", empty: "No heart rate recorded yet.", yFmt: (v) => `${v}`,
      xTicks: hist.map((b, i) => [i + 0.5, String(b.from)]).filter((_t, i) => i % every === 0),
      series: [{ color: CH_LEVEL }, { color: CH_MENU }],
      rows: hist.map((b) => ({ values: [b.level_minutes, b.menu_minutes], tip: [`${b.from}-${b.to - 1} BPM`,
        [CH_LEVEL, `In a level: ${hrMinutes(b.level_minutes)}`], [CH_MENU, `Menus: ${hrMinutes(b.menu_minutes)}`]] })) });
  }, (box) => chTable(box, ["BPM", "In a level", "Menus"],
    hist.map((b) => [`${b.from}-${b.to - 1}`, hrMinutes(b.level_minutes), hrMinutes(b.menu_minutes)]), "No heart rate recorded yet."));

  const levels = hh.levels || [];
  const chosen = hh.level ? hh.level.key : "";
  chLegend($("hrh-compare-legend"), [[CH_LEVEL, "Average"], ["#eceff4", "Peak (tick)"]]);
  hrCard("hrh-compare", [levels, chosen], (box) => chHBars(box, { empty: "Play a level with your heart rate on to compare levels.",
    color: CH_LEVEL, markColor: "#eceff4",
    rows: levels.filter((l) => l.avg_bpm !== null).map((l) => ({ label: l.name, value: l.avg_bpm, mark: l.max_bpm,
      valueText: hrNum(l.avg_bpm), on: l.key === chosen,
      tip: [l.name, `Average ${hrNum(l.avg_bpm)} BPM, peak ${hrNum(l.max_bpm)}`, `At deaths ${hrNum(l.death_bpm)} BPM`, `${l.attempts} attempts`],
      onClick: () => { heartLevel = l.key; heartHistAt = 0; heartLoop(); } })) }),
  (box) => chTable(box, ["Level", "Attempts", "Average BPM", "Peak BPM", "At deaths"],
    levels.map((l) => [l.name, l.attempts, hrNum(l.avg_bpm), hrNum(l.max_bpm), hrNum(l.death_bpm)]), "No levels yet."));

  renderHeartLevel(hh, levels);
}

function renderHeartLevel(hh, levels) {
  const lv = hh.level;
  $("hrl-section").hidden = !lv;
  if (!lv) return;
  const info = (heartLast && (heartLast.levels || []).find((l) => l.key === lv.key)) || levels.find((l) => l.key === lv.key);
  $("hrl-title").textContent = info ? info.name : "Level";
  const t = lv.totals || {};
  hrTiles("hrl-tiles", [
    ["Attempts", t.attempts ?? "-", "", `${hrMinutes(t.minutes)} played`],
    ["Completions", t.completions ?? "-", "", ""],
    ["Best from 0", t.best_pct !== null && t.best_pct !== undefined ? hrNum(t.best_pct, t.best_pct % 1 ? 1 : 0) : null, "%", ""],
    ["Average BPM", t.avg_bpm !== null && t.avg_bpm !== undefined ? hrNum(t.avg_bpm) : null, "BPM", "in attempts"],
    ["Peak BPM", t.max_bpm, "BPM", ""],
    ["At deaths", t.death_bpm !== null && t.death_bpm !== undefined ? hrNum(t.death_bpm) : null, "BPM",
      t.complete_bpm !== null && t.complete_bpm !== undefined ? `${hrNum(t.complete_bpm)} when you beat it` : ""],
  ]);
  const att = lv.attempts || [];
  const when = (a) => new Date(a.ended * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  const result = (a) => (a.completed ? "Completed" : `Died at ${hrNum(a.peak_pct, a.peak_pct % 1 ? 1 : 0)}%`)
    + (a.start_pct !== null && a.start_pct > 3 ? ` (from ${hrNum(a.start_pct)}%)` : "");
  const n = att.length;
  const ticksN = n > 1 ? [[0, "1", "start"], [n - 1, String(n), "end"]] : [[0, "1"]];

  chLegend($("hrl-trend-legend"), [[CH_LEVEL, "Average (line)"], [CH_LEVEL, "Peak (open dots)", true]]);
  hrCard("hrl-trend", att, (box) => chLine(box, { label: "Average and peak BPM in each attempt", empty: "No attempts with heart rate yet.",
    xmin: n > 1 ? 0 : -1, xmax: n > 1 ? n - 1 : 1, xTicks: ticksN, valueFmt: (v) => `${hrNum(v)} BPM`,
    xLabel: (i) => `Attempt ${i + 1} · ${when(att[i])}`,
    series: [{ name: "Average", color: CH_LEVEL, points: att.map((a, i) => [i, a.avg_bpm]) },
      { name: "Peak", color: CH_LEVEL, points: att.map((a, i) => [i, a.max_bpm]), dots: true, hollow: true, line: false }],
    extra: (i) => [result(att[i])] }),
  (box) => chTable(box, ["#", "When", "Result", "Average BPM", "Peak BPM", "At the end"],
    att.map((a, i) => [i + 1, when(a), result(a), hrNum(a.avg_bpm), a.max_bpm, a.end_bpm]).reverse(), "No attempts with heart rate yet."));

  chLegend($("hrl-reach-legend"), [[CH_LEVEL, "Died"], [CH_GOOD, "✓ Completed"]]);
  hrCard("hrl-reach", att, (box) => chBars(box, { label: "How far each attempt got", empty: "No attempts yet.", ymax: 100,
    yFmt: (v) => `${v}%`, xTicks: n > 1 ? [[0.5, "1", "start"], [n - 0.5, String(n), "end"]] : [],
    series: [{ color: CH_LEVEL }],
    rows: att.map((a, i) => ({ values: [a.completed ? 100 : (a.peak_pct || 0)], colors: [a.completed ? CH_GOOD : CH_LEVEL],
      tip: [`Attempt ${i + 1} · ${when(a)}`, a.completed ? "✓ Completed" : result(a), `Average ${hrNum(a.avg_bpm)} BPM, peak ${hrNum(a.max_bpm)}`] })) }),
  (box) => chTable(box, ["#", "When", "Result"], att.map((a, i) => [i + 1, when(a), a.completed ? "✓ Completed" : result(a)]).reverse(), "No attempts yet."));

  const deaths = att.map((a, i) => ({ a, i })).filter(({ a }) => !a.completed && a.end_bpm !== null && a.peak_pct !== null);
  hrCard("hrl-deaths", deaths.map(({ a }) => [a.peak_pct, a.end_bpm]), (box) => chScatter(box, {
    label: "BPM at each death by where you died", empty: "No deaths with heart rate yet.", xmin: 0, xmax: 100,
    xTicks: [[0, "0%", "start"], [25, "25%"], [50, "50%"], [75, "75%"], [100, "100%", "end"]],
    points: deaths.map(({ a, i }) => ({ x: a.peak_pct, y: a.end_bpm, color: CH_LEVEL,
      tip: [`Attempt ${i + 1} · ${when(a)}`, `Died at ${hrNum(a.peak_pct, a.peak_pct % 1 ? 1 : 0)}%`, `${a.end_bpm} BPM`] })) }),
  (box) => chTable(box, ["#", "Died at", "BPM"], deaths.map(({ a, i }) => [i + 1, `${hrNum(a.peak_pct, a.peak_pct % 1 ? 1 : 0)}%`, a.end_bpm]).reverse(),
    "No deaths with heart rate yet."));
}

async function heartHistoryTick() {
  const asked = `${heartLevel}|${heartSpan}`;
  if (asked === heartHistAsked && Date.now() - heartHistAt < 15000) return;
  heartHistAt = Date.now();
  heartHistAsked = asked;
  try {
    if (api() && api().get_heart_history) renderHeartHistory(await api().get_heart_history(heartLevel, heartSpan));
  } catch (_) {}
}

function heartHistoryBind() {
  document.querySelectorAll("#hr-spans button").forEach((b) => b.addEventListener("click", () => {
    heartSpan = b.dataset.span;
    heartHistAt = 0;
    heartHistoryTick();
  }));
  document.querySelectorAll(".ch-tbl").forEach((b) => b.addEventListener("click", () => {
    const id = b.dataset.chart;
    if (hrTables.has(id)) hrTables.delete(id); else hrTables.add(id);
    b.setAttribute("aria-pressed", String(hrTables.has(id)));
    b.textContent = hrTables.has(id) ? "Chart" : "Table";
    heartHistAt = 0;
    heartHistAsked = "";
    heartHistoryTick();
  }));
  window.addEventListener("resize", () => { heartHistAsked = ""; });
}

// GD Quiet page script: Heart rate tab (beta).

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

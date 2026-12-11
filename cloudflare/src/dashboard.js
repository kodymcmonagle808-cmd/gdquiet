// The developer dashboard, served at /admin. It holds no data itself: it asks for
// the ADMIN_KEY (kept in this browser tab only) and reads /v1/admin/*.
// Everything players sent (report notes, versions) goes in as text, never HTML.

export const DASHBOARD_HTML = `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>GD Quiet developer dashboard</title>
<style>
  :root { --bg:#16171a; --panel:#1f2125; --line:#2d3036; --ink:#f1f3f7; --body:#c4c9d3; --muted:#8d94a2; --faint:#6b7280;
          --accent:#82d1e0; --grid:#2a2d33; --r:2px; }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--body); font:14px/1.5 "Segoe UI", system-ui, sans-serif; }
  .wrap { max-width:1180px; margin:0 auto; padding:24px; }
  h1 { margin:0 0 4px; color:var(--ink); font-size:22px; font-weight:650; }
  h2 { margin:0 0 10px; color:var(--ink); font-size:15px; font-weight:600; }
  .sub { color:var(--muted); margin:0 0 20px; }
  .panel { background:var(--panel); border:1px solid var(--line); border-radius:var(--r); padding:16px; }
  .tiles { display:grid; grid-template-columns:repeat(6, minmax(0,1fr)); gap:12px; margin-bottom:16px; }
  .tile .k { color:var(--muted); font-size:12px; }
  .tile .v { color:var(--ink); font-size:26px; font-weight:650; font-variant-numeric:tabular-nums; margin-top:2px; }
  .tile .u { color:var(--faint); font-size:12px; margin-left:3px; font-weight:400; }
  .grid2 { display:grid; grid-template-columns:1fr 1fr; gap:16px; margin-bottom:16px; }
  .chart { position:relative; height:220px; }
  .chart svg { width:100%; height:100%; display:block; }
  .chart .tip { position:absolute; pointer-events:none; background:#0e0f12; border:1px solid var(--line); border-radius:var(--r);
                padding:6px 9px; font-size:12px; color:var(--ink); white-space:nowrap; display:none; }
  .chart .tip span { color:var(--muted); }
  .empty { color:var(--faint); font-size:13px; padding:30px 0; text-align:center; }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th { text-align:left; color:var(--muted); font-weight:500; padding:6px 8px; border-bottom:1px solid var(--line); }
  td { padding:6px 8px; border-bottom:1px solid var(--grid); font-variant-numeric:tabular-nums; vertical-align:top; }
  td.num, th.num { text-align:right; }
  tr.click { cursor:pointer; } tr.click:hover td { background:#24272c; }
  .note { color:var(--muted); max-width:420px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .login { max-width:420px; margin:80px auto; }
  input { width:100%; height:34px; background:#121316; border:1px solid var(--line); border-radius:var(--r); color:var(--ink); padding:0 10px; font:inherit; }
  button { height:34px; padding:0 14px; background:#2d7e8f; color:#fff; border:0; border-radius:var(--r); font:inherit; font-weight:600; cursor:pointer; }
  button.ghost { background:transparent; border:1px solid var(--line); color:var(--body); }
  .row { display:flex; gap:8px; margin-top:10px; }
  .err { color:#ec6f69; margin-top:8px; min-height:20px; }
  pre { white-space:pre-wrap; word-break:break-word; background:#121316; border:1px solid var(--line); border-radius:var(--r); padding:12px;
        max-height:480px; overflow:auto; font:12px/1.5 Consolas, monospace; color:var(--body); }
  .bar { display:flex; justify-content:space-between; align-items:center; margin-bottom:16px; }
  .flags td { vertical-align:middle; }
  .flags select { height:30px; background:#121316; border:1px solid var(--line); border-radius:var(--r); color:var(--ink); font:inherit; padding:0 6px; }
  .flags input { height:30px; }
  .flags button { height:30px; padding:0 12px; }
  .flags .url { color:var(--faint); font:12px Consolas, monospace; user-select:all; }
  .pill { display:inline-block; padding:1px 8px; border-radius:var(--r); font-size:12px; font-weight:600; }
  .pill.working { background:rgba(79,194,116,.16); color:#7fd69b; }
  .pill.problems { background:rgba(227,173,72,.18); color:#e8c27a; }
  .pill.down { background:rgba(236,111,105,.18); color:#f09a95; }
  textarea { width:100%; min-height:70px; background:#121316; border:1px solid var(--line); border-radius:var(--r); color:var(--ink); padding:8px 10px; font:inherit; resize:vertical; }
  .is-form { display:grid; gap:10px; }
  .is-form label { color:var(--muted); font-size:12px; display:block; margin-bottom:4px; }
  .is-comps { display:grid; grid-template-columns:repeat(auto-fill, minmax(260px, 1fr)); gap:6px 16px; }
  .is-comp { display:flex; justify-content:space-between; align-items:center; gap:8px; font-size:13px; }
  .is-comp select, .is-form select { height:30px; background:#121316; border:1px solid var(--line); border-radius:var(--r); color:var(--ink); font:inherit; padding:0 6px; }
  .is-inc { border-top:1px solid var(--line); padding-top:12px; margin-top:12px; }
  .is-inc h3 { margin:0 0 4px; color:var(--ink); font-size:14px; }
  .ok-msg { color:#7fd69b; margin-top:8px; min-height:20px; }
  .check { display:flex; align-items:center; gap:8px; color:var(--body); }
  .check input { width:auto; height:auto; }
  .ok-msg:empty, .err:empty { display:none; }
  @media (max-width: 900px) { .tiles { grid-template-columns:repeat(2, 1fr); } .grid2 { grid-template-columns:1fr; } }
</style>
</head>
<body>
<div class="wrap">
  <div id="login" class="panel login" hidden>
    <h1>GD Quiet developer dashboard</h1>
    <p class="sub">Enter the admin key. It's kept in this browser tab only.</p>
    <form id="login-form"><input id="key" type="password" autocomplete="off" placeholder="Admin key" aria-label="Admin key">
      <div class="row"><button type="submit">Open</button></div></form>
    <div class="err" id="login-err" role="alert"></div>
  </div>

  <div id="dash" hidden>
    <div class="bar">
      <div><h1>GD Quiet developer dashboard</h1>
        <p class="sub" id="as-of">Opt-in lag stats and reports</p></div>
      <div class="row" style="margin:0"><button class="ghost" id="refresh">Refresh</button><button class="ghost" id="logout">Lock</button></div>
    </div>

    <div class="panel" style="margin-bottom:16px"><h2>Status <span style="color:var(--muted);font-weight:400">(Down: its Instatus monitor URL reports it down until you set it back to Working. Problems: noted here and in /v1/status, the monitor stays up; post an incident to explain it)</span></h2>
      <table class="flags" id="t-flags"></table>
      <div class="err" id="flags-err" role="alert"></div></div>

    <div class="panel" style="margin-bottom:16px"><h2>Instatus incidents <span style="color:var(--muted);font-weight:400">(posted to your public status page)</span></h2>
      <div id="is-box"></div></div>

    <div class="tiles" id="tiles"></div>

    <div class="grid2">
      <div class="panel"><h2>GD Quiet's CPU use per day <span style="color:var(--muted);font-weight:400">(% of one core, average)</span></h2>
        <div class="chart" id="chart-cpu"></div></div>
      <div class="panel"><h2>Screen-read time per day <span style="color:var(--muted);font-weight:400">(ms per read, average)</span></h2>
        <div class="chart" id="chart-scan"></div></div>
    </div>

    <div class="panel" style="margin-bottom:16px"><h2>By version <span style="color:var(--muted);font-weight:400">(last 30 days)</span></h2>
      <table id="t-versions"></table></div>
    <div class="grid2">
      <div class="panel"><h2>By where the % comes from</h2><table id="t-modes"></table></div>
      <div class="panel"><h2>By CPU cores</h2><table id="t-cores"></table></div>
    </div>
    <div class="panel" style="margin-bottom:16px"><h2>Reports <span style="color:var(--muted);font-weight:400">(newest 30; click one to read it)</span></h2>
      <table id="t-reports"></table>
      <div id="report-view" hidden style="margin-top:12px"><h2 id="report-title"></h2><pre id="report-text"></pre></div>
    </div>
  </div>
</div>
<script>
(function () {
  const $ = (id) => document.getElementById(id);
  const KEY = "gdq-admin-key";
  const fmt = (v, d = 1) => (v === null || v === undefined || Number.isNaN(Number(v)) ? "-" : Number(v).toFixed(d));
  // Days are UTC days on the server: shown in local time, west of UTC each read a day early.
  const day = (t) => new Date(t * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
  const when = (t) => new Date(t * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });

  async function api(path) {
    const r = await fetch(path, { headers: { Authorization: "Bearer " + sessionStorage.getItem(KEY) } });
    if (r.status === 401) throw Object.assign(new Error("That key isn't right."), { unauthorized: true });
    if (!r.ok) throw new Error("The server said " + r.status + ".");
    return r.json();
  }

  async function apiPost(path, body) {
    const r = await fetch(path, { method: "POST", headers: { Authorization: "Bearer " + sessionStorage.getItem(KEY), "Content-Type": "application/json" },
                                  body: JSON.stringify(body) });
    if (r.status === 401) throw Object.assign(new Error("That key isn't right."), { unauthorized: true });
    if (!r.ok) throw new Error("The server said " + r.status + ".");
    return r.json();
  }

  const LABELS = { working: "Working", problems: "Problems", down: "Down" };

  function flags(d) {
    const t = $("t-flags"); t.textContent = "";
    const head = el("tr");
    ["Part", "Now", "Set to", "Note (for you)", "", "Instatus monitor URL"].forEach((h) => head.appendChild(el("th", h)));
    t.appendChild(head);
    d.components.forEach((c) => {
      const tr = el("tr");
      tr.appendChild(el("td", c.name));
      const now = el("td"); now.appendChild(el("span", LABELS[c.status] || c.status, "pill " + c.status));
      if (c.updated_at) now.appendChild(el("div", when(c.updated_at), "note"));
      tr.appendChild(now);
      const sel = el("select");
      Object.keys(LABELS).forEach((k) => { const o = el("option", LABELS[k]); o.value = k; if (k === c.status) o.selected = true; sel.appendChild(o); });
      const tdSel = el("td"); tdSel.appendChild(sel); tr.appendChild(tdSel);
      const msg = el("input"); msg.maxLength = 300; msg.value = c.message || ""; msg.placeholder = "e.g. Screen reading misses the % on 4:3 screens. Fix coming.";
      const tdMsg = el("td"); tdMsg.style.width = "38%"; tdMsg.appendChild(msg); tr.appendChild(tdMsg);
      const save = el("button", "Save"); save.className = "ghost";
      save.addEventListener("click", async () => {
        save.disabled = true; $("flags-err").textContent = "";
        try { flags(await apiPost("/v1/admin/status", { component: c.id, status: sel.value, message: msg.value })); }
        catch (e) { $("flags-err").textContent = String(e.message || e); save.disabled = false; }
      });
      const tdBtn = el("td"); tdBtn.appendChild(save); tr.appendChild(tdBtn);
      tr.appendChild(el("td", location.origin + "/health/" + c.id, "url"));
      t.appendChild(tr);
    });
  }

  const INC = { INVESTIGATING: "Investigating", IDENTIFIED: "Identified", MONITORING: "Monitoring", RESOLVED: "Resolved" };
  const IMPACT = { "": "Not affected", DEGRADEDPERFORMANCE: "Degraded performance", PARTIALOUTAGE: "Partial outage",
                   MAJOROUTAGE: "Major outage", UNDERMAINTENANCE: "Under maintenance", OPERATIONAL: "Operational" };

  function selectOf(map, value, keys) {
    const sel = el("select");
    (keys || Object.keys(map)).forEach((k) => { const o = el("option", map[k]); o.value = k; if (k === value) o.selected = true; sel.appendChild(o); });
    return sel;
  }

  function field(label, input) { const d = el("div"); d.appendChild(el("label", label)); d.appendChild(input); return d; }

  // Per component, how it's affected. Returns a function giving Instatus's "statuses" list.
  function impacts(box, comps, keys, start) {
    const grid = el("div", undefined, "is-comps"), sels = [];
    comps.forEach((c) => {
      const row = el("div", undefined, "is-comp"); row.appendChild(el("span", c.name));
      const sel = selectOf(IMPACT, start ? start(c) : "", keys); row.appendChild(sel); grid.appendChild(row); sels.push([c, sel]);
    });
    box.appendChild(field("Affected parts", grid));
    return () => sels.filter(([, sel]) => sel.value).map(([c, sel]) => ({ id: c.id, status: sel.value }));
  }

  function postButton(text, box, send) {
    const row = el("div", undefined, "row"), b = el("button", text), out = el("div", "", "ok-msg"), err = el("div", "", "err");
    b.type = "button";
    b.addEventListener("click", async () => {
      b.disabled = true; out.textContent = ""; err.textContent = "";
      try { const r = await send(); if (r.error) throw new Error(r.error); out.textContent = "Posted to Instatus."; setTimeout(loadInstatus, 1200); }
      catch (e) { err.textContent = String(e.message || e); b.disabled = false; }
    });
    row.appendChild(b); box.appendChild(row); box.appendChild(out); box.appendChild(err);
  }

  async function loadInstatus() {
    const box = $("is-box"); box.textContent = "";
    let d;
    try { d = await api("/v1/admin/instatus"); } catch (e) { box.appendChild(el("div", String(e.message || e), "err")); return; }
    if (!d.configured) { box.appendChild(el("p", "Not set up yet: the server needs your Instatus API key (INSTATUS_KEY).", "sub")); return; }
    if (d.error) { box.appendChild(el("div", d.error, "err")); return; }
    const comps = d.components || [];
    const byId = Object.fromEntries(comps.map((c) => [c.id, c]));

    // New incident.
    const form = el("div", undefined, "is-form");
    const title = el("input"); title.maxLength = 120; title.placeholder = "e.g. Screen reading misses the % on some screens";
    const msg = el("textarea"); msg.maxLength = 2000; msg.placeholder = "What players should know: what's wrong, who it affects, what to do for now.";
    const st = selectOf(INC, "INVESTIGATING", ["INVESTIGATING", "IDENTIFIED", "MONITORING"]);
    form.appendChild(field("Title", title)); form.appendChild(field("Message", msg)); form.appendChild(field("Status", st));
    const getImpacts = impacts(form, comps, ["", "DEGRADEDPERFORMANCE", "PARTIALOUTAGE", "MAJOROUTAGE", "UNDERMAINTENANCE"]);
    const notify = el("label", undefined, "check"); const nb = el("input"); nb.type = "checkbox"; notify.appendChild(nb); notify.appendChild(el("span", "Email/notify subscribers"));
    form.appendChild(notify);
    postButton("Post new incident", form, () => apiPost("/v1/admin/instatus/incident",
      { name: title.value, message: msg.value, status: st.value, notify: nb.checked, statuses: getImpacts() }));
    box.appendChild(form);

    // Open incidents: post an update or resolve.
    const incidents = d.incidents || [];
    const open = incidents.filter((i) => i.status !== "RESOLVED");
    open.forEach((i) => {
      const wrap = el("div", undefined, "is-inc is-form");
      wrap.appendChild(el("h3", i.name + "  ·  " + (INC[i.status] || i.status)));
      const last = (i.updates || [])[0];
      if (last) wrap.appendChild(el("div", "Last update: " + last.message, "note"));
      const um = el("textarea"); um.maxLength = 2000; um.placeholder = "Update for players (e.g. Fixed in 6.7.1: update GD Quiet.)";
      const us = selectOf(INC, "IDENTIFIED");
      wrap.appendChild(field("Update", um)); wrap.appendChild(field("Status", us));
      const parts = (i.components || []).map((id) => byId[id]).filter(Boolean);
      const getUpd = impacts(wrap, parts, ["", "OPERATIONAL", "DEGRADEDPERFORMANCE", "PARTIALOUTAGE", "MAJOROUTAGE", "UNDERMAINTENANCE"], (c) => c.status || "");
      postButton("Post update", wrap, () => {
        // Resolving puts every affected part back to Operational.
        const statuses = us.value === "RESOLVED" ? parts.map((c) => ({ id: c.id, status: "OPERATIONAL" })) : getUpd();
        return apiPost("/v1/admin/instatus/incident/" + encodeURIComponent(i.id) + "/update",
          { message: um.value || (us.value === "RESOLVED" ? "This has been fixed." : ""), status: us.value, notify: false, statuses });
      });
      box.appendChild(wrap);
    });
    const done = incidents.filter((i) => i.status === "RESOLVED").slice(0, 5);
    if (done.length) {
      const wrap = el("div", undefined, "is-inc"); wrap.appendChild(el("h3", "Recently resolved"));
      done.forEach((i) => wrap.appendChild(el("div", i.name + (i.resolved ? "  ·  " + new Date(i.resolved).toLocaleDateString() : ""), "note")));
      box.appendChild(wrap);
    }
  }

  function el(tag, text, cls) { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; }

  function table(id, cols, rows, onClick) {
    const t = $(id); t.textContent = "";
    if (!rows.length) { const tr = el("tr"); const td = el("td", "Nothing yet.", "note"); td.colSpan = cols.length; tr.appendChild(td); t.appendChild(tr); return; }
    const head = el("tr");
    cols.forEach(([label, , num]) => head.appendChild(el("th", label, num ? "num" : "")));
    t.appendChild(head);
    rows.forEach((row) => {
      const tr = el("tr", undefined, onClick ? "click" : "");
      cols.forEach(([, get, num, cls]) => tr.appendChild(el("td", String(get(row)), (num ? "num " : "") + (cls || ""))));
      if (onClick) tr.addEventListener("click", () => onClick(row));
      t.appendChild(tr);
    });
  }

  // One series per chart: a 2px line, a recessive grid, a crosshair + tooltip on hover.
  function lineChart(id, points, unit, digits) {
    const box = $(id); box.textContent = "";
    if (points.length < 2) { box.appendChild(el("div", points.length ? "One day of data so far." : "No data yet.", "empty")); return; }
    const W = box.clientWidth || 520, H = box.clientHeight || 220, L = 40, R = 12, T = 10, B = 24;
    const xs = points.map((p) => p.x), ys = points.map((p) => p.y);
    const x0 = Math.min(...xs), x1 = Math.max(...xs), yMax = Math.max(1e-9, ...ys) * 1.15;
    const X = (v) => L + (W - L - R) * (v - x0) / Math.max(1, x1 - x0);
    const Y = (v) => T + (H - T - B) * (1 - v / yMax);
    const NS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(NS, "svg"); svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    const add = (tag, attrs, text) => { const n = document.createElementNS(NS, tag); for (const k in attrs) n.setAttribute(k, attrs[k]); if (text !== undefined) n.textContent = text; svg.appendChild(n); return n; };
    for (let i = 0; i <= 3; i++) {
      const v = (yMax / 1.15) * i / 3, y = Y(v);
      add("line", { x1: L, x2: W - R, y1: y, y2: y, stroke: "#2a2d33", "stroke-width": 1 });
      add("text", { x: L - 6, y: y + 4, "text-anchor": "end", fill: "#8d94a2", "font-size": 11 }, fmt(v, v < 10 ? 1 : 0));
    }
    [0, Math.floor((points.length - 1) / 2), points.length - 1].forEach((i) =>
      add("text", { x: X(points[i].x), y: H - 6, "text-anchor": i === 0 ? "start" : i === points.length - 1 ? "end" : "middle", fill: "#8d94a2", "font-size": 11 }, day(points[i].x)));
    add("path", { d: points.map((p, i) => (i ? "L" : "M") + X(p.x).toFixed(1) + " " + Y(p.y).toFixed(1)).join(" "),
                  fill: "none", stroke: "#82d1e0", "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" });
    const cross = add("line", { y1: T, y2: H - B, stroke: "#8d94a2", "stroke-width": 1, "stroke-dasharray": "3 3", visibility: "hidden" });
    const dot = add("circle", { r: 5, fill: "#82d1e0", stroke: "#1f2125", "stroke-width": 2, visibility: "hidden" });
    box.appendChild(svg);
    const tip = el("div", undefined, "tip"); box.appendChild(tip);
    svg.addEventListener("pointermove", (e) => {
      const r = svg.getBoundingClientRect(), px = (e.clientX - r.left) * W / r.width;
      let best = points[0]; for (const p of points) if (Math.abs(X(p.x) - px) < Math.abs(X(best.x) - px)) best = p;
      cross.setAttribute("x1", X(best.x)); cross.setAttribute("x2", X(best.x)); cross.setAttribute("visibility", "visible");
      dot.setAttribute("cx", X(best.x)); dot.setAttribute("cy", Y(best.y)); dot.setAttribute("visibility", "visible");
      tip.textContent = ""; tip.appendChild(el("b", fmt(best.y, digits) + " " + unit)); tip.appendChild(el("span", "  " + day(best.x) + " · " + best.n + " installs"));
      tip.style.display = "block";
      const left = Math.min(r.width - tip.offsetWidth - 4, X(best.x) * r.width / W + 10);
      tip.style.left = left + "px"; tip.style.top = "6px";
    });
    svg.addEventListener("pointerleave", () => { tip.style.display = "none"; cross.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); });
  }

  function tiles(t) {
    const box = $("tiles"); box.textContent = "";
    [["Active PCs, 24 h", fmt(t.installs_24h, 0), ""], ["Active PCs, 7 days", fmt(t.installs_7d, 0), ""],
     ["Summaries, 24 h", fmt(t.summaries_24h, 0), ""], ["Reports, 7 days", fmt(t.reports_7d, 0), ""],
     ["CPU use, 7 days", fmt(t.cpu_7d), "% of a core"], ["Screen read, 7 days", fmt(t.scan_7d, 0), "ms"]].forEach(([k, v, u]) => {
      const d = el("div", undefined, "panel tile"); d.appendChild(el("div", k, "k"));
      const val = el("div", v, "v"); if (u) val.appendChild(el("span", u, "u")); d.appendChild(val); box.appendChild(d);
    });
  }

  async function openReport(row) {
    $("report-view").hidden = false; $("report-title").textContent = "Report " + row.id + " (loading...)"; $("report-text").textContent = "";
    try {
      const r = await api("/v1/admin/report/" + encodeURIComponent(row.id));
      $("report-title").textContent = "Report " + row.id + " · " + r.kind + " · " + r.app_version + " · " + when(r.created_at) + (r.country ? " · " + r.country : "");
      $("report-text").textContent = (r.note ? "Note: " + r.note + "\\n\\n" : "") + r.report;
    } catch (e) { $("report-title").textContent = String(e.message || e); }
  }

  async function load() {
    const [d, st] = await Promise.all([api("/v1/admin/summary"), api("/v1/admin/status")]);
    flags(st);
    loadInstatus();
    $("as-of").textContent = "Opt-in lag stats and reports · as of " + when(d.now);
    tiles(d.totals || {});
    lineChart("chart-cpu", d.daily.filter((r) => r.cpu !== null).map((r) => ({ x: r.day, y: r.cpu, n: r.installs })), "% of a core", 1);
    lineChart("chart-scan", d.daily.filter((r) => r.scan !== null).map((r) => ({ x: r.day, y: r.scan, n: r.installs })), "ms", 0);
    table("t-versions", [["Version", (r) => r.app_version], ["PCs", (r) => r.installs, true], ["Summaries", (r) => r.n, true],
      ["CPU (% core)", (r) => fmt(r.cpu), true], ["Read ms", (r) => fmt(r.scan, 0), true], ["Read ms p95", (r) => fmt(r.scan95, 0), true],
      ["Reads/s", (r) => fmt(r.reads), true], ["GD FPS", (r) => fmt(r.fps, 0), true], ["Lowest FPS", (r) => fmt(r.fps_low, 0), true]], d.versions);
    table("t-modes", [["Source", (r) => r.mode], ["PCs", (r) => r.installs, true], ["CPU (% core)", (r) => fmt(r.cpu), true], ["Read ms", (r) => fmt(r.scan, 0), true]], d.modes);
    table("t-cores", [["Cores", (r) => r.cores], ["PCs", (r) => r.installs, true], ["CPU (% core)", (r) => fmt(r.cpu), true], ["Read ms", (r) => fmt(r.scan, 0), true]], d.cores);
    table("t-reports", [["When", (r) => when(r.created_at)], ["Kind", (r) => r.kind], ["Version", (r) => r.app_version],
      ["Note", (r) => r.note || "", false, "note"], ["ID", (r) => r.id]], d.reports, openReport);
  }

  async function show() {
    if (!sessionStorage.getItem(KEY)) { $("login").hidden = false; $("dash").hidden = true; return; }
    try { await load(); $("login").hidden = true; $("dash").hidden = false; }
    catch (e) {
      // Only a wrong key logs you out: a server hiccup used to throw the key away too.
      if (e && e.unauthorized) { sessionStorage.removeItem(KEY); $("login").hidden = false; $("dash").hidden = true; $("login-err").textContent = String(e.message || e); }
      else if (!$("dash").hidden) { $("as-of").textContent = "Couldn't refresh: " + String(e.message || e); }
      else { $("login").hidden = false; $("login-err").textContent = String(e.message || e) + " Try again in a moment."; }
    }
  }
  $("login-form").addEventListener("submit", (e) => { e.preventDefault(); sessionStorage.setItem(KEY, $("key").value.trim()); $("key").value = ""; $("login-err").textContent = ""; show(); });
  $("refresh").addEventListener("click", () => show());
  $("logout").addEventListener("click", () => { sessionStorage.removeItem(KEY); show(); });
  window.addEventListener("resize", () => { if (!$("dash").hidden) show(); });
  show();
})();
</script>
</body>
</html>`;

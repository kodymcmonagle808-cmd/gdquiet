// GD Quiet page script: small SVG charts (line, bars, stacked bars, scatter) with hover
// tips, a legend for two or more series, and a table view of the same numbers.

// Series colors (checked for colorblind separation on the dark panels): in a level, menus.
const CH_LEVEL = "#ec6f69";
const CH_MENU = "#338ced";
const CH_GOOD = "#0aac23";     // status: completed (always with its label)
const CH_TEXT = "#a5abb8";     // tick labels and axis titles (secondary ink)
const CH_GRID = "#2e3138";     // gridlines
const CH_AXIS = "#3b3f48";     // baseline
const CH_NS = "http://www.w3.org/2000/svg";

function chNice(lo, hi, count = 4) {
  // Round axis ends and ticks, e.g. 62..131 -> 60, 80, 100, 120, 140.
  if (!(hi > lo)) { hi = lo + 1; }
  const raw = (hi - lo) / count;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) || raw;
  const start = Math.floor(lo / step) * step, end = Math.ceil(hi / step) * step;
  const ticks = [];
  for (let v = start; v <= end + step / 2; v += step) ticks.push(Math.round(v * 1000) / 1000);
  return { lo: start, hi: end, ticks };
}

// A chart card's frame: sizes, scales, gridlines, y ticks, the hover tip.
function chFrame(box, o) {
  box.textContent = "";
  const W = Math.max(240, box.clientWidth || 480), H = o.height || 170;
  const L = o.left || 36, R = 8, T = 8, B = o.bottom === undefined ? 20 : o.bottom;
  const svg = document.createElementNS(CH_NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("role", "img");
  if (o.label) svg.setAttribute("aria-label", o.label);
  const add = (tag, attrs, text, parent) => {
    const n = document.createElementNS(CH_NS, tag);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    if (text !== undefined) n.textContent = text;
    (parent || svg).appendChild(n);
    return n;
  };
  const y = chNice(o.ymin, o.ymax, o.yTickCount || 4);
  const X = (v) => L + (W - L - R) * (v - o.xmin) / Math.max(1e-9, o.xmax - o.xmin);
  const Y = (v) => T + (H - T - B) * (1 - (v - y.lo) / Math.max(1e-9, y.hi - y.lo));
  y.ticks.forEach((v) => {
    add("line", { x1: L, x2: W - R, y1: Y(v), y2: Y(v), stroke: v === y.lo ? CH_AXIS : CH_GRID, "stroke-width": 1 });
    add("text", { x: L - 6, y: Y(v) + 3.5, "text-anchor": "end", fill: CH_TEXT, "font-size": 10 }, (o.yFmt || String)(v));
  });
  (o.xTicks || []).forEach(([v, label, anchor]) =>
    add("text", { x: X(v), y: H - 5, "text-anchor": anchor || "middle", fill: CH_TEXT, "font-size": 10 }, label));
  box.appendChild(svg);
  const tip = document.createElement("div");
  tip.className = "tip";
  box.appendChild(tip);
  const showTip = (lines, px, py) => {
    tip.textContent = "";
    lines.forEach((l, i) => {
      const row = document.createElement("div");
      if (Array.isArray(l)) {   // [swatch color, text]
        const sw = document.createElement("span");
        sw.className = "ch-sw";
        sw.style.background = l[0];
        row.appendChild(sw);
        row.appendChild(document.createTextNode(l[1]));
      } else {
        row.textContent = l;
        if (i === 0) row.className = "ch-tip-head";
      }
      tip.appendChild(row);
    });
    tip.style.display = "block";
    const r = svg.getBoundingClientRect(), sx = r.width / W;
    let left = px * sx + 12;
    if (left + tip.offsetWidth > r.width) left = px * sx - tip.offsetWidth - 12;
    tip.style.left = Math.max(0, left) + "px";
    tip.style.top = Math.max(0, Math.min(r.height - tip.offsetHeight, py * sx - tip.offsetHeight / 2)) + "px";
  };
  const hideTip = () => { tip.style.display = "none"; };
  const pointerX = (e) => { const r = svg.getBoundingClientRect(); return (e.clientX - r.left) * W / r.width; };
  return { svg, add, X, Y, W, H, L, R, T, B, y, showTip, hideTip, pointerX };
}

function chEmpty(box, text) {
  box.textContent = "";
  const d = document.createElement("div");
  d.className = "hr-empty";
  d.textContent = text;
  box.appendChild(d);
}

// Lines (2px, gaps break them) and optional dots, with a crosshair tip at the nearest x.
// series: [{name, color, points: [[x, y|null], ...], dots: bool, line: bool}]
function chLine(box, o) {
  const all = o.series.flatMap((s) => s.points.filter((p) => p[1] !== null && p[1] !== undefined).map((p) => p[1]));
  if (!all.length) return chEmpty(box, o.empty);
  const f = chFrame(box, { ...o, ymin: o.ymin !== undefined ? o.ymin : Math.min(...all) - 4, ymax: Math.max(...all) + 4 });
  (o.bands || []).forEach(([a, b]) => f.add("rect", { x: f.X(a), y: f.T, width: Math.max(1, f.X(b) - f.X(a)),
    height: f.H - f.T - f.B, fill: "rgba(236,111,105,.09)" }));
  o.series.forEach((s) => {
    if (s.line !== false) {
      let d = "", pen = false;
      s.points.forEach((p, i) => {
        const gap = p[1] === null || p[1] === undefined || (o.gap && i > 0 && p[0] - s.points[i - 1][0] > o.gap);
        if (p[1] === null || p[1] === undefined) { pen = false; return; }
        d += `${!pen || gap ? "M" : "L"}${f.X(p[0]).toFixed(1)} ${f.Y(p[1]).toFixed(1)} `;
        pen = true;
      });
      f.add("path", { d, fill: "none", stroke: s.color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round",
        opacity: s.faint ? 0.55 : 1 });
    }
    const has = (p) => p && p[1] !== null && p[1] !== undefined;
    s.points.forEach((p, i) => {
      if (!has(p)) return;
      // A point with no neighbour on its line (a lone session or day) gets a dot, or it wouldn't show.
      const alone = s.line !== false && !(has(s.points[i - 1]) && !(o.gap && p[0] - s.points[i - 1][0] > o.gap))
        && !(has(s.points[i + 1]) && !(o.gap && s.points[i + 1][0] - p[0] > o.gap));
      if (!s.dots && !alone) return;
      f.add("circle", s.hollow
        ? { cx: f.X(p[0]), cy: f.Y(p[1]), r: 3.5, fill: "#16171a", stroke: s.color, "stroke-width": 1.75 }
        : { cx: f.X(p[0]), cy: f.Y(p[1]), r: 3, fill: s.color, stroke: "#16171a", "stroke-width": 1.5 });
    });
  });
  const cross = f.add("line", { y1: f.T, y2: f.H - f.B, stroke: CH_TEXT, "stroke-width": 1, "stroke-dasharray": "3 3", visibility: "hidden" });
  const marks = o.series.map((s) => f.add("circle", { r: 4, fill: s.color, stroke: "#16171a", "stroke-width": 2, visibility: "hidden" }));
  const xs = [...new Set(o.series.flatMap((s) => s.points.map((p) => p[0])))].sort((a, b) => a - b);
  f.svg.addEventListener("pointermove", (e) => {
    const px = f.pointerX(e);
    let best = xs[0];
    for (const x of xs) if (Math.abs(f.X(x) - px) < Math.abs(f.X(best) - px)) best = x;
    cross.setAttribute("x1", f.X(best)); cross.setAttribute("x2", f.X(best)); cross.setAttribute("visibility", "visible");
    const lines = [o.xLabel(best)];
    let topY = f.H;
    o.series.forEach((s, i) => {
      const p = s.points.find((q) => q[0] === best);
      const ok = p && p[1] !== null && p[1] !== undefined;
      marks[i].setAttribute("visibility", ok ? "visible" : "hidden");
      if (!ok) return;
      marks[i].setAttribute("cx", f.X(best)); marks[i].setAttribute("cy", f.Y(p[1]));
      topY = Math.min(topY, f.Y(p[1]));
      lines.push([s.color, `${s.name}: ${(o.valueFmt || String)(p[1])}`]);
    });
    if (o.extra) lines.push(...o.extra(best));
    f.showTip(lines, f.X(best), topY);
  });
  f.svg.addEventListener("pointerleave", () => {
    f.hideTip(); cross.setAttribute("visibility", "hidden"); marks.forEach((m) => m.setAttribute("visibility", "hidden"));
  });
}

// Vertical bars, stacked when there are several series (2px surface gap between parts,
// 4px rounded top on the top part only). rows: [{x label, values: [..per series], tip: [...]}]
function chBars(box, o) {
  const rows = o.rows;
  if (!rows.length || !rows.some((r) => r.values.some((v) => v > 0))) return chEmpty(box, o.empty);
  const totals = rows.map((r) => r.values.reduce((a, b) => a + (b || 0), 0));
  const f = chFrame(box, { ...o, xmin: 0, xmax: rows.length, ymin: 0, ymax: o.ymax || Math.max(...totals) });
  const slot = (f.W - f.L - f.R) / rows.length, bw = Math.max(2, Math.min(28, slot - (slot > 6 ? 2 : 0.5)));
  rows.forEach((r, i) => {
    const x = f.X(i) + (slot - bw) / 2;
    let base = 0;
    const g = f.add("g", {});
    const parts = r.values.map((v, si) => [v || 0, si]).filter(([v]) => v > 0);
    parts.forEach(([v, si], pi) => {
      const y0 = f.Y(base), y1 = f.Y(base + v);
      const top = pi === parts.length - 1;
      const h = Math.max(1, y0 - y1 - (top ? 0 : 2));   // 2px gap above each lower part
      const color = r.colors ? r.colors[si] : o.series[si].color;
      if (top && h > 4) {
        const rr = Math.min(4, bw / 2);
        f.add("path", { d: `M${x} ${y0}V${y0 - h + rr}Q${x} ${y0 - h} ${x + rr} ${y0 - h}H${x + bw - rr}Q${x + bw} ${y0 - h} ${x + bw} ${y0 - h + rr}V${y0}Z`, fill: color }, undefined, g);
      } else {
        f.add("rect", { x, y: y0 - h, width: bw, height: h, fill: color }, undefined, g);
      }
      base += v;
    });
    // Hover target: the whole column, taller than the bar.
    const hit = f.add("rect", { x: f.X(i), y: f.T, width: slot, height: f.H - f.T - f.B, fill: "transparent" });
    hit.addEventListener("pointerenter", () => { g.setAttribute("opacity", "0.8"); f.showTip(r.tip, f.X(i) + slot / 2, f.Y(totals[i])); });
    hit.addEventListener("pointerleave", () => { g.removeAttribute("opacity"); f.hideTip(); });
  });
}

// Horizontal bars (one per row) with an optional tick for a second value (e.g. peak).
// rows: [{label, value, mark, tip: [...], onClick, on}]
function chHBars(box, o) {
  const rows = o.rows;
  if (!rows.length) return chEmpty(box, o.empty);
  box.textContent = "";
  const hi = chNice(0, Math.max(...rows.map((r) => Math.max(r.value || 0, r.mark || 0))), 4).hi;
  const list = document.createElement("div");
  list.className = "ch-hbars";
  rows.forEach((r) => {
    const row = document.createElement("button");
    row.type = "button";
    row.className = "ch-hrow" + (r.on ? " on" : "");
    const name = document.createElement("span");
    name.className = "n";
    name.textContent = r.label;
    const track = document.createElement("span");
    track.className = "t";
    const bar = document.createElement("span");
    bar.className = "b";
    bar.style.width = `${100 * (r.value || 0) / hi}%`;
    bar.style.background = o.color;
    track.appendChild(bar);
    if (r.mark) {
      const m = document.createElement("span");
      m.className = "m";
      m.style.left = `${100 * r.mark / hi}%`;
      m.style.background = o.markColor;
      track.appendChild(m);
    }
    const val = document.createElement("span");
    val.className = "v";
    val.textContent = r.valueText;
    row.append(name, track, val);
    row.title = r.tip.join("\n");
    if (r.onClick) row.addEventListener("click", r.onClick);
    list.appendChild(row);
  });
  box.appendChild(list);
}

// Dots (8px) at x/y, nearest one shows its tip. points: [{x, y, color, tip: [...]}]
function chScatter(box, o) {
  const pts = o.points;
  if (!pts.length) return chEmpty(box, o.empty);
  const ys = pts.map((p) => p.y);
  const f = chFrame(box, { ...o, ymin: Math.min(...ys) - 4, ymax: Math.max(...ys) + 4 });
  pts.forEach((p) => f.add("circle", { cx: f.X(p.x), cy: f.Y(p.y), r: 4, fill: p.color, "fill-opacity": 0.75,
    stroke: "#16171a", "stroke-width": 1.5 }));
  const ring = f.add("circle", { r: 6, fill: "none", stroke: "#eceff4", "stroke-width": 1.5, visibility: "hidden" });
  f.svg.addEventListener("pointermove", (e) => {
    const r = f.svg.getBoundingClientRect(), px = f.pointerX(e), py = (e.clientY - r.top) * f.W / r.width;
    let best = pts[0], bd = Infinity;
    for (const p of pts) { const d = (f.X(p.x) - px) ** 2 + (f.Y(p.y) - py) ** 2; if (d < bd) { bd = d; best = p; } }
    if (bd > 900) { ring.setAttribute("visibility", "hidden"); return f.hideTip(); }
    ring.setAttribute("cx", f.X(best.x)); ring.setAttribute("cy", f.Y(best.y)); ring.setAttribute("visibility", "visible");
    f.showTip(best.tip, f.X(best.x), f.Y(best.y));
  });
  f.svg.addEventListener("pointerleave", () => { f.hideTip(); ring.setAttribute("visibility", "hidden"); });
}

// The same numbers as a table (the "Table" button on each chart).
function chTable(box, cols, rows, empty) {
  box.textContent = "";
  if (!rows.length) return chEmpty(box, empty);
  const wrap = document.createElement("div");
  wrap.className = "ch-table";
  const t = document.createElement("table");
  const head = t.createTHead().insertRow();
  cols.forEach((c) => { const th = document.createElement("th"); th.textContent = c; head.appendChild(th); });
  const body = t.createTBody();
  rows.forEach((r) => { const tr = body.insertRow(); r.forEach((v) => { tr.insertCell().textContent = v === null || v === undefined ? "-" : String(v); }); });
  wrap.appendChild(t);
  box.appendChild(wrap);
}

// A legend: [[color, name], ...] (shown for two or more series).
function chLegend(el, items) {
  el.textContent = "";
  items.forEach(([color, name, hollow]) => {
    const s = document.createElement("span");
    const sw = document.createElement("span");
    sw.className = "ch-sw" + (hollow ? " hollow" : "");
    if (hollow) sw.style.borderColor = color; else sw.style.background = color;
    s.append(sw, document.createTextNode(name));
    el.appendChild(s);
  });
}

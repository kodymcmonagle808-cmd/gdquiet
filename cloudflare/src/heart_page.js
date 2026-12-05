// A player's "Save online" heart-rate summary, served read-only at /heart/<id>.
// __DATA__ is replaced with the summary as JSON ("<" escaped); everything from it
// is drawn with textContent, never as HTML.

export const HEART_PAGE_HTML = `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Heart rate in Geometry Dash · GD Quiet</title>
<style>
  :root { --bg:#16171a; --panel:#1f2125; --line:#2d3036; --ink:#f1f3f7; --body:#c4c9d3; --muted:#8d94a2; --heart:#ec6f69; --r:2px; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--body); font:15px/1.5 "Segoe UI", system-ui, sans-serif; }
  .wrap { max-width:900px; margin:0 auto; padding:28px 20px 48px; }
  h1 { margin:0 0 4px; color:var(--ink); font-size:24px; }
  .sub { color:var(--muted); margin:0 0 22px; font-size:14px; }
  .level { background:var(--panel); border:1px solid var(--line); border-radius:var(--r); padding:16px 18px; margin-bottom:14px; }
  .level h2 { margin:0 0 8px; color:var(--ink); font-size:17px; }
  .stats { display:flex; flex-wrap:wrap; gap:6px 22px; font-size:14px; margin-bottom:12px; }
  .stats b { color:var(--ink); font-variant-numeric:tabular-nums; }
  .bars { display:grid; grid-template-columns:repeat(10, 1fr); gap:3px; align-items:end; height:90px; }
  .bar { background:var(--heart); opacity:.85; border-radius:2px 2px 0 0; min-height:2px; }
  .axis { display:grid; grid-template-columns:repeat(10, 1fr); gap:3px; font-size:11px; color:var(--muted); margin-top:4px; text-align:center; }
  .cap { font-size:12px; color:var(--muted); margin:10px 0 4px; }
  footer { color:var(--muted); font-size:12px; margin-top:24px; }
</style>
</head>
<body>
<div class="wrap">
  <h1>Heart rate in Geometry Dash</h1>
  <p class="sub" id="sub">Saved from GD Quiet</p>
  <div id="levels"></div>
  <footer>Saved with GD Quiet's Heart rate (beta) from a Pulsoid heart-rate monitor. Not medical data. The player can delete this page from GD Quiet at any time.</footer>
</div>
<script>
(function () {
  const data = __DATA__;
  const el = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };
  const num = (v) => (v === null || v === undefined ? "-" : String(v));
  document.getElementById("sub").textContent = "Saved from GD Quiet on " + new Date((data.saved_at || 0) * 1000).toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" });
  const box = document.getElementById("levels");
  if (!data.levels || !data.levels.length) { box.appendChild(el("p", "No levels in this summary yet.", "sub")); return; }
  data.levels.forEach((l) => {
    const card = el("div", undefined, "level");
    card.appendChild(el("h2", l.name || "Level"));
    const stats = el("div", undefined, "stats");
    [["Attempts", l.attempts], ["Average", l.avg_bpm, " BPM"], ["Peak", l.max_bpm, " BPM"], ["At deaths", l.death_bpm, " BPM"], ["Best", l.best_pct, "%"]]
      .forEach(([k, v, u]) => { const s = el("span", k + ": "); s.appendChild(el("b", num(v) + (v === null || v === undefined ? "" : (u || "")))); stats.appendChild(s); });
    card.appendChild(stats);
    const by = (l.by_pct || []).filter((b) => b.avg !== null && b.from !== null);
    if (by.length) {
      card.appendChild(el("div", "Average BPM by how far into the level (each bar is 10%)", "cap"));
      const lo = Math.min(...by.map((b) => b.avg)) - 5, hi = Math.max(...by.map((b) => b.avg));
      const bars = el("div", undefined, "bars"), axis = el("div", undefined, "axis");
      for (let i = 0; i < 10; i++) {
        const b = by.find((x) => Math.round(x.from / 10) === i);
        const bar = el("div", undefined, "bar");
        bar.style.height = b ? (8 + 82 * (b.avg - lo) / Math.max(1, hi - lo)) + "px" : "0";
        if (!b) bar.style.visibility = "hidden";   // no readings in that part of the level
        if (b) bar.title = i * 10 + "-" + (i * 10 + 10) + "%: " + b.avg + " BPM average, " + num(b.max) + " peak";
        bars.appendChild(bar); axis.appendChild(el("span", i * 10 + "%"));
      }
      card.appendChild(bars); card.appendChild(axis);
    }
    box.appendChild(card);
  });
})();
</script>
</body>
</html>`;

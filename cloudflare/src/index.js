import { DASHBOARD_HTML } from "./dashboard.js";
import { HEART_PAGE_HTML } from "./heart_page.js";

// GD Quiet's online helper (Cloudflare Worker).
//
//   GET  /v1/releases          GitHub's release list, cached (each asset gets a mirror_url);
//                              ?per_page=N keeps the newest N, ?lite=1 only what the launcher reads
//   GET  /v1/releases/latest   the newest stable release, same shape as GitHub's /releases/latest
//   GET  /dl/<tag>/<file>      a release file from R2; the first request copies it from GitHub
//   POST /v1/report            a lag/crash report the player chose to send (stored in D1)
//   POST /v1/stats             opt-in lag stats ("Share lag stats" in Settings), stored in D1
//   GET  /admin                the developer's dashboard (lag stats, reports): needs ADMIN_KEY
//   GET  /v1/admin/summary     its data; GET /v1/admin/report/<id> one report  } Bearer ADMIN_KEY
//   POST /v1/heart             Heart rate (beta) "Save online": a summary into D1; DELETE /v1/heart/<id> removes it
//   GET  /heart/<id>           that summary, read-only, for anyone with the link
//   GET  /health               for status pages (Instatus): 200 when D1, R2 and the release list work, else 503
//   GET  /health/<component>   one part of GD Quiet for its own Instatus monitor: 503 when its checks fail
//                              or the developer has flagged it on /admin (a bug the server can't see)
//   GET  /v1/status            the parts flagged right now, with their messages
//   GET/POST /v1/admin/status  read / set those flags (Bearer ADMIN_KEY)
//   GET  /v1/admin/instatus    the Instatus page's components and open incidents      } Bearer ADMIN_KEY; passed on to
//   POST /v1/admin/instatus/incident             post an incident                    } Instatus's API with the
//   POST /v1/admin/instatus/incident/<id>/update post an update (or resolve it)      } INSTATUS_KEY secret
//
//   POST /v1/admin/releases    the release workflow pushes GitHub's release list  } Bearer
//   PUT  /v1/admin/file/<sha>  the release workflow uploads a release file         } PUBLISH_KEY
//
// GitHub rate-limits Cloudflare's shared addresses, so the list normally comes
// from the release workflow's push; asking GitHub directly is only a backup.
//
// The app and launcher always fall back to GitHub, and check every download
// against GitHub's SHA-256, so this Worker being down never stops anything.

const REPO = "kodymcmonagle808-cmd/gdquiet";
const GITHUB_API = `https://api.github.com/repos/${REPO}/releases?per_page=100`;
const DOWNLOAD_PREFIX = `https://github.com/${REPO}/releases/download/`;
const MIRRORED_FILES = new Set(["GDQuiet-App.zip", "GDQuiet-Setup.exe"]);
const MAX_FILE_BYTES = 300 * 1024 * 1024;

const LEGACY_RELEASES_KEY = "cache/releases.json";   // where it was kept in R2 before D1 (moved on first read)
const MAX_RELEASE_ROW = 1_800_000;   // D1 rows hold up to 2 MB
const RELEASES_FRESH_S = 300;                 // ask GitHub at most every 5 minutes
const PUSHED_FRESH_S = 6 * 3600;              // a list the release workflow pushed is trusted this long
const EDGE_CACHE_S = 60;

const REPORT_MAX_BYTES = 200 * 1024;
const REPORTS_PER_HOUR = 5;

const VERSION_TAG = /^v\d+(\.\d+)*(-[0-9A-Za-z.-]+)?$/;

export default {
  async fetch(request, env, ctx) {
    try {
      return await route(request, env, ctx);
    } catch (err) {
      return json({ error: "internal", detail: String(err && err.message || err) }, 500);
    }
  },
};

async function route(request, env, ctx) {
  const url = new URL(request.url);
  const path = url.pathname.replace(/\/+$/, "") || "/";
  const method = request.method;

  if (path === "/" && method === "GET") return json({ ok: true, service: "gdquiet-api" });
  if (path === "/health" && (method === "GET" || method === "HEAD")) return health(env);
  let c = path.match(/^\/health\/([a-z-]{2,40})$/);
  if (c && (method === "GET" || method === "HEAD")) return componentHealth(c[1], env);
  if (path === "/v1/status" && method === "GET") return publicStatus(env);
  if (path === "/v1/admin/status" && method === "GET") return adminStatus(request, env);
  if (path === "/v1/admin/status" && method === "POST") return setStatus(request, env);
  if (path === "/v1/admin/instatus" && method === "GET") return instatusOverview(request, env);
  if (path === "/v1/admin/instatus/incident" && method === "POST") return instatusIncident(request, env, "");
  c = path.match(/^\/v1\/admin\/instatus\/incident\/([A-Za-z0-9_-]{5,60})\/update$/);
  if (c && method === "POST") return instatusIncident(request, env, c[1]);
  if (path === "/v1/releases" && method === "GET") return releasesResponse(url, env, ctx, false);
  if (path === "/v1/releases/latest" && method === "GET") return releasesResponse(url, env, ctx, true);

  let m = path.match(/^\/dl\/([^/]+)\/([^/]+)$/);
  if (m && (method === "GET" || method === "HEAD")) {
    let tag, name;
    try {
      tag = decodeURIComponent(m[1]);
      name = decodeURIComponent(m[2]);
    } catch (_) {
      return json({ error: "not found" }, 404);   // a broken %-escape: was an uncaught 500
    }
    return download(tag, name, env, ctx, method);
  }

  if (path === "/v1/report" && method === "POST") return report(request, env);
  if (path === "/v1/stats" && method === "POST") return lagStats(request, env);
  if (path === "/v1/heart" && method === "POST") return heartSave(request, env);
  m = path.match(/^\/v1\/heart\/([0-9a-f]{20})$/);
  if (m && method === "DELETE") return heartDelete(m[1], request, env);
  m = path.match(/^\/heart\/([0-9a-f]{20})$/);
  if (m && method === "GET") return heartPage(m[1], env);

  if (path === "/admin" && method === "GET") return new Response(DASHBOARD_HTML, {
    headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", "X-Robots-Tag": "noindex",
               "Content-Security-Policy": "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:" },
  });
  if (path === "/v1/admin/summary" && method === "GET") return adminSummary(request, env);
  m = path.match(/^\/v1\/admin\/report\/([0-9a-f-]{8,36})$/);
  if (m && method === "GET") return adminReport(m[1], request, env);
  if (path === "/v1/admin/releases" && method === "POST") return pushReleases(request, env);
  m = path.match(/^\/v1\/admin\/file\/([0-9a-f]{64})$/);
  if (m && method === "PUT") return uploadFile(m[1], request, env);

  return json({ error: "not found" }, 404);
}

// ---------------------------------------------------------------- releases

async function fetchGithubReleases(env) {
  const headers = { "Accept": "application/vnd.github+json", "User-Agent": "GDQuiet-API" };
  if (env.GITHUB_TOKEN) headers["Authorization"] = `Bearer ${env.GITHUB_TOKEN}`;
  const resp = await fetch(GITHUB_API, { headers });
  if (!resp.ok) throw new Error(`GitHub ${resp.status}`);
  const data = await resp.json();
  if (!Array.isArray(data)) throw new Error("GitHub sent something unexpected");
  // The permanent installer release is old: past the first 100 releases it would be
  // missing, and its file pruned from R2. Asked for by its tag.
  if (!data.some((r) => r && r.tag_name === "installer")) {
    try {
      const one = await fetch(`https://api.github.com/repos/${REPO}/releases/tags/installer`, { headers });
      if (one.ok) data.push(await one.json());
    } catch (_) { /* the list without it */ }
  }
  return data;
}

/** The release list: from R2 if it's fresh, else from GitHub (R2's copy if GitHub fails). */
/** Only the fields the app and launcher read (GitHub's full objects are mostly users and URLs). */
/** A release's notes without the "Earlier updates" list the workflow appends (the
 *  last 8 releases' notes, repeated in every release): GD Quiet builds that list
 *  itself from each release's own notes, and it was most of the list's size. */
function ownNotes(body) {
  const text = String(body || "");
  const cut = text.indexOf("### Earlier updates");
  return cut >= 0 ? text.slice(0, cut).replace(/\n-{3,}\s*$/, "").trimEnd() : text;
}

function trimRelease(r) {
  return {
    tag_name: r.tag_name, name: r.name, body: ownNotes(r.body), draft: Boolean(r.draft), prerelease: Boolean(r.prerelease),
    html_url: r.html_url, published_at: r.published_at, created_at: r.created_at,
    assets: (r.assets || []).map((a) => ({
      name: a.name, size: a.size, digest: a.digest, content_type: a.content_type,
      browser_download_url: a.browser_download_url,
    })),
  };
}

/** The release list, kept in D1 (one row). */
/** Newest first, whatever order the list came in: the app and launcher read the first
 *  ones as the newest (a list pushed oldest first offered no updates at all). */
function newestFirst(releases) {
  const when = (r) => Date.parse((r && (r.created_at || r.published_at)) || "") || 0;   // GitHub's own order
  return releases.slice().sort((a, b) => when(b) - when(a));
}

async function saveReleaseCache(env, releases, pushed) {
  let list = releases.map(trimRelease);
  let body = JSON.stringify(list);
  if (body.length > MAX_RELEASE_ROW) {
    // Too big for a row: older releases lose their notes (the newest keep theirs).
    list = list.map((r, i) => (i < 30 ? r : { ...r, body: "" }));
    body = JSON.stringify(list);
  }
  await env.DB.prepare("INSERT OR REPLACE INTO release_cache (id, at, pushed, body) VALUES (1, ?, ?, ?)")
    .bind(Math.floor(Date.now() / 1000), pushed ? 1 : 0, body).run();
  return list;
}

async function loadReleaseCache(env) {
  const row = await env.DB.prepare("SELECT at, pushed, body FROM release_cache WHERE id = 1").first();
  if (row) {
    // trimRelease again: a row saved by an older version of this Worker may hold more.
    try { return { at: row.at, pushed: Boolean(row.pushed), releases: JSON.parse(row.body).map(trimRelease) }; } catch (_) { return null; }
  }
  // Before D1 it was kept in R2: move it over once.
  const legacy = await env.FILES.get(LEGACY_RELEASES_KEY);
  if (!legacy) return null;
  try {
    const old = await legacy.json();
    if (!old || !Array.isArray(old.releases)) return null;
    const releases = await saveReleaseCache(env, old.releases, old.pushed);
    await env.FILES.delete(LEGACY_RELEASES_KEY);
    return { at: old.at || 0, pushed: Boolean(old.pushed), releases };
  } catch (_) {
    return null;
  }
}

async function releaseList(env, ctx) {
  const cached = await loadReleaseCache(env);
  const now = Math.floor(Date.now() / 1000);
  const fresh = cached && cached.pushed ? PUSHED_FRESH_S : RELEASES_FRESH_S;
  if (cached && Array.isArray(cached.releases) && now - (cached.at || 0) < fresh) {
    return newestFirst(cached.releases);
  }
  try {
    const releases = (await fetchGithubReleases(env)).filter((r) => r && !r.draft);
    ctx.waitUntil(saveReleaseCache(env, releases, false));
    return newestFirst(releases.map(trimRelease));
  } catch (err) {
    if (cached && Array.isArray(cached.releases)) return newestFirst(cached.releases);   // GitHub down or rate-limited
    throw err;
  }
}

function withMirrors(releases, origin) {
  return releases.map((release) => ({
    ...release,
    assets: (release.assets || []).map((asset) =>
      MIRRORED_FILES.has(asset.name)
        ? { ...asset, mirror_url: `${origin}/dl/${encodeURIComponent(release.tag_name)}/${encodeURIComponent(asset.name)}` }
        : asset
    ),
  }));
}

function versionKey(tag) {
  // Split at the first "-" only ("6.8.0-rc-2" keeps "rc-2"; split("-", 2) dropped the rest).
  const text = String(tag).replace(/^[vV]/, "");
  const dash = text.indexOf("-");
  const main = dash < 0 ? text : text.slice(0, dash);
  const pre = dash < 0 ? "" : text.slice(dash + 1);
  return { parts: main.split(".").map((n) => parseInt(n, 10) || 0), pre: pre || null };
}

// Pre-release labels compared part by part, numbers as numbers (semver):
// beta.2 < beta.10, which comparing the text got backwards.
function comparePre(a, b) {
  const x = a.split("."), y = b.split(".");
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    if (x[i] === undefined) return -1;
    if (y[i] === undefined) return 1;
    const nx = /^\d+$/.test(x[i]), ny = /^\d+$/.test(y[i]);
    if (nx && ny) {
      const d = parseInt(x[i], 10) - parseInt(y[i], 10);
      if (d) return d;
    } else if (nx !== ny) {
      return nx ? -1 : 1;   // numbers sort before words
    } else if (x[i] !== y[i]) {
      return x[i] < y[i] ? -1 : 1;
    }
  }
  return 0;
}

function compareTags(a, b) {
  const x = versionKey(a), y = versionKey(b);
  for (let i = 0; i < Math.max(x.parts.length, y.parts.length); i++) {
    const d = (x.parts[i] || 0) - (y.parts[i] || 0);
    if (d) return d;
  }
  if (x.pre === y.pre) return 0;
  if (x.pre === null) return 1;   // 6.6.3 is newer than 6.6.3-beta1
  if (y.pre === null) return -1;
  return comparePre(x.pre, y.pre);
}

function latestStable(releases) {
  let best = null;
  for (const r of releases) {
    if (!r || r.draft || r.prerelease || !VERSION_TAG.test(String(r.tag_name || ""))) continue;
    if (!best || compareTags(r.tag_name, best.tag_name) > 0) best = r;
  }
  return best;
}

/** Only what the launcher reads: the full list with every release's notes is ~700 KB. */
function liteRelease(r) {
  return {
    tag_name: r.tag_name, name: r.name, draft: r.draft, prerelease: r.prerelease, published_at: r.published_at,
    assets: (r.assets || []).map((a) => ({
      name: a.name, size: a.size, digest: a.digest, browser_download_url: a.browser_download_url,
      ...(a.mirror_url ? { mirror_url: a.mirror_url } : {}),
    })),
  };
}

async function releasesResponse(url, env, ctx, latestOnly) {
  const cache = caches.default;
  // The query matters (per_page, lite): keep it, in a fixed order, in the cache key.
  const perPage = Math.max(1, Math.min(100, parseInt(url.searchParams.get("per_page") || "100", 10) || 100));
  const lite = url.searchParams.get("lite") === "1";
  const cacheKey = new Request(`${url.origin}${url.pathname}?per_page=${perPage}&lite=${lite ? 1 : 0}`, { method: "GET" });
  const hit = await cache.match(cacheKey);
  if (hit) return hit;

  const releases = withMirrors(await releaseList(env, ctx), url.origin);
  let body;
  if (latestOnly) {
    body = latestStable(releases);
    if (!body) return json({ error: "no release" }, 404);
  } else {
    body = releases.slice(0, perPage);   // GitHub's order: newest first
    if (lite) body = body.map(liteRelease);
  }
  const resp = json(body, 200, { "Cache-Control": `public, max-age=${EDGE_CACHE_S}` });
  ctx.waitUntil(cache.put(cacheKey, resp.clone()));
  return resp;
}

// ---------------------------------------------------------------- downloads

async function download(tag, name, env, ctx, method) {
  if (!MIRRORED_FILES.has(name)) return json({ error: "not found" }, 404);
  const releases = await releaseList(env, ctx);
  const release = releases.find((r) => r && r.tag_name === tag && !r.draft);
  const asset = release && (release.assets || []).find((a) => a && a.name === name);
  if (!asset) return json({ error: "not found" }, 404);

  const github = String(asset.browser_download_url || "");
  const digest = String(asset.digest || "").toLowerCase();
  if (!github.startsWith(DOWNLOAD_PREFIX) || !digest.startsWith("sha256:")) return Response.redirect(github || `https://github.com/${REPO}/releases`, 302);

  // Stored by content, so a rebuilt file (the permanent installer) never serves an old copy.
  const key = `assets/${digest.slice(7)}`;
  const object = method === "HEAD" ? await env.FILES.head(key) : await env.FILES.get(key);
  if (object) {
    const headers = new Headers({
      "Content-Type": "application/octet-stream",
      "Content-Disposition": `attachment; filename="${name}"`,
      "Content-Length": String(object.size),
      // A version's files never change, but the permanent installer is rebuilt under the same URL.
      "Cache-Control": /^v\d/.test(tag) ? "public, max-age=31536000, immutable" : "no-cache",
      "X-GDQuiet-Source": "r2",
    });
    return new Response(method === "HEAD" ? null : object.body, { headers });
  }
  // Not copied yet: send this download to GitHub and copy the file meanwhile.
  if ((asset.size || 0) > 0 && asset.size <= MAX_FILE_BYTES) ctx.waitUntil(mirror(github, key, asset.size, env));
  return Response.redirect(github, 302);
}

async function mirror(github, key, size, env) {
  if (await env.FILES.head(key)) return;
  const resp = await fetch(github, { headers: { "User-Agent": "GDQuiet-API" }, redirect: "follow" });
  if (!resp.ok || !resp.body) return;
  const length = Number(resp.headers.get("Content-Length") || size);
  if (length !== size) return;
  // R2 needs the length up front; FixedLengthStream also refuses a short or long body.
  // Stored under its SHA-256 only once it's checked to have it: a file rebuilt on
  // GitHub under the same name (the permanent installer) was kept under the old
  // hash, and every download of it then failed its checksum.
  const pending = `pending/${key.slice(7)}-${crypto.randomUUID()}`;
  const [toStore, toHash] = resp.body.tee();
  const digest = new crypto.DigestStream("SHA-256");
  const { readable, writable } = new FixedLengthStream(length);
  const hashing = toHash.pipeTo(digest);
  const pumping = toStore.pipeTo(writable);
  await env.FILES.put(pending, readable, { httpMetadata: { contentType: "application/octet-stream" } });
  await Promise.all([pumping, hashing]);
  const got = [...new Uint8Array(await digest.digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
  if (got === key.slice(7)) {
    const checked = await env.FILES.get(pending);
    if (checked) await env.FILES.put(key, checked.body, { httpMetadata: { contentType: "application/octet-stream" } });
  }
  await env.FILES.delete(pending);
}

// ---------------------------------------------------------------- reports

async function sha256Hex(text) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function clip(value, max) {
  return typeof value === "string" ? value.slice(0, max) : "";
}

async function report(request, env) {
  const length = Number(request.headers.get("Content-Length") || 0);
  if (length > REPORT_MAX_BYTES) return json({ error: "too big" }, 413);
  const raw = await request.text();
  if (raw.length > REPORT_MAX_BYTES) return json({ error: "too big" }, 413);
  let data;
  try { data = JSON.parse(raw); } catch (_) { return json({ error: "bad json" }, 400); }
  if (!data || typeof data !== "object") return json({ error: "bad json" }, 400);

  const kind = ["lag", "crash", "bug", "other"].includes(data.kind) ? data.kind : "other";
  const text = clip(data.report, REPORT_MAX_BYTES);
  if (!text.trim()) return json({ error: "empty report" }, 400);

  // Only a salted hash of the address is kept, and only to stop floods.
  const ip = request.headers.get("CF-Connecting-IP") || "";
  const sender = await sha256Hex(`${env.REPORT_SALT || "gdquiet"}|${ip}`);
  const now = Math.floor(Date.now() / 1000);
  const recent = await env.DB.prepare("SELECT COUNT(*) AS n FROM reports WHERE sender = ? AND created_at > ?")
    .bind(sender, now - 3600).first();
  if (recent && recent.n >= REPORTS_PER_HOUR) return json({ error: "too many reports, try again later" }, 429);

  const id = crypto.randomUUID();
  await env.DB.prepare(
    "INSERT INTO reports (id, created_at, kind, app_version, note, report, country, sender) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
  ).bind(
    id, now, kind, clip(data.app_version, 40), clip(data.note, 2000), text,
    clip(request.cf && request.cf.country, 4), sender,
  ).run();
  return json({ ok: true, id: id.slice(0, 8) });
}

// ---------------------------------------------------------------- lag stats

const STATS_MAX_BYTES = 4096;
const STATS_MIN_GAP_S = 240;        // one summary per install every ~5 minutes
const STATS_PER_HOUR_PER_IP = 40;   // a few PCs behind one address is fine
const STATS_KEEP_DAYS = 90;

function num(v, lo, hi) {
  // Missing stays missing: Number(null) is 0, which stored FPS 0 for everyone
  // without game memory reading (and MIN(fps_low) showed 0).
  if (v === null || v === undefined || v === "" || typeof v === "boolean") return null;
  const n = Number(v);
  return Number.isFinite(n) && n >= lo && n <= hi ? n : null;
}

async function lagStats(request, env) {
  const raw = await request.text();
  if (raw.length > STATS_MAX_BYTES) return json({ error: "too big" }, 413);
  let d;
  try { d = JSON.parse(raw); } catch (_) { return json({ error: "bad json" }, 400); }
  if (!d || typeof d !== "object") return json({ error: "bad json" }, 400);
  const install = String(d.install || "");
  if (!/^[0-9a-f]{32}$/.test(install)) return json({ error: "bad install id" }, 400);
  const minutes = num(d.minutes, 0.5, 120);
  if (minutes === null) return json({ error: "bad minutes" }, 400);
  const mode = ["screen", "memory", "off"].includes(d.mode) ? d.mode : "off";

  const now = Math.floor(Date.now() / 1000);
  const ip = request.headers.get("CF-Connecting-IP") || "";
  const sender = await sha256Hex(`${env.REPORT_SALT || "gdquiet"}|stats|${ip}`);
  const recent = await env.DB.prepare(
    "SELECT (SELECT COUNT(*) FROM lag_stats WHERE install = ?1 AND created_at > ?2) AS mine, " +
    "(SELECT COUNT(*) FROM lag_stats WHERE sender = ?3 AND created_at > ?4) AS ours"
  ).bind(install, now - STATS_MIN_GAP_S, sender, now - 3600).first();
  if (recent && (recent.mine > 0 || recent.ours >= STATS_PER_HOUR_PER_IP)) return json({ error: "too soon" }, 429);

  await env.DB.prepare(
    "INSERT INTO lag_stats (created_at, install, app_version, windows, cpu_cores, mode, minutes, in_level, cpu_pct, " +
    "scan_ms_avg, scan_ms_p95, reads_per_s, fps_avg, fps_low, country, sender) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
  ).bind(
    now, install, clip(d.app_version, 40), clip(d.windows, 60), num(d.cpu_cores, 1, 512), mode, minutes,
    num(d.in_level, 0, 1), num(d.cpu_pct, 0, 6400), num(d.scan_ms_avg, 0, 60000), num(d.scan_ms_p95, 0, 60000),
    num(d.reads_per_s, 0, 1000), num(d.fps_avg, 0, 2000), num(d.fps_low, 0, 2000),
    clip(request.cf && request.cf.country, 4), sender,
  ).run();
  // Now and then, forget summaries older than STATS_KEEP_DAYS.
  if (Math.random() < 0.02) {
    await env.DB.prepare("DELETE FROM lag_stats WHERE created_at < ?").bind(now - STATS_KEEP_DAYS * 86400).run();
  }
  return json({ ok: true });
}

// ---------------------------------------------------------------- heart rate "Save online"

const HEART_MAX_BYTES = 64 * 1024;
const HEART_SAVES_PER_HOUR = 30;
const HEART_UPDATE_GAP_S = 60;      // one update of the same copy a minute

function randomHex(bytes) {
  return [...crypto.getRandomValues(new Uint8Array(bytes))].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** Only the fields the page shows, as numbers and short text. */
function cleanHeart(summary) {
  const n = (v, lo, hi) => { if (v === null || v === undefined || v === "" || typeof v === "boolean") return null; const x = Number(v); return Number.isFinite(x) && x >= lo && x <= hi ? Math.round(x * 10) / 10 : null; };
  const levels = Array.isArray(summary && summary.levels) ? summary.levels.slice(0, 100) : [];
  return {
    saved_at: Math.floor(Date.now() / 1000),
    levels: levels.map((l) => ({
      name: clip(l && l.name, 80), attempts: n(l && l.attempts, 0, 1e7), avg_bpm: n(l && l.avg_bpm, 0, 300),
      max_bpm: n(l && l.max_bpm, 0, 300), death_bpm: n(l && l.death_bpm, 0, 300), best_pct: n(l && l.best_pct, 0, 100),
      by_pct: (Array.isArray(l && l.by_pct) ? l.by_pct.slice(0, 20) : []).map((b) => ({
        from: n(b && b.from, 0, 100), avg: n(b && b.avg, 0, 300), max: n(b && b.max, 0, 300) })),
    })),
  };
}

async function heartSave(request, env) {
  const raw = await request.text();
  if (raw.length > HEART_MAX_BYTES) return json({ error: "too big" }, 413);
  let d;
  try { d = JSON.parse(raw); } catch (_) { return json({ error: "bad json" }, 400); }
  if (!d || typeof d !== "object") return json({ error: "bad json" }, 400);
  const now = Math.floor(Date.now() / 1000);
  const sender = await sha256Hex(`${env.REPORT_SALT || "gdquiet"}|heart|${request.headers.get("CF-Connecting-IP") || ""}`);
  const recent = await env.DB.prepare("SELECT COUNT(*) AS n FROM heart_saves WHERE sender = ? AND updated_at > ?")
    .bind(sender, now - 3600).first();
  if (recent && recent.n >= HEART_SAVES_PER_HOUR) return json({ error: "too many saves, try again later" }, 429);
  const body = JSON.stringify(cleanHeart(d.summary));
  // Updating an existing copy needs its key.
  if (typeof d.id === "string" && /^[0-9a-f]{20}$/.test(d.id) && typeof d.key === "string") {
    const row = await env.DB.prepare("SELECT key_hash, updated_at FROM heart_saves WHERE id = ?").bind(d.id).first();
    if (row && row.key_hash === (await sha256Hex(d.key))) {
      // Updating doesn't add a row, so the hourly limit above never counted it.
      if (row.updated_at > now - HEART_UPDATE_GAP_S) return json({ error: "too many saves, try again later" }, 429);
      await env.DB.prepare("UPDATE heart_saves SET body = ?, updated_at = ?, sender = ? WHERE id = ?")
        .bind(body, now, sender, d.id).run();
      return json({ ok: true, id: d.id });
    }
    // The copy is there but the key is wrong: making a new copy instead left the
    // old one online for good, with nobody able to delete it.
    if (row) return json({ error: "wrong key for that copy" }, 403);
  }
  const id = randomHex(10), key = randomHex(24);
  await env.DB.prepare("INSERT INTO heart_saves (id, key_hash, created_at, updated_at, body, sender) VALUES (?, ?, ?, ?, ?, ?)")
    .bind(id, await sha256Hex(key), now, now, body, sender).run();
  return json({ ok: true, id, key });
}

async function heartDelete(id, request, env) {
  const key = (request.headers.get("Authorization") || "").replace(/^Bearer\s+/i, "");
  const row = await env.DB.prepare("SELECT key_hash FROM heart_saves WHERE id = ?").bind(id).first();
  if (!row) return json({ error: "not found" }, 404);
  if (!key || row.key_hash !== (await sha256Hex(key))) return json({ error: "unauthorized" }, 401);
  await env.DB.prepare("DELETE FROM heart_saves WHERE id = ?").bind(id).run();
  return json({ ok: true });
}

async function heartPage(id, env) {
  const row = await env.DB.prepare("SELECT body FROM heart_saves WHERE id = ?").bind(id).first();
  const headers = { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", "X-Robots-Tag": "noindex",
                    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'" };
  if (!row) return new Response("<!DOCTYPE html><meta charset=utf-8><title>Not found</title><body style='background:#16171a;color:#c4c9d3;font-family:sans-serif;padding:40px'>This heart-rate summary was deleted or never existed.", { status: 404, headers });
  // The data goes in as JSON (with < escaped) and is drawn with textContent only.
  const data = row.body.split("<").join("\\u003c");
  return new Response(HEART_PAGE_HTML.replace("__DATA__", () => data), { headers });
}

// ---------------------------------------------------------------- developer dashboard

async function isAdmin(request, env) {
  const given = (request.headers.get("Authorization") || "").replace(/^Bearer\s+/i, "");
  if (!env.ADMIN_KEY || !given) return false;
  return (await sha256Hex(given)) === (await sha256Hex(env.ADMIN_KEY));
}

async function adminSummary(request, env) {
  if (!(await isAdmin(request, env))) return json({ error: "unauthorized" }, 401);
  const now = Math.floor(Date.now() / 1000);
  const day = 86400;
  const q = (sql, ...args) => env.DB.prepare(sql).bind(...args);
  const [totals, versions, modes, daily, cores, reports] = await env.DB.batch([
    q(`SELECT
         (SELECT COUNT(DISTINCT install) FROM lag_stats WHERE created_at > ?1) AS installs_7d,
         (SELECT COUNT(DISTINCT install) FROM lag_stats WHERE created_at > ?2) AS installs_24h,
         (SELECT COUNT(*) FROM lag_stats WHERE created_at > ?2) AS summaries_24h,
         (SELECT COUNT(*) FROM reports WHERE created_at > ?1) AS reports_7d,
         (SELECT AVG(cpu_pct) FROM lag_stats WHERE created_at > ?1) AS cpu_7d,
         (SELECT AVG(scan_ms_avg) FROM lag_stats WHERE created_at > ?1 AND mode = 'screen') AS scan_7d`, now - 7 * day, now - day),
    q(`SELECT app_version, COUNT(*) AS n, COUNT(DISTINCT install) AS installs, AVG(cpu_pct) AS cpu,
         AVG(scan_ms_avg) AS scan, AVG(scan_ms_p95) AS scan95, AVG(reads_per_s) AS reads, AVG(fps_avg) AS fps, MIN(fps_low) AS fps_low
       FROM lag_stats WHERE created_at > ?1 GROUP BY app_version ORDER BY MAX(created_at) DESC LIMIT 12`, now - 30 * day),
    q(`SELECT mode, COUNT(*) AS n, COUNT(DISTINCT install) AS installs, AVG(cpu_pct) AS cpu, AVG(scan_ms_avg) AS scan
       FROM lag_stats WHERE created_at > ?1 GROUP BY mode ORDER BY n DESC`, now - 30 * day),
    q(`SELECT (created_at / 86400) * 86400 AS day, COUNT(DISTINCT install) AS installs, AVG(cpu_pct) AS cpu, AVG(scan_ms_avg) AS scan
       FROM lag_stats WHERE created_at > ?1 GROUP BY day ORDER BY day`, now - 30 * day),
    q(`SELECT CASE WHEN cpu_cores <= 4 THEN '4 or fewer' WHEN cpu_cores <= 8 THEN '5-8' WHEN cpu_cores <= 16 THEN '9-16' ELSE '17+' END AS cores,
         COUNT(DISTINCT install) AS installs, AVG(cpu_pct) AS cpu, AVG(scan_ms_avg) AS scan
       FROM lag_stats WHERE created_at > ?1 AND cpu_cores IS NOT NULL GROUP BY cores ORDER BY MIN(cpu_cores)`, now - 30 * day),
    q(`SELECT substr(id, 1, 8) AS id, created_at, kind, app_version, note, country FROM reports ORDER BY created_at DESC LIMIT 30`),
  ]);
  return json({
    now, totals: totals.results[0] || {}, versions: versions.results, modes: modes.results,
    daily: daily.results, cores: cores.results, reports: reports.results,
  }, 200, { "Cache-Control": "no-store" });
}

async function adminReport(id, request, env) {
  if (!(await isAdmin(request, env))) return json({ error: "unauthorized" }, 401);
  const row = await env.DB.prepare("SELECT * FROM reports WHERE id LIKE ?1 ORDER BY created_at DESC LIMIT 1")
    .bind(`${id}%`).first();
  if (!row) return json({ error: "not found" }, 404);
  delete row.sender;
  return json(row, 200, { "Cache-Control": "no-store" });
}

// ---------------------------------------------------------------- admin (release workflow)

async function authorized(request, env) {
  const given = (request.headers.get("Authorization") || "").replace(/^Bearer\s+/i, "");
  if (!env.PUBLISH_KEY || !given) return false;
  // Compare hashes, so the time taken says nothing about the key.
  return (await sha256Hex(given)) === (await sha256Hex(env.PUBLISH_KEY));
}

async function pushReleases(request, env) {
  if (!(await authorized(request, env))) return json({ error: "unauthorized" }, 401);
  let releases;
  try { releases = await request.json(); } catch (_) { return json({ error: "bad json" }, 400); }
  if (!Array.isArray(releases)) return json({ error: "expected a list" }, 400);
  const kept = await saveReleaseCache(env, releases.filter((r) => r && !r.draft), true);
  const pruned = await pruneFiles(env, kept);
  return json({ ok: true, releases: releases.length, pruned });
}

// Files kept in R2: those of the newest KEEP_RELEASES releases (and the permanent
// installer). Each release adds a ~64 MB zip; kept forever they'd pass R2's free
// 10 GB in a few months. Older versions still download, from GitHub (a redirect).
const KEEP_RELEASES = 30;

async function pruneFiles(env, releases) {
  const keep = new Set();
  const versions = releases.filter((r) => r && VERSION_TAG.test(String(r.tag_name || "")));
  versions.sort((a, b) => compareTags(b.tag_name, a.tag_name));
  const kept = versions.slice(0, KEEP_RELEASES).concat(releases.filter((r) => r && r.tag_name === "installer"));
  for (const r of kept) {
    for (const a of r.assets || []) {
      const d = String(a.digest || "").toLowerCase();
      if (d.startsWith("sha256:")) keep.add(`assets/${d.slice(7)}`);
    }
  }
  if (!keep.size) return 0;   // a list without digests: never delete everything
  let removed = 0;
  let cursor;
  do {
    const page = await env.FILES.list({ prefix: "assets/", cursor });
    const stale = page.objects.map((o) => o.key).filter((k) => !keep.has(k));
    if (stale.length) {
      await env.FILES.delete(stale);
      removed += stale.length;
    }
    cursor = page.truncated ? page.cursor : undefined;
  } while (cursor);
  // Half-done uploads (the upload failed between storing and checking the file)
  // were never removed. An hour old is long past any upload still running.
  const cutoff = Date.now() - 3600 * 1000;
  cursor = undefined;
  do {
    const page = await env.FILES.list({ prefix: "pending/", cursor });
    const old = page.objects.filter((o) => !o.uploaded || new Date(o.uploaded).getTime() < cutoff).map((o) => o.key);
    if (old.length) {
      await env.FILES.delete(old);
      removed += old.length;
    }
    cursor = page.truncated ? page.cursor : undefined;
  } while (cursor);
  return removed;
}

/** Store a release file under its SHA-256, checking it really has that hash. */
async function uploadFile(sha, request, env) {
  if (!(await authorized(request, env))) return json({ error: "unauthorized" }, 401);
  const key = `assets/${sha}`;
  if (await env.FILES.head(key)) return json({ ok: true, stored: "already" });
  const length = Number(request.headers.get("Content-Length") || 0);
  if (!length || length > MAX_FILE_BYTES || !request.body) return json({ error: "bad length" }, 400);
  const pending = `pending/${sha}-${crypto.randomUUID()}`;
  const [toStore, toHash] = request.body.tee();
  const digest = new crypto.DigestStream("SHA-256");
  const fixed = new FixedLengthStream(length);
  const hashing = toHash.pipeTo(digest);
  const piping = toStore.pipeTo(fixed.writable);
  await env.FILES.put(pending, fixed.readable, { httpMetadata: { contentType: "application/octet-stream" } });
  await Promise.all([piping, hashing]);
  const got = [...new Uint8Array(await digest.digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
  if (got !== sha) {
    await env.FILES.delete(pending);
    return json({ error: "sha256 mismatch" }, 400);
  }
  // R2 has no rename: copy by streaming the checked object to its final key.
  const checked = await env.FILES.get(pending);
  await env.FILES.put(key, checked.body, { httpMetadata: { contentType: "application/octet-stream" } });
  await env.FILES.delete(pending);
  return json({ ok: true, stored: "new" });
}

// ---------------------------------------------------------------- health

/** Everything the app relies on, checked for real (no caching), for a status page. */
// ---------------------------------------------------------------- status flags

// The parts of GD Quiet on the status page. `checks`: which of health()'s automatic
// checks also count for that part (the rest only change when flagged on /admin).
export const COMPONENTS = [
  ["download-link", "Download link", ["installer"]],
  ["main-page", "Main page", []],
  ["windows-app", "Windows app", []],
  ["discord-sync", "Discord sign-in & level sync", []],
  ["app-updating", "App updating", ["releases", "files"]],
  ["memory-reading", "Game memory reading", []],
  ["screen-reading", "Screen reading", []],
  ["obs", "OBS overlay & auto-clips", []],
  ["discord-deafen", "Discord auto-deafen", []],
  ["updating-server", "Updating server", ["database", "releases", "files"]],
  ["heart-rate", "Heart rate (beta)", []],
  ["heart-online", "Heart rate Save online", ["database"]],
  ["reports", "Report a problem", ["database"]],
  ["lag-stats", "Lag stats", ["database"]],
  ["level-lookup", "Online difficulty lookup", []],
];
const STATUSES = ["working", "problems", "down"];

async function readFlags(env) {
  try {
    const { results } = await env.DB.prepare("SELECT component, status, message, updated_at FROM status_flags").all();
    return Object.fromEntries((results || []).map((r) => [r.component, r]));
  } catch (_) {
    return {};
  }
}

async function componentHealth(id, env) {
  const part = COMPONENTS.find((p) => p[0] === id);
  if (!part) return json({ error: "not found" }, 404);
  const flag = (await readFlags(env))[id];
  let checks = {};
  if (part[2].length) {
    const all = await (await health(env)).json();
    checks = Object.fromEntries(part[2].map((k) => [k, all.checks[k] || "failing"]));
  }
  const checksOk = Object.values(checks).every((v) => v === "ok");
  const status = flag && flag.status !== "working" ? flag.status : checksOk ? "working" : "down";
  const message = flag && flag.status !== "working" ? flag.message : checksOk ? "" : "An automatic check failed.";
  const ok = status === "working";
  // Only "down" answers 503. Instatus only knows up/down: "problems" (a part that works
  // but has a bug) answering 503 made it open its own "... is down" incident on top of
  // the one posted for the bug. The posted incident says what's wrong.
  return json({ ok, component: id, name: part[1], status, message, checks, updated_at: flag ? flag.updated_at : null },
              status === "down" ? 503 : 200, { "Cache-Control": "no-store" });
}

async function publicStatus(env) {
  const flags = await readFlags(env);
  const flagged = COMPONENTS.filter(([id]) => flags[id] && flags[id].status !== "working")
    .map(([id, name]) => ({ component: id, name, status: flags[id].status, message: flags[id].message, updated_at: flags[id].updated_at }));
  return json({ flagged }, 200, { "Cache-Control": "public, max-age=30" });
}

async function adminStatus(request, env) {
  if (!(await isAdmin(request, env))) return json({ error: "unauthorized" }, 401);
  const flags = await readFlags(env);
  return json({
    components: COMPONENTS.map(([id, name, checks]) => ({
      id, name, auto: checks, status: flags[id] ? flags[id].status : "working",
      message: flags[id] ? flags[id].message : "", updated_at: flags[id] ? flags[id].updated_at : null,
    })),
  }, 200, { "Cache-Control": "no-store" });
}

async function setStatus(request, env) {
  if (!(await isAdmin(request, env))) return json({ error: "unauthorized" }, 401);
  let body;
  try {
    body = await request.json();
  } catch (_) {
    return json({ error: "bad json" }, 400);
  }
  const id = String(body && body.component || "");
  const status = String(body && body.status || "");
  const message = String(body && body.message || "").replace(/[\u0000-\u001f]+/g, " ").trim().slice(0, 300);
  if (!COMPONENTS.some((p) => p[0] === id) || !STATUSES.includes(status)) return json({ error: "bad component or status" }, 400);
  const now = Math.floor(Date.now() / 1000);
  if (status === "working") {
    await env.DB.prepare("DELETE FROM status_flags WHERE component = ?").bind(id).run();
  } else {
    await env.DB.prepare("INSERT INTO status_flags (component, status, message, updated_at) VALUES (?, ?, ?, ?) " +
      "ON CONFLICT(component) DO UPDATE SET status = excluded.status, message = excluded.message, updated_at = excluded.updated_at")
      .bind(id, status, message, now).run();
  }
  return adminStatus(request, env);
}

// ---------------------------------------------------------------- Instatus

const INSTATUS_API = "https://api.instatus.com";
const INCIDENT_STATUSES = ["INVESTIGATING", "IDENTIFIED", "MONITORING", "RESOLVED"];
const IMPACTS = ["OPERATIONAL", "UNDERMAINTENANCE", "DEGRADEDPERFORMANCE", "PARTIALOUTAGE", "MAJOROUTAGE"];
let instatusPageId = "";

async function instatusCall(env, method, path, body) {
  const resp = await fetch(INSTATUS_API + path, {
    method,
    headers: { "Authorization": `Bearer ${env.INSTATUS_KEY}`, "Content-Type": "application/json", "User-Agent": "GDQuiet-API" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await resp.text();
  if (!resp.ok) throw new Error(`Instatus said ${resp.status}: ${text.slice(0, 200)}`);
  return text ? JSON.parse(text) : null;
}

async function instatusPage(env) {
  if (env.INSTATUS_PAGE_ID) return env.INSTATUS_PAGE_ID;
  if (!instatusPageId) {
    const pages = await instatusCall(env, "GET", "/v2/pages");
    if (!Array.isArray(pages) || !pages.length) throw new Error("No status page found for this Instatus key.");
    instatusPageId = String(pages[0].id);
  }
  return instatusPageId;
}

// Instatus's example times look like "2020-09-12 05:38:47.998" (UTC).
const instatusTime = () => new Date().toISOString().replace("T", " ").replace("Z", "");

async function instatusOverview(request, env) {
  if (!(await isAdmin(request, env))) return json({ error: "unauthorized" }, 401);
  if (!env.INSTATUS_KEY) return json({ configured: false });
  try {
    const page = await instatusPage(env);
    // Open incidents however old (the newest 20 alone dropped older open ones, which
    // then couldn't be updated or resolved here), plus the latest few resolved.
    const [components, open, recent] = await Promise.all([
      instatusCall(env, "GET", `/v2/${page}/components?per_page=100`),
      instatusCall(env, "GET", `/v1/${page}/incidents?per_page=100&status=INVESTIGATING,IDENTIFIED,MONITORING`),
      instatusCall(env, "GET", `/v1/${page}/incidents?per_page=10`),
    ]);
    const seen = new Set();
    const incidents = [...(open || []), ...(recent || [])].filter((i) => i && !seen.has(i.id) && seen.add(i.id));
    return json({
      configured: true,
      components: (components || []).map((x) => ({ id: x.id, name: x.name, status: x.status })),
      incidents: (incidents || []).map((i) => ({
        id: i.id, name: i.name, status: i.status, started: i.started, resolved: i.resolved || null,
        components: (i.components || []).map((x) => x.id || x),
        updates: (i.updates || []).map((u) => ({ status: u.status, message: u.message, started: u.started || u.createdAt })),
      })),
    }, 200, { "Cache-Control": "no-store" });
  } catch (exc) {
    return json({ configured: true, error: String(exc.message || exc) }, 502);
  }
}

async function instatusIncident(request, env, incidentId) {
  if (!(await isAdmin(request, env))) return json({ error: "unauthorized" }, 401);
  if (!env.INSTATUS_KEY) return json({ error: "Instatus isn't set up (no INSTATUS_KEY)." }, 400);
  let body;
  try {
    body = await request.json();
  } catch (_) {
    return json({ error: "bad json" }, 400);
  }
  if (!body || typeof body !== "object") return json({ error: "bad json" }, 400);
  const clean = (v, n) => String(v || "").replace(/[\u0000-\u0008\u000b-\u001f]+/g, " ").trim().slice(0, n);
  const name = clean(body.name, 120);
  const message = clean(body.message, 2000);
  const status = String(body.status || "");
  const statuses = (Array.isArray(body.statuses) ? body.statuses : [])
    .filter((x) => x && typeof x.id === "string" && IMPACTS.includes(x.status))
    .map((x) => ({ id: x.id.slice(0, 60), status: x.status }));
  if (!message || !INCIDENT_STATUSES.includes(status) || (!incidentId && !name)) {
    return json({ error: "A title (for a new incident), a message and a status are needed." }, 400);
  }
  const payload = { message, status, notify: Boolean(body.notify), started: instatusTime(),
                    components: statuses.map((x) => x.id), statuses };
  try {
    const page = await instatusPage(env);
    const result = incidentId
      ? await instatusCall(env, "POST", `/v1/${page}/incidents/${incidentId}/incident-updates`, payload)
      : await instatusCall(env, "POST", `/v1/${page}/incidents`, { name, ...payload });
    return json({ ok: true, id: result && (result.id || (result.incident && result.incident.id)) || incidentId });
  } catch (exc) {
    return json({ error: String(exc.message || exc) }, 502);
  }
}

async function health(env) {
  const checks = {};
  try {
    const row = await env.DB.prepare("SELECT COUNT(*) AS n FROM reports").first();
    checks.database = row && typeof row.n === "number" ? "ok" : "failing";
  } catch (_) {
    checks.database = "failing";
  }
  let latest = null;
  try {
    const cached = await loadReleaseCache(env);
    const releases = cached && Array.isArray(cached.releases) ? cached.releases : [];
    const best = latestStable(releases);
    checks.releases = best ? "ok" : "failing";
    latest = best ? best.tag_name : null;
    // The newest release's app zip must be in R2, or every download falls back to GitHub.
    const asset = best && (best.assets || []).find((a) => a && a.name === "GDQuiet-App.zip");
    const digest = String(asset && asset.digest || "").toLowerCase();
    checks.files = digest.startsWith("sha256:") && (await env.FILES.head(`assets/${digest.slice(7)}`)) ? "ok" : "failing";
    // The download link (plugtopower.com/gdquiet) serves the permanent installer.
    const inst = releases.find((r) => r && r.tag_name === "installer");
    const setup = inst && (inst.assets || []).find((a) => a && a.name === "GDQuiet-Setup.exe");
    const sd = String(setup && setup.digest || "").toLowerCase();
    checks.installer = sd.startsWith("sha256:") && (await env.FILES.head(`assets/${sd.slice(7)}`)) ? "ok" : "failing";
  } catch (_) {
    checks.releases = checks.releases || "failing";
    checks.files = "failing";
  }
  // The installer has its own monitor (/health/download-link): not part of "ok" here.
  const ok = Object.entries(checks).every(([k, v]) => k === "installer" || v === "ok");
  return json({ ok, latest, checks }, ok ? 200 : 503, { "Cache-Control": "no-store" });
}

// ---------------------------------------------------------------- helpers

function json(body, status = 200, headers = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", ...headers },
  });
}

export { compareTags, latestStable };

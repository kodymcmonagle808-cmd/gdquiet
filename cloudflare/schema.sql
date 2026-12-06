-- GD Quiet's online helper: D1 tables. Apply with
--   npx wrangler d1 execute gdquiet --remote --file schema.sql

-- Reports players chose to send ("Send report" in Settings).
CREATE TABLE IF NOT EXISTS reports (
  id          TEXT PRIMARY KEY,
  created_at  INTEGER NOT NULL,   -- unix seconds
  kind        TEXT NOT NULL,      -- lag | crash | bug | other
  app_version TEXT NOT NULL,
  note        TEXT NOT NULL,      -- what the player typed
  report      TEXT NOT NULL,      -- the diagnostics text (paths already scrubbed by the app)
  country     TEXT NOT NULL,
  sender      TEXT NOT NULL       -- salted hash of the IP address, only for rate limiting
);
CREATE INDEX IF NOT EXISTS reports_sender ON reports (sender, created_at);
CREATE INDEX IF NOT EXISTS reports_created ON reports (created_at);

-- The release list the app and launcher read (one row), pushed by the release
-- workflows. GitHub rate-limits Cloudflare's addresses, so it's kept here.
CREATE TABLE IF NOT EXISTS release_cache (
  id      INTEGER PRIMARY KEY CHECK (id = 1),
  at      INTEGER NOT NULL,   -- unix seconds
  pushed  INTEGER NOT NULL,   -- 1: pushed by a workflow, 0: fetched from GitHub
  body    TEXT NOT NULL       -- JSON list of releases (trimmed to the fields used)
);

-- Opt-in lag stats ("Share lag stats" in Settings, off by default): a summary
-- every few minutes, so lag can be measured across PCs and versions.
CREATE TABLE IF NOT EXISTS lag_stats (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at   INTEGER NOT NULL,
  install      TEXT NOT NULL,   -- random ID made by the app (not linked to anything else)
  app_version  TEXT NOT NULL,
  windows      TEXT NOT NULL,
  cpu_cores    INTEGER,
  mode         TEXT NOT NULL,   -- where the % came from: screen | memory | off
  minutes      REAL NOT NULL,   -- how long this summary covers
  in_level     REAL,            -- share of that time in a level (0-1)
  cpu_pct      REAL,            -- GD Quiet's own CPU use (% of one core)
  scan_ms_avg  REAL,            -- screen/memory read time
  scan_ms_p95  REAL,
  reads_per_s  REAL,
  fps_avg      REAL,            -- Geometry Dash's FPS in levels (with game memory on)
  fps_low      REAL,
  country      TEXT NOT NULL,
  sender       TEXT NOT NULL    -- salted IP hash, only to limit how often stats come in
);
CREATE INDEX IF NOT EXISTS lag_stats_created ON lag_stats (created_at);
CREATE INDEX IF NOT EXISTS lag_stats_install ON lag_stats (install, created_at);
CREATE INDEX IF NOT EXISTS lag_stats_sender ON lag_stats (sender, created_at);

-- Heart rate (beta) "Save online": a player's summary (per level: attempts, average
-- and peak BPM, BPM at deaths, BPM by %), only when they click Save online. Anyone
-- with the link can view it; the app keeps the key that updates or deletes it.
CREATE TABLE IF NOT EXISTS heart_saves (
  id          TEXT PRIMARY KEY,   -- in the link
  key_hash    TEXT NOT NULL,      -- SHA-256 of the key the app keeps
  created_at  INTEGER NOT NULL,
  updated_at  INTEGER NOT NULL,
  body        TEXT NOT NULL,
  sender      TEXT NOT NULL       -- salted IP hash, only to limit saves
);

-- Status switches the developer sets on /admin when something is broken (a bug
-- the server can't see itself). /health/<component> answers 503 while one is
-- set, so the status page (Instatus) shows it; /v1/status lists them.
CREATE TABLE IF NOT EXISTS status_flags (
  component   TEXT PRIMARY KEY,
  status      TEXT NOT NULL,      -- working | problems | down
  message     TEXT NOT NULL,
  updated_at  INTEGER NOT NULL
);

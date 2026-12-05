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

# gdquiet-api (Cloudflare Worker)

GD Quiet's online helper, live at https://gdquiet-api.kodymcmonagle808.workers.dev

| Route | What it does |
|---|---|
| `GET /v1/releases`, `GET /v1/releases/latest` | GitHub's release info, cached, each app file with a `mirror_url` |
| `GET /dl/<tag>/<file>` | `GDQuiet-App.zip` / `GDQuiet-Setup.exe` from R2 (redirects to GitHub if R2 doesn't have it yet) |
| `GET /admin` | the developer dashboard: opt-in lag stats and reports (asks for `ADMIN_KEY`) |
| `GET /health` | for Instatus: `200` when the database, R2 and the release list all work, else `503` |
| `POST /v1/report` | "Send report" in the app's Settings; 5 an hour per address |
| `POST /v1/admin/releases`, `PUT /v1/admin/file/<sha256>` | used by the release workflow (needs `PUBLISH_KEY`) |

The app and launcher always fall back to GitHub and check every download
against GitHub's SHA-256, so the Worker being down only makes things a little slower.

Resources: D1 database `gdquiet` (reports), R2 bucket `gdquiet-files`.
Secrets: `REPORT_SALT`, `ADMIN_KEY` (the dashboard's key), `PUBLISH_KEY` (the same value is the repo secret `GDQUIET_API_KEY`).

## Deploy
```
cd cloudflare
npx wrangler deploy
```

## Read reports
```
npx wrangler d1 execute gdquiet --remote --command "SELECT substr(id,1,8) AS id, datetime(created_at,'unixepoch') AS at, kind, app_version, note FROM reports ORDER BY created_at DESC LIMIT 20"
npx wrangler d1 execute gdquiet --remote --command "SELECT report FROM reports WHERE id LIKE '<id>%'"
```
Or in the Cloudflare dashboard: Storage & Databases → D1 → gdquiet → Console.

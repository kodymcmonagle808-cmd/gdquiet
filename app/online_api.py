"""GD Quiet's online helper on Cloudflare (the Worker in cloudflare/).

It serves cached release info (GitHub limits each internet address to 60
requests an hour, and shared networks hit that), release downloads from
Cloudflare R2, and lag/crash reports players choose to send. Everything that
uses it falls back to GitHub, and downloads are still checked against
GitHub's SHA-256, so the helper being down never breaks anything.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from typing import Any

API_BASE = "https://gdquiet-api.kodymcmonagle808.workers.dev"
# The newest 30 releases with their notes (the beta channel checks every 5 minutes:
# the whole list was ~350 KB each time). Enough to combine the notes of skipped versions.
RELEASES_URL = f"{API_BASE}/v1/releases?per_page=30"
LATEST_URL = f"{API_BASE}/v1/releases/latest"
REPORT_URL = f"{API_BASE}/v1/report"
STATS_URL = f"{API_BASE}/v1/stats"
DOWNLOAD_PREFIX = f"{API_BASE}/dl/"
TIMEOUT_S = 3.0
# Some networks (schools, workplaces) block *.workers.dev. After the helper fails,
# GD Quiet goes straight to GitHub for this long instead of waiting on it each time.
SKIP_AFTER_FAILURE_S = 3600.0
_skip_until = 0.0


def allowed() -> bool:
    """Off in the tests (and for anyone who sets GDQUIET_NO_ONLINE_API)."""
    return not os.environ.get("GDQUIET_NO_ONLINE_API")


def enabled() -> bool:
    """Allowed, and not skipped for a while after the helper couldn't be reached."""
    return allowed() and time.monotonic() >= _skip_until


def note_failure() -> None:
    global _skip_until
    _skip_until = time.monotonic() + SKIP_AFTER_FAILURE_S


def note_success() -> None:
    global _skip_until
    _skip_until = 0.0


def is_mirror_url(url: Any) -> bool:
    return isinstance(url, str) and url.startswith(DOWNLOAD_PREFIX)


def get_json(url: str, user_agent: str, timeout_s: float = TIMEOUT_S) -> Any:
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": user_agent})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        # Unreachable, or a network filter's block page instead of JSON.
        note_failure()
        raise
    note_success()
    return data


def post_json(url: str, body: dict[str, Any], user_agent: str, timeout_s: float = 15.0) -> Any:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": user_agent},
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8"))

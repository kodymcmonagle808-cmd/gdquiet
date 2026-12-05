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
import urllib.request
from typing import Any

API_BASE = "https://gdquiet-api.kodymcmonagle808.workers.dev"
RELEASES_URL = f"{API_BASE}/v1/releases"
LATEST_URL = f"{API_BASE}/v1/releases/latest"
REPORT_URL = f"{API_BASE}/v1/report"
DOWNLOAD_PREFIX = f"{API_BASE}/dl/"
TIMEOUT_S = 6.0


def enabled() -> bool:
    """Off in the tests (and for anyone who sets GDQUIET_NO_ONLINE_API)."""
    return not os.environ.get("GDQUIET_NO_ONLINE_API")


def is_mirror_url(url: Any) -> bool:
    return isinstance(url, str) and url.startswith(DOWNLOAD_PREFIX)


def get_json(url: str, user_agent: str, timeout_s: float = TIMEOUT_S) -> Any:
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post_json(url: str, body: dict[str, Any], user_agent: str, timeout_s: float = 15.0) -> Any:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": user_agent},
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8"))

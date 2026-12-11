"""A level's difficulty and stars, looked up online by its level ID.

For players who don't read game memory: the screen gives the level's name and
ID, and this asks Geometry Dash's own level server (the same request the game
makes when you search for a level ID) for the rest. Each ID is asked about
once and kept in GD Quiet's app data folder; unrated levels are asked again
after a day, since they can get rated.

This can't run on Cloudflare: GD's server blocks requests from Cloudflare's
servers, so it goes straight from the player's PC, like the game does.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

GD_SERVER = "https://www.boomlings.com/database/getGJLevels21.php"
GD_SECRET = "Wmfd2893gb7"   # GD's public client constant (every GD client sends it)
CACHE_FILE = "level_lookup.json"
RATED_FRESH_S = 30 * 24 * 3600
UNRATED_FRESH_S = 24 * 3600
FAILED_RETRY_S = 10 * 60      # the server was down or offline: try that ID again later
MIN_ONLINE_ID = 128           # lower IDs are GD's own levels, not on the server
MAX_CACHED = 5000             # the cache file keeps the most recently looked up this many
TIMEOUT_S = 8.0

_DEMON_TIERS = {0: "hard_demon", 1: "hard_demon", 2: "hard_demon", 3: "easy_demon",
                4: "medium_demon", 5: "insane_demon", 6: "extreme_demon"}
_FACES = {1: "easy", 2: "normal", 3: "hard", 4: "harder", 5: "insane"}


def parse_level(text: str) -> dict[str, Any] | None:
    """GD's "1:<id>:2:<name>:..." answer -> {"id", "name", "stars", "difficulty"}."""
    first = str(text or "").split("#", 1)[0].split("|", 1)[0]
    parts = first.split(":")
    fields = {parts[i]: parts[i + 1] for i in range(0, len(parts) - 1, 2)}

    def num(key: str) -> int:
        try:
            return int(fields.get(key) or 0)
        except ValueError:
            return 0

    if num("1") <= 0:
        return None
    if fields.get("25") == "1":
        difficulty = "auto"
    elif fields.get("17") == "1":
        difficulty = _DEMON_TIERS.get(num("43"), "hard_demon")
    else:
        difficulty = _FACES.get(num("9") // 10, "unrated")
    return {"id": num("1"), "name": str(fields.get("2") or "")[:80], "stars": num("18"), "difficulty": difficulty}


def fetch_level(level_id: int, timeout_s: float = TIMEOUT_S) -> dict[str, Any] | None:
    """Ask GD's server. None if there's no such level; raises if it can't be asked."""
    data = urllib.parse.urlencode({
        "str": str(int(level_id)), "type": "0", "secret": GD_SECRET, "gameVersion": "22", "binaryVersion": "42",
    }).encode()
    # GD's own client sends no User-Agent, and the server refuses some that it doesn't expect.
    req = urllib.request.Request(
        GD_SERVER, data=data, headers={"User-Agent": "", "Content-Type": "application/x-www-form-urlencoded"}
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        text = resp.read(256 * 1024).decode("utf-8", errors="replace").strip()
    if not text:
        # GD's server sends nothing when it's overloaded: an error to retry later, not
        # "no such level" (that was cached for a day, so the difficulty never showed).
        raise OSError("empty answer from Geometry Dash's server")
    if text == "-1":
        return None
    info = parse_level(text)
    if info is None or info["id"] != int(level_id):
        return None   # a search result, not this level
    return info


class LevelLookup:
    """Background lookups with a cache file. `request` never blocks."""

    def __init__(self, data_dir: Path, fetch: Callable[[int], dict[str, Any] | None] = fetch_level) -> None:
        self._path = Path(data_dir) / CACHE_FILE
        self._fetch = fetch
        self._lock = threading.Lock()
        self._busy: set[int] = set()
        self._failed: dict[int, float] = {}
        self._cache: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save(self) -> None:
        try:
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._cache), encoding="utf-8")
            os.replace(tmp, self._path)
        except Exception:
            pass

    def cached(self, level_id: int) -> dict[str, Any] | None:
        """A fresh cached answer ({"found": bool, ...}), or None if it needs asking."""
        with self._lock:
            entry = self._cache.get(str(level_id))
        if not isinstance(entry, dict):
            return None
        # Rated means it has stars: an unrated level still shows a face (the players'
        # vote), and kept for 30 days its rating didn't show once it got one.
        try:
            rated = int(entry.get("stars") or 0) > 0
        except (TypeError, ValueError):
            rated = False
        fresh = RATED_FRESH_S if entry.get("found") and rated else UNRATED_FRESH_S
        return entry if time.time() - float(entry.get("at") or 0) < fresh else None

    def request(self, level_id: Any, on_result: Callable[[dict[str, Any]], None]) -> bool:
        """Look `level_id` up; `on_result(info)` runs (on another thread, or right away
        from the cache) only if the level was found. False if it wasn't looked up."""
        try:
            level_id = int(str(level_id).strip())
        except (TypeError, ValueError):
            return False
        if level_id < MIN_ONLINE_ID:
            return False
        if self._fetch is fetch_level and os.environ.get("GDQUIET_NO_ONLINE_API"):
            return False   # the tests: no real requests
        hit = self.cached(level_id)
        if hit is not None:
            if hit.get("found"):
                on_result(hit)
            return True
        with self._lock:
            if level_id in self._busy or time.monotonic() - self._failed.get(level_id, -1e9) < FAILED_RETRY_S:
                return False
            self._busy.add(level_id)
        threading.Thread(target=self._run, args=(level_id, on_result), daemon=True).start()
        return True

    def _run(self, level_id: int, on_result: Callable[[dict[str, Any]], None]) -> None:
        try:
            info = self._fetch(level_id)
        except Exception as exc:
            with self._lock:
                self._failed[level_id] = time.monotonic()
                self._busy.discard(level_id)
            try:
                from diagnostics import log

                log().info("Couldn't look up level %s online: %s", level_id, exc)
            except Exception:
                pass
            return
        entry = {"found": info is not None, "at": time.time(), **(info or {})}
        with self._lock:
            self._cache[str(level_id)] = entry
            if len(self._cache) > MAX_CACHED:
                # Oldest first: one entry per level ID ever seen made it grow forever.
                for old in sorted(self._cache, key=lambda k: float((self._cache[k] or {}).get("at") or 0))[: len(self._cache) - MAX_CACHED]:
                    self._cache.pop(old, None)
            self._busy.discard(level_id)
            self._save()
        if info is not None:
            try:
                on_result(entry)
            except Exception:
                pass

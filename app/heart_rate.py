"""Heart rate (the "Heart rate" tab, beta): over Bluetooth, or from Pulsoid.

Bluetooth (free): GD Quiet connects straight to the heart-rate monitor (chest
straps and watches that broadcast heart rate use the standard Bluetooth Heart
Rate service). Pulsoid (pulsoid.net) relays a monitor's readings, but only lets
other apps read them on its BRO plan. Either way GD Quiet reads the
player's latest BPM about once a second, and
keeps every reading on this PC only, with the level and % being played at
the time (heart_rate.db in GD Quiet's app data folder). From that it shows
live BPM, BPM over the last minutes, and per level: average and peak BPM
during attempts, BPM at deaths, and BPM by % ("where your heart races").

Nothing leaves the PC except the requests to Pulsoid itself, unless the
player clicks "Save online" (a summary, see summary_for_upload).

Docs: https://docs.pulsoid.net/
  latest BPM   GET  https://dev.pulsoid.net/api/v1/data/heart_rate/latest   (Bearer token; 412 = no data)
  validate     GET  https://dev.pulsoid.net/api/v1/token/validate
  device flow  POST https://pulsoid.net/oauth2/device_authorization, then POST https://pulsoid.net/oauth2/token
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

API = "https://dev.pulsoid.net/api/v1"
LATEST_URL = f"{API}/data/heart_rate/latest"
VALIDATE_URL = f"{API}/token/validate"
DEVICE_URL = "https://pulsoid.net/oauth2/device_authorization"
TOKEN_URL = "https://pulsoid.net/oauth2/token"
KEYS_PAGE = "https://pulsoid.net/ui/keys"
SCOPE = "data:heart_rate:read"
# GD Quiet's Pulsoid API client (pulsoid.net/ui/api-clients): public by design (the
# device flow needs no secret, and the client secret must never be in the app).
# "Connect with Pulsoid" uses it; pasting a token (a Pulsoid BRO feature) still works.
CLIENT_ID = os.environ.get("GDQUIET_PULSOID_CLIENT_ID", "84b8ca7b-f064-4525-bb0a-3a4307fc7a6b")

POLL_S = 1.0                 # Pulsoid's docs: once per 500 ms is reasonable; once a second is plenty
READER_POLL_S = 0.25         # how often a Bluetooth monitor's or widget's latest reading is picked up
STORE_EVERY_S = 1.0          # readings are saved at most once a second (shown on screen as they come)
STALE_S = 8.0                # a reading older than this: the monitor isn't sending
KEEP_DAYS = 60               # readings kept on this PC
TIMEOUT_S = 6.0
DB_FILE = "heart_rate.db"
MIN_BPM, MAX_BPM = 25, 250   # anything outside is a sensor glitch


class PulsoidError(Exception):
    """Something the player can act on (bad token, no data, offline)."""

    def __init__(self, message: str, auth: bool = False) -> None:
        super().__init__(message)
        self.auth = auth   # the token is wrong or was revoked: reconnect


def _request(url: str, token: str = "", data: dict[str, str] | None = None, timeout: float = TIMEOUT_S) -> tuple[int, Any]:
    headers = {"Accept": "application/json", "User-Agent": "GDQuiet"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    if body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw.decode("utf-8")) if raw else None)
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
        except Exception:
            payload = None
        return exc.code, payload


def latest_bpm(token: str) -> tuple[int, float] | None:
    """(bpm, measured_at unix seconds), or None when Pulsoid has no reading. Raises PulsoidError."""
    try:
        status, payload = _request(LATEST_URL, token)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise PulsoidError(f"Can't reach Pulsoid ({exc}).") from exc
    if status == 412:
        return None   # "User doesn't have any heart rate data": no monitor sending
    if status in (401, 403):
        raise PulsoidError("Pulsoid didn't accept the token. Connect again.", auth=True)
    if status != 200 or not isinstance(payload, dict):
        raise PulsoidError(f"Pulsoid answered {status}.")
    data = payload.get("data")
    value = data.get("heart_rate") if isinstance(data, dict) else None
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        bpm = int(round(float(value)))
        measured = float(payload.get("measured_at") or 0) / 1000.0
    except (TypeError, ValueError):
        return None
    if not MIN_BPM <= bpm <= MAX_BPM:
        return None
    return bpm, measured


def validate_token(token: str) -> dict[str, Any]:
    """Pulsoid's token info. Raises PulsoidError if it can't read heart rate."""
    try:
        status, payload = _request(VALIDATE_URL, token)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise PulsoidError(f"Can't reach Pulsoid ({exc}).") from exc
    if status in (401, 403) or status != 200 or not isinstance(payload, dict):
        raise PulsoidError("That token wasn't accepted by Pulsoid. Check it and try again.", auth=True)
    scopes = payload.get("scopes") or []
    if SCOPE not in scopes:
        raise PulsoidError(f"That token can't read heart rate. Create one with the {SCOPE} scope.", auth=True)
    return payload


# ---------------------------------------------------------------------------
# "Connect with Pulsoid" (OAuth device flow; needs CLIENT_ID)
# ---------------------------------------------------------------------------


class DeviceLogin:
    """The player opens Pulsoid's page and approves; this polls until it's done."""

    def __init__(self, client_id: str = CLIENT_ID) -> None:
        self.client_id = client_id
        self.status = "idle"        # idle | waiting | done | failed
        self.message = ""
        self.url = ""
        self.user_code = ""
        self.token = ""
        self._cancel = threading.Event()

    def start(self, on_done: Callable[[str], None]) -> None:
        if not self.client_id:
            self.status, self.message = "failed", "Connecting through Pulsoid isn't set up in this version. Paste a token instead."
            return
        try:
            status, payload = _request(DEVICE_URL, data={"client_id": self.client_id, "scope": SCOPE})
        except (urllib.error.URLError, OSError, ValueError) as exc:
            self.status, self.message = "failed", f"Can't reach Pulsoid ({exc})."
            return
        if status != 200 or not isinstance(payload, dict) or not payload.get("device_code"):
            self.status, self.message = "failed", f"Pulsoid answered {status}."
            return
        self.url = str(payload.get("verification_uri_complete") or payload.get("verification_uri") or "")
        self.user_code = str(payload.get("user_code") or "")
        self.status, self.message = "waiting", "Approve GD Quiet on Pulsoid's page in your browser."
        device_code = str(payload["device_code"])
        interval = max(2.0, float(payload.get("interval") or 3))   # raised by "slow_down" answers
        ends = time.monotonic() + float(payload.get("expires_in") or 600)

        def poll() -> None:
            nonlocal interval
            while not self._cancel.is_set() and time.monotonic() < ends:
                self._cancel.wait(interval)
                try:
                    st, tok = _request(TOKEN_URL, data={
                        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                        "device_code": device_code, "client_id": self.client_id,
                    })
                except (urllib.error.URLError, OSError, ValueError):
                    continue
                if st == 200 and isinstance(tok, dict) and tok.get("access_token"):
                    self.token = str(tok["access_token"])
                    self.status, self.message = "done", "Connected to Pulsoid."
                    on_done(self.token)
                    return
                error = str((tok or {}).get("error") or "") if isinstance(tok, dict) else ""
                if error == "slow_down":
                    interval += 5.0   # RFC 8628: ask less often, and keep waiting
                    continue
                if error and error != "authorization_pending":
                    self.status, self.message = "failed", (
                        "Not approved on Pulsoid." if error in ("access_denied", "invalid_grant")
                        else "The Pulsoid link expired. Try again." if error == "expired_token"
                        else f"Pulsoid said: {error}. Try again.")
                    return
            if self.status == "waiting":
                self.status, self.message = "failed", "The Pulsoid link expired. Try again."

        threading.Thread(target=poll, daemon=True, name="GDQuiet-PulsoidLogin").start()

    def cancel(self) -> None:
        self._cancel.set()
        if self.status == "waiting":
            self.status, self.message = "idle", ""


# ---------------------------------------------------------------------------
# Bluetooth (free: straight from the monitor)
# ---------------------------------------------------------------------------

HR_SERVICE = "0000180d-0000-1000-8000-00805f9b34fb"        # Bluetooth Heart Rate service
HR_MEASUREMENT = "00002a37-0000-1000-8000-00805f9b34fb"    # its Heart Rate Measurement characteristic


def parse_hr_measurement(data: bytes | bytearray) -> int | None:
    """BPM from a Heart Rate Measurement notification (bit 0 of the flags: 16-bit value)."""
    if not data or len(data) < 2:
        return None
    if data[0] & 0x01:
        if len(data) < 3:
            return None
        bpm = int.from_bytes(bytes(data[1:3]), "little")
    else:
        bpm = int(data[1])
    return bpm if MIN_BPM <= bpm <= MAX_BPM else None


def scan_heart_monitors(timeout_s: float = 6.0) -> list[dict[str, Any]]:
    """Nearby Bluetooth devices broadcasting heart rate: [{"address", "name", "rssi"}], strongest first."""
    import asyncio

    from bleak import BleakScanner

    async def scan() -> list[dict[str, Any]]:
        found = await BleakScanner.discover(timeout=timeout_s, return_adv=True)
        out = []
        for device, adv in found.values():
            uuids = [u.lower() for u in (adv.service_uuids or [])]
            if HR_SERVICE not in uuids:
                continue
            out.append({"address": device.address, "name": adv.local_name or device.name or "Heart-rate monitor",
                        "rssi": adv.rssi})
        return sorted(out, key=lambda d: -(d["rssi"] or -999))

    return asyncio.run(scan())


class BluetoothHeartRate:
    """A connection to one monitor, kept up on its own thread (reconnects when it drops)."""

    RETRY_MAX_S = 30.0

    def __init__(self, address: str) -> None:
        self.address = address
        self.bpm: int | None = None
        self.measured_at = 0.0
        self.status = "connecting"      # connecting | live | lost
        self.message = "Connecting to your heart-rate monitor..."
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="GDQuiet-HeartRateBT")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def latest(self) -> tuple[int, float] | None:
        return (self.bpm, self.measured_at) if self.bpm is not None else None

    def _on_data(self, _sender: Any, data: bytearray) -> None:
        bpm = parse_hr_measurement(data)
        if bpm is not None:
            self.bpm, self.measured_at = bpm, time.time()
            self.status, self.message = "live", ""

    def _run(self) -> None:
        import asyncio

        asyncio.run(self._keep_connected())

    async def _keep_connected(self) -> None:
        import asyncio

        from bleak import BleakClient

        wait = 2.0
        while not self._stop.is_set():
            try:
                async with BleakClient(self.address, timeout=15.0) as client:
                    await client.start_notify(HR_MEASUREMENT, self._on_data)
                    self.status, self.message = "connecting", "Connected. Waiting for your heart rate..."
                    wait = 2.0
                    while not self._stop.is_set() and client.is_connected:
                        await asyncio.sleep(0.5)
            except Exception as exc:
                self.status = "lost"
                self.message = ("Can't reach your heart-rate monitor: is it on, nearby, and not connected to "
                                f"another app or phone? ({type(exc).__name__})")
            if self._stop.is_set():
                return
            if self.status == "live":
                self.status, self.message = "lost", "Your heart-rate monitor disconnected. Reconnecting..."
            await asyncio.sleep(wait)
            wait = min(self.RETRY_MAX_S, wait * 2)


# ---------------------------------------------------------------------------
# A heart-rate widget link (the kind added to OBS as a browser source)
# ---------------------------------------------------------------------------

# Finds the heart rate a widget page is showing: the biggest visible number from
# 30 to 250 (alone, or followed by "bpm"), looking inside shadow DOMs and same-site
# frames too. A number much smaller than the page's biggest text (a "max 140" in
# the corner while the main number shows "--") doesn't count. Numbers drawn on a
# canvas can't be read.
#
# It runs 4 times a second, so the element found is remembered: most reads only look
# at that one element, and the whole page is searched again every 8th read (2 s) or
# as soon as that element stops showing a heart rate.
WIDGET_READ_JS = r"""
(function () {
  var best = null, bestSize = -1, biggest = 0, bestEl = null;
  function shown(el) {
    for (var e = el; e && e.nodeType === 1; e = e.parentElement) {
      var s = getComputedStyle(e);
      if (s.display === "none" || s.visibility === "hidden" || parseFloat(s.opacity) === 0) return false;
    }
    return true;
  }
  function own(el) {
    var t = "";
    for (var n = el.firstChild; n; n = n.nextSibling) if (n.nodeType === 3) t += n.nodeValue;
    return t.trim();
  }
  function visit(root, depth) {
    if (!root || depth > 4) return;
    var all = root.querySelectorAll("*");
    for (var i = 0; i < all.length && i < 5000; i++) {
      var el = all[i];
      if (el.shadowRoot) visit(el.shadowRoot, depth + 1);
      if (el.tagName === "IFRAME") { try { visit(el.contentDocument, depth + 1); } catch (e) {} }
      var text = own(el);
      if (!text) continue;
      var m = /^(\d{2,3})(\s*bpm)?$/i.exec(text);
      if (!m) {
        if (/[0-9-]/.test(text) && text.length <= 8 && shown(el)) biggest = Math.max(biggest, parseFloat(getComputedStyle(el).fontSize) || 0);
        continue;
      }
      var v = parseInt(m[1], 10);
      if (v < 30 || v > 250 || !shown(el)) continue;
      var size = parseFloat(getComputedStyle(el).fontSize) || 0;
      if (size > bestSize) { best = v; bestSize = size; bestEl = el; }
    }
  }
  var n = (window.__gdqHrReads = (window.__gdqHrReads || 0) + 1);
  var known = window.__gdqHrEl;
  if (known && n % 8 !== 0 && known.isConnected) {
    var km = /^(\d{2,3})(\s*bpm)?$/i.exec(own(known));
    if (km) {
      var kv = parseInt(km[1], 10);
      if (kv >= 30 && kv <= 250 && shown(known)) return kv;
    }
  }
  visit(document, 0);
  var found = best !== null && bestSize >= biggest * 0.6 ? best : null;
  window.__gdqHrEl = found === null ? null : bestEl;
  return found;
})()
"""

WIDGET_HOSTS_HINT = "Pulsoid, HypeRate, Stromno and other heart-rate widgets"


def check_widget_url(url: str) -> str:
    """The cleaned-up link, or raises ValueError with a message for the player."""
    url = str(url or "").strip()
    if not url:
        raise ValueError("Paste your heart-rate widget link.")
    if "://" not in url:
        url = "https://" + url
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or "." not in parts.hostname:
        raise ValueError("That doesn't look like a widget link: it should start with https://")
    host = parts.hostname.lower()
    if host in ("localhost",) or host.endswith(".local") or host.replace(".", "").isdigit():
        raise ValueError("Use the widget's web link (https://...), not a local address.")
    return urllib.parse.urlunsplit(parts)


class NotReady(RuntimeError):
    """`open_page` can't open pages yet (GD Quiet's window is still starting): try again soon."""


class WidgetHeartRate:
    """Reads the heart rate off a widget page, the way OBS shows it: the page is
    opened in a hidden window and the number it shows is read once a second.

    `open_page(url)` returns a page with `evaluate(js)` and `close()` (in the app:
    a hidden pywebview window with no access to GD Quiet).
    """

    READ_S = 0.25            # the page is read 4 times a second (was once: up to 2 s behind)
    RELOAD_AFTER_S = 90.0     # nothing shown for this long: reload the page
    NO_DATA_AFTER_S = 15.0

    def __init__(self, url: str, open_page: Callable[[str], Any] | None) -> None:
        self.address = url
        self.bpm: int | None = None
        self.measured_at = 0.0
        self.status = "connecting"      # connecting | live | lost
        self.message = "Opening your widget link..."
        self._open_page = open_page
        self._page: Any = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="GDQuiet-HeartRateWidget")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._close_page()

    def latest(self) -> tuple[int, float] | None:
        return (self.bpm, self.measured_at) if self.bpm is not None else None

    def _close_page(self) -> None:
        with self._lock:
            page, self._page = self._page, None
        if page is not None:
            try:
                page.close()
            except Exception:
                pass

    def _run(self) -> None:
        wait = 2.0
        while not self._stop.is_set():
            if self._open_page is None:
                self.status, self.message = "lost", "Widget links can't be read here."
                return
            try:
                page = self._open_page(self.address)
            except NotReady:
                # Not an error: GD Quiet's own window isn't up yet. No backoff, so the
                # widget opens as soon as it is (it waited up to 30 s, saying it failed).
                self.status, self.message = "connecting", "Opening your widget link..."
                self._stop.wait(1.0)
                continue
            except Exception as exc:
                self.status, self.message = "lost", f"Couldn't open your widget link ({exc})."
                self._stop.wait(wait)
                wait = min(30.0, wait * 2)
                continue
            with self._lock:
                if self._stop.is_set():
                    try:
                        page.close()
                    except Exception:
                        pass
                    return
                self._page = page
            wait = 2.0
            self._read(page)
            self._close_page()
            if not self._stop.is_set():
                self.status = "connecting"
                self.message = "Your widget stopped showing a heart rate. Reloading it..."
                self._stop.wait(1.0)

    def _read(self, page: Any) -> None:
        """Read until the page stops showing a heart rate for RELOAD_AFTER_S (or errors)."""
        opened = last_seen = time.time()
        errors = 0
        while not self._stop.is_set():
            try:
                value = page.evaluate(WIDGET_READ_JS)
                errors = 0
            except Exception:
                errors += 1
                if errors >= 5:
                    return
                value = None
            now = time.time()
            bpm = value if isinstance(value, int) and not isinstance(value, bool) else None
            if bpm is None and isinstance(value, float) and value.is_integer():
                bpm = int(value)
            if bpm is not None and 30 <= bpm <= 250:
                self.bpm, self.measured_at = bpm, now
                self.status, self.message = "live", ""
                last_seen = now
            elif now - last_seen > self.NO_DATA_AFTER_S:
                self.status = "connecting" if self.bpm is None and now - opened < self.RELOAD_AFTER_S else "lost"
                self.message = ("Your widget isn't showing a heart rate. Is your monitor on and sending to it? "
                                "Check the link shows your heart rate in a browser.")
            if now - last_seen > self.RELOAD_AFTER_S:
                return
            self._stop.wait(self.READ_S)


# ---------------------------------------------------------------------------
# Storage (this PC only)
# ---------------------------------------------------------------------------


class HeartRateStore:
    """Readings and attempt summaries in an SQLite file. Thread-safe."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None

    def _conn(self) -> sqlite3.Connection:
        if self._db is None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(self._path), check_same_thread=False, timeout=5.0)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                "CREATE TABLE IF NOT EXISTS samples (t REAL NOT NULL, bpm INTEGER NOT NULL, level TEXT NOT NULL,"
                " pct REAL, playing INTEGER NOT NULL)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS samples_t ON samples (t)")
            db.execute("CREATE INDEX IF NOT EXISTS samples_level ON samples (level, t)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, level TEXT NOT NULL,"
                " name TEXT NOT NULL, started REAL NOT NULL, ended REAL NOT NULL, start_pct REAL, peak_pct REAL,"
                " full INTEGER, completed INTEGER NOT NULL, avg_bpm REAL, max_bpm INTEGER, end_bpm INTEGER, readings INTEGER)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS attempts_level ON attempts (level, ended)")
            self._db = db
        return self._db

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def add_sample(self, t: float, bpm: int, level: str, pct: float | None, playing: bool) -> None:
        with self._lock:
            db = self._conn()
            db.execute("INSERT INTO samples (t, bpm, level, pct, playing) VALUES (?, ?, ?, ?, ?)",
                       (t, int(bpm), level or "", pct, 1 if playing else 0))
            db.commit()

    def add_attempt(self, level: str, name: str, started: float, ended: float, start_pct: float | None,
                    peak_pct: float, full: bool | None, completed: bool) -> dict[str, Any] | None:
        """Summarize the readings during an attempt (from `started` to `ended`, unix
        seconds) and store it. None if there were no readings."""
        with self._lock:
            db = self._conn()
            row = db.execute(
                "SELECT AVG(bpm), MAX(bpm), COUNT(*) FROM samples WHERE t >= ? AND t <= ?", (started, ended + 1.5)
            ).fetchone()
            if not row or not row[2]:
                return None
            end = db.execute("SELECT bpm FROM samples WHERE t <= ? ORDER BY t DESC LIMIT 1", (ended + 1.5,)).fetchone()
            values = (level, name or level, started, ended, start_pct, peak_pct, None if full is None else int(full),
                      int(completed), round(float(row[0]), 1), int(row[1]), int(end[0]) if end else None, int(row[2]))
            db.execute(
                "INSERT INTO attempts (level, name, started, ended, start_pct, peak_pct, full, completed, avg_bpm,"
                " max_bpm, end_bpm, readings) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", values,
            )
            db.commit()
        return {"avg_bpm": values[8], "max_bpm": values[9], "end_bpm": values[10], "readings": values[11]}

    def prune(self, now: float | None = None) -> None:
        cutoff = (time.time() if now is None else now) - KEEP_DAYS * 86400
        with self._lock:
            db = self._conn()
            db.execute("DELETE FROM samples WHERE t < ?", (cutoff,))
            db.execute("DELETE FROM attempts WHERE ended < ?", (cutoff,))   # the terms say 60 days for all of it
            db.commit()

    def delete_all(self) -> None:
        with self._lock:
            db = self._conn()
            db.execute("DELETE FROM samples")
            db.execute("DELETE FROM attempts")
            db.commit()
            db.execute("VACUUM")

    # ---- what the tab shows ----

    def recent(self, seconds: float = 600.0, now: float | None = None) -> list[list[float]]:
        """[[seconds ago (negative), bpm, playing], ...] for the live chart."""
        now = time.time() if now is None else now
        with self._lock:
            rows = self._conn().execute(
                "SELECT t, bpm, playing FROM samples WHERE t >= ? ORDER BY t", (now - seconds,)
            ).fetchall()
        return [[round(t - now, 1), bpm, playing] for t, bpm, playing in rows]

    def session(self, since: float) -> dict[str, Any]:
        with self._lock:
            row = self._conn().execute(
                "SELECT AVG(bpm), MAX(bpm), MIN(bpm), COUNT(*),"
                " AVG(CASE WHEN playing = 1 THEN bpm END), AVG(CASE WHEN playing = 0 THEN bpm END)"
                " FROM samples WHERE t >= ?", (since,),
            ).fetchone()
        avg, mx, mn, n, play, rest = row or (None, None, None, 0, None, None)
        r = lambda v: round(v, 1) if isinstance(v, (int, float)) else None  # noqa: E731
        return {"avg": r(avg), "max": mx, "min": mn, "readings": n or 0, "playing_avg": r(play), "menus_avg": r(rest)}

    def levels(self) -> list[dict[str, Any]]:
        """Per level: attempts with readings, average / peak BPM in attempts, BPM at deaths.
        The best % only counts runs from the start (a start position's 100% isn't a best)."""
        with self._lock:
            rows = self._conn().execute(
                # The name of the latest attempt that had one (MAX(name) picked "id:123",
                # stored while the name wasn't known yet, over "Bloodbath").
                "SELECT level, COALESCE((SELECT a2.name FROM attempts a2 WHERE a2.level = attempts.level"
                " AND a2.name != a2.level ORDER BY a2.ended DESC LIMIT 1), MAX(name)), COUNT(*), AVG(avg_bpm), MAX(max_bpm),"
                " AVG(CASE WHEN completed = 0 THEN end_bpm END), MAX(ended), MAX(CASE WHEN full = 1 THEN peak_pct END)"
                " FROM attempts GROUP BY level ORDER BY MAX(ended) DESC"
            ).fetchall()
        return [
            {"key": k, "name": n, "attempts": c, "avg_bpm": round(a, 1) if a is not None else None, "max_bpm": m,
             "death_bpm": round(d, 1) if d is not None else None, "last": int(last), "best_pct": bp}
            for k, n, c, a, m, d, last, bp in rows
        ]

    def level_detail(self, level: str, bucket: float = 5.0) -> dict[str, Any]:
        """BPM by % (average while at that part of the level) and the latest attempts."""
        with self._lock:
            db = self._conn()
            by_pct = db.execute(
                # 100% goes in the last group (it was a group of its own that nothing
                # drew: the moment you beat the level was left out).
                "SELECT MIN(CAST(pct / ? AS INTEGER), CAST(99.9999 / ? AS INTEGER)) AS b, AVG(bpm), MAX(bpm), COUNT(*)"
                " FROM samples WHERE level = ? AND playing = 1 AND pct IS NOT NULL AND pct >= 0 AND pct <= 100"
                " GROUP BY b ORDER BY b", (bucket, bucket, level),
            ).fetchall()
            attempts = db.execute(
                "SELECT ended, start_pct, peak_pct, completed, avg_bpm, max_bpm, end_bpm FROM attempts"
                " WHERE level = ? ORDER BY ended DESC LIMIT 25", (level,),
            ).fetchall()
        return {
            "bucket": bucket,
            "by_pct": [{"from": b * bucket, "to": min(100.0, (b + 1) * bucket), "avg": round(a, 1), "max": m, "readings": n}
                       for b, a, m, n in by_pct if n >= 3],
            "attempts": [{"ended": int(e), "start_pct": s, "peak_pct": p, "completed": bool(c), "avg_bpm": a, "max_bpm": m,
                          "end_bpm": eb} for e, s, p, c, a, m, eb in attempts],
        }

    # ---- history (the History part of the tab) ----

    def timeline(self, seconds: float, now: float | None = None, points: int = 360) -> list[list[Any]]:
        """[[seconds ago (negative), average BPM in levels, average BPM in menus, peak BPM], ...]
        over `seconds`, in at most `points` steps (an average is None if there was none of it)."""
        now = time.time() if now is None else now
        step = max(1.0, seconds / points)
        with self._lock:
            rows = self._conn().execute(
                "SELECT CAST((t - ?) / ? AS INTEGER) AS b, AVG(CASE WHEN playing = 1 THEN bpm END),"
                " AVG(CASE WHEN playing = 0 THEN bpm END), MAX(bpm) FROM samples WHERE t >= ? GROUP BY b ORDER BY b",
                (now - seconds, step, now - seconds),
            ).fetchall()
        r = lambda v: round(v, 1) if v is not None else None  # noqa: E731
        return [[round(b * step - seconds + step / 2, 1), r(lvl), r(menu), mx] for b, lvl, menu, mx in rows]

    def overview(self) -> dict[str, Any]:
        """Totals over everything kept (60 days). Readings are stored about once a second."""
        with self._lock:
            db = self._conn()
            s = db.execute(
                "SELECT COUNT(*), SUM(playing), AVG(CASE WHEN playing = 1 THEN bpm END),"
                " AVG(CASE WHEN playing = 0 THEN bpm END), MIN(t) FROM samples"
            ).fetchone()
            a = db.execute(
                "SELECT COUNT(*), SUM(completed), COUNT(DISTINCT level), COUNT(DISTINCT CASE WHEN completed = 1 THEN level END)"
                " FROM attempts"
            ).fetchone()
            top = db.execute("SELECT bpm, t, level FROM samples ORDER BY bpm DESC, t DESC LIMIT 1").fetchone()
            name = None
            if top and top[2]:
                row = db.execute("SELECT name FROM attempts WHERE level = ? AND name != level ORDER BY ended DESC LIMIT 1",
                                 (top[2],)).fetchone()
                name = row[0] if row else None
        n, playing, play_avg, menu_avg, first = s or (0, 0, None, None, None)
        r = lambda v: round(v, 1) if isinstance(v, (int, float)) else None  # noqa: E731
        return {
            "minutes": round((n or 0) / 60, 1), "level_minutes": round((playing or 0) / 60, 1),
            "playing_avg": r(play_avg), "menus_avg": r(menu_avg), "since": int(first) if first else None,
            "attempts": a[0] if a else 0, "completions": int(a[1] or 0) if a else 0,
            "levels": a[2] if a else 0, "levels_beaten": a[3] if a else 0,
            "top": {"bpm": top[0], "at": int(top[1]), "level": name or (top[2] or None)} if top else None,
        }

    def daily(self, days: int = 30, now: float | None = None) -> list[dict[str, Any]]:
        """Per day (this PC's time zone), the last `days` days: BPM in levels, minutes played."""
        now = time.time() if now is None else now
        with self._lock:
            rows = self._conn().execute(
                "SELECT date(t, 'unixepoch', 'localtime') AS d, AVG(CASE WHEN playing = 1 THEN bpm END),"
                " MAX(CASE WHEN playing = 1 THEN bpm END), SUM(playing), COUNT(*) FROM samples WHERE t >= ?"
                " GROUP BY d ORDER BY d", (now - days * 86400,),
            ).fetchall()
            att = dict(self._conn().execute(
                "SELECT date(ended, 'unixepoch', 'localtime') AS d, COUNT(*) FROM attempts WHERE ended >= ? GROUP BY d",
                (now - days * 86400,),
            ).fetchall())
        return [{"day": d, "avg": round(a, 1) if a is not None else None, "max": m,
                 "level_minutes": round((p or 0) / 60, 1), "menu_minutes": round(((n or 0) - (p or 0)) / 60, 1),
                 "attempts": att.get(d, 0)} for d, a, m, p, n in rows]

    def histogram(self, width: int = 5) -> list[dict[str, Any]]:
        """Minutes at each heart rate (`width`-BPM steps), in levels and in menus."""
        with self._lock:
            rows = self._conn().execute(
                "SELECT CAST(bpm / ? AS INTEGER) AS b, SUM(playing), COUNT(*) FROM samples GROUP BY b ORDER BY b", (width,),
            ).fetchall()
        return [{"from": b * width, "to": b * width + width, "level_minutes": round((p or 0) / 60, 2),
                 "menu_minutes": round(((n or 0) - (p or 0)) / 60, 2)} for b, p, n in rows]

    def attempt_series(self, level: str, limit: int = 400) -> dict[str, Any]:
        """Every attempt at a level, oldest first, and its totals."""
        with self._lock:
            db = self._conn()
            rows = db.execute(
                "SELECT ended, start_pct, peak_pct, completed, avg_bpm, max_bpm, end_bpm, full FROM"
                " (SELECT * FROM attempts WHERE level = ? ORDER BY ended DESC LIMIT ?) ORDER BY ended", (level, limit),
            ).fetchall()
            t = db.execute(
                "SELECT COUNT(*), SUM(completed), MAX(CASE WHEN full = 1 THEN peak_pct END), AVG(avg_bpm), MAX(max_bpm),"
                " AVG(CASE WHEN completed = 0 THEN end_bpm END), AVG(CASE WHEN completed = 1 THEN end_bpm END),"
                " SUM(ended - started) FROM attempts WHERE level = ?", (level,),
            ).fetchone()
        r = lambda v: round(v, 1) if isinstance(v, (int, float)) else None  # noqa: E731
        return {
            "attempts": [{"ended": int(e), "start_pct": s, "peak_pct": p, "completed": bool(c), "avg_bpm": a,
                          "max_bpm": m, "end_bpm": eb, "full": None if f is None else bool(f)}
                         for e, s, p, c, a, m, eb, f in rows],
            "totals": {"attempts": t[0] or 0, "completions": int(t[1] or 0), "best_pct": t[2], "avg_bpm": r(t[3]),
                       "max_bpm": t[4], "death_bpm": r(t[5]), "complete_bpm": r(t[6]),
                       "minutes": round((t[7] or 0) / 60, 1)} if t else {},
        }

    def summary_for_upload(self) -> dict[str, Any]:
        """What "Save online" sends: per-level summaries and BPM by %, no raw readings."""
        out = []
        for lv in self.levels()[:100]:
            detail = self.level_detail(lv["key"], bucket=10.0)
            out.append({**{k: lv[k] for k in ("name", "attempts", "avg_bpm", "max_bpm", "death_bpm", "best_pct")},
                        "by_pct": [{k: b[k] for k in ("from", "avg", "max")} for b in detail["by_pct"]]})
        return {"levels": out, "saved_at": int(time.time())}


# ---------------------------------------------------------------------------
# Live reading
# ---------------------------------------------------------------------------


class HeartRateMonitor:
    """Reads the heart rate in the background while it's switched on.

    `get_source()` returns ("bluetooth", device address), ("widget", link),
    ("pulsoid", token) or ("", "") for none. `open_page` opens a widget link (see
    WidgetHeartRate). `get_context()` returns (level key, level name, % or None,
    playing) for each reading, so it can be stored against what was happening.
    """

    def __init__(self, store: HeartRateStore, get_source: Callable[[], tuple[str, str]], is_on: Callable[[], bool],
                 get_context: Callable[[], tuple[str, str, float | None, bool]],
                 log: Callable[..., Any] | None = None, open_page: Callable[[str], Any] | None = None) -> None:
        self.store = store
        self._get_source = get_source
        self._open_page = open_page
        self._ble: Any = None              # a BluetoothHeartRate or WidgetHeartRate
        self._ble_kind = ""
        self._is_on = is_on
        self._get_context = get_context
        self._log = log
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.bpm: int | None = None
        self.measured_at = 0.0       # unix seconds of the last reading
        self.status = "off"          # off | connecting | live | no_data | error | auth
        self.message = ""
        self.started_at = time.time()
        self._pruned_at = 0.0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="GDQuiet-HeartRate")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._close_ble()

    def _close_ble(self) -> None:
        if self._ble is not None:
            self._ble.stop()
            self._ble = None

    def _reader(self, source: str, address: str) -> Any:
        """The live connection for a Bluetooth monitor or a widget link."""
        if self._stop.is_set():
            return None   # stopping: never open a new one (a widget window would keep GD Quiet from exiting)
        if self._ble is None or self._ble.address != address or self._ble_kind != source:
            self._close_ble()
            self._ble = BluetoothHeartRate(address) if source == "bluetooth" else WidgetHeartRate(address, self._open_page)
            self._ble_kind = source
        return self._ble

    @property
    def live_bpm(self) -> int | None:
        """The BPM if the reading is fresh, else None."""
        return self.bpm if self.bpm is not None and time.time() - self.measured_at <= STALE_S else None

    def _note(self, msg: str, *args: Any) -> None:
        if self._log is not None:
            try:
                self._log(msg, *args)
            except Exception:
                pass

    def _loop(self) -> None:
        try:
            self._run_loop()
        finally:
            # stop() can close the reader while this loop is mid-way through opening
            # another: close whatever is left once the loop is done.
            self._close_ble()

    def _run_loop(self) -> None:
        backoff = POLL_S
        last_measured = 0.0
        # Pulsoid's measured_at is Pulsoid's clock. Compared with this PC's (off by more
        # than STALE_S on many PCs) every reading looked old, or old ones looked new; and
        # readings stored at Pulsoid's time missed the attempts timed on this PC. A reading
        # counts as new when measured_at changes, and is timed when it arrives here.
        pulsoid_seen = 0.0     # this PC's time when measured_at last changed (0: not yet)
        last_stored = 0.0      # when a Bluetooth or widget reading was last saved
        last_source = ""
        while not self._stop.is_set():
            if time.time() - self._pruned_at > 3600:
                # Also while it's switched off: readings older than 60 days go either way.
                self._pruned_at = time.time()
                try:
                    self.store.prune()
                except Exception:
                    pass
            source, value = self._get_source() if self._is_on() else ("", "")
            if source != last_source:
                # Each source has its own clock: carried over, Pulsoid's first (old)
                # reading after Bluetooth counted as new and showed live, and a
                # Pulsoid time ahead of this PC's held back Bluetooth's readings.
                last_source = source
                last_measured = pulsoid_seen = last_stored = 0.0
            if source not in ("bluetooth", "widget"):
                self._close_ble()
            if not value:
                self.status, self.message, self.bpm = "off", "", None
                self._stop.wait(1.0)
                continue
            if self.status == "off":
                self.status = "connecting"
            if source in ("bluetooth", "widget"):
                ble = self._reader(source, value)
                if ble is None:
                    break
                reading = ble.latest()
                fresh = reading is not None and time.time() - reading[1] <= STALE_S
                self.status = "live" if fresh else ("no_data" if ble.status == "live" else ble.status)
                self.message = "" if fresh else (ble.message or "No reading from your heart-rate monitor for a while.")
                if reading is not None:
                    self.bpm, self.measured_at = reading
                if fresh and reading is not None and reading[1] > last_measured                         and reading[1] - last_stored >= STORE_EVERY_S:
                    last_measured = last_stored = reading[1]
                    try:
                        level, _name, pct, playing = self._get_context()
                        self.store.add_sample(reading[1], reading[0], level, pct, playing)
                    except Exception as exc:
                        self._note("Heart rate: couldn't store a reading: %s", exc)
                self._stop.wait(READER_POLL_S)
                continue
            token = value
            try:
                reading = latest_bpm(token)
            except PulsoidError as exc:
                if exc.auth:
                    if self.status != "auth":
                        self._note("Heart rate: %s", exc)
                    self.status, self.message, self.bpm = "auth", str(exc), None
                    self._stop.wait(30.0)   # a bad token stays bad: don't hammer Pulsoid
                    continue
                if self.status != "error":
                    self._note("Heart rate: %s", exc)
                self.status, self.message = "error", str(exc)
                backoff = min(30.0, backoff * 2)
                self._stop.wait(backoff)
                continue
            backoff = POLL_S
            if reading is None:
                self.status, self.message = "no_data", "Pulsoid has no heart rate right now: is your monitor on and sending?"
            else:
                bpm, measured = reading
                now = time.time()
                changed = measured != last_measured
                first = last_measured == 0.0
                last_measured = measured
                if changed and not first:
                    pulsoid_seen = now   # a new reading (the first one seen may be old: wait for a change)
                fresh = pulsoid_seen > 0 and now - pulsoid_seen <= STALE_S
                self.bpm, self.measured_at = bpm, pulsoid_seen   # 0 until a new reading: not shown as live
                self.status = "live" if fresh else ("connecting" if first or not pulsoid_seen else "no_data")
                self.message = "" if fresh else ("" if not pulsoid_seen else "No new reading from your monitor for a while.")
                if fresh and changed:
                    try:
                        level, _name, pct, playing = self._get_context()
                        self.store.add_sample(now, bpm, level, pct, playing)
                    except Exception as exc:
                        self._note("Heart rate: couldn't store a reading: %s", exc)
            self._stop.wait(POLL_S)

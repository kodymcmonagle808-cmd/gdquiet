"""Heart rate (beta): Bluetooth, OBS widget links and Pulsoid.

Methods of GDQuietWebApp (web_ui.py), kept in their own file by feature."""

from __future__ import annotations

import base64
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from typing import Any

import webview

import online_api
from app_helpers import AppPart
from diagnostics import log
from heart_rate import (
    CLIENT_ID as PULSOID_CLIENT_ID,
    DeviceLogin,
    KEYS_PAGE as PULSOID_KEYS_PAGE,
    NotReady,
    PulsoidError,
    check_widget_url,
    scan_heart_monitors,
    validate_token,
)
from updater import APP_VERSION


class HeartMixin(AppPart):
    """Heart rate (beta): Bluetooth, OBS widget links and Pulsoid. Part of GDQuietWebApp (web_ui.py)."""

    # ---- Heart rate (beta, Pulsoid) ----

    HEART_ONLINE_URL = f"{online_api.API_BASE}/v1/heart"

    def _secret(self, key: str) -> str:
        with self.cfg_lock:
            stored = str(self.cfg.get(key) or "")
        if not stored:
            return ""
        # The status getters ask often: decrypt each stored value once.
        cache: dict[str, str] = self.__dict__.setdefault("_secret_cache", {})
        if stored in cache:
            return cache[stored]
        try:
            from auth import _dpapi

            plain = _dpapi(base64.b64decode(stored), protect=False).decode("utf-8")
        except Exception:
            plain = ""   # made on another PC or Windows account
        if len(cache) > 16:
            cache.clear()
        cache[stored] = plain
        return plain

    def _set_secret(self, key: str, text: str) -> None:
        enc = ""
        if text:
            from auth import _dpapi

            enc = base64.b64encode(_dpapi(text.encode("utf-8"), protect=True)).decode("ascii")
        with self.cfg_lock:
            self.cfg[key] = enc
        self._save_cfg()

    def _pulsoid_token(self) -> str:
        return self._secret("pulsoid_token_enc")

    def _heart_source(self) -> tuple[str, str]:
        """("bluetooth", address), ("widget", link), ("pulsoid", token), or ("", "") if nothing is set up."""
        with self.cfg_lock:
            source = str(self.cfg.get("heart_source") or "bluetooth")
            address = str(self.cfg.get("heart_ble_address") or "")
        if source == "bluetooth" and address:
            return "bluetooth", address
        if source == "widget":
            url = self._secret("heart_widget_url_enc")
            if url:
                return "widget", url
        if source == "pulsoid":
            token = self._pulsoid_token()
            if token:
                return "pulsoid", token
        return "", ""

    def heart_scan(self) -> dict[str, Any]:
        """Look for Bluetooth heart-rate monitors nearby (about 6 seconds)."""
        try:
            self._heart_scan = {"devices": scan_heart_monitors(6.0), "error": "", "at": time.time()}
        except Exception as exc:
            log().info("Heart rate: Bluetooth scan failed: %s", exc)
            self._heart_scan = {"devices": [], "at": time.time(),
                                "error": "Couldn't search over Bluetooth. Is Bluetooth on in Windows settings?"}
        return self.get_heart()

    def heart_use_device(self, address: str, name: str = "") -> dict[str, Any]:
        address = str(address or "").strip()
        if not address:
            return self.get_heart()
        with self.cfg_lock:
            self.cfg["heart_source"] = "bluetooth"
            self.cfg["heart_ble_address"] = address
            self.cfg["heart_ble_name"] = str(name or "")[:60]
            self.cfg["heart_rate_enabled"] = True
        self._save_cfg()
        log().info("Heart rate: using a Bluetooth monitor")
        return self.get_heart()

    WIDGET_WINDOW_TITLE = "GD Quiet heart rate widget"

    def _open_widget_page(self, url: str) -> "_WidgetPage":
        """Open a heart-rate widget link in a hidden window (no js_api: the page can't
        reach GD Quiet). Called on the widget reader's thread."""
        if not self._gui_up.is_set():
            raise NotReady("GD Quiet is still starting")
        window = webview.create_window(self.WIDGET_WINDOW_TITLE, url=url, hidden=True, width=480, height=320, focus=False)
        if window is None:
            raise RuntimeError("no window")
        if not window.events.loaded.wait(30):
            try:
                window.destroy()
            except Exception:
                pass
            raise RuntimeError("the page didn't load")
        return _WidgetPage(window)

    def heart_set_widget(self, url: str) -> dict[str, Any]:
        """Use a heart-rate widget link (the one added to OBS): kept encrypted on this PC."""
        try:
            url = check_widget_url(url)
        except ValueError as exc:
            self._footer_message = str(exc)
            return self.get_heart()
        self._set_secret("heart_widget_url_enc", url)
        with self.cfg_lock:
            self.cfg["heart_source"] = "widget"
            self.cfg["heart_widget_host"] = (urllib.parse.urlsplit(url).hostname or "")[:80]
            self.cfg["heart_rate_enabled"] = True
        self._save_cfg()
        log().info("Heart rate: using a widget link")
        return self.get_heart()

    def heart_forget_widget(self) -> dict[str, Any]:
        self._set_secret("heart_widget_url_enc", "")
        with self.cfg_lock:
            self.cfg["heart_widget_host"] = ""
        self._save_cfg()
        return self.get_heart()

    def heart_forget_device(self) -> dict[str, Any]:
        with self.cfg_lock:
            self.cfg["heart_ble_address"] = ""
            self.cfg["heart_ble_name"] = ""
        self._save_cfg()
        return self.get_heart()

    def _heart_on(self) -> bool:
        with self.cfg_lock:
            return bool(self.cfg.get("heart_rate_accepted", False) and self.cfg.get("heart_rate_enabled", False))

    def _heart_context(self) -> tuple[str, str, float | None, bool]:
        """(level key, level name, %, in a level) for a heart-rate reading."""
        with self.reading_lock:
            reading = self._latest_reading
        pct = reading.percent if reading is not None else None
        playing = bool(reading is not None and reading.is_playing and pct is not None)
        key = self._active_level_key if playing else ""
        return key, self._level_display_name() if key else "", pct if playing else None, playing

    def _heart_attempt(self, event: dict[str, Any]) -> None:
        """An attempt ended (died, restarted or completed): store its heart rate."""
        # (Not gated on a live reading at this moment: a Bluetooth blip or a widget reloading
        # right at the death dropped the whole attempt. add_attempt needs readings in it.)
        if event.get("type") not in ("run_end", "complete") or not self._heart_on():
            return
        if event.get("type") == "run_end" and event.get("completed"):
            return   # saved when it was completed: this is just leaving the endscreen (not a death)
        key = str(event.get("level") or "")
        started_m = event.get("started_at")
        if not key or not isinstance(started_m, (int, float)):
            return
        now = time.time()
        started = now - max(0.0, time.monotonic() - float(started_m))
        try:
            self.heart_store.add_attempt(
                key, self._level_display_name(), started, now, event.get("start"),
                float(event.get("peak") or self.runs.peak or 0.0), event.get("full"), event["type"] == "complete",
            )
        except Exception as exc:
            log().warning("Heart rate: couldn't save an attempt: %s", exc)

    def get_heart(self, level_key: str = "") -> dict[str, Any]:
        """Everything the Heart rate tab shows."""
        with self.cfg_lock:
            accepted = bool(self.cfg.get("heart_rate_accepted", False))
            enabled = bool(self.cfg.get("heart_rate_enabled", False))
            overlay = bool(self.cfg.get("heart_overlay", True))
            online_id = str(self.cfg.get("heart_online_id") or "")
        state: dict[str, Any] = {
            "accepted": accepted, "enabled": enabled, "overlay": overlay,
            "connected": bool(self._pulsoid_token()), "can_oauth": bool(PULSOID_CLIENT_ID),
            "source": str(self.cfg.get("heart_source") or "bluetooth"),
            "device": {"address": str(self.cfg.get("heart_ble_address") or ""), "name": str(self.cfg.get("heart_ble_name") or "")},
            "widget": {"set": bool(self._secret("heart_widget_url_enc")), "host": str(self.cfg.get("heart_widget_host") or "")},
            "scan": getattr(self, "_heart_scan", None),
            "keys_page": PULSOID_KEYS_PAGE,
            "status": self.heart.status, "message": self.heart.message, "bpm": self.heart.live_bpm,
            "login": None, "online": {"id": online_id, "url": f"{online_api.API_BASE}/heart/{online_id}" if online_id else ""},
        }
        login = self.heart_login
        if login is not None and login.status in ("waiting", "failed"):
            state["login"] = {"status": login.status, "message": login.message, "url": login.url, "code": login.user_code}
        if not accepted:
            return state
        try:
            state["recent"] = self.heart_store.recent(600.0)
            state["session"] = self.heart_store.session(self.heart.started_at)
            levels = self.heart_store.levels()
            state["levels"] = levels
            known = {lv["key"] for lv in levels}
            # A level picked before its data was deleted isn't shown (an empty panel stayed).
            chosen = level_key if level_key in known else (levels[0]["key"] if levels else "")
            state["level"] = {"key": chosen, **self.heart_store.level_detail(chosen)} if chosen else None
        except Exception as exc:
            state["store_error"] = str(exc)
        return state

    HISTORY_SPANS = {"1h": 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}
    HISTORY_CACHE_S = 20.0   # the page asks every few seconds; these read up to 60 days of readings

    def get_heart_history(self, level_key: str = "", span: str = "24h") -> dict[str, Any]:
        """The History part of the Heart rate tab: totals, BPM over time, by day, by BPM,
        levels compared, and the picked level's attempts."""
        with self.cfg_lock:
            if not self.cfg.get("heart_rate_accepted", False):
                return {"accepted": False}
        span = span if span in self.HISTORY_SPANS else "24h"
        now = time.monotonic()
        cache = getattr(self, "_heart_history_cache", None)
        if cache and cache[0] == (level_key, span) and now - cache[1] < self.HISTORY_CACHE_S:
            return cache[2]
        store = self.heart_store
        try:
            levels = store.levels()
            known = {lv["key"] for lv in levels}
            chosen = level_key if level_key in known else (levels[0]["key"] if levels else "")
            out: dict[str, Any] = {
                "accepted": True, "span": span,
                "overview": store.overview(),
                "timeline": store.timeline(self.HISTORY_SPANS[span]),
                "daily": store.daily(30),
                "histogram": store.histogram(5),
                "levels": [{k: lv[k] for k in ("key", "name", "attempts", "avg_bpm", "max_bpm", "death_bpm")}
                           for lv in levels[:12]],
                "level": {"key": chosen, **store.attempt_series(chosen)} if chosen else None,
            }
        except Exception as exc:
            out = {"accepted": True, "span": span, "store_error": str(exc)}
        self._heart_history_cache = ((level_key, span), now, out)
        return out

    def heart_accept(self, accepted: bool) -> dict[str, Any]:
        with self.cfg_lock:
            self.cfg["heart_rate_accepted"] = bool(accepted)
            if not accepted:
                self.cfg["heart_rate_enabled"] = False
        self._save_cfg()
        log().info("Heart rate: terms %s", "accepted" if accepted else "withdrawn")
        return self.get_heart()

    def heart_set_enabled(self, enabled: bool) -> dict[str, Any]:
        with self.cfg_lock:
            if not self.cfg.get("heart_rate_accepted", False):
                return self.get_heart()
            self.cfg["heart_rate_enabled"] = bool(enabled)
        self._save_cfg()
        return self.get_heart()

    def heart_set_token(self, token: str) -> dict[str, Any]:
        """Paste a Pulsoid token (pulsoid.net/ui/keys): checked, then kept encrypted."""
        token = str(token or "").strip()
        if not token:
            return self.get_heart()
        try:
            validate_token(token)
        except PulsoidError as exc:
            self._footer_message = str(exc)
            return self.get_heart()
        self._set_secret("pulsoid_token_enc", token)
        with self.cfg_lock:
            self.cfg["heart_rate_enabled"] = True
            self.cfg["heart_source"] = "pulsoid"
        self._save_cfg()
        self._footer_message = "Connected to Pulsoid."
        log().info("Heart rate: connected to Pulsoid (token)")
        return self.get_heart()

    def heart_connect(self) -> dict[str, Any]:
        """"Connect with Pulsoid": opens Pulsoid's approval page (OAuth device flow)."""
        if self.heart_login is not None:
            self.heart_login.cancel()
        login = DeviceLogin()

        def done(token: str) -> None:
            self._set_secret("pulsoid_token_enc", token)
            with self.cfg_lock:
                self.cfg["heart_rate_enabled"] = True
                self.cfg["heart_source"] = "pulsoid"
            self._save_cfg()
            log().info("Heart rate: connected to Pulsoid")

        login.start(done)
        self.heart_login = login
        if login.url:
            try:
                webbrowser.open(login.url)
            except Exception:
                pass
        return self.get_heart()

    def heart_disconnect(self) -> dict[str, Any]:
        if self.heart_login is not None:
            self.heart_login.cancel()
            self.heart_login = None
        self._set_secret("pulsoid_token_enc", "")
        with self.cfg_lock:
            if self.cfg.get("heart_source") == "pulsoid":
                self.cfg["heart_source"] = "bluetooth"
        self._save_cfg()
        log().info("Heart rate: disconnected from Pulsoid")
        return self.get_heart()

    def heart_set_source(self, source: str) -> dict[str, Any]:
        if source in ("bluetooth", "widget", "pulsoid"):
            with self.cfg_lock:
                self.cfg["heart_source"] = source
            self._save_cfg()
        return self.get_heart()

    def heart_delete_local(self) -> dict[str, Any]:
        """Delete every heart-rate reading and attempt kept on this PC."""
        try:
            self.heart_store.delete_all()
            self._heart_history_cache = None
            self._footer_message = "Deleted all heart-rate data on this PC."
        except Exception as exc:
            self._footer_message = f"Couldn't delete the heart-rate data: {exc}"
        return self.get_heart()

    def heart_save_online(self) -> dict[str, Any]:
        """"Save online": a summary (per level: attempts, average/peak BPM, BPM at deaths,
        BPM by %) to GD Quiet's server, viewable by its link. No raw readings."""
        if not online_api.allowed():
            self._footer_message = "Saving online is turned off on this PC."
            return self.get_heart()
        with self.cfg_lock:
            online_id = str(self.cfg.get("heart_online_id") or "")
        body: dict[str, Any] = {"summary": self.heart_store.summary_for_upload()}
        key = self._secret("heart_online_key_enc")
        if online_id and key:
            body.update({"id": online_id, "key": key})
        try:
            result = online_api.post_json(self.HEART_ONLINE_URL, body, f"GDQuiet/{APP_VERSION}")
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                # The key kept here doesn't open that copy: forget it, so the next save
                # makes a new copy (the server no longer makes one silently).
                with self.cfg_lock:
                    self.cfg["heart_online_id"] = ""
                self._set_secret("heart_online_key_enc", "")
                self._save_cfg()
                self._footer_message = "This PC can't update that online copy. Click Save online again to make a new one."
            else:
                self._footer_message = f"Couldn't save online (error {exc.code})."
            return self.get_heart()
        except Exception as exc:
            self._footer_message = f"Couldn't save online: {exc}"
            return self.get_heart()
        if isinstance(result, dict) and result.get("id"):
            with self.cfg_lock:
                self.cfg["heart_online_id"] = str(result["id"])
            if result.get("key"):
                self._set_secret("heart_online_key_enc", str(result["key"]))
            self._save_cfg()
            self._footer_message = "Saved online. Only people with the link can see it."
            log().info("Heart rate: saved a summary online")
        return self.get_heart()

    def heart_delete_online(self) -> dict[str, Any]:
        with self.cfg_lock:
            online_id = str(self.cfg.get("heart_online_id") or "")
        key = self._secret("heart_online_key_enc")
        if online_id and not key:
            # Saved from another PC, or the key can't be read on this one: nothing
            # was deleted, so don't say it was.
            self._footer_message = ("Couldn't delete the online copy: the key to it isn't on this PC. "
                                    "Delete it from the PC that saved it.")
            return self.get_heart()
        if online_id and key:
            try:
                req = urllib.request.Request(
                    f"{self.HEART_ONLINE_URL}/{online_id}", method="DELETE",
                    headers={"Authorization": f"Bearer {key}", "User-Agent": f"GDQuiet/{APP_VERSION}"},
                )
                with urllib.request.urlopen(req, timeout=10):
                    pass
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    self._footer_message = f"Couldn't delete the online copy (error {exc.code})."
                    return self.get_heart()
            except Exception as exc:
                self._footer_message = f"Couldn't delete the online copy: {exc}"
                return self.get_heart()
        with self.cfg_lock:
            self.cfg["heart_online_id"] = ""
        self._set_secret("heart_online_key_enc", "")
        self._footer_message = "Deleted the online copy."
        log().info("Heart rate: deleted the online copy")
        return self.get_heart()


class _WidgetPage:
    """A heart-rate widget page in a hidden window (see GDQuietWebApp._open_widget_page)."""

    def __init__(self, window: Any) -> None:
        self.window = window

    def evaluate(self, js: str) -> Any:
        return self.window.evaluate_js(js)

    def close(self) -> None:
        self.window.destroy()

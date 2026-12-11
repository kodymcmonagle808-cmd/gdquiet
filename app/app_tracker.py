"""Tracker: your levels in a Google Sheet (sheets_sync.py does the Google part).

Methods of GDQuietWebApp (web_ui.py), kept in their own file by feature."""

from __future__ import annotations

import threading
import time
import webbrowser
from typing import Any

import sheets_sync
from app_helpers import AppPart
from diagnostics import log
from profiles import NOT_GROUPED, startpos_base, startpos_base_display, startpos_parents
from screen_reader import split_level_id

TRACKER_ADD = ("played", "demons", "beaten", "none")
TRACKER_WHEN = ("after_level", "every_10", "manual")


class TrackerMixin(AppPart):
    """Tracker: your levels in a Google Sheet. Part of GDQuietWebApp (web_ui.py)."""

    TRACKER_CHECK_S = 15
    TRACKER_EVERY_S = 600          # "Every 10 minutes"
    TRACKER_AFTER_LEVEL_S = 20     # "After each level": this long out of a level first
    _tracker_status = ""
    _tracker_busy = ""
    _tracker_changes: list[dict[str, Any]] = []
    _tracker_tabs: list[str] = []
    _tracker_signing_in: threading.Event | None = None
    _tracker_google: sheets_sync.Google | None = None
    _tracker_dirty = False
    _tracker_synced_sig = ""
    _tracker_failed_sig = ""
    _tracker_retry_at = 0.0
    TRACKER_RETRY_S = 300.0

    # ---- start-position bests (for the StartPOS best column) ----

    def _note_startpos_complete(self, key: str, start: Any) -> None:
        """A run from part-way in reached 100%: remember the lowest start that has."""
        if not key or not isinstance(start, (int, float)) or start <= 3.0:
            return
        with self.cfg_lock:
            profile = (self.cfg.get("level_profiles") or {}).get(key)
            if not isinstance(profile, dict):
                return
            old = profile.get("sp_best_start")
            if isinstance(old, (int, float)) and old <= start:
                return
            # A new dict, like every other change (it was changed in place).
            profiles = dict(self.cfg.get("level_profiles") or {})
            profiles[key] = {**profile, "sp_best_start": round(float(start), 2)}
            self.cfg["level_profiles"] = profiles
        self._save_cfg()
        self._tracker_dirty = True

    # ---- the levels, as the sheet sees them ----

    def _tracker_levels(self) -> list[dict[str, Any]]:
        with self.cfg_lock:
            profiles = {k: dict(p) for k, p in (self.cfg.get("level_profiles") or {}).items() if isinstance(p, dict)}
        parents = startpos_parents(profiles)
        sp: dict[str, float] = {}
        for key, p in profiles.items():
            v = p.get("sp_best_start")
            if isinstance(v, (int, float)):
                owner: str = parents[key] if key in parents and parents[key] else key
                sp[owner] = min(sp.get(owner, 101.0), float(v))
        out = []
        orphans: dict[str, dict[str, Any]] = {}
        for key, p in profiles.items():
            if key in parents or (startpos_base(str(p.get("name") or "")) and p.get("startpos_parent") != NOT_GROUPED):
                # A start-position copy: its best goes in its level's StartPOS column.
                # Its level isn't saved here: still put it in that level's row, by name.
                name = startpos_base_display(split_level_id(str(p.get("name") or ""))[0])
                if key not in parents and name and isinstance(sp.get(key), float):
                    row = orphans.setdefault(name.casefold(), {
                        "key": key, "name": name, "level_id": None, "best": None, "sp_start": sp[key],
                        "attempts": 0, "gd_attempts": None, "difficulty": p.get("difficulty"),
                        "beaten": False, "last_played": p.get("last_played") or 0})
                    row["sp_start"] = min(row["sp_start"], sp[key])
                continue
            bests = [v for v in (p.get("gd_best"), p.get("best_percent")) if isinstance(v, (int, float))]
            best = max(bests) if bests else None
            gd_att = p.get("gd_attempts")
            out.append({
                "key": key, "name": split_level_id(str(p.get("name") or ""))[0].strip(),
                "level_id": p.get("level_id"), "best": best if best else None,
                "sp_start": sp.get(key), "attempts": int(p.get("attempts") or 0),
                "gd_attempts": int(gd_att) if isinstance(gd_att, (int, float)) and gd_att > 0 else None,
                "difficulty": p.get("difficulty"), "beaten": bool(best is not None and best >= 99.95),
                "last_played": p.get("last_played") or 0,
            })
        have = {lv["name"].casefold() for lv in out}
        out.extend(row for name, row in orphans.items() if name not in have)
        out.sort(key=lambda lv: (lv["last_played"], lv["name"]))   # oldest first: new rows go in the order played
        return out

    def _tracker_opts(self) -> dict[str, Any]:
        with self.cfg_lock:
            c = self.cfg
            add = c.get("tracker_add") if c.get("tracker_add") in TRACKER_ADD else "played"
            return {"add": add, "best": bool(c.get("tracker_fill_best", True)),
                    "startpos": bool(c.get("tracker_fill_startpos", True)),
                    "attempts": bool(c.get("tracker_fill_attempts", True)),
                    "difficulty": bool(c.get("tracker_fill_difficulty", True))}

    # ---- Google ----

    def _tracker_client(self) -> sheets_sync.Google | None:
        refresh = self._secret("google_refresh_enc")
        if not refresh:
            self._tracker_google = None
            return None
        if self._tracker_google is None or self._tracker_google.refresh_token != refresh:
            self._tracker_google = sheets_sync.Google(refresh)
        return self._tracker_google

    def tracker_connect_google(self) -> dict[str, Any]:
        if self._tracker_signing_in is not None:
            return self.get_tracker()
        cancel = threading.Event()
        self._tracker_signing_in = cancel
        self._tracker_status = "Finish signing in on Google's page (it opened in your browser)."

        def run() -> None:
            try:
                refresh = sheets_sync.sign_in(webbrowser.open, cancel)
                self._set_secret("google_refresh_enc", refresh)
                self._tracker_google = None
                self._tracker_status = "Connected to Google. Now make a sheet or connect one you have."
                log().info("Tracker: connected to Google")
            except sheets_sync.SheetsError as exc:
                self._tracker_status = str(exc)
            except Exception as exc:
                log().warning("Tracker: sign-in failed: %s", exc)
                self._tracker_status = "Couldn't connect to Google. Try again."
            finally:
                self._tracker_signing_in = None

        threading.Thread(target=run, daemon=True, name="GDQuiet-TrackerSignIn").start()
        return self.get_tracker()

    def tracker_cancel_sign_in(self) -> dict[str, Any]:
        if self._tracker_signing_in is not None:
            self._tracker_signing_in.set()
        return self.get_tracker()

    def tracker_disconnect_google(self) -> dict[str, Any]:
        refresh = self._secret("google_refresh_enc")
        self._set_secret("google_refresh_enc", "")
        self._tracker_google = None
        if refresh:
            threading.Thread(target=sheets_sync.revoke, args=(refresh,), daemon=True).start()
        with self.cfg_lock:
            self.cfg["tracker_enabled"] = False
        self._save_cfg()
        self._tracker_status = "Disconnected from Google. Your sheet is still in your Google Drive."
        log().info("Tracker: disconnected from Google")
        return self.get_tracker()

    # ---- the sheet ----

    def _tracker_background(self, label: str, work: Any) -> dict[str, Any]:
        """Runs `work()` (it talks to Google) off the page's thread; its message shows when done."""
        if self._tracker_busy:
            return self.get_tracker()
        self._tracker_busy = label

        def run() -> None:
            try:
                self._tracker_status = work() or ""
            except sheets_sync.SheetsError as exc:
                self._tracker_status = str(exc)
            except Exception as exc:
                log().warning("Tracker: %s failed: %s", label, exc)
                self._tracker_status = f"Something went wrong ({label.lower()}). Try again."
            finally:
                self._tracker_busy = ""

        threading.Thread(target=run, daemon=True, name="GDQuiet-Tracker").start()
        return self.get_tracker()

    def tracker_create_sheet(self, title: str = "") -> dict[str, Any]:
        def work() -> str:
            google = self._tracker_client()
            if google is None:
                return "Connect Google first."
            name = (str(title or "").strip() or "GD Quiet levels")[:100]
            sheet_id, _link = google.create_from_template(name, "Levels")
            self._tracker_use(sheet_id, name, "Levels")
            log().info("Tracker: made a sheet from the template")
            msg = self._tracker_sync_now(google)
            return f"Made \"{name}\" in your Google Drive. {msg}"
        return self._tracker_background("Making your sheet", work)

    def tracker_use_sheet(self, link: str, tab: str = "") -> dict[str, Any]:
        sheet_id = sheets_sync.parse_sheet_id(link)
        if not sheet_id:
            self._tracker_status = "That doesn't look like a Google Sheets link."
            return self.get_tracker()

        def work() -> str:
            google = self._tracker_client()
            if google is None:
                return "Connect Google first."
            info = google.sheet_info(sheet_id)
            tabs = [t["title"] for t in info["tabs"]]
            self._tracker_tabs = tabs
            chosen = tab if tab in tabs else ""
            if not chosen:
                # The first tab with a Level column.
                for t in tabs:
                    head = google.values(sheet_id, f"{sheets_sync.a1_tab(t)}!1:1")
                    if "name" in sheets_sync.find_columns(head[0] if head else []):
                        chosen = t
                        break
            if not chosen:
                return "None of that sheet's tabs has a \"Level\" column in its first row. Add one, or make a new sheet."
            self._tracker_use(sheet_id, info["title"], chosen)
            return f"Connected \"{info['title']}\" (tab {chosen}). Press Sync now to fill it in."
        return self._tracker_background("Connecting the sheet", work)

    def tracker_pick_tab(self, tab: str) -> dict[str, Any]:
        with self.cfg_lock:
            sheet_id = str(self.cfg.get("tracker_sheet_id") or "")
        if not sheet_id:
            return self.get_tracker()
        return self.tracker_use_sheet(sheet_id, str(tab or ""))

    def _tracker_use(self, sheet_id: str, title: str, tab: str) -> None:
        with self.cfg_lock:
            changed = self.cfg.get("tracker_sheet_id") != sheet_id or self.cfg.get("tracker_tab") != tab
            self.cfg["tracker_sheet_id"] = sheet_id
            self.cfg["tracker_sheet_title"] = title
            self.cfg["tracker_tab"] = tab
            if changed:
                self.cfg["tracker_memory"] = {}   # attempt counts were for the other sheet
            self.cfg["tracker_enabled"] = True
        self._save_cfg()
        self._tracker_synced_sig = ""

    def tracker_forget_sheet(self) -> dict[str, Any]:
        with self.cfg_lock:
            for key, value in (("tracker_sheet_id", ""), ("tracker_sheet_title", ""), ("tracker_tab", ""),
                               ("tracker_memory", {}), ("tracker_enabled", False)):
                self.cfg[key] = value
        self._save_cfg()
        self._tracker_changes = []
        self._tracker_status = "GD Quiet won't change that sheet anymore. It's still in your Google Drive."
        return self.get_tracker()

    def tracker_open_sheet(self) -> dict[str, Any]:
        with self.cfg_lock:
            sheet_id = str(self.cfg.get("tracker_sheet_id") or "")
        if sheet_id:
            webbrowser.open(f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit")
        return self.get_tracker()

    # ---- syncing ----

    def _tracker_sync_now(self, google: sheets_sync.Google, dry_run: bool = False) -> str:
        with self.cfg_lock:
            sheet_id = str(self.cfg.get("tracker_sheet_id") or "")
            tab = str(self.cfg.get("tracker_tab") or "")
            memory = dict(self.cfg.get("tracker_memory") or {})
        if not sheet_id or not tab:
            return "Pick a sheet first."
        levels = self._tracker_levels()
        sig = repr((levels, self._tracker_opts(), sheet_id, tab))
        # The whole tab: a sheet can have its columns past L.
        values = google.values(sheet_id, sheets_sync.a1_tab(tab))
        formulas = google.values(sheet_id, sheets_sync.a1_tab(tab), render="FORMULA")[1:]
        header, rows = (values[0] if values else []), values[1:]
        plan = sheets_sync.plan_sync(header, rows, levels, self._tracker_opts(), memory, tab, formulas_in=formulas)
        self._tracker_changes = plan["changes"][-40:]
        if dry_run:
            n = len(plan["changes"])
            return f"Sync now would change {n} {'level' if n == 1 else 'levels'}." if n else "The sheet is up to date."
        google.write(sheet_id, plan["data"])
        with self.cfg_lock:
            self.cfg["tracker_memory"] = plan["memory"]
            self.cfg["tracker_last_sync"] = time.time()
        self._save_cfg()
        self._tracker_synced_sig = sig
        self._tracker_dirty = False
        if plan["data"]:
            log().info("Tracker: synced (%d added, %d updated)", plan["added"], plan["updated"])
        parts = []
        if plan["added"]:
            parts.append(f"added {plan['added']} {'level' if plan['added'] == 1 else 'levels'}")
        if plan["updated"]:
            parts.append(f"updated {plan['updated']}")
        return ("Synced: " + " and ".join(parts) + ".") if parts else "Synced. The sheet was already up to date."

    def tracker_sync_now(self) -> dict[str, Any]:
        def work() -> str:
            google = self._tracker_client()
            return self._tracker_sync_now(google) if google else "Connect Google first."
        return self._tracker_background("Syncing", work)

    def tracker_preview(self) -> dict[str, Any]:
        def work() -> str:
            google = self._tracker_client()
            return self._tracker_sync_now(google, dry_run=True) if google else "Connect Google first."
        return self._tracker_background("Checking", work)

    def _tracker_loop(self) -> None:
        """Syncs on its own: after you leave a level, or every 10 minutes, when something changed."""
        out_since: float | None = None
        last_auto = 0.0
        while not self._closing:
            for _ in range(self.TRACKER_CHECK_S):
                if self._closing:
                    return
                time.sleep(1.0)
            with self.cfg_lock:
                on = bool(self.cfg.get("tracker_enabled")) and bool(self.cfg.get("tracker_sheet_id"))
                when = self.cfg.get("tracker_when") if self.cfg.get("tracker_when") in TRACKER_WHEN else "after_level"
            if not on or when == "manual" or self._tracker_busy or not self._secret("google_refresh_enc"):
                continue
            now = time.monotonic()
            try:
                in_level = self._in_level_now()
            except Exception:
                in_level = False
            if in_level:
                out_since = None
                if when == "after_level":
                    continue
            elif out_since is None:
                out_since = now
            if when == "after_level" and now - (out_since or now) < self.TRACKER_AFTER_LEVEL_S:
                continue
            if when == "every_10" and now - last_auto < self.TRACKER_EVERY_S:
                continue
            levels = self._tracker_levels()
            with self.cfg_lock:
                sig = repr((levels, self._tracker_opts(), self.cfg.get("tracker_sheet_id"), self.cfg.get("tracker_tab")))
            if sig == self._tracker_synced_sig:
                continue
            if sig == self._tracker_failed_sig and now < self._tracker_retry_at:
                continue
            last_auto = now
            google = self._tracker_client()
            if google is None:
                continue
            self._tracker_busy = "Syncing"
            try:
                self._tracker_status = self._tracker_sync_now(google)
            except Exception as exc:
                if isinstance(exc, sheets_sync.SheetsError):
                    self._tracker_status = str(exc)
                else:
                    log().warning("Tracker: sync failed: %s", exc)
                # Not every 15 s, but again in a few minutes: marking it synced meant a
                # dropped connection skipped these changes until something else changed.
                self._tracker_failed_sig = sig
                self._tracker_retry_at = now + self.TRACKER_RETRY_S
            finally:
                self._tracker_busy = ""

    # ---- what the tab shows ----

    def get_tracker(self) -> dict[str, Any]:
        with self.cfg_lock:
            c = self.cfg
            sheet_id = str(c.get("tracker_sheet_id") or "")
            state = {
                "enabled": bool(c.get("tracker_enabled")), "configured": bool(sheets_sync.client_settings()[0]),
                "connected": bool(self._secret("google_refresh_enc")), "signing_in": self._tracker_signing_in is not None,
                "sheet": {"id": sheet_id, "title": str(c.get("tracker_sheet_title") or ""), "tab": str(c.get("tracker_tab") or ""),
                          "url": f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit" if sheet_id else ""},
                "tabs": list(self._tracker_tabs),
                "add": c.get("tracker_add") if c.get("tracker_add") in TRACKER_ADD else "played",
                "when": c.get("tracker_when") if c.get("tracker_when") in TRACKER_WHEN else "after_level",
                "fill": {k: bool(c.get(f"tracker_fill_{k}", True)) for k in ("best", "startpos", "attempts", "difficulty")},
                "last_sync": float(c.get("tracker_last_sync") or 0.0),
            }
        state["busy"] = self._tracker_busy
        state["status"] = self._tracker_status
        state["changes"] = list(self._tracker_changes)
        levels = self._tracker_levels()
        opts = self._tracker_opts()
        state["levels_total"] = len(levels)
        state["levels_wanted"] = sum(1 for lv in levels if sheets_sync.plan_sync(
            ["Level"], [], [lv], {**opts, "best": False, "startpos": False, "attempts": False, "difficulty": False},
            {}, "x")["added"])
        return state

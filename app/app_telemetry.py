"""Reports, opt-in lag stats and opt-in crash reports.

Methods of GDQuietWebApp (web_ui.py), kept in their own file by feature."""

from __future__ import annotations

import math
import os
import platform
import re
import time
import urllib.error
import urllib.request
from copy import deepcopy
from pathlib import Path
from typing import Any

import psutil

import online_api
from app_helpers import AppPart, fit_report_for_json
from config import app_data_dir
from diagnostics import build_report, had_hard_crash, log, scrub_paths, take_pending_crashes
from screen_reader import ScreenReading
from updater import APP_VERSION
from window_audio import list_output_devices


class TelemetryMixin(AppPart):
    """Reports, opt-in lag stats and opt-in crash reports. Part of GDQuietWebApp (web_ui.py)."""

    REPORT_KINDS = ("lag", "crash", "bug", "other")
    # The helper refuses reports over 200 KB (with ~1,900+ levels the full list was
    # bigger): stay under it, with room for the note and the JSON around it.
    REPORT_MAX_BYTES = 180 * 1024

    def send_report(self, kind: str, note: str) -> dict[str, Any]:
        """"Send report" (Settings): the diagnostics text and the player's note, sent to
        GD Quiet's Cloudflare helper. Only ever sent from this button."""
        kind = kind if kind in self.REPORT_KINDS else "other"
        note = str(note or "").strip()[:2000]
        if not online_api.allowed():   # (a report is always tried, even while update checks skip the helper)
            return {"ok": False, "message": "Sending reports is turned off on this PC. Use Copy diagnostics instead."}
        text = self.get_diagnostics()
        # The log can name the Discord account ("Signed in as ..."): not needed to fix
        # anything. The whole rest of the line goes ("J. Smith" kept "Smith." before).
        text = re.sub(r"Signed in as [^\r\n]*", "Signed in as (name removed).", text)
        text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "(email removed)", text)
        # Device names can hold a name too ("Headphones (Sam's AirPods)"): a sent
        # report only needs to tell the outputs apart.
        private: list[str] = []
        try:
            private += [name for _id, name, _d in list_output_devices()]
        except Exception:
            pass
        with self.cfg_lock:
            private.append(str(self.cfg.get("heart_ble_name") or ""))
        for i, name in enumerate(sorted({n for n in private if len(n) >= 3}, key=len, reverse=True), start=1):
            text = text.replace(name, f"(device {i})")
        text = fit_report_for_json(text, self.REPORT_MAX_BYTES)
        try:
            result = online_api.post_json(
                online_api.REPORT_URL,
                {"kind": kind, "app_version": APP_VERSION, "note": note, "report": text},
                f"GDQuiet/{APP_VERSION}",
            )
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                return {"ok": False, "message": "You've sent a few reports already. Try again in an hour."}
            log().warning("Sending a report failed: HTTP %s", exc.code)
            return {"ok": False, "message": f"Couldn't send the report (error {exc.code}). Use Copy diagnostics instead."}
        except Exception as exc:
            log().warning("Sending a report failed: %s", exc)
            return {"ok": False, "message": "Couldn't send the report. Check your internet, or use Copy diagnostics."}
        report_id = str((result or {}).get("id") or "") if isinstance(result, dict) else ""
        log().info("Sent a %s report%s", kind, f" ({report_id})" if report_id else "")
        return {"ok": True, "message": f"Sent. Thanks! Report ID: {report_id}" if report_id else "Sent. Thanks!"}

    def get_diagnostics(self) -> str:
        """Text for the "Copy diagnostics" button: settings, state and recent events."""
        with self.cfg_lock:
            cfg_copy = deepcopy(self.cfg)
        with self.reading_lock:
            reading = self._latest_reading
        account = self.auth.to_state()
        extra = {
            "watching": cfg_copy.get("watch_enabled"),
            "muted": bool(self.current_want_mute),
            "last percent read": None if reading is None else reading.percent,
            "screen status": None if reading is None else reading.status_text,
            "detected level": self._active_level_name or "(none)",
            "level scan": self._level_scan_status_text(cfg_copy),
            "level muting": self._level_mute_gate_text(cfg_copy) or "(normal % muting)",
            "watching turned on by a level": self._watch_auto_on,
            "signed in": account.get("status") == "signed_in",
            "level sync": self.level_sync.to_state(),
            "last label OCR": (self._last_level_label_raw or "")[:200],
            "mute zone now": self._mute_zone_end(cfg_copy) or "(none: muted to the end)",
            # How many rules, never what's in them (they can hold names).
            "rules": f"{len(cfg_copy.get('rules') or [])} saved, "
                     f"{'running' if cfg_copy.get('rules_enabled', True) else 'all off'}, "
                     f"mute override now: {self._rule_audio_override}, mute at override: {self._rule_threshold_override}",
        }
        sections: dict[str, list[str]] = {}
        audio = [f"  selected apps: {', '.join(sorted(cfg_copy.get('selected_apps') or [])) or '(none)'}"]
        recording_id = str(cfg_copy.get("recording_output_id") or "")
        if recording_id:
            try:
                names = {dev_id: name for dev_id, name, _d in list_output_devices()}
            except Exception:
                names = {}
            audio.append(f"  recording output: {names.get(recording_id, '(not connected)')}")
        leftovers = [
            name for name in (
                "device_mute.json", "route_mute.json", "app_mute.json", "route_fallback_mute.json", "game_audio_moved.json",
            )
            if (app_data_dir() / name).is_file()
        ]
        audio.append(f"  crash-safety files: {', '.join(leftovers) or 'none'}")
        game = self.audio_ctrl.game
        audio.append(
            f"  Geometry Dash only in recordings: {'on' if cfg_copy.get('hide_game_audio') else 'off'}, "
            f"moved now: {game.active}, status: {game.status or 'ok'}, moved again: {game.reroutes}x"
        )
        clipper = self.obs_clipper
        clip_status = clipper.status or {}
        audio.append(
            f"  OBS clips: last: {clip_status.get('message') or '(nothing yet)'}; "
            f"GD Quiet recording: {'yes' if clipper._own_recording else 'no'}, clips waiting: {len(clipper._pending)}, "
            f"recordings to delete: {len(clipper._to_delete)}, in a level: {self._clip_in_level}"
        )
        try:
            audio += self.audio_ctrl.report()
        except Exception as exc:
            audio.append(f"  (audio details unavailable: {exc})")
        sections["Audio"] = audio
        if cfg_copy.get("memory_reading_accepted"):
            try:
                sections["Game memory"] = ["  " + line for line in self.get_memory_report().splitlines()]
            except Exception as exc:
                sections["Game memory"] = [f"  (unavailable: {exc})"]
        try:   # what the launcher did last (updates that failed say why here)
            local = os.environ.get("LOCALAPPDATA") or ""
            text = (Path(local) / "GDQuiet" / "launcher.log").read_text(encoding="utf-8", errors="replace")
            sections["Launcher"] = ["  " + scrub_paths(line) for line in text.splitlines()[-25:]]
        except OSError:
            pass
        return build_report(APP_VERSION, cfg_copy, extra, sections)

    # ---- Opt-in lag stats ----

    STATS_EVERY_S = 300.0
    STATS_MAX_SAMPLES = 3000

    def _stats_reset(self, now: float) -> None:
        self._stats_started = now
        self._stats_scan_ms: list[float] = []
        self._stats_reads = 0
        self._stats_playing = 0
        try:
            t = psutil.Process().cpu_times()
            self._stats_cpu = t.user + t.system
        except Exception:
            self._stats_cpu = None

    def _stats_note(self, reading: ScreenReading) -> None:
        """One reading, for the next lag summary (cheap: it runs for every reading)."""
        with self._stats_lock:
            self._stats_reads += 1
            if reading.is_playing:
                self._stats_playing += 1
            ms = reading.scan_ms
            if isinstance(ms, (int, float)) and len(self._stats_scan_ms) < self.STATS_MAX_SAMPLES:
                self._stats_scan_ms.append(float(ms))

    def _stats_summary(self, now: float) -> dict[str, Any] | None:
        """What a lag summary sends: numbers only, nothing about you or your levels."""
        with self._stats_lock:
            minutes = (now - self._stats_started) / 60.0
            samples, reads, playing, cpu0 = sorted(self._stats_scan_ms), self._stats_reads, self._stats_playing, self._stats_cpu
            self._stats_reset(now)
        if minutes < 0.5:
            return None
        cpu_pct = None
        try:
            t = psutil.Process().cpu_times()
            if cpu0 is not None:
                cpu_pct = round(100.0 * ((t.user + t.system) - cpu0) / (minutes * 60.0), 2)
        except Exception:
            pass
        fps_avg = fps_low = None
        try:
            # Since the last summary, in levels, with Geometry Dash the active window (Windows
            # slows a game in the background: alt-tabbing showed as lag). The Processing tab's
            # history only reached back 3 of the 5 minutes, and counted background time.
            fps_avg, fps_low = self.perf.take_lag_window()
        except Exception:
            pass
        with self.cfg_lock:
            watching = bool(self.cfg.get("watch_enabled", True))
            memory_pct = bool(self.cfg.get("memory_reading_accepted", False) and self.cfg.get("memory_read_percent", False))
        status = getattr(getattr(self, "watcher", None), "memory_status", None)
        memory_ok = memory_pct and isinstance(status, tuple) and status[0] in ("ok", "menu")
        return {
            "app_version": APP_VERSION,
            "windows": platform.platform(terse=True)[:60],
            "cpu_cores": os.cpu_count(),
            "mode": "off" if not watching else "memory" if memory_ok else "screen",
            "minutes": round(minutes, 2),
            "in_level": round(playing / reads, 3) if reads else None,
            "cpu_pct": cpu_pct,
            "scan_ms_avg": round(sum(samples) / len(samples), 2) if samples else None,
            # Nearest rank (the old index took the lowest of 2 samples, the 9th of 10).
            "scan_ms_p95": round(samples[min(len(samples) - 1, math.ceil(len(samples) * 0.95) - 1)], 2) if samples else None,
            "reads_per_s": round(reads / (minutes * 60.0), 2),
            "fps_avg": fps_avg,
            "fps_low": fps_low,
        }

    def _stats_install_id(self) -> str:
        with self.cfg_lock:
            install = str(self.cfg.get("stats_install_id") or "")
            if re.fullmatch(r"[0-9a-f]{32}", install):
                return install
            install = os.urandom(16).hex()
            self.cfg["stats_install_id"] = install
        self._save_cfg()
        return install

    def _stats_loop(self) -> None:
        """Every STATS_EVERY_S, if "Share lag stats" is on, send a lag summary."""
        while not self._closing:
            for _ in range(int(self.STATS_EVERY_S)):
                if self._closing:
                    return
                time.sleep(1.0)
            with self.cfg_lock:
                on = bool(self.cfg.get("share_lag_stats", False))
            summary = self._stats_summary(time.monotonic())   # always: the window restarts
            if not on or summary is None or not online_api.allowed():
                continue
            try:
                online_api.post_json(online_api.STATS_URL, {"install": self._stats_install_id(), **summary},
                                     f"GDQuiet/{APP_VERSION}", timeout_s=10.0)
            except Exception as exc:
                log().debug("Couldn't send lag stats: %s", exc)

    CRASH_CHECK_S = 20
    _crash_sends = 0
    CRASH_SENDS_MAX = 5   # automatic crash reports per run, at most

    def _crash_report_text(self, crash: str) -> str:
        """What one crash report holds: versions and the traceback, nothing about the player."""
        text = scrub_paths(crash)
        text = re.sub(r"Signed in as [^\r\n]*", "Signed in as (name removed).", text)
        text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "(email removed)", text)
        head = [f"GD Quiet {APP_VERSION} crash report (sent automatically: Send crash reports is on)",
                f"Windows: {platform.platform(terse=True)[:60]}",
                f"Python: {platform.python_version()}", ""]
        return "\n".join(head) + text

    def _send_crashes(self) -> int:
        """Send the crashes waiting, if "Send crash reports" is on. Returns how many went."""
        with self.cfg_lock:
            on = bool(self.cfg.get("send_crash_reports", False))
        if not on or not online_api.allowed():
            return 0
        sent = 0
        for crash in take_pending_crashes():
            if self._crash_sends >= self.CRASH_SENDS_MAX:
                break   # (the rest are dropped: one bug in a loop shouldn't send dozens)
            self._crash_sends += 1
            try:
                online_api.post_json(online_api.REPORT_URL,
                                     {"kind": "crash", "app_version": APP_VERSION, "note": "Sent automatically",
                                      "report": self._crash_report_text(crash)},
                                     f"GDQuiet/{APP_VERSION}", timeout_s=10.0)
                sent += 1
            except Exception as exc:
                log().debug("Couldn't send a crash report: %s", exc)
        if sent:
            log().info("Sent %d crash report%s", sent, "" if sent == 1 else "s")
        return sent

    def _crash_loop(self) -> None:
        """Sends crashes as they happen (and one from last time, after a hard crash)."""
        if had_hard_crash():
            with self.cfg_lock:
                on = bool(self.cfg.get("send_crash_reports", False))
            if not on:
                self._footer_message = ("GD Quiet closed unexpectedly last time. To tell the developer, "
                                        "use Send report in Settings (or turn on Send crash reports).")
        while not self._closing:
            try:
                self._send_crashes()
            except Exception as exc:
                log().debug("Crash reports: %s", exc)
            for _ in range(self.CRASH_CHECK_S):
                if self._closing:
                    return
                time.sleep(1.0)

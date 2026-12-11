"""OBS: automatic clips and the browser-source overlay.

Methods of GDQuietWebApp (web_ui.py), kept in their own file by feature."""

from __future__ import annotations

import base64
import time
import webbrowser
from typing import Any

from app_helpers import AppPart
from config import clean_overlay_style
from diagnostics import log
from memory_reader import DIFFICULTY_NAMES
from obs_clips import CLIP_DELAY_S, COMPLETE_DELAY_S
from screen_reader import split_level_id


class ObsMixin(AppPart):
    """OBS: automatic clips and the browser-source overlay. Part of GDQuietWebApp (web_ui.py)."""

    # ---- OBS auto-clips ----

    def _obs_password(self) -> str:
        with self.cfg_lock:
            stored = str(self.cfg.get("obs_ws_password_enc") or "")
        if not stored:
            return ""
        try:
            from auth import _dpapi

            return _dpapi(base64.b64decode(stored), protect=False).decode("utf-8")
        except Exception:
            return ""   # made on another PC or Windows account: ask for it again

    def _obs_clip_settings(self) -> tuple[int, str]:
        with self.cfg_lock:
            port = int(self.cfg.get("obs_ws_port") or 4455)
        return port, self._obs_password()

    def set_obs_password(self, password: str) -> dict[str, Any]:
        """Store OBS's WebSocket password, encrypted to this Windows account."""
        text = str(password or "")
        if text:
            try:
                from auth import _dpapi

                enc = base64.b64encode(_dpapi(text.encode("utf-8"), protect=True)).decode("ascii")
            except Exception as exc:
                self._footer_message = f"Couldn't save the password: {exc}"
                return self.get_state()
        else:
            enc = ""
        with self.cfg_lock:
            self.cfg["obs_ws_password_enc"] = enc
        self._save_cfg()
        self._footer_message = "OBS password saved." if text else "OBS password removed."
        return self.get_state()

    def test_obs_clips(self) -> dict[str, Any]:
        """Settings' "Test connection": connect to OBS and check its Replay Buffer."""
        self.obs_clipper.test()
        return self.get_state()

    def _obs_clip_options(self) -> dict[str, Any]:
        with self.cfg_lock:
            return {
                "trim": bool(self.cfg.get("obs_clip_trim", True)),
                # Only record when there's something to clip: clips on, from the
                # recording, and at least one of new best / complete switched on.
                "long_record": bool(self.cfg.get("obs_clip_enabled", False))
                and bool(self.cfg.get("obs_clip_long_attempts", False))
                and (bool(self.cfg.get("obs_clip_on_best", True)) or bool(self.cfg.get("obs_clip_on_complete", True))),
            }

    LEAVE_LEVEL_AFTER_S = 1.5
    LEAVE_LEVEL_NO_MEMORY_S = 6.0   # going by the % only: it can vanish for a moment (alt-tab, a covered window)

    def _refresh_clip_recording(self) -> None:
        """A clip setting changed while you're in a level: start recording now if
        clipping from the recording just turned on, or finish up and stop GD
        Quiet's recording if it just turned off (instead of waiting for the next level)."""
        if not self._clip_in_level or self._closing:
            return
        if self._obs_clip_options()["long_record"]:
            self.obs_clipper.level_entered()
        else:
            self.obs_clipper.level_left()

    def _recover_obs_recording(self) -> None:
        try:
            result = self.obs_clipper.recover_after_crash()
        except Exception as exc:
            log().warning("Checking for a leftover OBS recording failed: %s", exc)
            return
        if result == "stopped":
            log().info("Stopped the OBS recording GD Quiet had started before it closed unexpectedly")
            self._footer_message = "Stopped the OBS recording GD Quiet started before it closed unexpectedly."

    def _tell_clipper_level(self, in_level: bool | None, leave_after: float | None = None) -> None:
        """Entering or leaving a level: with clipping from the recording, OBS records while you're in one.
        Leaving only counts after LEAVE_LEVEL_AFTER_S out of the level, so a misread
        or a quick exit-and-retry doesn't stop the recording."""
        if in_level is None or self._closing:
            return
        if leave_after is None:
            leave_after = self.LEAVE_LEVEL_AFTER_S
        now = time.monotonic()
        if in_level:
            self._clip_out_since = None
            if not self._clip_in_level:
                self._clip_in_level = True
                self.obs_clipper.level_entered()
                self._rules_event("level_starts")
            return
        if not self._clip_in_level:
            return
        if self._clip_out_since is None:
            self._clip_out_since = now
            return
        if now - self._clip_out_since >= leave_after:
            self._clip_in_level = False
            self._clip_out_since = None
            self.obs_clipper.level_left()
            self._rules_clear_attempt()
            self._rules_event("level_ends")

    def _auto_clip(self, kind: str, percent: float, started_at: float | None = None) -> None:
        """Save a clip for a new best ("best") or a completed level ("complete"), if that's turned on.
        With "Name clips after the run" the file becomes e.g. "Bloodbath 87% new best 2026-12-01 16-22.mkv".
        `started_at` (time.monotonic()) is when the attempt started: the clip is cut to start there."""
        with self.cfg_lock:
            on = bool(self.cfg.get("obs_clip_enabled", False)) and bool(self.cfg.get(f"obs_clip_on_{kind}", True))
            rename = bool(self.cfg.get("obs_clip_rename", True))
            folders = bool(self.cfg.get("obs_clip_folders", False))
        # Whether or not a clip is wanted, a recording GD Quiet started is now kept.
        self.obs_clipper.note_run_worth_keeping()
        if not on or self._closing:
            return
        level = split_level_id(self._active_level_name)[0] if self._active_level_name else "Geometry Dash"
        what = "complete" if kind == "complete" else f"{percent:g}% new best"
        reason = f"{level} {what}"
        queued = self.obs_clipper.save_clip(
            reason, delay_s=COMPLETE_DELAY_S if kind == "complete" else CLIP_DELAY_S,
            rename_to=reason if rename else None, folder=level if rename and folders else None,
            run_started_at=started_at or None,
        )
        if not queued:
            self.obs_clipper.note_skipped(reason)

    def set_overlay_style(self, style: Any) -> dict[str, Any]:
        """The OBS overlay's look (OBS tab). The overlay picks it up within half a second."""
        with self.cfg_lock:
            merged = {**clean_overlay_style(self.cfg.get("overlay_style")), **(style if isinstance(style, dict) else {})}
            self.cfg["overlay_style"] = clean_overlay_style(merged)
        self._save_cfg()
        return self.get_state()

    def _obs_clip_state(self, cfg: dict[str, Any]) -> dict[str, Any]:
        return {
            "enabled": bool(cfg.get("obs_clip_enabled", False)),
            "has_password": bool(self._obs_password()),
            "status": dict(self.obs_clipper.status),
            "checks": dict(self.obs_clipper.checks),
            "on_best": bool(cfg.get("obs_clip_on_best", True)),
            "on_complete": bool(cfg.get("obs_clip_on_complete", True)),
            "from_recording": bool(cfg.get("obs_clip_long_attempts", False)),
        }

    # ---- OBS Overlay ----

    def _get_obs_overlay_status(self) -> dict[str, Any]:
        with self.cfg_lock:
            watching = bool(self.cfg.get("watch_enabled", True))
            threshold = float(self.cfg.get("mute_at_percent", 50.0))
            overlay_info = bool(self.cfg.get("overlay_level_info", True))
        with self.reading_lock:
            reading = self._latest_reading
        with self.test_lock:
            testing = bool(self.test_session.active)
        apps_muted = bool(self.audio_ctrl.is_muted)
        ducking = bool(self.audio_ctrl.is_ducking)
        deafened = bool(self.discord_ctrl.deafened_by_us)
        return {
            "watching": watching,
            "testing": testing,
            "percent": reading.percent if reading is not None else None,
            "threshold": threshold,
            "muted": bool(self.current_want_mute or apps_muted or deafened),
            "ducking": ducking,
            # Only turned down (the Audio mixer or Duck): say so instead of "Muted".
            "state_word": "Ducked" if ducking and not apps_muted and not deafened else "Muted",
            "level": split_level_id(self._active_level_name)[0] if self._active_level_name else "",
            "best": self._overlay_best(),
            "attempts": self._overlay_attempts() if overlay_info else None,
            "difficulty": self._overlay_difficulty() if overlay_info else "",
            "alert": dict(self._alert),
            "style": clean_overlay_style(self.cfg.get("overlay_style")),
            "bpm": self.heart.live_bpm if self._heart_on() and self.cfg.get("heart_overlay", True) else None,
        }

    def _overlay_attempts(self) -> int | None:
        with self.cfg_lock:
            profile = (self.cfg.get("level_profiles") or {}).get(self._active_level_key)
        if not isinstance(profile, dict):
            return None
        for key in ("gd_attempts", "attempts"):
            if isinstance(profile.get(key), int) and profile[key] > 0:
                return int(profile[key])
        return None

    def _overlay_difficulty(self) -> str:
        difficulty = self._active_difficulty()
        return DIFFICULTY_NAMES.get(str(difficulty), "") if difficulty else ""

    def _overlay_best(self) -> float | None:
        with self.cfg_lock:
            profile = (self.cfg.get("level_profiles") or {}).get(self._active_level_key)
        if isinstance(profile, dict) and isinstance(profile.get("gd_best"), (int, float)):
            return float(profile["gd_best"])
        bests = []
        if isinstance(profile, dict) and isinstance(profile.get("best_percent"), (int, float)):
            bests.append(float(profile["best_percent"]))
        if self._stats_key and self._stats_key == self._active_level_key:
            bests.append(float(self._stats_best))
        best = max(bests) if bests else 0.0
        return best if best > 0 else None

    def _queue_obs_overlay_control(self, payload: dict[str, Any]) -> bool:
        if self._closing:
            return False
        action = payload.get("action")
        if action == "watch":
            self.set_setting("watch_enabled", bool(payload.get("enabled", True)))
        elif action == "threshold":
            self.set_threshold(float(payload.get("value", 50.0)))
        return True

    def _start_obs_overlay(self, persist: bool = True) -> bool:
        try:
            self.obs_overlay_server.start()
        except Exception as exc:
            self._footer_message = f"OBS overlay failed: {exc}"
            return False
        if persist:
            with self.cfg_lock:
                self.cfg["obs_overlay_enabled"] = True
            self._save_cfg()
        return True

    def _stop_obs_overlay(self, persist: bool = True) -> None:
        self.obs_overlay_server.stop()
        if persist:
            with self.cfg_lock:
                self.cfg["obs_overlay_enabled"] = False
            self._save_cfg()

    def toggle_obs_overlay(self) -> dict[str, Any]:
        if self.obs_overlay_server.running:
            self._stop_obs_overlay(persist=True)
        else:
            self._start_obs_overlay(persist=True)
        return self.get_state()

    def preview_obs_overlay(self) -> dict[str, Any]:
        if not self.obs_overlay_server.running and not self._start_obs_overlay(persist=True):
            return self.get_state()
        webbrowser.open(self.obs_overlay_server.url)
        return self.get_state()

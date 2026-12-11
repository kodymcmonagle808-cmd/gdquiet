from __future__ import annotations

import atexit
from copy import deepcopy
import base64
import ctypes
from ctypes import wintypes
import io
import math
import os
import platform
from pathlib import Path
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import tkinter as tk
from typing import Any
import webbrowser

from PIL import Image
import psutil
import webview

from auth import DiscordAuth
from diagnostics import (build_report, had_hard_crash, install_crash_logging, log, mark_clean_exit, scrub_paths,
                         setup_logging, take_pending_crashes)
from difficulty_icons import DifficultyIcons
from heart_rate import CLIENT_ID as PULSOID_CLIENT_ID, KEYS_PAGE as PULSOID_KEYS_PAGE
from heart_rate import DeviceLogin, HeartRateMonitor, HeartRateStore, NotReady, PulsoidError, check_widget_url, scan_heart_monitors, validate_token
from level_lookup import LevelLookup
from perf_monitor import PerformanceMonitor
from run_tracker import FULL_RUN_MAX_START, DeathStats, RunTracker
import autostart
import online_api
from level_sync import LevelSync
from config import (
    DEFAULT_CONFIG, app_data_dir, checked_setting, clean_app_list, clean_app_volumes, clean_overlay_style, clean_stages, config_path,
    load_config, save_config,
)
from discord_hotkey import DiscordDeafenController, GlobalHotkeyWatcher, send_hotkey
from memory_reader import DIFFICULTIES, DIFFICULTY_NAMES, GD_VERSIONS, is_demon_difficulty
from media_control import MediaPauser
from obs_clips import COMPLETE_DELAY_S, CLIP_DELAY_S, ObsClipper
from obs_overlay import OverlayServer
from profiles import (
    MATCH_CUTOFF,
    apply_level_profile,
    build_level_profile,
    clean_level_id,
    find_lookalike_level,
    find_matching_profile,
    level_key,
    merge_duplicate_levels,
    new_auto_added_profile,
    profile_enabled,
    profile_key,
    profile_mute_until,
    profile_mutes_to_end,
    profile_threshold,
    NOT_GROUPED,
    startpos_base,
    startpos_parents,
)
from screen_reader import (
    ScreenPercentWatcher,
    ScreenReading,
    ScreenTestSession,
    find_window_client_rect,
    format_level_label,
    find_level_label_box,
    level_name_similarity,
    probe_level_label,
    split_level_id,
)
from updater import (
    APP_VERSION,
    UpdateError,
    UpdateInfo,
    check_for_update,
    check_latest_stable_release,
    cleanup_stale_update_files,
    current_executable_path,
    download_update,
    is_packaged_executable,
    is_prerelease_version,
    launch_update_swap_and_restart,
    launcher_path,
    restart_through_launcher,
    startup_executable_path,
    update_installed_launcher,
)
from window_audio import (
    GAME_EXES,
    AudioController,
    MuteTarget,
    play_chime,
    _friendly_name,
    app_peak_levels,
    list_mute_targets,
    list_open_window_processes,
    get_output_label,
    list_output_devices,
    rename_output_device,
    set_default_output,
    run_route_self_test,
)

from common import (
    PERCENT_PRESETS,
    RegionSelectorOverlay,
    _resource_path,
    fade_volume_for_percent,
    format_ocr_diagnostics,
)

from app_helpers import (  # noqa: F401 (also used by tests as web_ui.X)
    GD_GAME_KEYS,
    MEMORY_READ_KEYS,
    RESET_KEEPS_KEYS,
    _BITMAP,
    _BITMAPINFOHEADER,
    _ICONINFO,
    _ICON_WIN32,
    _NUMERIC_BOUNDS,
    _PRESET_MAP,
    _extract_exe_icon_png,
    _finite_pct,
    _memory_level_on,
    _setup_icon_win32,
    app_mute_level,
    default_mute_level,
    fade_levels,
    fit_report,
    fit_report_for_json,
    hotkey_problem,
    mixer_volumes,
    mute_levels,
    pre_mute_levels,
    set_clipboard_text,
    stage_volume_for,
)
from app_heart import HeartMixin, _WidgetPage  # noqa: F401
from app_telemetry import TelemetryMixin
from app_tracker import TrackerMixin
from app_obs import ObsMixin
from app_updates import UpdatesMixin
from app_levels import LevelsMixin
from app_audio import AudioMixin
from app_memory import MemoryMixin
from app_rules import RulesMixin


class GDQuietWebApp(
    HeartMixin, TelemetryMixin, TrackerMixin, ObsMixin, UpdatesMixin, LevelsMixin, AudioMixin, MemoryMixin, RulesMixin,
):
    """Backend controller powering the WebView2 HTML/CSS/JS desktop UI."""

    # How often an idle audio worker retries moving apps back from the recording output.
    PENDING_UNROUTE_RETRY_S = 5.0
    # How often it checks for apps Windows still has on a recording output.
    STUCK_CHECK_S = 30.0

    def __init__(self) -> None:
        self.window: webview.Window | None = None
        self._gui_up = threading.Event()     # the main window is up: other windows can open
        self._maximized = False

        setup_logging(app_data_dir())
        install_crash_logging(None if os.environ.get("GDQUIET_NO_LOG_FILE") else app_data_dir())
        log().info("GD Quiet %s starting", APP_VERSION)
        self.cfg_lock = threading.RLock()
        self._save_lock = threading.Lock()   # one settings write at a time (see _save_cfg)
        self._save_seq = 0     # settings copies taken to save, and the newest one written
        self._saved_seq = 0
        self.cfg = load_config()
        self._beta_notice = ""
        self._active_level_name = ""
        self._active_level_key = ""
        # Difficulty of the level being played (a memory_reader.DIFFICULTIES key), if known.
        self._active_level_difficulty: str | None = None
        self._tray_audio_override: bool | None = None
        self.tray_icon: Any | None = None

        self.audio_ctrl = AudioController(
            marker_path=app_data_dir() / "device_mute.json",
            route_marker_path=app_data_dir() / "route_mute.json",
            apps_marker_path=app_data_dir() / "app_mute.json",
            fallback_marker_path=app_data_dir() / "route_fallback_mute.json",
            game_marker_path=app_data_dir() / "game_audio_moved.json",
        )
        # Held for every change to what the audio worker applies (it's taken by
        # _apply_recording_mode below, so it has to exist first).
        self.apply_lock = threading.Lock()
        try:
            game = self.audio_ctrl.game
            still_wanted = bool(self.cfg.get("hide_game_audio", False)) and bool(self.cfg.get("recording_output_id"))
            if still_wanted and game.marker_target() == str(self.cfg.get("recording_output_id")):
                # Still on, same output: carry on (moving it back first would blip it into the headphones).
                game.adopt_marker()
            elif game.restore_from_marker():
                log().info("Moved Geometry Dash's sound back to your headphones (GD Quiet closed while it was moved)")
        except Exception:
            pass
        try:
            if self.audio_ctrl.device.restore_from_marker():
                log().info("Unmuted your output device (GD Quiet closed while it was muted)")
        except Exception:
            pass
        # Apps muted or turned down when GD Quiet last closed (Windows remembers it).
        for controller in (self.audio_ctrl.apps, self.audio_ctrl.route.fallback):
            try:
                fixed = controller.restore_from_marker()
                if fixed:
                    log().info("Unmuted %s (GD Quiet closed while they were muted)", ", ".join(fixed))
            except Exception:
                pass
        try:
            if self.audio_ctrl.route.restore_from_marker():
                log().info("Moved apps back to your headphones (GD Quiet closed while they were moved)")
        except Exception:
            pass
        self._apply_recording_mode()
        self._recording_test: dict[str, Any] | None = None
        self._outputs: list[tuple[str, str, bool]] = []
        self._outputs_at = 0.0
        self._outputs_refreshing = False
        self.discord_ctrl = DiscordDeafenController(
            toggle_cooldown_s=float(self.cfg.get("discord_cooldown_ms", 180)) / 1000.0,
            marker_path=app_data_dir() / "discord_deafened.json",
        )
        # GD Quiet closed unexpectedly while it had you deafened: say so (see left_deafened).
        self._deafen_left_on = self.discord_ctrl.left_deafened()
        if self._deafen_left_on:
            log().info("GD Quiet closed while it had Discord deafened: told the player")
        self._stuck_checked_at = 0.0   # 0: checked on the first idle tick after starting
        self._game_audio_checked_at = 0.0
        self._game_audio_quick_at = 0.0
        self._idle_work_at = 0.0
        self._clip_recording_checked_at = 0.0
        self._apply_cond = threading.Condition()
        self._pending_mute: bool | None = None
        self._pending_fade_volume: float | None = None
        self._pending_stage: float | None = None
        self._force_reapply = False
        self._apply_stop = False
        # Pauses music for apps set to "Pause" on the Audio mixer (and plays it again after).
        self.media = MediaPauser()
        self._media_paused_for: frozenset[str] = frozenset()
        # True while the Audio mixer's "Preview" is playing the mute levels.
        self._previewing = False
        self._preview_id = 0
        self._preview_level_key = ""
        self._apply_thread = threading.Thread(target=self._apply_worker, daemon=True)
        self._apply_thread.start()

        self.reading_lock = threading.Lock()
        self.test_lock = threading.RLock()
        self.test_session = ScreenTestSession(duration_s=float(self.cfg.get("test_duration_s", 30.0)))

        self.current_want_mute = False
        self._current_fade_volume: float | None = None
        # Volume of the mute stage reached before the threshold (Audio mixer), or None.
        self._current_stage: float | None = None
        self.global_hotkey = GlobalHotkeyWatcher(on_trigger=self._on_global_watch_toggle)
        self._watch_hotkey_status = "Inactive"

        self._pending_update: UpdateInfo | None = None
        self._latest_stable: UpdateInfo | None = None
        self._is_beta_build = is_prerelease_version(APP_VERSION)
        self._dismissed_update_version = ""
        self._dismissed_downgrade = False
        self._update_btn_text = "Check for updates"
        self._footer_message = (
            "GD Quiet closed unexpectedly while it had you deafened on Discord. "
            "If you still are, undeafen in Discord (or press your deafen hotkey)."
            if getattr(self, "_deafen_left_on", False) else ""
        )
        self._updating = False
        self._checking_updates = False
        self._update_check_lock = threading.Lock()

        self._last_level_label_raw = ""
        self._level_detection_error = ""
        self._level_scan_status = "idle"
        self._last_level_scan_at = 0.0
        # True while watching is on only because a switched-on level turned it on.
        # Leaving that level pauses watching again; any manual change clears it.
        self._watch_auto_on = False
        self._level_test: dict[str, Any] | None = None
        # Set once a "{levelName} ({levelID})" label has been read this session.
        self._seen_id_labels = False
        self._last_ignored_text = ""
        # The memory label (and level key) GD's own stats are being applied to.
        self._active_memory_label: str | None = None
        self._active_memory_key = ""
        self._gd_stats_saved_at = 0.0
        self._stats_run_start: float | None = None
        self._label_find: dict[str, Any] | None = None
        # Personal bests / attempts for the level being played (see _track_stats).
        self._stats_key = ""
        self._stats_peak = 0.0
        self._stats_low = 0
        self._stats_prev: float | None = None
        self._stats_prev2: float | None = None
        self._stats_best = 0.0
        self._stats_pending: dict[str, dict[str, float]] = {}
        self._stats_last_flush = 0.0

        self.difficulty_icons = DifficultyIcons(app_data_dir())
        # Difficulty and stars by level ID, for levels not read from game memory.
        self.level_lookup = LevelLookup(app_data_dir())
        self.auth = DiscordAuth(app_data_dir() / "session.bin")
        self.auth.load()
        self._merge_duplicate_levels(reason="startup")
        self.level_sync = LevelSync(
            self.auth, app_data_dir(), self._get_level_profiles, self._replace_level_profiles,
            get_profiles_ref=self._level_profiles_ref,
        )

        # "Share lag stats" (off until turned on, see _stats_loop): before the screen
        # watcher starts, since every reading is noted for it.
        self._stats_lock = threading.Lock()
        self._stats_reset(time.monotonic())
        # Heart rate tab (beta): reads Pulsoid only once its terms are accepted, it's
        # switched on and connected. Everything stays in heart_rate.db on this PC.
        # (Before the watcher and the OBS overlay: both use it from their first reading.)
        self.heart_store = HeartRateStore(app_data_dir() / "heart_rate.db")
        self.heart = HeartRateMonitor(
            self.heart_store, self._heart_source, self._heart_on, self._heart_context, log=log().info,
            open_page=self._open_widget_page,
        )
        self.heart_login: DeviceLogin | None = None
        self.heart.start()

        # Runs, deaths and alerts: set up before the OBS overlay server and the screen
        # watcher start below, whose threads use them from their first reading (5.4.0
        # restarted the watcher with "no attribute '_last_menu_at'" when it was after).
        self.runs = RunTracker()
        self._rules_init()
        self.deaths = DeathStats(app_data_dir() / "deaths.json")
        self._deaths_saved_at = 0.0
        self._last_menu_at = 0.0
        self._run_best_before = 0.0
        # Bests seen this session, per level: the saved profile only catches up every
        # few seconds, and a run right after a new best has to beat that new best.
        self._session_bests: dict[str, float] = {}
        self._alert: dict[str, Any] = {"id": 0, "text": ""}

        self.obs_clipper = ObsClipper(
            self._obs_clip_settings, log=log().info, get_options=self._obs_clip_options,
            marker_path=app_data_dir() / "obs-recording.json",
        )
        # GD Quiet closed unexpectedly while its own recording ran: stop that recording now.
        if (app_data_dir() / "obs-recording.json").exists():
            threading.Thread(target=self._recover_obs_recording, daemon=True).start()
        self._clip_in_level = False   # what the clipper was last told: in a level or not
        self._clip_out_since: float | None = None   # when the game first read as out of the level
        self.obs_overlay_server = OverlayServer(
            get_status=self._get_obs_overlay_status,
            on_control=self._queue_obs_overlay_control,
        )

        self._closing = False
        self._force_exit = False
        self._last_audio_enforce_at = 0.0
        self._all_targets: list[MuteTarget] = []
        self._open_processes: list[dict[str, str]] = []
        self._icon_cache: dict[str, str | None] = {}
        self._latest_reading: ScreenReading | None = None
        self._cached_preview_reading_id: int | None = None
        self._cached_preview_url: str | None = None
        self._region_picking = False

        if self.cfg.get("obs_overlay_enabled", False):
            self._start_obs_overlay(persist=False)

        self._apply_watch_toggle_hotkey()
        self._refresh_windows()
        self._refresh_target_windows()

        self.watcher = ScreenPercentWatcher(
            get_settings=self._watcher_settings,
            on_reading=self._on_screen_reading,
            on_level_result=self._on_level_result,
        )
        self.watcher.start()
        self.level_sync.start()
        self.perf = PerformanceMonitor(app_data_dir() / "performance.json", self._perf_context)
        self.perf.start()
        threading.Thread(target=self._stats_loop, daemon=True, name="GDQuiet-LagStats").start()
        threading.Thread(target=self._crash_loop, daemon=True, name="GDQuiet-CrashReports").start()
        threading.Thread(target=self._tracker_loop, daemon=True, name="GDQuiet-Tracker").start()
        threading.Thread(target=self._rules_loop, daemon=True, name="GDQuiet-Rules").start()

        self._start_tray_icon()
        atexit.register(self._cleanup_sync)

        if is_packaged_executable():
            cleanup_stale_update_files(current_executable_path())
            self._sync_autostart()
            threading.Thread(target=self._keep_launcher_current, daemon=True).start()

        self._update_thread = threading.Thread(target=self._update_scheduler_loop, daemon=True)
        self._update_thread.start()

    # The window is titled STARTING_TITLE until the page has loaded, then WINDOW_TITLE.
    # The launcher keeps its progress bar up until a window titled "GD Quiet" exists;
    # the window used to exist (blank) seconds before the page in it was ready, so the
    # bar finished and closed and GD Quiet showed up ~5 s later.
    WINDOW_TITLE = "GD Quiet"
    STARTING_TITLE = "GD Quiet (starting)"
    UI_READY_FALLBACK_S = 20.0

    def attach_window(self, window: webview.Window) -> None:
        self.window = window
        window.events.closing += self._on_window_closing
        # Follow maximizing done outside the button too (Win+Up, snapping): the flag
        # went stale, and the button then took two clicks.
        try:
            window.events.maximized += self._on_window_maximized
            window.events.restored += self._on_window_restored
        except Exception:
            pass
        self._ui_ready = False

        def fallback() -> None:
            # Never stay "starting" (the page failed to load or call in): title it anyway.
            time.sleep(self.UI_READY_FALLBACK_S)
            self.ui_ready()

        threading.Thread(target=fallback, daemon=True).start()

    def ui_ready(self) -> None:
        """The page has loaded and shown its first state: take the real title."""
        if getattr(self, "_ui_ready", False) or self.window is None:
            return
        self._ui_ready = True
        self._gui_up.set()
        try:
            self.window.set_title(self.WINDOW_TITLE)
        except Exception:
            pass

    def _on_window_closing(self) -> bool:
        if self._force_exit:
            self._hide_while_closing()
            self._shutdown_and_save()
            return True
        with self.cfg_lock:
            close_to_tray = bool(self.cfg.get("close_to_tray", False))
        if close_to_tray and self.tray_icon is not None and self.window is not None:
            try:
                self.window.hide()
            except Exception:
                pass
            return False
        self._hide_while_closing()
        self._shutdown_and_save()
        return True

    def _hide_while_closing(self) -> None:
        """pywebview runs this close handler on the window's own thread, so the window
        froze ("Not responding") for the whole cleanup: seconds, more with clips to
        finish. Hidden first, it just goes away while the cleanup runs."""
        if self.window is None:
            return
        try:
            self.window.hide()
        except Exception:
            pass

    def _shutdown_and_save(self) -> None:
        self._cleanup_sync()
        self._save_cfg()

    def _snapshot_cfg(self) -> dict[str, Any]:
        with self.cfg_lock:
            return dict(self.cfg)

    def _watcher_settings(self) -> dict[str, Any]:
        """Settings for the screen watcher, plus where the mute zone ends right now."""
        cfg = self._snapshot_cfg()
        if self._rule_threshold_override is not None:
            cfg["mute_at_percent"] = self._rule_threshold_override   # a rule's "mute at" (this attempt)
        cfg["mute_zone_end"] = self._mute_zone_end(cfg)
        return cfg

    def _mute_zone_end(self, cfg: dict[str, Any]) -> float | None:
        """The % where audio comes back mid-run, or None (muted to the end).

        The level you're playing uses its own "unmute at" when it has one (and is
        switched on with its own %); otherwise the overall setting. Only an end
        above the mute % and below 100 makes a zone.
        """
        end: float | None = None
        key = self._active_level_key
        profile = (cfg.get("level_profiles") or {}).get(key) if key else None
        if isinstance(profile, dict) and profile_enabled(profile) and profile_threshold(profile) is not None:
            if profile_mutes_to_end(profile):
                return None   # this level: muted to the end
            end = profile_mute_until(profile)
        if end is None:
            try:
                overall = float(cfg.get("mute_until_percent") or 0.0)
            except (TypeError, ValueError):
                overall = 0.0
            end = overall if overall > 0 else None
        try:
            threshold = float(cfg.get("mute_at_percent", 50.0))
        except (TypeError, ValueError):
            threshold = 50.0
        return end if end is not None and threshold < end < 100.0 else None

    def _save_cfg(self) -> None:
        """Save the config. A failed write is logged, never raised: it's called
        from the watcher and sync threads too, and the settings stay in memory
        (the next save writes them).

        Only a shallow copy is taken under the settings lock; the JSON is written
        after releasing it. Writing under it held the lock 23 ms with 1,000 levels
        (66 ms with 3,000), and the % watcher waits on that lock every frame.
        Values are replaced, never edited in place, so the copy can't change while
        it's written. The settings lock is let go before _save_lock is taken (never
        the other way round, so a caller holding the settings lock can't deadlock),
        and each copy is numbered so an older one never overwrites a newer one."""
        with self.cfg_lock:
            self._save_seq += 1
            seq = self._save_seq
            snapshot = dict(self.cfg)
        with self._save_lock:
            if seq < self._saved_seq:
                return   # a newer copy is already on disk
            try:
                save_config(snapshot)
                self._saved_seq = seq
            except Exception as exc:
                log().error("Couldn't save settings: %s", exc)
                self._footer_message = f"Couldn't save settings: {exc}"

    # ---- Window actions ----

    def window_minimize(self) -> None:
        if self.window is not None:
            try:
                self.window.minimize()
            except Exception:
                pass

    def _on_window_maximized(self, *_args: Any) -> None:
        self._maximized = True

    def _on_window_restored(self, *_args: Any) -> None:
        self._maximized = False

    def window_toggle_maximize(self) -> None:
        if self.window is None:
            return
        try:
            if self._maximized:
                self.window.restore()
                self._maximized = False
            else:
                self.window.maximize()
                self._maximized = True
        except Exception:
            pass

    def window_close(self) -> None:
        with self.cfg_lock:
            close_to_tray = bool(self.cfg.get("close_to_tray", False))
        if close_to_tray and self.tray_icon is not None and self.window is not None:
            try:
                self.window.hide()
            except Exception:
                pass
            return
        self._force_exit = True
        if self.window is not None:
            try:
                self.window.destroy()
            except Exception:
                pass

    def _apply_window_preferences(self) -> None:
        if self.window is None:
            return
        with self.cfg_lock:
            on_top = bool(self.cfg.get("always_on_top", False))
        try:
            self.window.on_top = on_top
        except Exception:
            pass

    # ---- Tray ----

    def _start_tray_icon(self) -> None:
        try:
            import pystray
        except Exception:
            return
        logo_path = _resource_path("logo.png")
        try:
            if logo_path.is_file():
                with Image.open(logo_path) as im:
                    tray_img = im.convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
            else:
                tray_img = Image.new("RGBA", (64, 64), (90, 82, 201, 255))
        except Exception:
            tray_img = Image.new("RGBA", (64, 64), (90, 82, 201, 255))

        menu = pystray.Menu(
            pystray.MenuItem("Show GD Quiet", lambda _i, _item: self._show_window(), default=True),
            pystray.MenuItem(
                lambda _item: "Pause Watching" if self.cfg.get("watch_enabled", True) else "Resume Watching",
                lambda _i, _item: self.toggle_watching(),
            ),
            pystray.MenuItem("Unmute & Undeafen All", lambda _i, _item: self.force_restore_all()),
            pystray.MenuItem("Exit", lambda _i, _item: self._exit_from_tray()),
        )
        try:
            icon = pystray.Icon("gdquiet", tray_img, "GD Quiet", menu)
            self.tray_icon = icon
            threading.Thread(target=icon.run, daemon=True).start()
        except Exception:
            self.tray_icon = None

    def _show_window(self) -> None:
        if self.window is None:
            return
        self._window_hidden_cache = None   # the page speeds back up straight away
        try:
            self.window.show()
            # restore() also un-maximizes: a window you had maximized came back small.
            if self._maximized:
                self.window.maximize()
            else:
                self.window.restore()
        except Exception:
            pass

    def _exit_from_tray(self) -> None:
        self._force_exit = True
        self._shutdown_and_save()
        if self.window is not None:
            try:
                self.window.destroy()
            except Exception:
                pass

    # ---- State Snapshot for UI ----

    def _describe_region_mode(self) -> str:
        with self.cfg_lock:
            mode = self.cfg.get("watch_mode")
            reg = self.cfg.get("custom_region")
        if mode == "custom_region" and isinstance(reg, dict):
            preset = reg.get("preset")
            if preset:
                return f"Preset: {preset}"
            if reg.get("kind") == "window_rel":
                return "Custom box (locked to window)"
            if reg.get("kind") == "screen":
                return f"Custom screen ({reg.get('width')}x{reg.get('height')})"
        return "Auto top 12%"

    def _get_preview_data_url(self, reading: ScreenReading | None) -> str | None:
        if reading is None or reading.preview_image is None:
            # Return the last cached preview so the frontend keeps showing it
            # between preview_interval ticks instead of flickering.
            return self._cached_preview_url
        rid = id(reading)
        if self._cached_preview_reading_id == rid and self._cached_preview_url is not None:
            return self._cached_preview_url
        try:
            thumb = reading.preview_image.copy()
            thumb.thumbnail((520, 180), Image.Resampling.BILINEAR)   # LANCZOS cost far more, 4x a second
            buf = io.BytesIO()
            thumb.save(buf, format="PNG")
            encoded = base64.b64encode(buf.getvalue()).decode("ascii")
            url = f"data:image/png;base64,{encoded}"
            self._cached_preview_reading_id = rid
            self._cached_preview_url = url
            return url
        except Exception:
            return None

    TEST_CHART_POINTS = 400

    # Settings the page never reads, left out of its 4-times-a-second refresh: all the
    # level profiles were sent twice (here and as "levels"), 230 KB with 440 levels.
    PAGE_SKIPS_CFG = ("level_profiles", "recording_output_history", "routed_apps_history", "obs_ws_password_enc",
                      "pulsoid_token_enc", "heart_online_key_enc", "heart_widget_url_enc", "google_refresh_enc",
                      "tracker_memory", "rules")   # (the Rules tab asks for its rules itself)

    def get_state(self, want_preview: bool = True, slim: bool = False) -> dict[str, Any]:
        """Everything the page shows. `want_preview`: the Screen capture page (the only
        place the capture preview shows) is open; otherwise the preview isn't encoded.
        `slim` (the page's own refresh): settings it never reads are left out."""
        with self.cfg_lock:
            cfg_copy = dict(self.cfg)

        deafened = self.discord_ctrl.deafened_by_us
        apps_muted = self.audio_ctrl.is_muted
        apps_ducked = self.audio_ctrl.is_ducking

        with self.test_lock:
            active_test = self.test_session.active
            completed_test = self.test_session.completed
            remaining = self.test_session.remaining_seconds()
            elapsed = self.test_session.elapsed_seconds()
            duration = self.test_session.duration_s
            valid_reads = self.test_session.valid_reads
            peak = self.test_session.peak_percent
            last_pct = self.test_session.last_percent
            milestones = list(self.test_session.milestones)
            samples = list(self.test_session.samples)
            if len(samples) > self.TEST_CHART_POINTS:
                # Fast memory reading records up to 250 readings a second: the chart only
                # needs a few hundred, and sending them all 4 times a second lagged the window.
                step = len(samples) / self.TEST_CHART_POINTS
                samples = [samples[int(i * step)] for i in range(self.TEST_CHART_POINTS - 1)] + [samples[-1]]
            if active_test and remaining <= 0.0:
                self.test_session.stop()
                active_test = False
                completed_test = True
                self._end_screen_test()
            passed, headline, detail = self.test_session.summary() if completed_test else (False, "", "")

        if active_test:
            st_code, st_head = "testing", f"TESTING ({int(round(duration))}S)"
        elif not cfg_copy.get("watch_enabled", True):
            st_code, st_head = "paused", "WATCHER PAUSED"
        elif apps_muted or deafened:
            st_code, st_head = "muted", "MUTED"
        elif apps_ducked:
            st_code, st_head = "ducking", "DUCKING"
        else:
            st_code, st_head = "watching", "WATCHING"

        if deafened and apps_muted:
            st_sub = "Apps & Discord: Muted"
        elif deafened:
            st_sub = "Discord: Deafened" + (" · Apps Ducked" if apps_ducked else "")
        elif apps_muted:
            st_sub = "Apps: Muted"
        elif apps_ducked:
            st_sub = "Apps: Ducked"
        elif not cfg_copy.get("watch_enabled", True):
            st_sub = "Waiting for a run"
        else:
            st_sub = "Audio & Discord: Clear"

        with self.reading_lock:
            reading = self._latest_reading

        if reading is not None:
            diag, _ = format_ocr_diagnostics(reading)
            reading_dict = {
                "percent": reading.percent,
                "raw_text": reading.raw_text,
                "should_mute": reading.should_mute,
                "is_playing": reading.is_playing,
                "status_text": reading.status_text,
                "scan_ms": reading.scan_ms,
                "diagnostic": diag,
                "preview_data_url": self._get_preview_data_url(reading) if want_preview else None,
            }
        else:
            self._cached_preview_url = None
            self._cached_preview_reading_id = None
            reading_dict = {
                "percent": None,
                "raw_text": "",
                "should_mute": False,
                "is_playing": False,
                "status_text": "Waiting for Geometry Dash..." if cfg_copy.get("watch_enabled", True) else "Screen watcher paused",
                "scan_ms": 0.0,
                "diagnostic": "Raw OCR: (waiting)",
                "preview_data_url": None,
            }

        reg = cfg_copy.get("custom_region")
        if cfg_copy.get("watch_mode") == "custom_region" and isinstance(reg, dict):
            capture_short = str(reg.get("preset")) if reg.get("preset") else "Custom"
        else:
            capture_short = "Auto"

        if active_test:
            test_status_text = f"{remaining:4.1f}s left"
            verdict = "Test running — switch to Geometry Dash and play a level!"
        elif completed_test:
            test_status_text = f"Done ({int(round(duration))}s)"
            verdict = f"{headline} — {detail}"
        else:
            test_status_text = "Ready to test"
            verdict = (
                'Start a level in Geometry Dash with "Show Percentage" enabled, '
                f"then select Start {int(round(duration))}s test."
            )

        pending_upd = None
        show_banner = False
        if self._pending_update is not None and self._pending_update.update_available:
            pending_upd = {
                "latest_version": self._pending_update.latest_version,
                "tag_name": self._pending_update.tag_name,
                "release_notes": self._pending_update.release_notes or "",
            }
            show_banner = self._pending_update.latest_version != self._dismissed_update_version

        profile_count = len(cfg_copy.get("level_profiles") or {})
        if not cfg_copy.get("level_label_enabled", False):
            level_det_status = "Level label reading is off"
        elif self._level_detection_error:
            level_det_status = f"Level label error: {self._level_detection_error[:80]}"
        elif _memory_level_on(cfg_copy):
            level_det_status = f"Reading the level from game memory · {profile_count} saved profiles"
        else:
            level_det_status = f"Reading Eclipse level label · {profile_count} saved profiles"
        active_profile = (
            f"Level profile: {self._active_level_name}"
            if self._active_level_name
            else "No level detected yet"
        )
        level_region = cfg_copy.get("level_label_region")
        if isinstance(level_region, dict) and level_region.get("kind"):
            level_region_desc = "Custom box (also checks above and below it)"
        else:
            level_region_desc = "Default · left 30% of the game window"

        latest_stable_dict = (
            {
                "version": self._latest_stable.latest_version,
                "tag_name": self._latest_stable.tag_name,
                "is_downgrade": self._latest_stable.is_downgrade,
                "release_notes": self._latest_stable.release_notes or "",
            }
            if self._latest_stable is not None
            else None
        )
        show_downgrade_banner = bool(
            self._is_beta_build
            and not cfg_copy.get("beta_updates", False)
            and not self._dismissed_downgrade
            and self._latest_stable is not None
            and self._latest_stable.is_downgrade
        )

        return {
            "app_version": APP_VERSION,
            "is_beta_build": self._is_beta_build,
            "latest_stable": latest_stable_dict,
            "show_downgrade_banner": show_downgrade_banner,
            "config_path": str(config_path()),
            "cfg": {k: v for k, v in cfg_copy.items() if k not in self.PAGE_SKIPS_CFG} if slim else cfg_copy,
            "status": {
                "code": st_code,
                "headline": st_head,
                "sub": st_sub,
                "deafened_by_us": deafened,
            },
            "reading": reading_dict,
            "targets": [
                {
                    "process_name": t.process_name,
                    "display_name": t.display_name,
                    "window_titles": list(t.window_titles),
                    "has_audio": t.has_audio,
                    "currently_muted": t.currently_muted,
                    "icon_data_url": self._icon_cache.get(t.process_name.lower()),
                }
                for t in self._all_targets
            ],
            "open_processes": list(self._open_processes),
            "capture_short": capture_short,
            "region_description": self._describe_region_mode(),
            "watch_hotkey_status": self._watch_hotkey_status,
            # Hotkeys saved before GD's keys were refused: shown as warnings.
            "hotkey_warnings": {
                "deafen": hotkey_problem(cfg_copy.get("deafen_hotkey"), "deafen"),
                "watch": hotkey_problem(cfg_copy.get("watch_toggle_hotkey"), "watch"),
            },
            "active_level_profile": active_profile,
            "level_detection_status": level_det_status,
            "level_label": {
                "region_description": level_region_desc,
                "last_raw": self._last_level_label_raw,
                "active_level": self._active_level_name,
                "scan_status": self._level_scan_status_text(cfg_copy),
                "mute_gate": self._level_mute_gate_text(cfg_copy),
                "test": self._level_test,
                "find": self._label_find,
            },
            "account": self.auth.to_state(),
            "level_sync": self.level_sync.to_state(),
            "levels": self._levels_state(cfg_copy),
            "difficulties": [
                {
                    "id": d,
                    "name": DIFFICULTY_NAMES[d],
                    "start_pct": (cfg_copy.get("level_difficulty_start_pct") or {}).get(d)
                    if isinstance(cfg_copy.get("level_difficulty_start_pct"), dict) else None,
                }
                for d in DIFFICULTIES
            ],
            "beta_updates_notice": self._beta_notice,
            "memory_reading": self._memory_reading_state(cfg_copy),
            "pending_update": pending_upd,
            "show_update_banner": show_banner,
            "update_btn_text": self._update_btn_text,
            "updating": self._updating,
            "checking_updates": self._checking_updates,
            "footer_message": self._footer_message,
            "recording_test": self._recording_test,
            "recording": self._recording_state(),
            "mixer": self._mixer_state(cfg_copy),
            "obs_clips": self._obs_clip_state(cfg_copy),
            "overlay_style": clean_overlay_style(cfg_copy.get("overlay_style")),
            "obs": {
                "running": self.obs_overlay_server.running,
                "url": self.obs_overlay_server.url,
                "status_text": (
                    f"Running locally on {self.obs_overlay_server.url}"
                    if self.obs_overlay_server.running
                    else "Stopped"
                ),
            },
            "test": {
                "active": active_test,
                "completed": completed_test,
                "passed": passed,
                "ratio": max(0.0, min(1.0, elapsed / duration if duration > 0 else 1.0)) if (active_test or completed_test) else 0.0,
                "duration_s": duration,
                "status_text": test_status_text,
                "last_percent": last_pct,
                "peak_percent": peak,
                "valid_reads": valid_reads,
                "milestones": milestones,
                "samples": samples,
                "verdict": verdict,
            },
        }

    # ---- Settings & Controls ----

    # Messages for a value that couldn't be used. Each input handler clears the last
    # one first: it stayed on screen after a correct value, as if that was refused.
    INPUT_ERRORS = ("That needs to be a number.", "Unmute at needs to be above the mute %")

    def _clear_input_error(self) -> None:
        if self._footer_message.startswith(self.INPUT_ERRORS):
            self._footer_message = ""

    def set_threshold(self, pct: Any) -> dict[str, Any]:
        self._clear_input_error()
        clamped = _finite_pct(pct)
        if clamped is None:
            self._footer_message = "That needs to be a number."
            return self.get_state()
        with self.cfg_lock:
            self.cfg["mute_at_percent"] = clamped
            self._sync_active_level_threshold(clamped)
            unmute_100 = bool(self.cfg.get("unmute_at_100", True))
        self._save_cfg()
        if clamped >= 99.95 and unmute_100:
            # Muting at 100% and unmuting at 100% cancel out: it never muted, silently.
            self._footer_message = "Muting at 100% does nothing while \"Unmute at 100%\" is on. Turn that off to mute the ending."
        return self.get_state()

    # Kept by GD Quiet itself (levels, histories, IDs, devices): the page changes
    # them through their own actions, never as a plain setting.
    PAGE_NEVER_SETS = ("level_profiles", "rules", "recording_output_history", "routed_apps_history", "stats_install_id",
                       "heart_ble_address", "heart_ble_name", "heart_widget_host", "google_refresh_enc",
                       "tracker_sheet_id", "tracker_sheet_title", "tracker_tab", "tracker_memory", "tracker_last_sync")

    def set_setting(self, key: str, value: Any) -> dict[str, Any]:
        self._clear_input_error()
        if key not in DEFAULT_CONFIG:
            log().warning("Ignored unknown setting %r", key)
            return self.get_state()
        if key in self.PAGE_NEVER_SETS:
            log().warning("Ignored setting %r: only GD Quiet itself changes it", key)
            return self.get_state()
        if key not in _NUMERIC_BOUNDS:
            ok, fixed = checked_setting(key, value)
            if not ok:
                # The wrong kind of value (text for an on/off switch: "false" counted as on;
                # a list for the GD version crashed this; text for the levels broke the page).
                log().warning("Ignored setting %r: wrong kind of value (%s)", key, type(value).__name__)
                return self.get_state()
            value = fixed
        if key == "hidden_tabs":
            # Tab names only; Overview and Settings can't be hidden (or you couldn't get back).
            value = sorted({str(v) for v in value if isinstance(v, str) and v.isalnum() and len(v) <= 20}
                           - {"overview", "settings"})
        if key in _NUMERIC_BOUNDS:
            try:
                parsed = float(value)
            except (TypeError, ValueError):
                self._footer_message = "That needs to be a number."
                return self.get_state()
            if parsed != parsed or parsed in (float("inf"), float("-inf")):
                self._footer_message = "That needs to be a number."
                return self.get_state()
        if key == "memory_gd_version" and value not in GD_VERSIONS:
            return self.get_state()
        if key == "audio_mode" and value not in ("mute", "duck"):
            return self.get_state()
        if key == "fade_in_mode" and value not in ("off", "slow", "fast"):
            return self.get_state()
        if key == "app_mute_volumes":
            value = clean_app_volumes(value)
        if key == "mute_stages":
            value = clean_stages(value)
        if key == "pause_apps":
            value = clean_app_list(value)
        if key == "overlay_style":
            value = clean_overlay_style(value)
        if key == "obs_ws_password_enc":
            return self.get_state()   # only set_obs_password() stores it (encrypted)
        if key in ("pulsoid_token_enc", "heart_online_id", "heart_online_key_enc", "heart_rate_accepted",
                   "heart_widget_url_enc", "heart_widget_host"):
            return self.get_state()   # only the Heart rate tab's own actions set these
        if key in ("memory_read_speed", "memory_level_speed") and value not in ("fast", "normal", "saver"):
            return self.get_state()
        if key == "levels_sort" and value not in ("name", "recent", "best", "attempts", "difficulty", "threshold"):
            return self.get_state()
        if key == "levels_filter" and value not in ("all", "favorites", "demons", "on", "off", "zone"):
            return self.get_state()
        if key == "memory_reading_accepted":
            if value:
                # Only accept_memory_reading() turns this on (after the warning is read).
                return self.get_state()
            return self.withdraw_memory_reading()
        if key in MEMORY_READ_KEYS and value:
            with self.cfg_lock:
                accepted = bool(self.cfg.get("memory_reading_accepted", False))
            if not accepted:
                self._footer_message = "Read the warning on the Game memory page and accept it first."
                return self.get_state()
        if key == "beta_updates" and value:
            self._beta_notice = (
                "Beta updates are on. Betas try new features early and may have bugs. "
                "You can downgrade to stable anytime."
            )
        elif key == "beta_updates":
            self._beta_notice = ""

        if key in _NUMERIC_BOUNDS:
            min_v, max_v, is_int = _NUMERIC_BOUNDS[key]
            parsed = float(value)
            clamped = max(min_v, min(max_v, parsed))
            value = int(round(clamped)) if is_int else round(clamped, 3)
        if key not in ("deafen_hotkey", "watch_toggle_hotkey"):
            log().info("Setting changed: %s = %r", key, value)

        with self.cfg_lock:
            self.cfg[key] = value
            if key == "keep_audio_in_recordings":
                self.cfg["keep_audio_in_recordings_chosen"] = True
            if key == "recording_output_id" and value:
                self._remember_recording_output(str(value))
            if key == "mute_at_percent":
                self._sync_active_level_threshold(float(value))
            turn_on_levels = (
                key in ("memory_read_level_id", "memory_read_level_name") and bool(value)
                and not self.cfg.get("level_label_enabled", False)
            )
            if turn_on_levels:
                # Reading the level needs level detection on; memory replaces the Eclipse label.
                self.cfg["level_label_enabled"] = True
        self._save_cfg()
        if turn_on_levels:
            log().info("Setting changed: level_label_enabled = True (for memory level reading)")

        if key in ("obs_clip_enabled", "obs_clip_long_attempts", "obs_clip_on_best", "obs_clip_on_complete"):
            self._refresh_clip_recording()
        if key == "hide_game_audio":
            with self.apply_lock:
                self._apply_game_audio()
            log().info("Geometry Dash's sound %s", "moved to the recording output" if value else "back on your headphones")
        if key in ("audio_mode", "keep_audio_in_recordings", "recording_output_id"):
            self._apply_recording_mode()
            # Under apply_lock, like the audio worker's own restores: without it, this
            # could undo a mute the worker was putting on at the same moment.
            with self.apply_lock:
                if self.audio_ctrl.has_active_effect:
                    self.audio_ctrl.restore()
            with self._apply_cond:
                self._force_reapply = True
                self._apply_cond.notify_all()
        elif key in ("ducking_volume", "app_mute_volumes", "mute_stages"):
            self._reapply_if_active()
        elif key == "discord_cooldown_ms":
            self.discord_ctrl.set_cooldown_ms(float(value))
        elif key == "test_duration_s":
            with self.test_lock:
                self.test_session.duration_s = float(value)
        elif key == "show_background_audio":
            self._refresh_windows()
        elif key == "rules_enabled" and not value:
            self._rules_clear_attempt()   # a rule's mute for this attempt ends with the switch
        elif key == "watch_enabled":
            self._watch_auto_on = False
            self._tray_audio_override = None
            if not value:
                self._apply_mute_state(False)
        elif key == "always_on_top":
            self._apply_window_preferences()
        elif key == "start_with_windows":
            self._apply_start_with_windows(bool(value))
        elif key == "mute_until_percent" and value:
            with self.cfg_lock:
                threshold = float(self.cfg.get("mute_at_percent", 50.0))
            if float(value) <= threshold or float(value) >= 100:
                self._footer_message = (
                    f"Unmute again at only works above the mute % ({threshold:g}%) and below 100%."
                )
        elif key == "beta_updates":
            self._dismissed_update_version = ""
            if not value:
                self._pending_update = None
                self._dismissed_downgrade = False
            threading.Thread(target=lambda: self._check_updates_sync(silent=False), daemon=True).start()
        elif key == "auto_deafen" and not value:
            if self.discord_ctrl.deafened_by_us:
                with self.cfg_lock:
                    hk = self.cfg.get("deafen_hotkey")
                self.discord_ctrl.set_deafened(False, hk, False)
        elif key == "level_label_enabled":
            if not value:
                self._active_level_name = ""
                self._active_level_key = ""
                self._active_level_difficulty = None
                self._last_level_label_raw = ""
                self._level_detection_error = ""
                self._level_scan_status = "idle"
                self._last_level_scan_at = 0.0
                self._level_test = None

        return self.get_state()

    def _pre_active(self) -> bool:
        """Apps are being turned down before the threshold (a fade or a mute stage)."""
        return self._current_fade_volume is not None or self._current_stage is not None

    def _mixer_profile(self, cfg: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """The switched-on level being played, whose own mixer levels are used (else None)."""
        cfg = self.cfg if cfg is None else cfg
        if not cfg.get("level_label_enabled", False) or not self._active_level_key:
            return None
        profile = (cfg.get("level_profiles") or {}).get(self._active_level_key)
        return profile if isinstance(profile, dict) and profile_enabled(profile) else None

    def _pause_targets(self) -> frozenset[str]:
        """Selected apps set to "Pause" on the Audio mixer (cfg_lock held)."""
        selected = {str(a).lower() for a in self.cfg.get("selected_apps") or []}
        return frozenset(selected & {str(a).lower() for a in self.cfg.get("pause_apps") or []})

    def _sync_media_pause(self, wanted: frozenset[str]) -> None:
        """Pause the music of `wanted` apps once per mute (not on every re-apply,
        so pressing play yourself mid-run sticks), and play it again after."""
        try:
            dropped = self._media_paused_for - wanted
            if wanted and dropped:
                # Apps taken off the list (or set back to mute) mid-run: their music plays again now.
                resumed = self.media.resume(dropped)
                if resumed:
                    log().info("Played music again: %s", ", ".join(resumed))
                self._media_paused_for = self._media_paused_for & wanted
            if wanted and wanted != self._media_paused_for:
                self.media.pause(wanted - self._media_paused_for)
                self._media_paused_for = wanted
            elif not wanted and self._media_paused_for:
                self._media_paused_for = frozenset()
                resumed = self.media.resume()
                if resumed:
                    log().info("Played music again: %s", ", ".join(resumed))
        except Exception as exc:
            log().warning("Couldn't pause or play music: %s", exc)

    def _reapply_if_active(self) -> None:
        """Use changed levels right away if GD Quiet is muting, fading or previewing now."""
        if self._previewing:
            self._apply_preview_levels()
        elif self.current_want_mute or self._pre_active():
            with self._apply_cond:
                self._force_reapply = True
                self._apply_cond.notify_all()

    def toggle_watching(self) -> dict[str, Any]:
        with self.cfg_lock:
            new_state = not bool(self.cfg.get("watch_enabled", True))
            self.cfg["watch_enabled"] = new_state
        self._save_cfg()
        self._watch_auto_on = False
        self._tray_audio_override = None
        if not new_state:
            self._apply_mute_state(False)
        return self.get_state()

    def _on_global_watch_toggle(self) -> None:
        if not self._closing:
            self.toggle_watching()

    def _apply_watch_toggle_hotkey(self) -> None:
        with self.cfg_lock:
            hk = self.cfg.get("watch_toggle_hotkey")
        ok, status = self.global_hotkey.set_hotkey(hk if isinstance(hk, dict) else None)
        if not isinstance(hk, dict):
            self._watch_hotkey_status = "Inactive"
        else:
            self._watch_hotkey_status = status

    def set_watch_hotkey(self, spec: dict[str, Any]) -> dict[str, Any]:
        problem = hotkey_problem(spec, "watch")
        if problem:
            self._footer_message = problem
            return self.get_state()
        with self.cfg_lock:
            self.cfg["watch_toggle_hotkey"] = spec
        self._save_cfg()
        self._apply_watch_toggle_hotkey()
        return self.get_state()

    def clear_watch_hotkey(self) -> dict[str, Any]:
        with self.cfg_lock:
            self.cfg["watch_toggle_hotkey"] = None
        self._save_cfg()
        self._apply_watch_toggle_hotkey()
        return self.get_state()

    def set_deafen_hotkey(self, spec: dict[str, Any]) -> dict[str, Any]:
        problem = hotkey_problem(spec, "deafen")
        if problem:
            self._footer_message = problem
            log().info("Refused Discord hotkey %s: it's a Geometry Dash key", spec.get("label") if isinstance(spec, dict) else spec)
            return self.get_state()
        with self.cfg_lock:
            self.cfg["deafen_hotkey"] = spec
        self._save_cfg()
        return self.get_state()

    def clear_deafen_hotkey(self) -> dict[str, Any]:
        with self.cfg_lock:
            self.cfg["deafen_hotkey"] = None
            self.cfg["auto_deafen"] = False
        self._save_cfg()
        return self.get_state()

    def test_deafen_hotkey(self) -> dict[str, Any]:
        with self.cfg_lock:
            hk = self.cfg.get("deafen_hotkey")
        if not isinstance(hk, dict):
            self._footer_message = "No Discord hotkey set. Click Record hotkey first."
            return self.get_state()
        if self.discord_ctrl.deafened_by_us:
            # Toggling now would undeafen you behind GD Quiet's back, and its own
            # "undeafen" after the run would then deafen you instead.
            self._footer_message = "GD Quiet has you deafened right now. Test the hotkey once you're out of the mute zone."
            return self.get_state()
        ok = send_hotkey(hk)
        if ok:
            self._footer_message = f"Sent {hk.get('label', 'hotkey')} — check Discord deafen icon."
        else:
            self._footer_message = "Could not send hotkey."
        return self.get_state()

    # ---- Apps ----

    def _refresh_windows(self) -> None:
        with self.cfg_lock:
            include_bg = bool(self.cfg.get("show_background_audio", False))
        targets = list_mute_targets(include_background_audio=include_bg)
        missing = {t.process_name.lower() for t in targets if t.process_name.lower() not in self._icon_cache}
        if missing:
            exe_by_proc: dict[str, str] = {}
            try:
                for proc in psutil.process_iter(["name", "exe"]):
                    pname = str(proc.info.get("name") or "").lower()
                    if pname in missing and pname not in exe_by_proc:
                        exe_path = proc.info.get("exe")
                        if exe_path:
                            exe_by_proc[pname] = str(exe_path)
            except Exception:
                pass
            for pname in missing:
                exe_path = exe_by_proc.get(pname, "")
                self._icon_cache[pname] = _extract_exe_icon_png(exe_path) if exe_path else None
        self._all_targets = targets

    def refresh_windows(self) -> dict[str, Any]:
        self._refresh_windows()
        return self.get_state()

    def toggle_app(self, proc_name: str) -> dict[str, Any]:
        target = str(proc_name or "").strip().lower() if isinstance(proc_name, str) else ""
        if not target:
            return self.get_state()
        with self.cfg_lock:
            selected = [str(p).lower() for p in (self.cfg.get("selected_apps") or [])]
            if target in selected:
                selected = [p for p in selected if p != target]
                unchecked = True
            else:
                selected.append(target)
                unchecked = False
            self.cfg["selected_apps"] = sorted(set(selected))
            self._sync_active_level_apps(self.cfg["selected_apps"])
        self._save_cfg()

        if unchecked:
            with self.apply_lock:   # not in the middle of the audio worker's mute
                if self.audio_ctrl.has_active_effect:
                    self.audio_ctrl.restore_process(target)
            if self.current_want_mute:
                # Routing (Keep audio in recordings) lets go of it on the next apply.
                with self._apply_cond:
                    self._force_reapply = True
                    self._apply_cond.notify_all()
        elif self.current_want_mute or self._pre_active():
            with self._apply_cond:
                self._force_reapply = True
                self._apply_cond.notify_all()
        return self.get_state()

    def clear_selected_apps(self) -> dict[str, Any]:
        with self.cfg_lock:
            self.cfg["selected_apps"] = []
            self._sync_active_level_apps([])
        self._save_cfg()
        with self.apply_lock:   # not in the middle of the audio worker's mute
            if self.audio_ctrl.has_active_effect:
                self.audio_ctrl.restore()
            self._sync_media_pause(frozenset())   # music it paused plays again too
        return self.get_state()

    # ---- Capture & Region ----

    def _refresh_target_windows(self) -> None:
        raw = list_open_window_processes()
        normalized: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in raw:
            if isinstance(item, (tuple, list)) and len(item) >= 2:
                val = str(item[0]).strip().lower()
                lbl = str(item[1]).strip() or val
            else:
                val = str(item).strip().lower()
                lbl = val
            if val and val not in seen:
                seen.add(val)
                normalized.append({"value": val, "label": lbl})
        with self.cfg_lock:
            cur = str(self.cfg.get("target_process") or "geometrydash.exe").lower()
        if cur and cur not in seen:
            normalized.insert(0, {"value": cur, "label": cur})
        self._open_processes = normalized

    def refresh_target_windows(self) -> dict[str, Any]:
        self._refresh_target_windows()
        return self.get_state()

    def set_target_process(self, proc: str) -> dict[str, Any]:
        val = (proc or "").strip().lower() or "geometrydash.exe"
        with self.cfg_lock:
            self.cfg["target_process"] = val
        self._save_cfg()
        self._refresh_target_windows()
        return self.get_state()

    def set_region_preset(self, preset: str) -> dict[str, Any]:
        if preset == "auto":
            with self.cfg_lock:
                self.cfg["watch_mode"] = "auto_window"
                self.cfg["custom_region"] = None
            self._save_cfg()
            return self.get_state()

        coords = _PRESET_MAP.get(preset)
        if coords is not None:
            rx, ry, rw, rh = coords
            with self.cfg_lock:
                self.cfg["watch_mode"] = "custom_region"
                self.cfg["custom_region"] = {
                    "kind": "window_rel",
                    "preset": preset,
                    "rx": round(rx, 5),
                    "ry": round(ry, 5),
                    "rw": round(rw, 5),
                    "rh": round(rh, 5),
                }
            self._save_cfg()
        return self.get_state()

    def pick_region_now(self, target: str = "percent") -> dict[str, Any]:
        """Drag a box on screen. target="percent" sets the % region, "level" the Eclipse label box."""
        for_level = target == "level"
        if self._region_picking:
            return self.get_state()
        self._region_picking = True

        done = threading.Event()

        def worker() -> None:
            try:
                if self.window is not None:
                    try:
                        self.window.minimize()
                    except Exception:
                        pass
                time.sleep(0.18)
                root = tk.Tk()
                root.withdraw()

                def on_sel(left: int, top: int, width: int, height: int) -> None:
                    with self.cfg_lock:
                        target_proc = str(self.cfg.get("target_process") or "geometrydash.exe")
                    rect = find_window_client_rect(target_proc)
                    if rect is not None:
                        wx, wy, ww, wh = rect
                        if ww > 0 and wh > 0:
                            cx = left + width / 2
                            cy = top + height / 2
                            if wx <= cx <= wx + ww and wy <= cy <= wy + wh:
                                reg = {
                                    "kind": "window_rel",
                                    "rx": round((left - wx) / ww, 5),
                                    "ry": round((top - wy) / wh, 5),
                                    "rw": round(width / ww, 5),
                                    "rh": round(height / wh, 5),
                                }
                            else:
                                reg = {"kind": "screen", "left": left, "top": top, "width": width, "height": height}
                        else:
                            reg = {"kind": "screen", "left": left, "top": top, "width": width, "height": height}
                    else:
                        reg = {"kind": "screen", "left": left, "top": top, "width": width, "height": height}
                    with self.cfg_lock:
                        if for_level:
                            self.cfg["level_label_region"] = reg
                        else:
                            self.cfg["watch_mode"] = "custom_region"
                            self.cfg["custom_region"] = reg
                    self._save_cfg()
                    try:
                        root.destroy()
                    except Exception:
                        pass

                def on_cancel() -> None:
                    try:
                        root.destroy()
                    except Exception:
                        pass

                RegionSelectorOverlay(
                    root, on_selected=on_sel, on_cancel=on_cancel,
                    target="the level's name" if for_level else "the % number",
                )
                root.mainloop()
            except Exception:
                pass
            finally:
                self._region_picking = False
                if self.window is not None:
                    try:
                        # (restore() would also un-maximize a maximized window.)
                        if self._maximized:
                            self.window.maximize()
                        else:
                            self.window.restore()
                    except Exception:
                        pass
                done.set()

        threading.Thread(target=worker, daemon=True).start()
        done.wait(timeout=120)
        return self.get_state()

    # ---- Processing tab ----

    def _perf_context(self) -> dict[str, Any]:
        """What the performance monitor needs each sample (called from its thread)."""
        with self.cfg_lock:
            enabled = bool(self.cfg.get("memory_reading_accepted", False) and self.cfg.get("perf_enabled", True))
            ping = bool(self.cfg.get("perf_ping_enabled", False))
            process = str(self.cfg.get("target_process") or "geometrydash.exe")
            version = str(self.cfg.get("memory_gd_version") or "auto")
        watcher = getattr(self, "watcher", None)
        try:
            in_level = watcher.in_level if watcher is not None else None
        except Exception:
            in_level = None
        return {
            "enabled": enabled,
            "ping": ping,
            "process": process,
            "version": version,
            "level_key": self._active_level_key,
            "level_name": self._active_level_name,
            "in_level": in_level is True,
        }

    def get_performance(self) -> dict[str, Any]:
        """Everything the Processing tab shows (polled while it's open)."""
        with self.cfg_lock:
            accepted = bool(self.cfg.get("memory_reading_accepted", False))
            enabled = bool(self.cfg.get("perf_enabled", True))
            ping = bool(self.cfg.get("perf_ping_enabled", False))
        data = self.perf.snapshot(ping_on=ping)
        data.update({"accepted": accepted, "enabled": enabled})
        return data

    def reset_performance(self) -> dict[str, Any]:
        self.perf.reset()
        log().info("Processing stats reset")
        return self.get_performance()

    def get_difficulty_icons(self) -> dict[str, str]:
        """Difficulty faces from the player's own Geometry Dash (empty until it's been found)."""
        with self.cfg_lock:
            target = str(self.cfg.get("target_process") or "geometrydash.exe")
        try:
            return self.difficulty_icons.get(target)
        except Exception:
            return {}

    # ---- 30s Screen Test ----

    def toggle_screen_test(self) -> dict[str, Any]:
        stopped_early = False
        need_enable_watch = False
        with self.test_lock:
            if self.test_session.active:
                self.test_session.stop()
                stopped_early = True
            else:
                with self.cfg_lock:
                    if not self.cfg.get("watch_enabled", True):
                        self.cfg["watch_enabled"] = True
                        need_enable_watch = True
                self._test_turned_watching_on = need_enable_watch
                self.test_session.start()

        if stopped_early:
            self._end_screen_test()
            return self.get_state()

        if need_enable_watch:
            self._save_cfg()
        if self.current_want_mute:
            self._apply_mute_state(False)
        return self.get_state()

    def _end_screen_test(self) -> None:
        """The screen test ended: pause watching again if the test switched it on."""
        if not getattr(self, "_test_turned_watching_on", False):
            return
        self._test_turned_watching_on = False
        with self.cfg_lock:
            self.cfg["watch_enabled"] = False
        self._save_cfg()
        self._apply_mute_state(False)

    # ---- Screen Reading & Audio Pipeline ----

    def _on_level_result(
        self, candidate: str | None, raw: str | None, error: str | None, status: str = "ok"
    ) -> None:
        """Called by the level-label thread after each scan (runs even while muting is paused)."""
        if self._closing or not self.cfg.get("level_label_enabled", False):
            return
        new_status = "error" if error else "covered" if status == "covered" else "no_window" if raw is None else "scanning"
        if new_status != self._level_scan_status:
            log().info(
                "Level scan: %s%s",
                {"error": "error", "covered": "game covered by another window", "no_window": "game not found",
                 "scanning": "reading labels"}[new_status],
                f" ({error})" if error else "",
            )
        if error:
            self._level_detection_error = error
            self._level_scan_status = "error"
        elif status == "covered":
            self._level_scan_status = "covered"
        elif raw is None:
            self._level_scan_status = "no_window"
            if self._active_level_key:
                self._active_level_key = ""
                self._active_level_difficulty = None
                self._active_level_name = ""
            self._pause_auto_watching("Watching paused: Geometry Dash was closed.")
        else:
            self._last_level_label_raw = raw.strip()
            self._level_detection_error = ""
            self._level_scan_status = "scanning"
            self._last_level_scan_at = time.time()
        level_name = (candidate or "").strip()
        if status == "memory":
            if level_name:
                self._on_memory_level(candidate or level_name)
            self._apply_memory_stats()
        elif level_name:
            with self.cfg_lock:
                profiles = dict(self.cfg.get("level_profiles") or {})
            name, level_id = split_level_id(level_name)
            if level_id:
                self._seen_id_labels = True
            # "name (levelID)" labels match by ID only; name-only labels by name.
            key = find_matching_profile(profiles, level_name)
            if key is None and level_id:
                # An almost-identical ID on a same-named level is an OCR misread.
                key = find_lookalike_level(profiles, level_name)
                if key is not None:
                    log().info("Read %r as saved level %s (ID misread)", level_name, key)
            if key is None:
                uses_ids = self._seen_id_labels or any(
                    isinstance(p, dict) and p.get("level_id") for p in profiles.values()
                )
                if not level_id and uses_ids:
                    # Plain text that isn't a saved level (menu words, usernames)
                    # while you use ID labels: not a level, so change nothing.
                    if level_name != self._last_ignored_text:
                        self._last_ignored_text = level_name
                        log().info("Ignored text without a level ID: %r", level_name)
                    return
                key = level_key(name, level_id)
            if key and key != self._active_level_key:
                self._activate_level_profile(level_name, key)

    def _on_memory_level(self, label: str) -> None:
        """A level read from game memory: "name (id)", "Level <id> (id)" or just "name".

        Memory reads are exact, so none of the OCR guesswork applies: an ID only
        matches that ID (no "misread ID" look-alikes) and a name only matches the
        same name (no fuzzy spelling, so "Clubstep 2" never becomes "Clubstep").
        """
        name = getattr(label, "level_name", None)
        level_id = getattr(label, "level_id", None)
        if name is None:
            name, level_id = split_level_id(str(label))
        level_id = clean_level_id(level_id)
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
        key: str | None = None
        if level_id:
            key = next(
                (
                    k for k, p in profiles.items()
                    if isinstance(p, dict) and (k == f"id:{level_id}" or clean_level_id(p.get("level_id")) == level_id)
                ),
                level_key(name, level_id),
            )
        else:
            wanted = profile_key(name)
            if not wanted:
                return
            if isinstance(profiles.get(wanted), dict):
                key = wanted
            else:
                key = next(
                    (
                        k for k, p in profiles.items()
                        if isinstance(p, dict) and profile_key(str(p.get("name") or "")) == wanted
                    ),
                    wanted,
                )
        if not key:
            return
        stars = getattr(label, "stars", None)
        difficulty = getattr(label, "difficulty", None)
        self._remember_difficulty(key, stars, difficulty)
        self._active_memory_label, self._active_memory_key = str(label), key
        with self.cfg_lock:
            add_local = bool(self.cfg.get("memory_auto_add_local", True))
        # Your own and editor levels have no ID; "Auto-add your own levels" decides if they're added.
        exact = add_local or not getattr(label, "local", False)
        if key != self._active_level_key:
            self._activate_level_profile(
                str(label), key, exact=exact, parts=(name, level_id), stars=stars, difficulty=difficulty
            )
        elif difficulty:
            self._active_level_difficulty = difficulty

    def _apply_memory_stats(self) -> None:
        """Copy Geometry Dash's own attempts and best % (read from memory) onto the
        level being played. They're exact, unlike counting deaths from the screen,
        and include everything played before GD Quiet was installed."""
        with self.cfg_lock:
            if not self.cfg.get("memory_read_stats", True):
                return
        watcher = getattr(self, "watcher", None)
        info = getattr(watcher, "memory_level_info", None)
        label = getattr(watcher, "memory_level_label", None)
        key = self._active_level_key
        if not key or not isinstance(label, str) or label != self._active_memory_label or key != self._active_memory_key:
            return
        values = {
            "gd_attempts": getattr(info, "attempts", None),
            "gd_best": getattr(info, "best", None),
            "gd_practice_best": getattr(info, "practice_best", None),
        }
        values = {k: int(v) for k, v in values.items() if isinstance(v, int) and not isinstance(v, bool)}
        if not values:
            return
        new_best = False
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            profile = profiles.get(key)
            if not isinstance(profile, dict):
                return
            # Stats only go up (level sync keeps the higher number too). Lowering them made a
            # tug-of-war: sync put the cloud's higher best back, memory lowered it again,
            # once a minute, each time logged as a "new best", saved and synced.
            values = {
                k: v for k, v in values.items()
                if not isinstance(profile.get(k), (int, float)) or isinstance(profile.get(k), bool) or v > profile[k]
            }
            updated = {**profile, **values}
            if updated == profile:
                return
            old_best = profile.get("gd_best")
            new_best = "gd_best" in values and isinstance(old_best, (int, float)) and values["gd_best"] > old_best
            profiles[key] = updated
            self.cfg["level_profiles"] = profiles
        if new_best and profile.get("gd_best") is not None:
            log().info("New best on %s: %s%% (from Geometry Dash)", updated.get("name") or key, values.get("gd_best"))
        # Attempts change every death: save at most every 10 s (a new best right away).
        now = time.monotonic()
        if new_best or now - self._gd_stats_saved_at >= 10.0:
            self._gd_stats_saved_at = now
            self._save_cfg()

    def _remember_difficulty(self, key: str | None, stars: int | None, difficulty: str | None) -> None:
        """Save the stars and difficulty read from memory on an already saved level."""
        if not key or (stars is None and not difficulty):
            return
        changed = False
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            profile = profiles.get(key)
            if isinstance(profile, dict):
                updated = dict(profile)
                if stars is not None:
                    updated["stars"] = int(stars)
                if difficulty:
                    updated["difficulty"] = difficulty
                if updated != profile:
                    profiles[key] = updated
                    self.cfg["level_profiles"] = profiles
                    changed = True
        if changed:
            self._save_cfg()

    def _level_mute_gate_text(self, cfg_copy: dict[str, Any]) -> str:
        if cfg_copy.get("level_label_enabled", False) and cfg_copy.get("level_demons_only", False):
            if self._known_non_demon():
                name = DIFFICULTY_NAMES.get(str(self._active_difficulty()), "")
                return f"Not muting: {self._active_level_name} is {name}, not a demon"
        if not (cfg_copy.get("level_only_mute", False) and cfg_copy.get("level_label_enabled", False)):
            return ""
        profile = (cfg_copy.get("level_profiles") or {}).get(self._active_level_key)
        if isinstance(profile, dict) and profile_enabled(profile):
            pct = profile_threshold(profile)
            if pct is None:
                return f"Not muting: {self._active_level_name} has no % set"
            return f"Muting at {pct:g}% for {self._active_level_name}"
        if self._active_level_name:
            return f"Not muting: {self._active_level_name} isn't switched on"
        return "Not muting: no switched-on level detected"

    def _level_scan_status_text(self, cfg_copy: dict[str, Any]) -> str:
        if not cfg_copy.get("level_label_enabled", False):
            return "Off"
        if self._level_scan_status == "no_window":
            return "Waiting for Geometry Dash to open"
        if self._level_scan_status == "covered":
            return "Paused: another window is covering Geometry Dash"
        if self._level_scan_status == "error":
            return f"Scan error: {self._level_detection_error[:80]}"
        if self._last_level_scan_at:
            ago = max(0, int(time.time() - self._last_level_scan_at))
            paused = "" if cfg_copy.get("watch_enabled", True) else " (muting is paused, levels still load)"
            return f"Scanning every second · last scan {ago}s ago{paused}"
        return "Starting…"

    def test_level_detection(self) -> dict[str, Any]:
        """One-off scan of the label box for the Levels tab's Test button."""
        with self.cfg_lock:
            region = self.cfg.get("level_label_region")
            target = str(self.cfg.get("target_process") or "geometrydash.exe")
            profiles = dict(self.cfg.get("level_profiles") or {})
        try:
            probe = probe_level_label(region, target)
        except Exception as exc:
            self._level_test = {"ok": False, "problem": f"Test failed: {exc}", "at": time.time()}
            return self.get_state()

        match_key = find_matching_profile(profiles, probe.name) if probe.name else None
        match = profiles.get(match_key) if match_key else None
        preview = None
        if probe.image is not None:
            try:
                img = probe.image
                if img.width > 520:
                    img = img.resize((520, max(1, int(img.height * 520 / img.width))))
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                preview = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
            except Exception:
                preview = None
        self._level_test = {
            "ok": bool(probe.name),
            "name": split_level_id(probe.name or "")[0],
            "level_id": split_level_id(probe.name or "")[1] or "",
            "raw": probe.raw_text,
            "problem": probe.problem,
            "matched_name": (
                format_level_label(str(match.get("name") or match_key), match.get("level_id"))
                if isinstance(match, dict)
                else ""
            ),
            "matched_enabled": profile_enabled(match) if isinstance(match, dict) else None,
            "preview": preview,
            "at": time.time(),
        }
        return self.get_state()

    def _percent_for_log(self, percent: float | None, now_m: float) -> str:
        if percent is not None:
            return f"{percent:g}%"
        seen_at = getattr(self, "_last_percent_seen_at", None)
        if seen_at is None:
            return "?% (no % seen yet)"
        return f"?% (no % seen for {now_m - seen_at:.1f}s)"

    def _on_screen_reading(self, reading: ScreenReading) -> None:
        if self._closing:
            return
        with self.test_lock:
            testing = self.test_session.active
            if testing:
                self.test_session.record(reading.percent)
                if self.test_session.remaining_seconds() <= 0.0:
                    self.test_session.stop()
                    testing = False
                    self._end_screen_test()

        # Level-label results normally arrive via _on_level_result; this path is a fallback.
        if reading.level_name_candidate or reading.level_label_raw is not None or reading.level_detection_error:
            self._on_level_result(
                reading.level_name_candidate, reading.level_label_raw, reading.level_detection_error
            )

        with self.cfg_lock:
            watch_enabled = bool(self.cfg.get("watch_enabled", True))
            remute_interval_s = max(0.1, min(5.0, float(self.cfg.get("remute_interval_s", 0.4))))
            unmute_on_death = bool(self.cfg.get("unmute_on_death", True))
            unmute_on_pause = bool(self.cfg.get("unmute_on_pause", True))
            sound_feedback = bool(self.cfg.get("sound_feedback", False))
            fade_mode = str(self.cfg.get("fade_in_mode", "off"))
            stages = list(self.cfg.get("mute_stages") or [])
            threshold = float(self.cfg.get("mute_at_percent", 50.0))
            audio_mode = str(self.cfg.get("audio_mode", "mute"))
        if self._rule_threshold_override is not None:
            threshold = self._rule_threshold_override

        self._follow_runs(reading)
        level_ok = self._level_allows_mute() and self._run_allows_mute()
        rule_mute = self._rule_audio_override   # a rule's mute / unmute (this attempt)
        if self._tray_audio_override is not None:
            effective_mute = self._tray_audio_override
        elif rule_mute is not None and not testing and watch_enabled:
            effective_mute = rule_mute
        else:
            effective_mute = bool(not testing and watch_enabled and level_ok and reading.should_mute)
        fade_volume = None
        stage_volume = None
        if (self._tray_audio_override is None and rule_mute is None and not testing and watch_enabled and level_ok
                and not effective_mute):
            # Mute stages: steps that turn apps down before the threshold.
            stage_volume = stage_volume_for(reading.percent, threshold, stages)
            # How far into the fade we are (100 at its start, 0 at the threshold).
            # The apply worker turns that into each app's own volume, so every
            # app fades toward its Audio mixer level.
            fade_volume = fade_volume_for_percent(reading.percent, threshold, fade_mode, 0.0)
            if reading.percent is None and reading.is_playing:
                # The % went unreadable for a moment mid-run: keep apps where they
                # are instead of letting audio blip back up.
                stage_volume, fade_volume = self._current_stage, self._current_fade_volume
            if reading.stalled and (unmute_on_pause if reading.paused else unmute_on_death):
                # Died or paused (the % stopped) before the mute %: audio comes back now, like it does past it.
                stage_volume = fade_volume = None

        now_m = time.monotonic()
        if reading.percent is not None:
            self._last_percent_seen_at = now_m
            self._last_percent_value = reading.percent
        mute_changed = effective_mute != self.current_want_mute
        fade_changed = fade_volume != self._current_fade_volume
        stage_changed = stage_volume != self._current_stage
        fade_due = stage_changed or fade_changed and (
            fade_volume is None
            or self._current_fade_volume is None
            or now_m - self._last_audio_enforce_at >= 0.15
        )
        if mute_changed:
            log().info(
                "%s%s at %s (threshold %g%%%s%s)",
                ("Ducked" if audio_mode == "duck" else "Muted") if effective_mute else "Restored audio",
                " (output device)" if getattr(self.audio_ctrl, "device_mode", False) else "",
                self._percent_for_log(reading.percent, now_m),
                threshold,
                f", level {self._active_level_name}" if self._active_level_name else "",
                "" if level_ok else ", blocked: level has no switched-on %",
            )
        if mute_changed or fade_due:
            if effective_mute or fade_due:
                self._last_audio_enforce_at = now_m
            self._apply_mute_state(effective_mute, fade_volume=fade_volume, stage_volume=stage_volume)
            if mute_changed and sound_feedback:
                play_chime("mute" if effective_mute else "unmute")
            if mute_changed and effective_mute and reading.percent is not None and rule_mute is None:
                self._raise_alert(f"Past {threshold:g}%: {'ducked' if audio_mode == 'duck' else 'muted'}")
            if mute_changed:
                self._rules_event("muted" if effective_mute else "unmuted")
        elif effective_mute and (now_m - self._last_audio_enforce_at) >= remute_interval_s:
            self._last_audio_enforce_at = now_m
            self._apply_mute_state(True, force_reapply=True)
        elif stage_volume is not None and (now_m - self._last_audio_enforce_at) >= remute_interval_s:
            # A step holds one volume for a while: re-apply it now and then too, so a
            # sound that starts mid-step (a new video or tab) is turned down as well.
            self._last_audio_enforce_at = now_m
            self._apply_mute_state(False, force_reapply=True, fade_volume=fade_volume, stage_volume=stage_volume)

        self._track_stats(reading, testing)
        self._stats_note(reading)

        with self.reading_lock:
            self._latest_reading = reading

    # ---- Personal bests ----

    # ---- Runs, deaths and alerts ----

    def _follow_runs(self, reading: ScreenReading) -> None:
        """Feed the run tracker; record deaths and announce new bests."""
        now = time.monotonic()
        watcher = getattr(self, "watcher", None)
        try:
            in_level = watcher.in_level if watcher is not None else None
        except Exception:
            in_level = None
        if in_level is False:
            self._last_menu_at = now
        if in_level is None:
            # No game memory: a level is open while there's a % to read.
            self._tell_clipper_level(reading.percent is not None, leave_after=self.LEAVE_LEVEL_NO_MEMORY_S)
        else:
            self._tell_clipper_level(in_level)
        key = self._active_level_key
        was = (self.runs.level, self.runs.start, self.runs._started)
        attempt_before = (self.runs._started, self.runs.started_at, self.runs.level)
        events = self.runs.update(key, reading.percent, now, entered_level=now - self._last_menu_at < 5.0)
        # Judge the run that just ended against the best from before it, then
        # remember the best the new run has to beat.
        for event in events:
            self._heart_attempt(event)
            if event["type"] == "run_end":
                self._on_run_end(event)
            elif event["type"] == "complete" and event.get("full") is False:
                self._note_startpos_complete(key, event.get("start"))   # Tracker's StartPOS best
            elif event["type"] == "complete" and event.get("full") is not False:
                self._announce(f"{self._level_display_name() or 'Level'} complete!", sound=True)
                self._auto_clip("complete", 100.0, event.get("started_at"))
        if events or (self.runs.level, self.runs.start, self.runs._started) != was:
            self._run_best_before = self._best_to_beat(key)
        new_attempt = self.runs._started and (self.runs._started, self.runs.started_at, self.runs.level) != attempt_before
        self._rules_on_runs(events, bool(new_attempt))

    def _level_display_name(self) -> str:
        """The level's name for alerts and the overlay, without its ID."""
        return split_level_id(self._active_level_name)[0] if self._active_level_name else ""

    def _best_to_beat(self, key: str) -> float:
        """The best a run on this level has to beat: saved, or reached this session."""
        return max(self._saved_best(key), self._session_bests.get(key, 0.0))

    def _saved_best(self, key: str) -> float:
        with self.cfg_lock:
            profile = (self.cfg.get("level_profiles") or {}).get(key)
        if not isinstance(profile, dict):
            return 0.0
        values = [profile.get(k) for k in ("gd_best", "best_percent")]
        return max([float(v) for v in values if isinstance(v, (int, float))] or [0.0])

    def _on_run_end(self, event: dict[str, Any]) -> None:
        key, peak = event.get("level") or "", float(event.get("peak") or 0.0)
        if not key or event.get("full") is not True or event.get("completed"):
            return
        self.deaths.add(key, self._active_level_name, peak)
        beats = peak > self._run_best_before + 0.005
        if beats:
            # Even a first best on a level: GD Quiet's own recording of it is kept, since
            # Pointercrate and AREDL take progress records and need the untouched file.
            self.obs_clipper.note_run_worth_keeping()
        if beats and self._run_best_before > 0:
            self._announce(f"New best on {self._level_display_name() or 'this level'}: {peak:g}%", sound=True)
            self._auto_clip("best", peak, event.get("started_at"))
            self._rules_event("new_best", percent=peak)
        if beats:
            # Remember it now, so the next run (judged before the profile is saved)
            # has to beat this one and doesn't clip as a "new best" too.
            self._session_bests[key] = peak
            self._run_best_before = peak
        now = time.monotonic()
        if now - self._deaths_saved_at >= 20.0:
            self._deaths_saved_at = now
            self.deaths.save()

    def _run_allows_mute(self) -> bool:
        """With "Don't mute in practice or from a start position", only runs that
        started at the beginning of the level mute (an unknown start still does)."""
        with self.cfg_lock:
            only_full = bool(self.cfg.get("mute_only_full_runs", True))
        return not only_full or self.runs.full_run is not False

    def _announce(self, text: str, sound: bool = False) -> None:
        with self.cfg_lock:
            beep = sound and bool(self.cfg.get("alert_new_best_sound", True))
        log().info("Alert: %s", text)
        self._raise_alert(text)
        if beep:
            play_chime("best")

    def _raise_alert(self, text: str) -> None:
        with self.cfg_lock:
            on = bool(self.cfg.get("alert_overlay", True))
        if on:
            self._alert = {"id": int(self._alert.get("id") or 0) + 1, "text": text}

    def get_deaths(self, key: str = "") -> dict[str, Any]:
        """"Where you die" for one level (the one being played if none is given)."""
        levels = self.deaths.levels()
        chosen = key or self._active_level_key or (levels[0]["key"] if levels else "")
        summary = self.deaths.summary(chosen) if chosen else None
        with self.cfg_lock:
            profile = (self.cfg.get("level_profiles") or {}).get(chosen)
        return {
            "levels": levels,
            "key": chosen,
            "summary": summary,
            "saved_level": isinstance(profile, dict),
            "threshold": profile_threshold(profile) if isinstance(profile, dict) else None,
        }

    def reset_deaths(self, key: str) -> dict[str, Any]:
        self.deaths.reset(key)
        self.deaths.save()
        return self.get_deaths(key)

    # ---- Start with Windows ----

    def _sync_autostart(self) -> None:
        """Keep the Windows startup entry matching the setting (and this exe's path)."""
        with self.cfg_lock:
            wanted = bool(self.cfg.get("start_with_windows", False))
        exe = startup_executable_path()
        have = autostart.current_command()
        if wanted and have != autostart.command_for(exe):
            autostart.set_autostart(True, exe)
        elif not wanted and have is not None:
            autostart.set_autostart(False, None)

    def _apply_start_with_windows(self, enabled: bool) -> None:
        if not is_packaged_executable():
            self._footer_message = "Start with Windows only works in the installed GD Quiet."
            ok = False
        elif autostart.set_autostart(enabled, startup_executable_path()):
            self._footer_message = (
                "GD Quiet will start minimized when you sign in to Windows." if enabled
                else "GD Quiet won't start with Windows."
            )
            ok = True
        else:
            self._footer_message = "Windows didn't allow changing the startup setting."
            ok = False
        if not ok and enabled:
            # The switch stayed on although nothing was set up to start.
            with self.cfg_lock:
                self.cfg["start_with_windows"] = False
            self._save_cfg()

    def _track_stats(self, reading: ScreenReading, testing: bool) -> None:
        """Record the best % and attempt count for the saved level being played.

        A new best needs three frames in a row above it (OCR often misreads
        the same way on back-to-back frames, so two isn't enough). A confirmed drop below the attempt's peak (death or
        restart) counts as a new attempt; entering a level counts as one too.

        Only runs that started at the beginning of the level count toward the
        best: a start position or a practice checkpoint starts part-way in, so
        reaching 100% from there isn't a real best. Game memory, when on,
        replaces all of this with Geometry Dash's own numbers.
        """
        key = self._active_level_key
        pct = reading.percent
        if testing or not key or pct is None or not reading.is_playing:
            self._stats_prev = None
            self._stats_prev2 = None
            return
        with self.cfg_lock:
            profile = (self.cfg.get("level_profiles") or {}).get(key)
        if not isinstance(profile, dict):
            return
        pending = self._stats_pending.setdefault(key, {"best": 0.0, "attempts": 0})
        if key != self._stats_key:
            self._flush_stats(force=True)
            pending = self._stats_pending.setdefault(key, {"best": 0.0, "attempts": 0})
            self._stats_key = key
            self._stats_peak = pct
            self._stats_low = 0
            self._stats_prev = None
            self._stats_prev2 = None
            self._stats_best = float(profile.get("best_percent") or 0.0)
            self._stats_run_start = pct
            pending["attempts"] += 1
        # A death or restart: the % falls back. Deaths right at the start
        # (peak under 1%) count too when the % goes back to 0.
        origin = self._stats_run_start or 0.0
        dropped = pct < self._stats_peak - 1.0 or (pct <= origin + 0.05 and self._stats_peak >= origin + 0.3)
        if dropped:
            self._stats_low += 1
            if self._stats_low >= 2:
                pending["attempts"] += 1
                self._stats_peak = pct
                self._stats_low = 0
                self._stats_run_start = pct
                self._stats_prev = self._stats_prev2 = None
        else:
            self._stats_low = 0
            # A jump too big for real play waits for a second reading: one misread frame
            # raised the peak, and the real readings after it then counted as a death
            # (an attempt that never happened).
            prev = self._stats_prev
            confirmed = pct if prev is None or pct <= prev + 10.0 else min(pct, prev)
            self._stats_peak = max(self._stats_peak, confirmed)
        from_start = self._stats_run_start is not None and self._stats_run_start <= FULL_RUN_MAX_START
        if from_start and self._stats_prev is not None and self._stats_prev2 is not None:
            confirmed = min(pct, self._stats_prev, self._stats_prev2)
            if confirmed > self._stats_best + 0.005:
                self._stats_best = round(confirmed, 2)
                pending["best"] = self._stats_best
                if self._stats_best >= 99.95:
                    log().info("Level complete: %s (100%%)", self._active_level_name)
        self._stats_prev2 = self._stats_prev
        self._stats_prev = pct
        due = time.monotonic() - self._stats_last_flush
        if (pending["best"] and due >= 5.0) or due >= 30.0:
            self._flush_stats()

    def _flush_stats(self, force: bool = False) -> None:
        """Write pending bests/attempts into the level profiles (and so to sync)."""
        if not self._stats_pending:
            return
        self._stats_last_flush = time.monotonic()
        changed = False
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            for key, pending in list(self._stats_pending.items()):
                profile = profiles.get(key)
                if not isinstance(profile, dict) or not (pending["best"] or pending["attempts"]):
                    continue
                updated = dict(profile)
                old_best = float(profile.get("best_percent") or 0.0)
                if pending["best"] > old_best:
                    updated["best_percent"] = pending["best"]
                    # Saved every few seconds mid-run: not worth a line each time
                    # (the alert at the end of the run is logged).
                    log().debug("Best so far on %s: %g%%", profile.get("name") or key, pending["best"])
                if pending["attempts"]:
                    updated["attempts"] = int(profile.get("attempts") or 0) + int(pending["attempts"])
                if updated != profile:
                    profiles[key] = updated
                    changed = True
            self._stats_pending = {}
            if changed:
                self.cfg["level_profiles"] = profiles
        if changed:
            self._save_cfg()

    def _apply_worker(self) -> None:
        restore_retries = 0
        while True:
            idle = False
            with self._apply_cond:
                while (
                    self._pending_mute is None
                    and not self._force_reapply
                    and not self._apply_stop
                ):
                    if not self._apply_cond.wait(timeout=self._worker_wait_s()):
                        idle = True
                        break
                if self._apply_stop:
                    return
            if idle:
                self._background_checks()
                now_idle = time.monotonic()
                if now_idle - self._idle_work_at < self.PENDING_UNROUTE_RETRY_S:
                    continue   # woken early for the game-audio check: the rest keeps its pace
                self._idle_work_at = now_idle
                # Apps that were moved to the recording output but weren't running
                # when we moved them back: try again now they may have started.
                try:
                    route = self.audio_ctrl.route
                    quiet = not self.current_want_mute and not self._pre_active() and not self._previewing
                    if quiet and route.has_pending_unroute:
                        with self.apply_lock:
                            route.retry_pending_unroute()
                    if quiet:
                        # An app's muted session ended before the unmute (Chrome does this):
                        # Windows gives its next session that mute. Unmute it when it shows up.
                        with self.apply_lock:
                            for controller in (self.audio_ctrl.apps, route.fallback):
                                fixed = controller.retry_pending_unmute()
                                if fixed:
                                    log().info("Unmuted %s (it came back muted after GD Quiet's mute)", ", ".join(fixed))
                except Exception:
                    pass
                if time.monotonic() - self._stuck_checked_at >= self.STUCK_CHECK_S:
                    self._stuck_checked_at = time.monotonic()
                    self._release_stuck_apps(everything=False)
                continue
            with self._apply_cond:
                want_mute = self._pending_mute
                fade_volume = self._pending_fade_volume
                stage_volume = self._pending_stage
                self._pending_mute = None
                self._force_reapply = False

            if want_mute is None:
                want_mute = self.current_want_mute
                fade_volume = self._current_fade_volume
                stage_volume = self._current_stage

            with self.cfg_lock:
                hk = self.cfg.get("deafen_hotkey")
                auto_deaf = bool(self.cfg.get("auto_deafen", False))
                pause_now = self._pause_targets() if want_mute else frozenset()
                profile = self._mixer_profile()
                pre = fade_volume is not None or stage_volume is not None
                if want_mute:
                    levels = mute_levels(self.cfg, profile)
                elif pre:
                    levels = pre_mute_levels(self.cfg, fade_volume, stage_volume, profile)
                else:
                    levels = {}

            try:
                with self.apply_lock:
                    self._previewing = False   # a real mute or restore ends a mixer preview
                    if levels:
                        self.audio_ctrl.apply_levels(levels)
                    else:
                        self.audio_ctrl.restore()
                    # Always: it only presses the hotkey when Discord's state has to change.
                    # Skipping it on a re-apply lost a deafen or undeafen whenever one was
                    # waiting at the same moment (Discord then stayed deafened after a death).
                    # Before the music: pausing or playing it goes through Windows' media
                    # controls and the app (up to a few seconds), and Discord waited on that.
                    self.discord_ctrl.set_deafened(want_mute, hk, auto_deaf)
                    self._sync_media_pause(pause_now)
            except Exception as exc:
                # Never let this thread end: with it gone nothing could be muted or
                # unmuted again until GD Quiet restarted (an output unplugged mid-mute
                # did it: Windows' audio calls fail while the default device changes).
                # Log it, wait a moment and try the same state again.
                now_err = time.monotonic()
                if now_err - getattr(self, "_apply_error_logged_at", 0.0) >= 60.0:
                    self._apply_error_logged_at = now_err
                    log().error("Changing app audio failed (trying again): %s", exc, exc_info=True)
                time.sleep(1.0)
                with self._apply_cond:
                    if self._pending_mute is None and not self._apply_stop:
                        self._force_reapply = True
                continue
            # After the mute, not before: a mute waiting at your % never waits on these.
            self._background_checks()
            if want_mute and getattr(self.audio_ctrl, "route_mode", False):
                self._remember_routed_apps(self.audio_ctrl.route.routed_apps)

            if want_mute or pre or not self.audio_ctrl.has_active_effect:
                restore_retries = 0

            if not want_mute and not pre and self.audio_ctrl.has_active_effect:
                # Retry a restore that didn't fully succeed, backing off so a
                # persistent WASAPI failure can't turn into a busy loop.
                restore_retries += 1
                time.sleep(min(2.0, 0.08 * (2 ** min(restore_retries - 1, 5))))
                with self._apply_cond:
                    if self._pending_mute is None and not self._apply_stop:
                        self._pending_mute = False
                        self._pending_fade_volume = None
                        self._pending_stage = None
                        self._force_reapply = False

    def _apply_mute_state(
        self,
        muted: bool,
        force_reapply: bool = False,
        fade_volume: float | None = None,
        stage_volume: float | None = None,
    ) -> None:
        self.current_want_mute = muted
        self._current_fade_volume = None if muted else fade_volume
        self._current_stage = None if muted else stage_volume
        with self._apply_cond:
            self._pending_mute = muted
            self._pending_fade_volume = None if muted else fade_volume
            self._pending_stage = None if muted else stage_volume
            if force_reapply:
                self._force_reapply = True
            self._apply_cond.notify_all()

    def _apply_recording_mode(self) -> None:
        """Pick how muting works.

        "Keep audio in recordings" + a recording output: muted apps move to that
        output (muted there, recorded by OBS) and Geometry Dash stays in the
        headphones. Otherwise apps are muted directly. Muting the whole output
        device is no longer used: it silenced Geometry Dash too.
        """
        with self.cfg_lock:
            keep = bool(self.cfg.get("keep_audio_in_recordings", True))
            target = str(self.cfg.get("recording_output_id") or "") or None
        # Under apply_lock, like every other change the audio worker acts on: the
        # game's sound and the recording output's mute change hands between the
        # mute and "Hear Geometry Dash only in recordings" only while it's held.
        with self.apply_lock:
            self.audio_ctrl.device_mode = False
            self.audio_ctrl.route.set_target(target)
            self.audio_ctrl.route_mode = bool(keep and target)
            self._apply_game_audio()

    GAME_AUDIO_CHECK_S = 3.0
    # Geometry Dash can land back on your headphones (it happens as a level starts):
    # a quick look (a few ms) this often catches it, instead of after up to 5 s.
    GAME_AUDIO_QUICK_S = 0.5
    CLIP_RECORDING_CHECK_S = 5.0

    def _background_checks(self) -> None:
        """The audio worker's regular checks (each keeps its own pace)."""
        self._check_game_audio()
        self._check_clip_recording()

    def _worker_wait_s(self) -> float:
        """How long the audio worker sleeps with nothing to do: only briefly while
        Geometry Dash is kept on the recording output (see GAME_AUDIO_QUICK_S)."""
        try:
            if self.audio_ctrl.game.active:
                return self.GAME_AUDIO_QUICK_S
        except Exception:
            pass
        return self.PENDING_UNROUTE_RETRY_S

    def _check_clip_recording(self) -> None:
        """Geometry Dash closed (or crashed) while in a level: GD Quiet never sees you
        leave it, so finish the long-attempt clips and stop its own recording now
        instead of recording until GD Quiet closes."""
        now = time.monotonic()
        if now - self._clip_recording_checked_at < self.CLIP_RECORDING_CHECK_S:
            return
        self._clip_recording_checked_at = now
        try:
            if not self.obs_clipper.recording_open:
                return
            running = any((p.info.get("name") or "").lower() in GAME_EXES for p in psutil.process_iter(["name"]))
            if not running:
                log().info("Geometry Dash closed in a level: finishing clips and stopping GD Quiet's recording")
                self._clip_in_level = False
                self.obs_clipper.level_left()
        except Exception:
            pass

    def _check_game_audio(self) -> None:
        """While "Hear Geometry Dash only in recordings" is on: put Geometry Dash back
        on the recording output if it isn't there (a restarted game, Windows resetting
        it as a level starts, the device unmuted), whether or not audio is being
        muted right now. A full check every GAME_AUDIO_CHECK_S, and a quick look at
        where Windows has it every GAME_AUDIO_QUICK_S in between (the worker wakes
        that often while it's on: it used to sleep 5 s, so the game could play in
        your headphones that long)."""
        now = time.monotonic()
        if now - self._game_audio_checked_at < self.GAME_AUDIO_CHECK_S:
            # Between full checks, a quick look at where Windows has it.
            if now - self._game_audio_quick_at < self.GAME_AUDIO_QUICK_S:
                return
            self._game_audio_quick_at = now
            try:
                if not self.audio_ctrl.game.drifted():
                    return
            except Exception:
                return
        self._game_audio_checked_at = now
        self._game_audio_quick_at = now
        try:   # never let this stop the audio worker
            with self.cfg_lock:
                wanted = bool(self.cfg.get("hide_game_audio", False))
            game = self.audio_ctrl.game
            if not wanted and not game.active:
                return
            before = game.reroutes
            with self.apply_lock:
                self._apply_game_audio()
        except Exception:
            return
        if game.reroutes != before:
            log().info("Geometry Dash's sound was back on your headphones: moved it to the recording output again")

    def _apply_game_audio(self) -> None:
        """"Hear Geometry Dash only in recordings" (beta): keep Geometry Dash on the
        recording output, or put it back on the headphones.

        It only needs a recording output, not "Keep audio in recordings": with
        that off, muted apps are still silenced completely (OBS doesn't get
        them) and only Geometry Dash goes to the recording output."""
        with self.cfg_lock:
            wanted = bool(self.cfg.get("hide_game_audio", False))
            target = str(self.cfg.get("recording_output_id") or "") or None
        if getattr(self, "_closing", False):
            wanted = False
        try:
            if wanted and target:
                self.audio_ctrl.hide_game(target)
            else:
                self.audio_ctrl.show_game()
                if wanted:
                    self.audio_ctrl.game.status = "Pick a recording output first (step 2 above)."
        except Exception as exc:
            log().warning("Couldn't move Geometry Dash's sound: %s", exc)

    LIVE_HOLD_S = 0.6

    def get_live(self) -> dict[str, Any]:
        """Just the live %, for the UI's fast refresh (the full state is ~17 KB).
        A gap shorter than LIVE_HOLD_S keeps showing the last value instead of "--"."""
        with self.reading_lock:
            reading = self._latest_reading
        pct = reading.percent if reading is not None else None
        if pct is None and time.monotonic() - getattr(self, "_last_percent_seen_at", 0.0) < self.LIVE_HOLD_S:
            pct = getattr(self, "_last_percent_value", None)
        return {"percent": pct, "hidden": self._window_hidden()}

    WINDOW_CHECK_S = 0.5

    def _window_hidden(self) -> bool:
        """True while GD Quiet's window is minimized or hidden in the tray, so the page
        stops refreshing itself many times a second for nobody to see."""
        now = time.monotonic()
        cached = getattr(self, "_window_hidden_cache", None)
        if cached is not None and now - cached[0] < self.WINDOW_CHECK_S:
            return cached[1]
        hidden = False
        try:
            user32 = ctypes.windll.user32
            own_pid = os.getpid()
            shown = []

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def callback(hwnd: int, _lparam: int) -> bool:
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == own_pid and user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd)                         and user32.GetWindowTextLengthW(hwnd) > 0:
                    shown.append(hwnd)
                    return False
                return True

            user32.EnumWindows(callback, 0)
            hidden = not shown and self.window is not None
        except Exception:
            hidden = False
        self._window_hidden_cache = (now, hidden)
        return hidden

    # Links the page may open in the browser (Pulsoid's pages, the online copy).
    OPEN_URL_PREFIXES = ("https://pulsoid.net/", f"{online_api.API_BASE}/heart/")

    def open_url(self, url: str) -> bool:
        url = str(url or "")
        if not url.startswith(self.OPEN_URL_PREFIXES):
            return False
        try:
            webbrowser.open(url)
            return True
        except Exception:
            return False

    def copy_obs_url(self) -> dict[str, Any]:
        if set_clipboard_text(self.obs_overlay_server.url):
            self._footer_message = f"Copied {self.obs_overlay_server.url}"
        else:
            self._footer_message = "Couldn't copy the URL: select it and press Ctrl+C."
        return self.get_state()

    def copy_text(self, text: str) -> bool:
        """The Copy buttons (diagnostics, memory report): Windows' clipboard. True if it worked."""
        try:
            return set_clipboard_text(str(text or ""))
        except Exception:
            return False

    # ---- Config & Reset ----

    def open_config_folder(self) -> None:
        folder = str(app_data_dir())
        try:
            os.startfile(folder)  # type: ignore[attr-defined]
        except Exception:
            webbrowser.open(Path(folder).as_uri())

    def reset_defaults(self) -> dict[str, Any]:
        self._tray_audio_override = None
        self._rules_clear_attempt()
        if self.current_want_mute or self.discord_ctrl.deafened_by_us or self.audio_ctrl.is_muted:
            self.force_restore_all()

        # Undo any routing before the recording output setting is reset below.
        with self.apply_lock:
            self.audio_ctrl.restore()

        with self.cfg_lock:
            # Levels are kept: they aren't settings, and with sync on, clearing
            # them here would delete them from the cloud and every other PC.
            # The renamed-output record is kept so the rename can still be undone.
            kept = {k: deepcopy(self.cfg.get(k)) for k in RESET_KEEPS_KEYS if self.cfg.get(k) is not None}
            self.cfg.clear()
            self.cfg.update(deepcopy(DEFAULT_CONFIG))
            self.cfg.update(kept)
        self._active_level_name = ""
        self._active_level_key = ""
        self._active_level_difficulty = None
        self._last_level_label_raw = ""
        self._level_detection_error = ""
        self._watch_auto_on = False
        self._overall_settings = None   # the defaults are the overall settings now
        self._save_cfg()
        self._apply_recording_mode()
        if is_packaged_executable():
            # "Start with Windows" is off again: remove the startup entry too.
            try:
                self._sync_autostart()
            except Exception:
                log().exception("Couldn't update the Windows startup entry after reset")

        self.discord_ctrl.set_cooldown_ms(float(DEFAULT_CONFIG["discord_cooldown_ms"]))
        with self.test_lock:
            self.test_session.duration_s = float(DEFAULT_CONFIG["test_duration_s"])
        self._stop_obs_overlay(persist=False)
        self._apply_window_preferences()
        self._apply_watch_toggle_hotkey()
        self._refresh_windows()
        self._refresh_target_windows()
        self._footer_message = "All settings reset to defaults. Your levels and connected accounts were kept."
        return self.get_state()

    # ---- Cleanup ----

    def _cleanup_sync(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._rule_stop.set()   # a rule waiting ("wait") stops now
        # Without this line a normal close and a crash looked the same in the log.
        log().info("GD Quiet closing")
        try:
            self._flush_stats(force=True)
        except Exception:
            pass
        try:
            self.heart.stop()
            self.heart_store.close()
        except Exception:
            pass
        try:
            self.level_sync.stop()
        except Exception:
            pass
        try:
            self.perf.stop()
        except Exception:
            pass
        try:
            self.deaths.save()
        except Exception:
            pass
        try:
            self.watcher.stop()
        except Exception:
            pass
        try:
            self.global_hotkey.stop()
        except Exception:
            pass
        try:
            self.obs_overlay_server.stop()
        except Exception:
            pass
        try:
            with self._apply_cond:
                self._apply_stop = True
                self._apply_cond.notify_all()
        except Exception:
            pass
        # Let a mute the worker is in the middle of finish first, or it could
        # land after the restore below and leave apps muted once we've exited.
        if self._apply_thread is not threading.current_thread():
            self._apply_thread.join(timeout=3.0)
        got_lock = self.apply_lock.acquire(timeout=3.0)
        try:
            # After the worker has stopped, so nothing can move it back afterwards.
            self.audio_ctrl.show_game()   # Geometry Dash back on your headphones
        except Exception:
            pass
        try:
            self.audio_ctrl.restore()
        except Exception:
            pass
        try:
            self._sync_media_pause(frozenset())
        except Exception:
            pass
        finally:
            if got_lock:
                self.apply_lock.release()
        try:
            with self.cfg_lock:
                hk = self.cfg.get("deafen_hotkey")
                auto_deaf = bool(self.cfg.get("auto_deafen", False))
            self.discord_ctrl.set_deafened(False, hk, auto_deaf)
        except Exception:
            pass
        # Last: finishing clips and stopping GD Quiet's OBS recording can take
        # seconds. Your sound and Discord are already back by now (this used to
        # run first, so muted apps waited on it, or stayed muted if GD Quiet was
        # ended during the wait).
        try:
            self.obs_clipper.shutdown()   # cut waiting clips, stop GD Quiet's own recording
        except Exception:
            pass
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        mark_clean_exit()   # closed normally: next start doesn't report a crash


def _text(value: Any) -> str:
    """A key or name from the page as text: anything else (a list, a number) is ""
    instead of crashing the call (a list as a level key was "unhashable")."""
    return value if isinstance(value, str) else ""


class WebApi:
    """Thin pywebview JS API wrapper exposing methods of GDQuietWebApp."""

    def __init__(self, app: GDQuietWebApp) -> None:
        self._app = app

    def get_state(self, want_preview: bool = True, slim: bool = False) -> dict[str, Any]:
        return self._app.get_state(want_preview, slim)

    def window_minimize(self) -> None:
        self._app.window_minimize()

    def window_toggle_maximize(self) -> None:
        self._app.window_toggle_maximize()

    def window_close(self) -> None:
        self._app.window_close()

    def set_threshold(self, pct: Any) -> dict[str, Any]:
        return self._app.set_threshold(pct)

    def set_setting(self, key: str, value: Any) -> dict[str, Any]:
        return self._app.set_setting(key, value)

    def toggle_watching(self) -> dict[str, Any]:
        return self._app.toggle_watching()

    def force_restore_all(self) -> dict[str, Any]:
        return self._app.force_restore_all()

    def run_recording_test(self) -> dict[str, Any]:
        return self._app.run_recording_test()

    def name_recording_output(self, device_id: str) -> dict[str, Any]:
        return self._app.name_recording_output(device_id)

    def set_listening_output(self, device_id: str) -> dict[str, Any]:
        return self._app.set_listening_output(device_id)

    def accept_memory_reading(self) -> dict[str, Any]:
        return self._app.accept_memory_reading()

    def get_live(self) -> dict[str, Any]:
        return self._app.get_live()

    def withdraw_memory_reading(self) -> dict[str, Any]:
        return self._app.withdraw_memory_reading()

    def restore_recording_output_name(self) -> dict[str, Any]:
        return self._app.restore_recording_output_name()

    def check_or_install_update(self) -> dict[str, Any]:
        return self._app.check_or_install_update()

    def install_pending_update(self) -> dict[str, Any]:
        return self._app.install_pending_update()

    def dismiss_update_banner(self) -> dict[str, Any]:
        return self._app.dismiss_update_banner()

    def dismiss_downgrade_banner(self) -> dict[str, Any]:
        return self._app.dismiss_downgrade_banner()

    def downgrade_to_stable(self) -> dict[str, Any]:
        return self._app.downgrade_to_stable()

    def set_watch_hotkey(self, spec: dict[str, Any]) -> dict[str, Any]:
        return self._app.set_watch_hotkey(spec)

    def clear_watch_hotkey(self) -> dict[str, Any]:
        return self._app.clear_watch_hotkey()

    def set_deafen_hotkey(self, spec: dict[str, Any]) -> dict[str, Any]:
        return self._app.set_deafen_hotkey(spec)

    def clear_deafen_hotkey(self) -> dict[str, Any]:
        return self._app.clear_deafen_hotkey()

    def test_deafen_hotkey(self) -> dict[str, Any]:
        return self._app.test_deafen_hotkey()

    def toggle_app(self, proc_name: str) -> dict[str, Any]:
        return self._app.toggle_app(proc_name)

    def refresh_windows(self) -> dict[str, Any]:
        return self._app.refresh_windows()

    def clear_selected_apps(self) -> dict[str, Any]:
        return self._app.clear_selected_apps()

    def set_app_mute_volume(self, app: str, value: Any, level_key: str = "") -> dict[str, Any]:
        return self._app.set_app_mute_volume(_text(app), value, _text(level_key))

    def set_default_mute_volume(self, value: Any) -> dict[str, Any]:
        return self._app.set_default_mute_volume(value)

    def reset_app_mute_volumes(self, level_key: str = "") -> dict[str, Any]:
        return self._app.reset_app_mute_volumes(_text(level_key))

    def preview_mixer(self, level_key: str = "") -> dict[str, Any]:
        return self._app.preview_mixer(_text(level_key))

    def stop_mixer_preview(self) -> dict[str, Any]:
        return self._app.stop_mixer_preview()

    def get_mixer_meters(self) -> dict[str, Any]:
        return self._app.get_mixer_meters()

    def set_mute_stages(self, stages: Any) -> dict[str, Any]:
        return self._app.set_mute_stages(stages)

    def set_app_pause(self, app: str, on: bool) -> dict[str, Any]:
        return self._app.set_app_pause(app, on)

    def set_overlay_style(self, style: Any) -> dict[str, Any]:
        return self._app.set_overlay_style(style)

    def set_obs_password(self, password: str) -> dict[str, Any]:
        return self._app.set_obs_password(password)

    def test_obs_clips(self) -> dict[str, Any]:
        return self._app.test_obs_clips()

    def toggle_screen_test(self) -> dict[str, Any]:
        return self._app.toggle_screen_test()

    def set_target_process(self, proc: str) -> dict[str, Any]:
        return self._app.set_target_process(_text(proc))

    def refresh_target_windows(self) -> dict[str, Any]:
        return self._app.refresh_target_windows()

    def set_region_preset(self, preset: str) -> dict[str, Any]:
        return self._app.set_region_preset(_text(preset))

    def pick_region_now(self, target: str = "percent") -> dict[str, Any]:
        return self._app.pick_region_now(target)

    def reset_level_region(self) -> dict[str, Any]:
        return self._app.reset_level_region()

    def find_label_box(self) -> dict[str, Any]:
        return self._app.find_label_box()

    def clean_up_duplicate_levels(self) -> dict[str, Any]:
        return self._app.clean_up_duplicate_levels()

    def save_setup(self) -> dict[str, Any]:
        return self._app.save_setup()

    def add_level(self, name: str, threshold: Any = None, level_id: Any = None) -> dict[str, Any]:
        return self._app.add_level(name, threshold, level_id)

    def set_level_enabled(self, key: str, enabled: bool) -> dict[str, Any]:
        return self._app.set_level_enabled(_text(key), enabled)

    def set_level_threshold(self, key: str, threshold: Any) -> dict[str, Any]:
        return self._app.set_level_threshold(_text(key), threshold)

    def set_level_mute_until(self, key: str, value: Any) -> dict[str, Any]:
        return self._app.set_level_mute_until(_text(key), value)

    def set_level_apps(self, key: str, apps: Any) -> dict[str, Any]:
        return self._app.set_level_apps(_text(key), apps)

    def set_difficulty_start_pct(self, difficulty: str, value: Any) -> dict[str, Any]:
        return self._app.set_difficulty_start_pct(difficulty, value)

    def get_difficulty_icons(self) -> dict[str, str]:
        return self._app.get_difficulty_icons()

    def get_performance(self) -> dict[str, Any]:
        return self._app.get_performance()

    def reset_performance(self) -> dict[str, Any]:
        return self._app.reset_performance()

    def delete_level(self, key: str) -> dict[str, Any]:
        return self._app.delete_level(_text(key))

    def reset_level_stats(self, key: str) -> dict[str, Any]:
        return self._app.reset_level_stats(_text(key))

    def set_level_favorite(self, key: str, favorite: bool) -> dict[str, Any]:
        return self._app.set_level_favorite(_text(key), favorite)

    def set_level_parent(self, key: str, parent: str) -> dict[str, Any]:
        return self._app.set_level_parent(_text(key), _text(parent))

    def get_deaths(self, key: str = "") -> dict[str, Any]:
        return self._app.get_deaths(_text(key))

    def rescan_memory(self) -> dict[str, Any]:
        return self._app.rescan_memory()

    def release_stuck_apps(self) -> dict[str, Any]:
        return self._app.release_stuck_apps()

    def get_memory_report(self) -> str:
        return self._app.get_memory_report()

    def reset_deaths(self, key: str) -> dict[str, Any]:
        return self._app.reset_deaths(_text(key))

    def test_level_detection(self) -> dict[str, Any]:
        return self._app.test_level_detection()

    def sync_levels_now(self) -> dict[str, Any]:
        return self._app.sync_levels_now()

    def get_diagnostics(self) -> str:
        return self._app.get_diagnostics()

    def ui_ready(self) -> None:
        self._app.ui_ready()

    def get_heart(self, level_key: str = "") -> dict[str, Any]:
        return self._app.get_heart(_text(level_key))

    def get_tracker(self) -> dict[str, Any]:
        return self._app.get_tracker()

    def tracker_connect_google(self) -> dict[str, Any]:
        return self._app.tracker_connect_google()

    def tracker_cancel_sign_in(self) -> dict[str, Any]:
        return self._app.tracker_cancel_sign_in()

    def tracker_disconnect_google(self) -> dict[str, Any]:
        return self._app.tracker_disconnect_google()

    def tracker_create_sheet(self, title: str = "") -> dict[str, Any]:
        return self._app.tracker_create_sheet(title)

    def tracker_use_sheet(self, link: str, tab: str = "") -> dict[str, Any]:
        return self._app.tracker_use_sheet(link, tab)

    def tracker_pick_tab(self, tab: str) -> dict[str, Any]:
        return self._app.tracker_pick_tab(_text(tab))

    def tracker_forget_sheet(self) -> dict[str, Any]:
        return self._app.tracker_forget_sheet()

    def tracker_open_sheet(self) -> dict[str, Any]:
        return self._app.tracker_open_sheet()

    def tracker_sync_now(self) -> dict[str, Any]:
        return self._app.tracker_sync_now()

    def tracker_preview(self) -> dict[str, Any]:
        return self._app.tracker_preview()

    def get_heart_history(self, level_key: str = "", span: str = "24h") -> dict[str, Any]:
        return self._app.get_heart_history(_text(level_key), _text(span))

    def heart_accept(self, accepted: bool) -> dict[str, Any]:
        return self._app.heart_accept(accepted)

    def heart_set_enabled(self, enabled: bool) -> dict[str, Any]:
        return self._app.heart_set_enabled(enabled)

    def heart_set_token(self, token: str) -> dict[str, Any]:
        return self._app.heart_set_token(token)

    def heart_connect(self) -> dict[str, Any]:
        return self._app.heart_connect()

    def heart_disconnect(self) -> dict[str, Any]:
        return self._app.heart_disconnect()

    def heart_delete_local(self) -> dict[str, Any]:
        return self._app.heart_delete_local()

    def heart_save_online(self) -> dict[str, Any]:
        return self._app.heart_save_online()

    def heart_delete_online(self) -> dict[str, Any]:
        return self._app.heart_delete_online()

    def heart_scan(self) -> dict[str, Any]:
        return self._app.heart_scan()

    def heart_use_device(self, address: str, name: str = "") -> dict[str, Any]:
        return self._app.heart_use_device(address, name)

    def heart_forget_device(self) -> dict[str, Any]:
        return self._app.heart_forget_device()

    def heart_set_widget(self, url: str) -> dict[str, Any]:
        return self._app.heart_set_widget(url)

    def heart_forget_widget(self) -> dict[str, Any]:
        return self._app.heart_forget_widget()

    def heart_set_source(self, source: str) -> dict[str, Any]:
        return self._app.heart_set_source(_text(source))

    def open_url(self, url: str) -> bool:
        return self._app.open_url(url)

    def send_report(self, kind: str, note: str) -> dict[str, Any]:
        return self._app.send_report(kind, note)

    def discord_sign_in(self) -> dict[str, Any]:
        return self._app.discord_sign_in()

    def discord_cancel_sign_in(self) -> dict[str, Any]:
        return self._app.discord_cancel_sign_in()

    def discord_sign_out(self) -> dict[str, Any]:
        return self._app.discord_sign_out()

    def toggle_obs_overlay(self) -> dict[str, Any]:
        return self._app.toggle_obs_overlay()

    def copy_obs_url(self) -> dict[str, Any]:
        return self._app.copy_obs_url()

    def copy_text(self, text: str) -> bool:
        return self._app.copy_text(text)

    def preview_obs_overlay(self) -> dict[str, Any]:
        return self._app.preview_obs_overlay()

    def open_config_folder(self) -> None:
        self._app.open_config_folder()

    def reset_defaults(self) -> dict[str, Any]:
        return self._app.reset_defaults()

    # ---- Rules tab ----

    def get_rules(self) -> dict[str, Any]:
        return self._app.get_rules()

    def save_rule(self, rule: Any) -> dict[str, Any]:
        return self._app.save_rule(rule)

    def delete_rule(self, rule_id: str) -> dict[str, Any]:
        return self._app.delete_rule(_text(rule_id))

    def set_rule_enabled(self, rule_id: str, enabled: bool) -> dict[str, Any]:
        return self._app.set_rule_enabled(_text(rule_id), bool(enabled))

    def parse_rule_code(self, text: str) -> dict[str, Any]:
        return self._app.parse_rule_code(_text(text))

    def rule_to_code(self, rule: Any) -> dict[str, Any]:
        return self._app.rule_to_code(rule)

    def run_rule_now(self, rule_id: str) -> dict[str, Any]:
        return self._app.run_rule_now(_text(rule_id))


def run_web_app() -> None:
    app = GDQuietWebApp()
    api = WebApi(app)
    ui_index = _resource_path("ui/index.html")
    ico_path = _resource_path("assets/gdquiet.ico")

    window = webview.create_window(
        GDQuietWebApp.STARTING_TITLE,   # "GD Quiet" once the page is ready (see attach_window)
        url=str(ui_index),
        js_api=api,
        width=1160,
        height=760,
        min_size=(920, 620),
        resizable=True,
        frameless=True,
        easy_drag=False,
        shadow=True,
        minimized=bool(app.cfg.get("start_minimized", False)) or autostart.AUTOSTART_FLAG in sys.argv,
        on_top=bool(app.cfg.get("always_on_top", False)),
        background_color="#1a1b1e",
    )
    if window is not None:
        app.attach_window(window)

    # A hidden page (the heart-rate widget link) has its timers slowed to once a second
    # by WebView2, so a widget's number reached GD Quiet up to a second late (and the
    # page was only read that often). Off for GD Quiet's pages: its own window already
    # slows its loops while hidden (see pageHidden in app/ui/app.js).
    flags = "--disable-background-timer-throttling --disable-renderer-backgrounding --disable-backgrounding-occluded-windows"
    existing = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
    if "--disable-background-timer-throttling" not in existing:
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"{existing} {flags}".strip()

    storage = str(app_data_dir() / "webview")
    try:
        webview.start(
            gui="edgechromium",
            debug=False,
            storage_path=storage,
            icon=str(ico_path) if ico_path.is_file() else None,
        )
    finally:
        app._shutdown_and_save()

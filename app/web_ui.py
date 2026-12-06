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
from diagnostics import build_report, install_crash_logging, log, mark_clean_exit, setup_logging
from difficulty_icons import DifficultyIcons
from heart_rate import CLIENT_ID as PULSOID_CLIENT_ID, KEYS_PAGE as PULSOID_KEYS_PAGE
from heart_rate import DeviceLogin, HeartRateMonitor, HeartRateStore, NotReady, PulsoidError, check_widget_url, scan_heart_monitors, validate_token
from level_lookup import LevelLookup
from perf_monitor import PerformanceMonitor
from run_tracker import DeathStats, RunTracker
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

_PRESET_MAP: dict[str, tuple[float, float, float, float]] = {
    label: (rx, ry, rw, rh) for label, rx, ry, rw, rh in PERCENT_PRESETS
}

_NUMERIC_BOUNDS: dict[str, tuple[float, float, bool]] = {
    "mute_at_percent": (0.0, 100.0, False),
    "mute_until_percent": (0.0, 100.0, False),
    "ducking_volume": (0.0, 100.0, False),
    "missing_timeout_s": (0.05, 5.0, False),
    "remute_interval_s": (0.1, 5.0, False),
    "scan_interval_playing_ms": (5.0, 500.0, True),
    "scan_interval_idle_ms": (10.0, 1000.0, True),
    "preview_interval_ms": (50.0, 2000.0, True),
    "test_duration_s": (5.0, 120.0, True),
    "discord_cooldown_ms": (0.0, 2000.0, True),
    "obs_ws_port": (1.0, 65535.0, True),
}


class _ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class _BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", wintypes.LONG),
        ("bmWidth", wintypes.LONG),
        ("bmHeight", wintypes.LONG),
        ("bmWidthBytes", wintypes.LONG),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", ctypes.c_void_p),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


def _setup_icon_win32() -> tuple[Any, Any, Any] | None:
    try:
        shell32 = ctypes.windll.shell32
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        shell32.ExtractIconExW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.c_int,
            ctypes.POINTER(wintypes.HICON),
            ctypes.POINTER(wintypes.HICON),
            wintypes.UINT,
        ]
        shell32.ExtractIconExW.restype = wintypes.UINT
        user32.GetIconInfo.argtypes = [wintypes.HICON, ctypes.POINTER(_ICONINFO)]
        user32.GetIconInfo.restype = wintypes.BOOL
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.ReleaseDC.restype = ctypes.c_int
        gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
        gdi32.GetObjectW.restype = ctypes.c_int
        gdi32.GetDIBits.argtypes = [
            wintypes.HDC,
            wintypes.HBITMAP,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.UINT,
        ]
        gdi32.GetDIBits.restype = ctypes.c_int
        gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
        gdi32.DeleteObject.restype = wintypes.BOOL
        return shell32, user32, gdi32
    except Exception:
        return None


_ICON_WIN32 = _setup_icon_win32()


def _extract_exe_icon_png(exe_path: str) -> str | None:
    if _ICON_WIN32 is None or not exe_path or not os.path.isfile(exe_path):
        return None
    shell32, user32, gdi32 = _ICON_WIN32
    large = wintypes.HICON()
    count = shell32.ExtractIconExW(exe_path, 0, ctypes.byref(large), None, 1)
    if count == 0 or not large.value:
        return None
    hicon = large.value
    try:
        ii = _ICONINFO()
        if not user32.GetIconInfo(hicon, ctypes.byref(ii)):
            return None
        try:
            hbmp = ii.hbmColor or ii.hbmMask
            bm = _BITMAP()
            if not gdi32.GetObjectW(hbmp, ctypes.sizeof(bm), ctypes.byref(bm)):
                return None
            w, h = int(bm.bmWidth), int(bm.bmHeight)
            if w <= 0 or h <= 0:
                return None
            bmi = _BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.biWidth = w
            bmi.biHeight = -h
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = 0
            buf = (ctypes.c_ubyte * (w * h * 4))()
            hdc = user32.GetDC(None)
            try:
                rows = gdi32.GetDIBits(hdc, hbmp, 0, h, buf, ctypes.byref(bmi), 0)
            finally:
                user32.ReleaseDC(None, hdc)
            if not rows:
                return None
            img = Image.frombuffer("RGBA", (w, h), bytes(buf), "raw", "BGRA", 0, 1)
            img = img.resize((32, 32), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, format="PNG")
            return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode("ascii")
        finally:
            if ii.hbmColor:
                gdi32.DeleteObject(ii.hbmColor)
            if ii.hbmMask:
                gdi32.DeleteObject(ii.hbmMask)
    except Exception:
        return None
    finally:
        user32.DestroyIcon(hicon)


# Kept by "Reset to defaults": saved levels and the record needed to undo the
# "GD Quiet" output rename.
RESET_KEEPS_KEYS = ("level_profiles", "recording_output_renamed")

# Keys Geometry Dash reacts to while you play: jump, move, restart, pause and the
# practice checkpoint keys. GD Quiet presses the Discord hotkey while you play
# (the game gets that key too), and its own toggle hotkey takes the key away from
# the game, so neither may use one of these.
GD_GAME_KEYS = {
    0x20: "Space", 0x26: "Up", 0x25: "Left", 0x27: "Right", 0x28: "Down",
    0x57: "W", 0x41: "A", 0x44: "D", 0x52: "R", 0x5A: "Z", 0x58: "X",
    0x1B: "Esc", 0x0D: "Enter",
}


def fit_report(text: str, max_bytes: int) -> str:
    """`text` cut to at most `max_bytes` (UTF-8) by taking out the middle (mostly the
    saved levels list), keeping the settings at the top and the recent events at the end."""
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return text
    note = "\n\n[... {} KB taken out here to fit the report ...]\n\n"
    budget = max_bytes - len(note.format(9999).encode())
    head, tail = data[: budget * 2 // 5], data[len(data) - budget * 3 // 5:]
    cut_kb = (len(data) - len(head) - len(tail)) // 1024
    return head.decode("utf-8", "ignore") + note.format(cut_kb) + tail.decode("utf-8", "ignore")


def fit_report_for_json(text: str, max_bytes: int) -> str:
    """fit_report, measured the way the report is sent: inside JSON, where every
    newline and quote takes 2 bytes and other characters up to 6. Sized as plain
    text, a report with a big levels list still came to over the server's 200 KB."""
    import json as _json

    budget = max_bytes
    for _ in range(6):
        fitted = fit_report(text, budget)
        size = len(_json.dumps(fitted).encode("utf-8"))
        if size <= max_bytes:
            return fitted
        budget = max(1024, budget - (size - max_bytes) - 1024)
    return fit_report(text, max(1024, budget // 2))


def hotkey_problem(spec: Any, purpose: str) -> str:
    """Why a hotkey can't be used ("" if it's fine). `purpose` is "deafen" or "watch"."""
    if not isinstance(spec, dict) or "vk" not in spec:
        return ""
    try:
        key = GD_GAME_KEYS.get(int(spec["vk"]))
    except (TypeError, ValueError):
        return ""
    if not key:
        return ""
    mods = spec.get("modifiers")
    mods = {str(m).lower() for m in mods} if isinstance(mods, list) else set()
    if purpose == "watch" and mods & {"ctrl", "alt"}:
        # Windows only takes that exact combo for GD Quiet: the plain key still reaches
        # the game. (The Discord hotkey is pressed for you mid-run, so the game would
        # get its key whatever is held with it.)
        return ""
    if purpose == "deafen":
        return (
            f"{key} is a Geometry Dash key. GD Quiet presses your Discord hotkey while you play, "
            f"and the game would get it too (it could make you jump). Use something like Ctrl+Shift+F12, "
            f"in Discord and here."
        )
    return (
        f"{key} is a Geometry Dash key. While it's GD Quiet's hotkey the game wouldn't get it. "
        f"Hold Ctrl or Alt with it (like Ctrl+Alt+{key}), or use something like Ctrl+Shift+F11."
    )


def set_clipboard_text(text: str, user32: Any = None, kernel32: Any = None) -> bool:
    """Put `text` on the Windows clipboard. True if it worked.

    The web view's own clipboard (navigator.clipboard) can fail without saying
    so, which left an old Copy diagnostics on the clipboard; this is Windows' own.
    """
    CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002
    u32 = user32 or ctypes.windll.user32
    k32 = kernel32 or ctypes.windll.kernel32
    try:
        k32.GlobalAlloc.restype = ctypes.c_void_p
        k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [ctypes.c_void_p]
        k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        k32.GlobalFree.argtypes = [ctypes.c_void_p]
        u32.SetClipboardData.restype = ctypes.c_void_p
        u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    except Exception:
        pass   # test doubles
    data = (str(text) + "\0").encode("utf-16-le")
    for _attempt in range(5):   # another app can have the clipboard open for a moment
        if u32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        return False
    try:
        u32.EmptyClipboard()
        handle = k32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            return False
        pointer = k32.GlobalLock(handle)
        if not pointer:
            k32.GlobalFree(handle)
            return False
        ctypes.memmove(pointer, data, len(data))
        k32.GlobalUnlock(handle)
        if not u32.SetClipboardData(CF_UNICODETEXT, handle):
            k32.GlobalFree(handle)
            return False
        return True   # Windows owns the memory now
    finally:
        u32.CloseClipboard()


MEMORY_READ_KEYS = ("memory_read_percent", "memory_read_level_id", "memory_read_level_name")


def _finite_pct(value: Any) -> float | None:
    """`value` as a % from 0 to 100 (rounded to 3 places), or None if it isn't a real number.

    float("nan") and float("inf") parse fine, and clamping NaN gives 100, so
    they're refused here instead of quietly becoming a 100% threshold.
    """
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return round(max(0.0, min(100.0, number)), 3)


def default_mute_level(cfg: dict[str, Any]) -> float | None:
    """What apps without their own Audio mixer level do while muting:
    None = mute, a number = turn down to that % (the Audio action setting)."""
    if cfg.get("audio_mode") != "duck":
        return None
    return _finite_pct(cfg.get("ducking_volume", 20.0)) or 0.0


def mixer_volumes(cfg: dict[str, Any], profile: dict[str, Any] | None = None) -> dict[str, Any]:
    """{app: 0-100} mixer levels in use: the overall ones, with the level's own on top."""
    volumes = dict(cfg.get("app_mute_volumes") or {})
    own = profile.get("app_mute_volumes") if isinstance(profile, dict) else None
    if isinstance(own, dict):
        volumes.update(own)
    return volumes


def app_mute_level(cfg: dict[str, Any], app: str, profile: dict[str, Any] | None = None) -> float | None:
    """One app's level while muting: its own mixer level if it has one (0 mutes), else the default.
    `profile` is the level being played, whose own mixer levels come first."""
    custom = mixer_volumes(cfg, profile).get(str(app).lower())
    pct = _finite_pct(custom) if custom is not None else None
    if pct is None:
        return default_mute_level(cfg)
    return None if pct <= 0 else pct


def mute_levels(cfg: dict[str, Any], profile: dict[str, Any] | None = None) -> dict[str, float | None]:
    """{app: level} for every selected app while muting. Apps at 100% are left out (untouched)."""
    levels: dict[str, float | None] = {}
    for app in cfg.get("selected_apps") or []:
        name = str(app).lower()
        level = app_mute_level(cfg, name, profile)
        if level is None or level < 100.0:
            levels[name] = level
    return levels


def stage_volume_for(percent: float | None, threshold: float, stages: Any) -> float | None:
    """The volume of the last mute stage reached before the threshold (None if no stage applies)."""
    if percent is None:
        return None
    volume = None
    for stage in stages or []:
        if not isinstance(stage, dict):
            continue
        at, vol = _finite_pct(stage.get("at")), _finite_pct(stage.get("volume"))
        if at is None or vol is None or at >= threshold or percent < at:
            continue
        volume = vol   # stages are sorted by "at": the last one reached wins
    if percent >= threshold:
        # Past the mute %: the mute (or, after the mute zone, dying or 100%, full volume) takes over.
        return None
    return volume if volume is not None and volume < 100.0 else None


def pre_mute_levels(
    cfg: dict[str, Any], fade_volume: float | None, stage_volume: float | None,
    profile: dict[str, Any] | None = None,
) -> dict[str, float | None]:
    """{app: volume} before the threshold, from the fade and/or the mute stage reached.

    The fade (`fade_volume` 100 at its start, 0 at the threshold) moves each app
    toward its own level. A stage turns apps down to its volume, but never below
    the level the app gets at the threshold. Where both apply, the quieter wins.
    """
    levels: dict[str, float | None] = {}
    for app, level in mute_levels(cfg, profile).items():
        end = 0.0 if level is None else level
        volume = 100.0
        if fade_volume is not None:
            share = max(0.0, min(100.0, float(fade_volume))) / 100.0
            volume = min(volume, end + share * (100.0 - end))
        if stage_volume is not None:
            volume = min(volume, max(end, float(stage_volume)))
        if volume < 100.0:
            levels[app] = round(volume, 3)
    return levels


def fade_levels(cfg: dict[str, Any], fade_volume: float, profile: dict[str, Any] | None = None) -> dict[str, float | None]:
    """{app: volume} partway through a fade. `fade_volume` runs from 100 (start)
    to 0 (the threshold); each app heads toward its own level."""
    share = max(0.0, min(100.0, float(fade_volume))) / 100.0
    levels: dict[str, float | None] = {}
    for app, level in mute_levels(cfg, profile).items():
        end = 0.0 if level is None else level
        levels[app] = round(end + share * (100.0 - end), 3)
    return levels


def _memory_level_on(cfg: dict[str, Any]) -> bool:
    """Level ID/name come from game memory (overruling the Eclipse label)."""
    return bool(
        cfg.get("memory_reading_accepted", False)
        and cfg.get("level_label_enabled", False)
        and (cfg.get("memory_read_level_id", False) or cfg.get("memory_read_level_name", False))
    )


class GDQuietWebApp:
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
        return "Auto top 10%"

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
                      "pulsoid_token_enc", "heart_online_key_enc", "heart_widget_url_enc")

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
        self._save_cfg()
        return self.get_state()

    # Kept by GD Quiet itself (levels, histories, IDs, devices): the page changes
    # them through their own actions, never as a plain setting.
    PAGE_NEVER_SETS = ("level_profiles", "recording_output_history", "routed_apps_history", "stats_install_id",
                       "heart_ble_address", "heart_ble_name", "heart_widget_host")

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
        target = proc_name.strip().lower()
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
        self._save_cfg()
        with self.apply_lock:   # not in the middle of the audio worker's mute
            if self.audio_ctrl.has_active_effect:
                self.audio_ctrl.restore()
            self._sync_media_pause(frozenset())   # music it paused plays again too
        return self.get_state()

    # ---- Audio mixer ----

    PREVIEW_S = 4.0

    def _mixer_state(self, cfg: dict[str, Any]) -> dict[str, Any]:
        """The Audio mixer tab: the default level and one channel per selected app."""
        default = default_mute_level(cfg)
        custom = cfg.get("app_mute_volumes") or {}
        pause = {str(a).lower() for a in cfg.get("pause_apps") or []}
        targets = {t.process_name.lower(): t for t in self._all_targets}
        channels = []
        for app in sorted({str(a).lower() for a in cfg.get("selected_apps") or []}):
            target = targets.get(app)
            level = app_mute_level(cfg, app)
            channels.append({
                "process_name": app,
                "display_name": target.display_name if target else _friendly_name(app),
                "icon_data_url": self._icon_cache.get(app),
                "level": 0 if level is None else int(round(level)),
                "custom": app in custom,
                "pause": app in pause,
                "open": target is not None,
                "has_audio": bool(target and target.has_audio),
            })
        return {
            "default": 0 if default is None else int(round(default)),
            "default_mode": "mute" if default is None else "duck",
            "channels": channels,
            "keep_recordings": bool(self.audio_ctrl.route_mode),
            "engaged": bool(self.current_want_mute),
            "fading": self._pre_active(),
            "previewing": bool(self._previewing),
            "playing_level": self._active_level_key
            if self._mixer_profile(cfg) is not None and self._in_level_now() else "",
            "stages": list(cfg.get("mute_stages") or []),
        }

    def set_app_mute_volume(self, app: str, value: Any, level_key: str = "") -> dict[str, Any]:
        """One app's level while muting (0 mutes it, 100 leaves it alone). An empty
        value (or None) takes its own level away, so it follows the default again.

        With `level_key`, it's that saved level's own mixer level instead: used
        only while that level is played, and synced with the level. Taking it
        away there means the level uses the overall mixer level again.
        """
        self._clear_input_error()
        name = str(app or "").strip().lower()
        if not name:
            return self.get_state()
        clear = value is None or str(value).strip() == ""
        pct = None if clear else _finite_pct(value)
        if not clear and pct is None:
            self._footer_message = "That needs to be a number."
            return self.get_state()
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            profile = profiles.get(level_key) if level_key else None
            if level_key and not isinstance(profile, dict):
                return self.get_state()
            updated = dict(profile) if isinstance(profile, dict) else {}
            source = updated.get("app_mute_volumes") if level_key else self.cfg.get("app_mute_volumes")
            levels = dict(source or {})
            if clear:
                levels.pop(name, None)
            else:
                levels[name] = int(round(pct or 0.0))
            if level_key:
                if levels:
                    updated["app_mute_volumes"] = levels
                else:
                    updated.pop("app_mute_volumes", None)
                profiles[level_key] = updated
                self.cfg["level_profiles"] = profiles
            else:
                self.cfg["app_mute_volumes"] = levels
        self._save_cfg()
        log().info("Mixer%s: %s set to %s", f" ({level_key})" if level_key else "", name, levels.get(name, "default"))
        if not level_key or level_key == self._active_level_key or level_key == self._preview_level_key:
            self._reapply_if_active()
        return self.get_state()

    def set_app_pause(self, app: str, on: bool) -> dict[str, Any]:
        """Pause this app's music past the % (instead of only muting it)."""
        name = str(app or "").strip().lower()
        if not name:
            return self.get_state()
        with self.cfg_lock:
            apps = {str(a).lower() for a in self.cfg.get("pause_apps") or []}
            if on:
                apps.add(name)
            else:
                apps.discard(name)
            self.cfg["pause_apps"] = sorted(apps)
        self._save_cfg()
        log().info("Mixer: %s %s", name, "pauses its music" if on else "no longer pauses its music")
        self._reapply_if_active()
        return self.get_state()

    def set_default_mute_volume(self, value: Any) -> dict[str, Any]:
        """The default level for apps without their own: 0 means Mute (the Audio
        action), above 0 means Duck to that %. Same as Settings > Audio action."""
        self._clear_input_error()
        pct = _finite_pct(value)
        if pct is None:
            self._footer_message = "That needs to be a number."
            return self.get_state()
        level = int(round(pct))
        with self.cfg_lock:
            if level <= 0:
                self.cfg["audio_mode"] = "mute"
            else:
                self.cfg["audio_mode"] = "duck"
                self.cfg["ducking_volume"] = float(level)
        self._save_cfg()
        log().info("Mixer: default set to %s", "mute" if level <= 0 else f"{level}%")
        self._reapply_if_active()
        return self.get_state()

    def reset_app_mute_volumes(self, level_key: str = "") -> dict[str, Any]:
        """Every app follows the default level again (with `level_key`: that level
        drops its own mixer levels and uses the overall ones)."""
        with self.cfg_lock:
            if level_key:
                profiles = dict(self.cfg.get("level_profiles") or {})
                profile = profiles.get(level_key)
                if isinstance(profile, dict):
                    profiles[level_key] = {k: v for k, v in profile.items() if k != "app_mute_volumes"}
                    self.cfg["level_profiles"] = profiles
            else:
                self.cfg["app_mute_volumes"] = {}
        self._save_cfg()
        log().info("Mixer%s: levels reset", f" ({level_key})" if level_key else "")
        self._footer_message = (
            "This level uses your overall mixer levels again." if level_key
            else "Every app follows the default level again."
        )
        self._reapply_if_active()
        return self.get_state()

    def _apply_preview_levels(self) -> None:
        with self.cfg_lock:
            profile = None
            if self._preview_level_key:
                found = (self.cfg.get("level_profiles") or {}).get(self._preview_level_key)
                profile = found if isinstance(found, dict) else None
            levels = mute_levels(self.cfg, profile)
        with self.apply_lock:
            if self._previewing and not self.current_want_mute and not self._pre_active():
                if levels:
                    self.audio_ctrl.apply_levels(levels)
                else:
                    self.audio_ctrl.restore()
                with self.cfg_lock:
                    targets = self._pause_targets()
                self._sync_media_pause(targets)

    def preview_mixer(self, level_key: str = "") -> dict[str, Any]:
        """Play the mute levels for a few seconds, so you can hear them before a run.
        Discord isn't deafened. A real mute (you passed your %) takes over at once.
        With `level_key`, that level's levels are played."""
        if self.current_want_mute or self._pre_active():
            self._footer_message = "GD Quiet is muting right now: that's what it sounds like."
            return self.get_state()
        with self.cfg_lock:
            if not self.cfg.get("selected_apps"):
                self._footer_message = "Pick some apps on the Apps to mute tab first."
                return self.get_state()
        self._preview_id += 1
        preview_id = self._preview_id
        self._preview_level_key = str(level_key or "")
        self._previewing = True
        self._apply_preview_levels()

        def finish() -> None:
            end = time.monotonic() + self.PREVIEW_S
            while time.monotonic() < end:
                if not self._previewing or self._preview_id != preview_id or self._closing:
                    return   # stopped, restarted, or a real mute took over
                time.sleep(0.05)
            with self.apply_lock:
                if not self._previewing or self._preview_id != preview_id:
                    return
                self._previewing = False
                if not self.current_want_mute and not self._pre_active():
                    self.audio_ctrl.restore()
                    self._sync_media_pause(frozenset())

        threading.Thread(target=finish, daemon=True).start()
        return self.get_state()

    def stop_mixer_preview(self) -> dict[str, Any]:
        with self.apply_lock:
            if self._previewing:
                self._previewing = False
                if not self.current_want_mute and not self._pre_active():
                    self.audio_ctrl.restore()
                    self._sync_media_pause(frozenset())
        return self.get_state()

    def get_mixer_meters(self) -> dict[str, Any]:
        """How loud each selected app is playing right now (0-1), for the mixer's meters."""
        with self.cfg_lock:
            apps = [str(a).lower() for a in self.cfg.get("selected_apps") or []]
        try:
            peaks = app_peak_levels(apps)
        except Exception:
            peaks = {}
        return {
            "peaks": peaks,
            "engaged": bool(self.current_want_mute),
            "previewing": bool(self._previewing),
        }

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

                RegionSelectorOverlay(root, on_selected=on_sel, on_cancel=on_cancel)
                root.mainloop()
            except Exception:
                pass
            finally:
                self._region_picking = False
                if self.window is not None:
                    try:
                        self.window.restore()
                    except Exception:
                        pass
                done.set()

        threading.Thread(target=worker, daemon=True).start()
        done.wait(timeout=120)
        return self.get_state()

    # ---- Level Profiles & Detection ----

    def save_setup(self) -> dict[str, Any]:
        if self._active_level_key:
            with self.cfg_lock:
                profiles = dict(self.cfg.get("level_profiles") or {})
                existing = profiles.get(self._active_level_key)
                enabled = profile_enabled(existing) if isinstance(existing, dict) else True
                if isinstance(existing, dict):
                    name, level_id = str(existing.get("name") or ""), existing.get("level_id")
                else:
                    name, level_id = split_level_id(self._active_level_name)
                built = build_level_profile(name, self.cfg, enabled, level_id)
                # Keep everything else on the level (stats, its own mixer levels,
                # unmute at, favorite, grouping, difficulty...).
                profiles[self._active_level_key] = {**existing, **built} if isinstance(existing, dict) else built
                self.cfg["level_profiles"] = profiles
            self._save_cfg()
            self._footer_message = f"Saved profile for {self._active_level_name}."
        else:
            self._save_cfg()
            self._footer_message = "Saved current settings."
        return self.get_state()

    def find_label_box(self) -> dict[str, Any]:
        """Locate the Eclipse level label on screen and save a box around it."""
        with self.cfg_lock:
            target = str(self.cfg.get("target_process") or "geometrydash.exe")
        try:
            region, label, problem = find_level_label_box(target)
        except Exception as exc:
            region, label, problem = None, "", f"Couldn't search the screen: {exc}"
        if region is None:
            self._footer_message = problem
            log().info("Find label box: %s", problem)
            self._label_find = {"ok": False, "message": problem, "at": time.time()}
            return self.get_state()
        with self.cfg_lock:
            self.cfg["level_label_region"] = region
        self._save_cfg()
        message = f"Found your level label: {label}"
        self._footer_message = message
        self._label_find = {"ok": True, "message": message, "at": time.time()}
        log().info("Find label box: found %r, box %s", label, region)
        return self.get_state()

    def reset_level_region(self) -> dict[str, Any]:
        with self.cfg_lock:
            self.cfg["level_label_region"] = None
        self._save_cfg()
        return self.get_state()

    def _sync_active_level_threshold(self, pct: float) -> None:
        """Keep the switched-on level you're playing in step with the overall %.

        Must be called with cfg_lock held.
        """
        key = self._active_level_key
        profiles = dict(self.cfg.get("level_profiles") or {})
        profile = profiles.get(key) if key else None
        if isinstance(profile, dict) and profile_enabled(profile):
            profiles[key] = {**profile, "mute_at_percent": round(float(pct), 3)}
            self.cfg["level_profiles"] = profiles

    def _level_allows_mute(self) -> bool:
        """With "Only use each level's %", muting needs a switched-on level with its
        own % being played; the overall % is never used."""
        with self.cfg_lock:
            levels_on = bool(self.cfg.get("level_label_enabled", False))
            if levels_on and self.cfg.get("level_demons_only", False) and self._known_non_demon():
                return False  # "Only mute on demons", and this level isn't one
            if not (self.cfg.get("level_only_mute", False) and levels_on):
                return True
            profile = (self.cfg.get("level_profiles") or {}).get(self._active_level_key)
        return isinstance(profile, dict) and profile_enabled(profile) and profile_threshold(profile) is not None

    def _active_difficulty(self) -> str | None:
        """Difficulty of the level being played: read from memory, else saved on its level."""
        if self._active_level_difficulty:
            return self._active_level_difficulty
        profile = (self.cfg.get("level_profiles") or {}).get(self._active_level_key)
        difficulty = profile.get("difficulty") if isinstance(profile, dict) else None
        return str(difficulty) if difficulty else None

    def _known_non_demon(self) -> bool:
        """True only when the level's difficulty is known and it isn't a demon.
        An unknown difficulty (no level read from memory yet) never blocks muting."""
        difficulty = self._active_difficulty()
        return bool(difficulty) and not is_demon_difficulty(difficulty)

    def _starting_percent(self, difficulty: str | None) -> float | None:
        """The starting % for a new level of this difficulty, if that option is on."""
        if not difficulty or not self.cfg.get("level_difficulty_start", False):
            return None
        table = self.cfg.get("level_difficulty_start_pct") or {}
        value = table.get(difficulty) if isinstance(table, dict) else None
        try:
            return None if value in (None, "") else round(max(0.0, min(100.0, float(value))), 3)
        except (TypeError, ValueError):
            return None

    def set_difficulty_start_pct(self, difficulty: str, value: Any) -> dict[str, Any]:
        """Set (or clear, with an empty value) the starting % for one difficulty."""
        self._clear_input_error()
        if difficulty not in DIFFICULTIES:
            return self.get_state()
        if value is None or str(value).strip() == "":
            pct: float | None = None
        else:
            pct = _finite_pct(value)
            if pct is None:
                self._footer_message = "That needs to be a number."
                return self.get_state()
        with self.cfg_lock:
            table = dict(self.cfg.get("level_difficulty_start_pct") or {})
            table[difficulty] = pct
            self.cfg["level_difficulty_start_pct"] = table
        self._save_cfg()
        log().info("Starting %% for %s set to %s", difficulty, pct)
        return self.get_state()

    def _apply_enabled_level(self, profile: dict[str, Any]) -> bool:
        """Apply a switched-on level's settings and make sure watching is on.

        Must be called with cfg_lock held. Returns True if watching was turned on.
        """
        self.cfg.update(apply_level_profile(self.cfg, profile))
        if self.cfg.get("watch_enabled", True):
            return False
        self.cfg["watch_enabled"] = True
        self._watch_auto_on = True
        self._tray_audio_override = None
        return True

    def _pause_auto_watching(self, reason: str) -> bool:
        """Pause watching if (and only if) a level turned it on. Returns True if paused."""
        if not self._watch_auto_on:
            return False
        with self.cfg_lock:
            self.cfg["watch_enabled"] = False
        self._watch_auto_on = False
        self._tray_audio_override = None
        self._save_cfg()
        self._apply_mute_state(False)
        self._footer_message = reason
        log().info(reason)
        return True

    def _merge_duplicate_levels(self, reason: str) -> int:
        """Fold OCR-misread duplicate levels into the real one. Returns how many were removed."""
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            merged, removed = merge_duplicate_levels(profiles)
            if removed:
                self.cfg["level_profiles"] = merged
                if self._active_level_key in removed:
                    self._active_level_key = ""
                    self._active_level_difficulty = None
                    self._active_level_name = ""
        if removed:
            self._save_cfg()
            log().info("Merged %d duplicate levels (%s): %s", len(removed), reason, ", ".join(removed))
        return len(removed)

    def clean_up_duplicate_levels(self) -> dict[str, Any]:
        count = self._merge_duplicate_levels(reason="button")
        self._footer_message = (
            f"Merged {count} duplicate level{'s' if count != 1 else ''} into the real ones."
            if count
            else "No duplicate levels found."
        )
        return self.get_state()

    def _activate_level_profile(
        self, level_label: str, key: str, exact: bool = False, parts: tuple[str, str | None] | None = None,
        stars: int | None = None, difficulty: str | None = None,
    ) -> None:
        """Handle a newly detected level. `level_label` may be "name" or "name (levelID)".

        - Saved and switched on: apply its threshold/settings and turn watching on.
        - Saved and switched off: recognised only; nothing changes.
        - Not saved: added (switched off, empty %) when "Auto-add levels" is on,
          otherwise just shown as the detected level.

        `exact` is True for levels read from game memory: those are added even
        without a level ID (name-only reading, or local levels with ID 0).
        `parts` is the exact (name, level ID) when known, instead of parsing the label.
        `stars` and `difficulty` come from game memory; a new level stores them, and
        with "Starting % by difficulty" on, gets that difficulty's % and is switched on.
        """
        name_and_id = parts if parts is not None else split_level_id(level_label)
        watch_turned_on = False
        added = False
        level_is_on = False
        start_pct: float | None = None
        self._active_level_difficulty = difficulty
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            profile = profiles.get(key)
            if isinstance(profile, dict):
                if profile_enabled(profile):
                    level_is_on = True
                    watch_turned_on = self._apply_enabled_level(profile)
            elif self.cfg.get("level_auto_add", False) and (exact or name_and_id[1]):
                # OCR labels are only added with a level ID: plain text (menu words,
                # usernames) is too easy to misread as a level. Memory reads are exact.
                name, level_id = name_and_id
                profile = new_auto_added_profile(name or f"Level {level_id}", level_id)
                if stars is not None:
                    profile["stars"] = int(stars)
                if difficulty:
                    profile["difficulty"] = difficulty
                start_pct = self._starting_percent(difficulty)
                if start_pct is not None:
                    # A % means the level is meant to be used, so it starts switched on.
                    profile["mute_at_percent"] = start_pct
                    profile["enabled"] = True
                profiles[key] = profile
                self.cfg["level_profiles"] = profiles
                added = True
                if start_pct is not None:
                    level_is_on = True
                    watch_turned_on = self._apply_enabled_level(profile)
        if isinstance(profile, dict):
            self._active_level_name = format_level_label(str(profile.get("name") or ""), profile.get("level_id"))
        else:
            self._active_level_name = format_level_label(*name_and_id)
        self._active_level_key = key
        # For "Recently played" sorting on the Levels tab.
        with self.cfg_lock:
            saved = dict(self.cfg.get("level_profiles") or {})
            if isinstance(saved.get(key), dict):
                saved[key] = {**saved[key], "last_played": int(time.time())}
                self.cfg["level_profiles"] = saved
        self._save_cfg()
        log().info(
            "Level detected: %s (%s)%s",
            self._active_level_name,
            f"added at {start_pct:g}% ({difficulty})" if added and start_pct is not None else
            "switched on" if level_is_on else "added, switched off" if added else
            "switched off" if isinstance(profile, dict) else "not saved",
            "; watching turned on" if watch_turned_on else "",
        )
        paused = not level_is_on and self._pause_auto_watching(
            f"Watching paused: {self._active_level_name} isn't switched on."
        )
        # After the pause above: a looked-up difficulty can switch the level on again.
        self._look_up_level_online(key, name_and_id[1], difficulty, profile)
        if paused:
            return
        if added and start_pct is not None:
            self._footer_message = (
                f"Added {self._active_level_name} ({DIFFICULTY_NAMES.get(str(difficulty), difficulty)}), "
                f"muting at {start_pct:g}%."
            )
        elif watch_turned_on:
            self._footer_message = f"Watching turned on for {self._active_level_name}."
        elif added:
            self._footer_message = f"Added {self._active_level_name} to your levels (switched off)."
        else:
            self._footer_message = f"Level detected: {self._active_level_name}"
        # A loaded profile can change the selected apps; re-apply if we're mid-mute,
        # or unmute right away if "Only mute on my levels" no longer allows it.
        if self.current_want_mute:
            if self._level_allows_mute():
                self._apply_mute_state(True, force_reapply=True)
            else:
                self._apply_mute_state(False)

    def _look_up_level_online(
        self, key: str, level_id: Any, difficulty: str | None, profile: Any,
    ) -> None:
        """No difficulty from game memory: ask GD's level server by the level's ID
        (see level_lookup.py), when "Look up difficulty online" is on and stars and
        difficulty aren't switched off (Settings > Where GD Quiet reads from)."""
        if (difficulty and difficulty != "unrated") or not level_id:
            return
        # "unrated" is asked again (the lookup's own cache does that a day later): a level
        # that got rated stayed "unrated" for good, and "Only mute on demons" never muted it.
        if isinstance(profile, dict) and profile.get("difficulty") not in (None, "", "unrated"):
            return
        with self.cfg_lock:
            if not self.cfg.get("online_level_lookup", True) or not self.cfg.get("memory_read_difficulty", True):
                return
        try:
            self.level_lookup.request(level_id, lambda info: self._on_level_looked_up(key, info))
        except Exception as exc:
            log().warning("Level lookup failed: %s", exc)

    def _on_level_looked_up(self, key: str, info: dict[str, Any]) -> None:
        """A level's difficulty and stars arrived (from the lookup's own thread)."""
        difficulty = str(info.get("difficulty") or "")
        if difficulty not in DIFFICULTIES and difficulty != "unrated":
            return
        stars = info.get("stars")
        changed = turned_on = False
        start_pct: float | None = None
        online_name = str(info.get("name") or "")
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            profile = profiles.get(key)
            saved_name = str(profile.get("name") or "") if isinstance(profile, dict) else ""
            # IDs read from the screen can be misread into another real level's ID:
            # then the server describes a different level. Only use an answer whose
            # name matches (a demon labelled as a non-demon stopped muting).
            if online_name and saved_name and not saved_name.startswith("Level ") and (
                level_name_similarity(online_name, saved_name) < MATCH_CUTOFF
            ):
                log().info("Ignored the online lookup for %s: it's %r, not %r (misread ID?)", key, online_name, saved_name)
                return
            if isinstance(profile, dict) and profile.get("difficulty") in (None, "", "unrated") and (
                profile.get("difficulty") != difficulty
            ):
                updated = dict(profile)
                updated["difficulty"] = difficulty
                if isinstance(stars, int) and stars > 0 and not updated.get("stars"):
                    updated["stars"] = stars
                # Like a level added from game memory: "Starting % by difficulty" sets it up.
                if updated.get("auto_added") and updated.get("mute_at_percent") is None and not updated.get("enabled"):
                    start_pct = self._starting_percent(difficulty)
                    if start_pct is not None:
                        updated["mute_at_percent"] = start_pct
                        updated["enabled"] = True
                profiles[key] = updated
                self.cfg["level_profiles"] = profiles
                changed = True
                if start_pct is not None and key == self._active_level_key:
                    turned_on = self._apply_enabled_level(updated)
        if key == self._active_level_key and self._active_level_difficulty in (None, "", "unrated"):
            self._active_level_difficulty = difficulty
        if changed:
            self._save_cfg()
            log().info(
                "Looked up %s online: %s%s", key, DIFFICULTY_NAMES.get(difficulty, difficulty),
                f", muting at {start_pct:g}%" if start_pct is not None else "",
            )
        if start_pct is not None and key == self._active_level_key:
            self._footer_message = (
                f"Added {self._active_level_name} ({DIFFICULTY_NAMES.get(difficulty, difficulty)}), muting at {start_pct:g}%."
            )
            if turned_on and self.current_want_mute and not self._level_allows_mute():
                self._apply_mute_state(False)

    # ---- Levels page ----

    IN_LEVEL_RECENT_S = 3.0

    def _in_level_now(self) -> bool:
        """Are you in a level right now? From game memory when it's read (exact),
        else from the screen: the % was seen in the last few seconds."""
        watcher = getattr(self, "watcher", None)
        try:
            in_level = watcher.in_level if watcher is not None else None
        except Exception:
            in_level = None
        if isinstance(in_level, bool):
            return in_level
        seen_at = getattr(self, "_last_percent_seen_at", None)
        return seen_at is not None and time.monotonic() - seen_at < self.IN_LEVEL_RECENT_S

    def _levels_state(self, cfg_copy: dict[str, Any]) -> list[dict[str, Any]]:
        profiles = cfg_copy.get("level_profiles") or {}
        # Startpos copies are listed under the level they're a copy of.
        grouping = bool(cfg_copy.get("level_group_startpos", False))
        # "Playing now": the detected level, only while you're in it (not after going back to the menus).
        playing = self._active_level_key if self._active_level_key and self._in_level_now() else ""
        # Built 4 times a second for the page (25 ms with 1,100 levels): reuse the last
        # list until the levels (a new dict on every change), grouping or level changes.
        cached = getattr(self, "_levels_cache", None)
        if cached is not None and cached[0] is profiles and cached[1] == grouping and cached[2] == playing:
            return cached[3]
        parents = startpos_parents(profiles) if grouping else {}
        rows = []
        for key, profile in profiles.items():
            if not isinstance(profile, dict):
                continue
            rows.append(
                {
                    "key": key,
                    "name": str(profile.get("name") or key),
                    "level_id": str(profile.get("level_id") or ""),
                    "threshold": profile_threshold(profile),
                    "until": profile_mute_until(profile),
                    "enabled": profile_enabled(profile),
                    "app_count": len(profile.get("selected_apps") or []),
                    "apps": list(profile.get("selected_apps") or []),
                    "has_apps": isinstance(profile.get("selected_apps"), list),
                    **self._level_stats_for_display(profile),
                    "active": key == playing,
                    "stars": profile.get("stars") if isinstance(profile.get("stars"), int) else None,
                    "difficulty": str(profile.get("difficulty") or ""),
                    "difficulty_name": DIFFICULTY_NAMES.get(str(profile.get("difficulty") or ""), ""),
                    "favorite": bool(profile.get("favorite", False)),
                    "parent": parents.get(key, ""),
                    "parent_choice": str(profile.get("startpos_parent") or "")
                    if isinstance(profile.get("startpos_parent"), str) else "",
                    "startpos": grouping and startpos_base(str(profile.get("name") or "")) is not None,
                    "mix": dict(profile.get("app_mute_volumes") or {})
                    if isinstance(profile.get("app_mute_volumes"), dict) else {},
                    "last_played": int(profile.get("last_played") or 0)
                    if isinstance(profile.get("last_played"), (int, float)) else 0,
                }
            )
        rows.sort(key=lambda r: r["name"].casefold())
        self._levels_cache = (profiles, grouping, playing, rows)
        return rows

    @staticmethod
    def _level_stats_for_display(profile: dict[str, Any]) -> dict[str, Any]:
        """Best % and attempts for the Levels tab: Geometry Dash's own numbers when
        they've been read from memory, else what GD Quiet counted from the screen."""
        gd_best, gd_attempts = profile.get("gd_best"), profile.get("gd_attempts")
        from_game = isinstance(gd_best, (int, float)) or isinstance(gd_attempts, int)
        practice = profile.get("gd_practice_best")
        return {
            "best": float(gd_best if isinstance(gd_best, (int, float)) else (profile.get("best_percent") or 0.0)),
            "attempts": int(gd_attempts if isinstance(gd_attempts, int) else (profile.get("attempts") or 0)),
            "practice_best": float(practice) if isinstance(practice, (int, float)) else None,
            "stats_from_game": from_game,
        }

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

    def add_level(self, name: str, threshold: Any = None, level_id: Any = None) -> dict[str, Any]:
        """Add a level (or update an existing one), using the current apps and capture settings.

        With a level ID the level is stored and matched by ID, so levels that share
        a name stay separate. "Name (12345)" typed into the name box works too.
        """
        self._clear_input_error()
        level_name = re.sub(r"\s+", " ", str(name or "")).strip()[:80]
        raw_id = str(level_id if level_id is not None else "").strip()
        if raw_id and not raw_id.isdigit():
            self._footer_message = "The level ID can only contain numbers."
            return self.get_state()
        lid = clean_level_id(raw_id)
        if lid is None:
            level_name, parsed = split_level_id(level_name)
            lid = clean_level_id(parsed)
        if not profile_key(level_name):
            self._footer_message = "Type a level name first."
            return self.get_state()
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            key = level_key(level_name, lid)
            existing = profiles.get(key)
            profile = build_level_profile(level_name, self.cfg, level_id=lid)
            if isinstance(existing, dict):
                profile = {**existing, "name": level_name, "level_id": lid}
            if threshold not in (None, ""):
                pct = _finite_pct(threshold)
                if pct is None:
                    self._footer_message = "That needs to be a number."
                    return self.get_state()
                profile["mute_at_percent"] = pct
                profile["enabled"] = True   # like the Levels tab: giving it a % means using it
            profiles[key] = profile
            self.cfg["level_profiles"] = profiles
            if key == self._active_level_key and profile_enabled(profile) and profile_threshold(profile) is not None:
                self._apply_enabled_level(profile)
        self._save_cfg()
        self._footer_message = f"{'Updated' if existing else 'Added'} {format_level_label(level_name, lid)}."
        log().info("Level %s by hand: %s, %% %s", "updated" if existing else "added", format_level_label(level_name, lid), profile.get("mute_at_percent"))
        return self.get_state()

    def set_level_enabled(self, key: str, enabled: bool) -> dict[str, Any]:
        log().info("Level %s switched %s", key, "on" if enabled else "off")
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            profile = profiles.get(key)
            if isinstance(profile, dict):
                profiles[key] = {**profile, "enabled": bool(enabled)}
                self.cfg["level_profiles"] = profiles
                # Turning on the level you're playing applies it (and starts watching) right away.
                if enabled and key == self._active_level_key:
                    self._apply_enabled_level(profiles[key])
        self._save_cfg()
        if not enabled and key == self._active_level_key:
            self._pause_auto_watching(f"Watching paused: {self._active_level_name} was switched off.")
        return self.get_state()

    def set_level_threshold(self, key: str, threshold: Any) -> dict[str, Any]:
        """Set a level's %, or clear it with an empty value (the level then keeps the current %)."""
        self._clear_input_error()
        if threshold is None or str(threshold).strip() == "":
            pct: float | None = None
        else:
            pct = _finite_pct(threshold)
            if pct is None:
                self._footer_message = "That needs to be a number."
                return self.get_state()
        log().info("Level %s %% set to %s", key, pct)
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            profile = profiles.get(key)
            if isinstance(profile, dict):
                updated = {**profile, "mute_at_percent": pct}
                if pct is not None:
                    # Giving a level a % means you want it used, so switch it on.
                    updated["enabled"] = True
                profiles[key] = updated
                self.cfg["level_profiles"] = profiles
                if pct is not None and key == self._active_level_key:
                    self._apply_enabled_level(updated)
        self._save_cfg()
        return self.get_state()

    def set_level_mute_until(self, key: str, value: Any) -> dict[str, Any]:
        """Set where a level's mute zone ends (audio comes back at this %), or clear it
        with an empty value (the level then uses the overall setting)."""
        self._clear_input_error()
        if value is None or str(value).strip() == "":
            pct: float | None = None
        else:
            pct = _finite_pct(value)
            if pct is None:
                self._footer_message = "That needs to be a number."
                return self.get_state()
            if pct <= 0 or pct >= 100:
                pct = None
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            profile = profiles.get(key)
            if not isinstance(profile, dict):
                return self.get_state()
            threshold = profile_threshold(profile)
            if pct is not None and threshold is not None and pct <= threshold:
                self._footer_message = f"Unmute at needs to be above the mute % ({threshold:g}%)."
                return self.get_state()
            profiles[key] = {**profile, "mute_until_percent": pct}
            self.cfg["level_profiles"] = profiles
        log().info("Level %s unmute-at set to %s", key, pct)
        self._save_cfg()
        return self.get_state()

    def set_level_apps(self, key: str, apps: Any) -> dict[str, Any]:
        """Choose which apps a level mutes. `apps=None` clears the choice so the
        level leaves your current app selection alone."""
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            profile = profiles.get(key)
            if not isinstance(profile, dict):
                return self.get_state()
            updated = dict(profile)
            if apps is None:
                updated.pop("selected_apps", None)
            else:
                names = sorted(
                    {str(a).strip().lower() for a in (apps or []) if isinstance(a, str) and str(a).strip()}
                )
                updated["selected_apps"] = names
                if key == self._active_level_key and profile_enabled(updated):
                    self.cfg["selected_apps"] = list(names)
            profiles[key] = updated
            self.cfg["level_profiles"] = profiles
        self._save_cfg()
        if apps is not None and key == self._active_level_key and self.current_want_mute:
            self._apply_mute_state(True, force_reapply=True)
        return self.get_state()

    def set_level_parent(self, key: str, parent: str) -> dict[str, Any]:
        """"Group under" on the Levels tab: put this startpos copy under `parent`
        (a level's key), "" to let GD Quiet work it out, or "none" to never group it."""
        choice = str(parent or "")
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            profile = profiles.get(key)
            if not isinstance(profile, dict) or choice == key:
                return self.get_state()
            if choice and choice != NOT_GROUPED and not isinstance(profiles.get(choice), dict):
                return self.get_state()
            updated = dict(profile)
            if choice:
                updated["startpos_parent"] = choice
            else:
                updated.pop("startpos_parent", None)
            profiles[key] = updated
            self.cfg["level_profiles"] = profiles
        self._save_cfg()
        log().info("Level %s grouped under %s", key, choice or "(automatic)")
        return self.get_state()

    def set_level_favorite(self, key: str, favorite: bool) -> dict[str, Any]:
        """Star a level: favorites are listed first on the Levels tab (and sync)."""
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            profile = profiles.get(key)
            if not isinstance(profile, dict):
                return self.get_state()
            updated = dict(profile)
            if favorite:
                updated["favorite"] = True
            else:
                updated.pop("favorite", None)
            profiles[key] = updated
            self.cfg["level_profiles"] = profiles
        self._save_cfg()
        return self.get_state()

    STAT_KEYS = ("best_percent", "attempts", "gd_best", "gd_attempts", "gd_practice_best")

    def _forget_session_best(self, key: str) -> None:
        """The level's stats were reset or it was removed: the best this session goes too."""
        self._session_bests.pop(key, None)
        if key == self._active_level_key:
            self._run_best_before = 0.0

    def reset_level_stats(self, key: str) -> dict[str, Any]:
        """Clear a level's best % and attempts (e.g. a wrong best from an older version).

        With game memory reading on, Geometry Dash's own numbers come back the
        next time the level is read; this mostly fixes numbers counted from the screen.
        """
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            profile = profiles.get(key)
            if not isinstance(profile, dict):
                return self.get_state()
            updated = {k: v for k, v in profile.items() if k not in self.STAT_KEYS}
            try:
                updated["stats_epoch"] = int(profile.get("stats_epoch") or 0) + 1
            except (TypeError, ValueError):
                updated["stats_epoch"] = 1
            profiles[key] = updated
            self.cfg["level_profiles"] = profiles
        self._stats_pending.pop(key, None)
        self._forget_session_best(key)
        if self._stats_key == key:
            self._stats_best = 0.0
            self._stats_key = ""
        self._save_cfg()
        self._footer_message = f"Reset the best % and attempts for {updated.get('name') or key}."
        log().info("Stats reset for %s", key)
        return self.get_state()

    def delete_level(self, key: str) -> dict[str, Any]:
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            removed = profiles.pop(key, None)
            self.cfg["level_profiles"] = profiles
        self._forget_session_best(key)
        if key == self._active_level_key:
            self._active_level_key = ""
            self._active_level_difficulty = None
            self._active_level_name = ""
            self._pause_auto_watching("Watching paused: the level you were playing was removed.")
        self._save_cfg()
        if isinstance(removed, dict):
            self._footer_message = f"Removed {removed.get('name') or key}."
            log().info("Level removed: %s", key)
        return self.get_state()

    # ---- Level sync (Discord account) ----

    def _level_profiles_ref(self) -> dict[str, Any]:
        """The live level profiles, not copied: read-only. Every change swaps in a new
        dict (never edited in place), so its identity says whether anything changed."""
        with self.cfg_lock:
            profiles = self.cfg.get("level_profiles")
            return profiles if isinstance(profiles, dict) else {}

    def _get_level_profiles(self) -> dict[str, Any]:
        with self.cfg_lock:
            return deepcopy(dict(self.cfg.get("level_profiles") or {}))

    def _replace_level_profiles(self, new: dict[str, Any], expected: dict[str, Any]) -> bool:
        """Swap in synced levels unless the user changed them since the sync started."""
        with self.cfg_lock:
            if dict(self.cfg.get("level_profiles") or {}) != expected:
                return False
            self.cfg["level_profiles"] = deepcopy(new)
            # If the sync changed the switched-on level you're playing, use it now.
            active = new.get(self._active_level_key) if self._active_level_key else None
            before = expected.get(self._active_level_key) if self._active_level_key else None
            if isinstance(active, dict) and active != before and profile_enabled(active):
                self.cfg.update(apply_level_profile(self.cfg, active))
        if self._active_level_key and self._active_level_key not in new:
            self._active_level_key = ""
            self._active_level_difficulty = None
            self._active_level_name = ""
        self._save_cfg()
        return True

    def sync_levels_now(self) -> dict[str, Any]:
        self.level_sync.request_sync()
        return self.get_state()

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
        return build_report(APP_VERSION, cfg_copy, extra, sections)

    # ---- Discord account (Supabase) ----

    def discord_sign_in(self) -> dict[str, Any]:
        self.auth.start_sign_in()
        return self.get_state()

    def discord_cancel_sign_in(self) -> dict[str, Any]:
        self.auth.cancel_sign_in()
        return self.get_state()

    def discord_sign_out(self) -> dict[str, Any]:
        self.auth.sign_out()
        return self.get_state()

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

        self._follow_runs(reading)
        level_ok = self._level_allows_mute() and self._run_allows_mute()
        effective_mute = (
            self._tray_audio_override
            if self._tray_audio_override is not None
            else bool(not testing and watch_enabled and level_ok and reading.should_mute)
        )
        fade_volume = None
        stage_volume = None
        if self._tray_audio_override is None and not testing and watch_enabled and level_ok and not effective_mute:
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
            if mute_changed and effective_mute and reading.percent is not None:
                self._raise_alert(f"Past {threshold:g}%: {'ducked' if audio_mode == 'duck' else 'muted'}")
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
        events = self.runs.update(key, reading.percent, now, entered_level=now - self._last_menu_at < 5.0)
        # Judge the run that just ended against the best from before it, then
        # remember the best the new run has to beat.
        for event in events:
            self._heart_attempt(event)
            if event["type"] == "run_end":
                self._on_run_end(event)
            elif event["type"] == "complete" and event.get("full") is not False:
                self._announce(f"{self._level_display_name() or 'Level'} complete!", sound=True)
                self._auto_clip("complete", 100.0, event.get("started_at"))
        if events or (self.runs.level, self.runs.start, self.runs._started) != was:
            self._run_best_before = self._best_to_beat(key)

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
            return
        if autostart.set_autostart(enabled, startup_executable_path()):
            self._footer_message = (
                "GD Quiet will start minimized when you sign in to Windows." if enabled
                else "GD Quiet won't start with Windows."
            )
        else:
            self._footer_message = "Windows didn't allow changing the startup setting."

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
        dropped = pct < self._stats_peak - 1.0 or (pct <= 0.05 and self._stats_peak >= 0.3)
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
            self._stats_peak = max(self._stats_peak, pct)
        from_start = self._stats_run_start is not None and self._stats_run_start <= 1.5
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

    def _cached_outputs(self) -> list[tuple[str, str, bool]]:
        """Output devices, refreshed in the background every 10 s.

        Listing devices takes about half a second, far too slow for the UI's
        several-times-a-second state refresh.
        """
        now = time.monotonic()
        if now - self._outputs_at >= 10.0 and not self._outputs_refreshing:
            self._outputs_refreshing = True

            def refresh() -> None:
                try:
                    self._outputs = list_output_devices()
                except Exception:
                    pass
                finally:
                    self._outputs_at = time.monotonic()
                    self._outputs_refreshing = False

            threading.Thread(target=refresh, daemon=True).start()
        return list(self._outputs)

    def set_listening_output(self, device_id: str) -> dict[str, Any]:
        """Switch where you listen (the Windows default output). Geometry Dash and
        un-muted apps play there; muted apps still go to the recording output."""
        device_id = str(device_id or "")
        names = {i: n for i, n, _d in list_output_devices()}
        if device_id not in names:
            self._footer_message = "That output isn't connected."
            return self.get_state()
        with self.cfg_lock:
            recording = str(self.cfg.get("recording_output_id") or "")
        if device_id == recording:
            self._footer_message = "That's your recording output. Pick a different one to listen on."
            return self.get_state()
        # Put muted apps back first so nothing is left on the old device.
        was_muted = bool(self.current_want_mute)
        with self.apply_lock:
            if self.audio_ctrl.has_active_effect:
                self.audio_ctrl.restore()
        if not set_default_output(device_id):
            self._footer_message = "Windows didn't switch the output."
            return self.get_state()
        self._outputs_at = 0.0
        log().info("Listening output set to %s", names[device_id])
        self._footer_message = f"Now listening on {names[device_id]}."
        if was_muted:
            self._apply_mute_state(True, force_reapply=True)
        return self.get_state()

    def _remember_recording_output(self, device_id: str) -> None:
        """Keep every recording output ever used (cfg_lock held), so apps left on an
        old one can still be found and moved back."""
        history = [str(d) for d in (self.cfg.get("recording_output_history") or []) if d]
        if device_id and device_id not in history:
            self.cfg["recording_output_history"] = (history + [device_id])[-10:]

    def _remember_routed_apps(self, apps: Any) -> None:
        """Remember apps moved to a recording output (rarely changes, so saving is cheap)."""
        try:
            names = {str(a).lower() for a in apps if a}
        except TypeError:
            return
        with self.cfg_lock:
            history = [str(a).lower() for a in (self.cfg.get("routed_apps_history") or [])]
            new = sorted(names - set(history))
            if not new:
                return
            self.cfg["routed_apps_history"] = (history + new)[-50:]
        self._save_cfg()

    def _recording_targets(self) -> set[str]:
        with self.cfg_lock:
            targets = {str(d) for d in (self.cfg.get("recording_output_history") or []) if d}
            current = self.cfg.get("recording_output_id")
            renamed = self.cfg.get("recording_output_renamed")
        if current:
            targets.add(str(current))
        if isinstance(renamed, dict) and renamed.get("id"):
            targets.add(str(renamed["id"]))
        return targets

    def _release_stuck_apps(self, everything: bool) -> list[str]:
        """Move apps stuck on a recording output back to the normal output.

        Automatic checks only look at the apps on the mute list and apps GD Quiet
        has moved before; the button (`everything`) checks every running app.
        """
        targets = self._recording_targets()
        if not targets or self.current_want_mute or self._pre_active() or self._previewing:
            return []
        with self.cfg_lock:
            apps = {str(a).lower() for a in (self.cfg.get("selected_apps") or [])}
            apps |= {str(a).lower() for a in (self.cfg.get("routed_apps_history") or [])}
        if not everything and not apps:
            return []
        if not self.apply_lock.acquire(timeout=2.0):
            return []
        try:
            skip = GAME_EXES if self.audio_ctrl.game.active else ()   # moved there on purpose
            moved = self.audio_ctrl.route.release_stuck_apps(targets, None if everything else apps, skip=skip)
        except Exception as exc:
            log().warning("Couldn't check for apps stuck on the recording output: %s", exc)
            moved = []
        finally:
            self.apply_lock.release()
        if moved:
            log().info("Moved apps stuck on the recording output back: %s", ", ".join(moved))
            self._footer_message = (
                f"Moved {', '.join(moved)} back to your normal output (they were stuck on the recording output)."
            )
        return moved

    def release_stuck_apps(self) -> dict[str, Any]:
        """The "Move stuck apps back" button."""
        moved = self._release_stuck_apps(everything=True)
        if not moved:
            self._footer_message = (
                "Unmute first, then try again." if self.current_want_mute
                else "No apps were stuck on the recording output."
            )
        return self.get_state()

    def name_recording_output(self, device_id: str) -> dict[str, Any]:
        """Rename the chosen output to "GD Quiet" and use it as the recording output."""
        device_id = str(device_id or "")
        if not device_id:
            self._footer_message = "Choose an output first."
            return self.get_state()
        with self.cfg_lock:
            previous = self.cfg.get("recording_output_renamed")
        if isinstance(previous, dict) and previous.get("id") and previous.get("id") != device_id:
            # Another output is still called "GD Quiet": give it its name back first,
            # or its original name would be forgotten (only one rename is remembered).
            if rename_output_device(str(previous["id"]), str(previous.get("name") or "Speakers")):
                log().info("Restored output name to %r before renaming another", previous.get("name"))
                previous = None
            else:
                self._footer_message = (
                    "Rename back the output you renamed before first (it may be unplugged): use Restore name."
                )
                return self.get_state()
        original = get_output_label(device_id)
        if original is None or not rename_output_device(device_id, "GD Quiet"):
            self._footer_message = "Couldn't rename that output."
            return self.get_state()
        with self.cfg_lock:
            # Keep the very first original name if it's renamed again.
            if not (isinstance(previous, dict) and previous.get("id") == device_id):
                self.cfg["recording_output_renamed"] = {"id": device_id, "name": original}
            self.cfg["recording_output_id"] = device_id
            self._remember_recording_output(device_id)
            if not self.cfg.get("hide_game_audio", False):
                # Naming it is a step of Keep audio in recordings. Not for someone using
                # it only for "Hear Geometry Dash only in recordings": they chose to keep
                # muted apps out of OBS.
                self.cfg["keep_audio_in_recordings"] = True
                self.cfg["keep_audio_in_recordings_chosen"] = True
        self._save_cfg()
        self._apply_recording_mode()
        self._outputs_at = 0.0  # refresh the device list so the new name shows
        log().info("Renamed output %s (was %r) to 'GD Quiet' and made it the recording output", device_id, original)
        self._footer_message = "Your GD Quiet output is ready. In OBS, add an Audio Output Capture for it."
        return self.get_state()

    def restore_recording_output_name(self) -> dict[str, Any]:
        with self.cfg_lock:
            renamed = self.cfg.get("recording_output_renamed")
        if not isinstance(renamed, dict) or not renamed.get("id"):
            return self.get_state()
        if rename_output_device(str(renamed["id"]), str(renamed.get("name") or "Speakers")):
            with self.cfg_lock:
                self.cfg["recording_output_renamed"] = None
            self._save_cfg()
            self._outputs_at = 0.0
            log().info("Restored output name to %r", renamed.get("name"))
            self._footer_message = f"Renamed it back to {renamed.get('name')}."
        else:
            self._footer_message = "Couldn't rename it back (is it unplugged?)."
        return self.get_state()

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

    def _memory_reading_state(self, cfg_copy: dict[str, Any]) -> dict[str, Any]:
        watcher = getattr(self, "watcher", None)

        def status_of(prop: str) -> tuple[str, str] | None:
            try:
                value = getattr(watcher, prop) if watcher is not None else None
            except Exception:
                return None
            ok = isinstance(value, tuple) and len(value) == 2 and all(isinstance(v, str) for v in value)
            return value if ok else None

        accepted = bool(cfg_copy.get("memory_reading_accepted", False))
        pct_text = level_text = ""
        if accepted and cfg_copy.get("memory_read_percent", False):
            pct = status_of("memory_status")
            pct_text = pct[1] if pct and pct[1] else "Waiting for you to play a level..."
        if accepted and _memory_level_on(cfg_copy):
            lvl = status_of("level_memory_status")
            level_text = lvl[1] if lvl and lvl[1] else "Waiting for Geometry Dash..."
        elif accepted and (cfg_copy.get("memory_read_level_id") or cfg_copy.get("memory_read_level_name")):
            level_text = "Turn on level detection (Settings) to use this."
        bits = None
        try:
            bits = watcher.memory_bits if watcher is not None else None
        except Exception:
            bits = None
        if not isinstance(bits, int):
            bits = None
        version = str(cfg_copy.get("memory_gd_version") or "auto")
        detected = ""
        if accepted and bits:
            detected = (
                "Detected: 64-bit Geometry Dash (2.206 or newer)" if bits == 64
                else "Detected: 32-bit Geometry Dash (2.205 or older)"
            )
        return {
            "accepted": accepted,
            "percent_text": pct_text,
            "level_text": level_text,
            "gd_version": version if version in GD_VERSIONS else "auto",
            "gd_versions": [{"id": k, "label": v[0]} for k, v in GD_VERSIONS.items()],
            "detected": detected,
            "live": self._memory_live(cfg_copy, watcher) if accepted else None,
        }

    def _memory_live(self, cfg_copy: dict[str, Any], watcher: Any) -> dict[str, Any] | None:
        """What game memory is reading right now, for the Game memory tab."""
        info = getattr(watcher, "memory_level_info", None)
        if info is None or not isinstance(getattr(info, "name", None), str):
            return None
        with self.reading_lock:
            reading = self._latest_reading
        pct = reading.percent if reading is not None and cfg_copy.get("memory_read_percent", False) else None
        difficulty = getattr(info, "difficulty", None) if cfg_copy.get("memory_read_difficulty", True) else None
        stats = cfg_copy.get("memory_read_stats", True)

        def number(value: Any) -> Any:
            return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None

        return {
            "name": info.name,
            "level_id": number(getattr(info, "level_id", None)),
            "stars": number(getattr(info, "stars", None)) if difficulty else None,
            "difficulty": difficulty if isinstance(difficulty, str) else None,
            "difficulty_name": DIFFICULTY_NAMES.get(str(difficulty), "") if difficulty else "",
            "attempts": number(getattr(info, "attempts", None)) if stats else None,
            "best": number(getattr(info, "best", None)) if stats else None,
            "practice_best": number(getattr(info, "practice_best", None)) if stats else None,
            "percent": number(pct),
        }

    def rescan_memory(self) -> dict[str, Any]:
        """"Search again": find everything in Geometry Dash's memory from scratch."""
        watcher = getattr(self, "watcher", None)
        if watcher is not None:
            try:
                watcher.request_memory_rescan()
            except Exception:
                pass
        self.perf.request_rescan()
        log().info("Game memory: searching again")
        self._footer_message = "Searching Geometry Dash's memory again..."
        return self.get_state()

    def get_memory_report(self) -> str:
        """Text for "Copy memory report": what memory reading found, for bug reports."""
        with self.cfg_lock:
            cfg = {k: self.cfg.get(k) for k in self.cfg if k.startswith("memory_") or k.startswith("perf_")}
        lines = [f"GD Quiet {APP_VERSION} memory report", ""]
        lines += [f"{k}: {v!r}" for k, v in sorted(cfg.items())]
        lines.append("")
        watcher = getattr(self, "watcher", None)
        try:
            if watcher is None:
                raise RuntimeError("not started")
            lines += [str(line) for line in watcher.memory_report()]
        except Exception as exc:
            lines.append(f"(readers unavailable: {exc})")
        try:
            lines += self.perf.report()
        except Exception:
            pass
        return "\n".join(str(line) for line in lines)

    def accept_memory_reading(self) -> dict[str, Any]:
        """The player read the warning (it may count as a hack; records may be rejected) and accepted it."""
        with self.cfg_lock:
            self.cfg["memory_reading_accepted"] = True
        self._save_cfg()
        log().info("Memory reading warning accepted")
        self._footer_message = "Memory reading unlocked. Pick what to read."
        return self.get_state()

    def withdraw_memory_reading(self) -> dict[str, Any]:
        with self.cfg_lock:
            self.cfg["memory_reading_accepted"] = False
            for key in MEMORY_READ_KEYS:
                self.cfg[key] = False
        self._save_cfg()
        log().info("Memory reading turned off and warning withdrawn")
        self._footer_message = "Memory reading is off. GD Quiet reads the screen only."
        return self.get_state()

    def _recording_state(self) -> dict[str, Any]:
        with self.cfg_lock:
            keep = bool(self.cfg.get("keep_audio_in_recordings", True))
            target = str(self.cfg.get("recording_output_id") or "")
        outputs = self._cached_outputs()
        names = {dev_id: name for dev_id, name, _default in outputs}
        if not keep:
            status = "Muted apps are silenced completely (they won't be in recordings)."
        elif not target:
            status = "Pick a recording output below. Until then, muted apps are silenced completely."
        elif target not in names:
            status = "Your recording output isn't connected, so muted apps are silenced completely."
        elif any(dev_id == target and default for dev_id, _n, default in outputs):
            status = (
                "You're listening on your recording output. Pick a different listening output in step 1. "
                "Until then, muted apps are silenced completely."
            )
        else:
            status = f"Ready: muted apps move to {names[target]}."
        with self.cfg_lock:
            renamed = self.cfg.get("recording_output_renamed")
        return {
            "outputs": [{"id": i, "name": n, "default": d} for i, n, d in outputs],
            "status": status,
            "active": bool(self.audio_ctrl.route_mode and target in names),
            "renamed": bool(isinstance(renamed, dict) and renamed.get("id")),
            "game_hidden": self.audio_ctrl.game.active,
            "game_status": self.audio_ctrl.game.status,
        }

    def run_recording_test(self) -> dict[str, Any]:
        """Check (in the background) that muting the output device keeps audio in recordings."""
        if self._recording_test and self._recording_test.get("result") == "running":
            return self.get_state()
        if self.current_want_mute or self.audio_ctrl.has_active_effect:
            self._recording_test = {"result": "unknown", "message": "Wait until audio isn't muted, then try again."}
            return self.get_state()
        self._recording_test = {"result": "running", "message": "Testing... you may hear a short tone."}

        def worker() -> None:
            with self.cfg_lock:
                selected = list(self.cfg.get("selected_apps") or [])
            try:
                with self.apply_lock:
                    game = self.audio_ctrl.game
                    if self.audio_ctrl.route_mode:
                        result, message = run_route_self_test(self.audio_ctrl.route, selected)
                        if result == "pass" and game.active and game.target_id == self.audio_ctrl.route.target_id:
                            # Its sound is on that output too, so it can pass the "OBS hears it" half alone.
                            message += " (Geometry Dash plays there too: pause it during the test for a sure result.)"
                    elif game.active:
                        # Only "Hear Geometry Dash only in recordings" is on: this test is for
                        # muted apps, which then aren't sent to the recording output at all.
                        result, message = (
                            "unknown",
                            "This test is for Keep audio in recordings. To check Hear Geometry Dash only in "
                            "recordings, make a short OBS recording while you play and listen to it.",
                        )
                    else:
                        result, message = (
                            "unknown",
                            "Turn on Keep audio in recordings and pick a recording output, then test.",
                        )
            except Exception as exc:
                # Without this the test would show "running" until GD Quiet restarts.
                result, message = "unknown", f"The test couldn't finish: {exc}"
            log().info("Recording self-test: %s (%s)", result, message)
            self._recording_test = {"result": result, "message": message}

        threading.Thread(target=worker, daemon=True).start()
        return self.get_state()

    def force_restore_all(self) -> dict[str, Any]:
        self._tray_audio_override = None
        self._apply_mute_state(False)
        with self.cfg_lock:
            hk = self.cfg.get("deafen_hotkey")
            auto_deaf = bool(self.cfg.get("auto_deafen", False))
            apps = {str(a).lower() for a in (self.cfg.get("selected_apps") or [])}
            apps |= {str(a).lower() for a in (self.cfg.get("routed_apps_history") or [])}
        with self.apply_lock:
            self.audio_ctrl.restore()
            self.discord_ctrl.set_deafened(False, hk, auto_deaf)   # before the music (see _apply_worker)
            self._sync_media_pause(frozenset())
            # Also apps left muted by an earlier run (a crash, say): GD Quiet no
            # longer knows it muted them, but they're on its mute list.
            fixed: list[str] = []
            for controller in (self.audio_ctrl.apps, self.audio_ctrl.route.fallback):
                try:
                    fixed += controller.unmute_apps(apps)
                except Exception:
                    pass
        moved = self._release_stuck_apps(everything=True)
        if fixed or moved:
            self._footer_message = "Unmuted " + ", ".join(sorted(set(fixed) | set(moved))) + "."
            log().info("Unmute all: %s", self._footer_message)
        return self.get_state()

    # ---- Mute stages ----

    def set_mute_stages(self, stages: Any) -> dict[str, Any]:
        """Steps before the mute %: [{"at": %, "volume": 0-100}] (up to 4)."""
        cleaned = clean_stages(stages)
        with self.cfg_lock:
            self.cfg["mute_stages"] = cleaned
            threshold = float(self.cfg.get("mute_at_percent", 50.0))
        self._save_cfg()
        log().info("Mute stages: %s", ", ".join(f"{st['at']:g}% -> {st['volume']}%" for st in cleaned) or "none")
        late = [st for st in cleaned if st["at"] >= threshold]
        if late:
            self._footer_message = (
                f"A step at {late[0]['at']:g}% won't do anything: it has to come before your mute % ({threshold:g}%)."
            )
        self._reapply_if_active()
        return self.get_state()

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

    # ---- Heart rate (beta, Pulsoid) ----

    HEART_ONLINE_URL = f"{online_api.API_BASE}/v1/heart"

    def _secret(self, key: str) -> str:
        with self.cfg_lock:
            stored = str(self.cfg.get(key) or "")
        if not stored:
            return ""
        try:
            from auth import _dpapi

            return _dpapi(base64.b64decode(stored), protect=False).decode("utf-8")
        except Exception:
            return ""   # made on another PC or Windows account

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
            "widget": {"set": bool(self.cfg.get("heart_widget_url_enc")), "host": str(self.cfg.get("heart_widget_host") or "")},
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
            "has_password": bool(cfg.get("obs_ws_password_enc")),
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

    def preview_obs_overlay(self) -> dict[str, Any]:
        if not self.obs_overlay_server.running and not self._start_obs_overlay(persist=True):
            return self.get_state()
        webbrowser.open(self.obs_overlay_server.url)
        return self.get_state()

    # ---- Config & Reset ----

    def open_config_folder(self) -> None:
        folder = str(app_data_dir())
        try:
            os.startfile(folder)  # type: ignore[attr-defined]
        except Exception:
            webbrowser.open(Path(folder).as_uri())

    def reset_defaults(self) -> dict[str, Any]:
        self._tray_audio_override = None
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
        self._footer_message = "All settings reset to defaults. Your levels were kept."
        return self.get_state()

    # ---- Updater ----

    def _update_scheduler_loop(self) -> None:
        time.sleep(1.5)
        if not self._closing and self.cfg.get("auto_check_updates", True):
            self._check_updates_sync(silent=True)
        while not self._closing:
            for _ in range(300):
                if self._closing:
                    return
                time.sleep(1.0)
            if not self._updating and self.cfg.get("auto_check_updates", True):
                self._check_updates_sync(silent=True)

    def _refresh_latest_stable_locked(self) -> None:
        if not self._is_beta_build:
            self._latest_stable = None
            return
        try:
            stable = check_latest_stable_release(current_version=APP_VERSION)
            if stable.download_url and (stable.is_downgrade or stable.update_available):
                self._latest_stable = stable
        except Exception:
            pass

    def _check_updates_sync(self, silent: bool = True) -> None:
        if self._updating or self._closing:
            if not silent:
                self._checking_updates = False
            return
        # A check you asked for waits for an automatic one that's running, then runs:
        # giving up left "Checking for updates..." on screen with no answer.
        got = self._update_check_lock.acquire(timeout=30.0) if not silent else self._update_check_lock.acquire(blocking=False)
        if not got:
            if not silent:
                self._checking_updates = False
                self._update_btn_text = "Check for updates"
                self._footer_message = "Couldn't check for updates right now. Try again in a moment."
            return
        try:
            self._checking_updates = True
            if not silent:
                self._update_btn_text = "Checking..."
                self._footer_message = "Checking for updates..."
            with self.cfg_lock:
                include_pre = bool(self.cfg.get("beta_updates", False))
            info = check_for_update(current_version=APP_VERSION, include_prereleases=include_pre)
            result = f"v{info.latest_version} available" if info.update_available else "up to date"
            # Background checks run every few minutes: only log when the result changes.
            if not silent or result != getattr(self, "_last_update_log", None):
                log().info("Update check: %s", result)
            self._last_update_log = result
            self._refresh_latest_stable_locked()
            if info.update_available:
                self._pending_update = info
                self._update_btn_text = f"Install v{info.latest_version} update"
                self._footer_message = f"Update available: v{info.latest_version}"
            else:
                self._pending_update = None
                self._update_btn_text = "Check for updates"
                if not silent:
                    if self._is_beta_build and not include_pre and self._latest_stable and self._latest_stable.is_downgrade:
                        self._footer_message = (
                            f"On beta v{APP_VERSION}. Latest stable v{self._latest_stable.latest_version} is available to downgrade."
                        )
                    else:
                        self._footer_message = f"You are up to date (v{APP_VERSION})."
        except UpdateError as exc:
            log().warning("Update check failed: %s", exc)
            self._update_btn_text = "Check for updates"
            if not silent:
                self._footer_message = f"Update check failed: {exc}"
        except Exception as exc:
            self._update_btn_text = "Check for updates"
            if not silent:
                self._footer_message = f"Update check failed: {exc}"
        finally:
            self._checking_updates = False
            self._update_check_lock.release()

    def check_or_install_update(self) -> dict[str, Any]:
        if self._updating or self._checking_updates:
            return self.get_state()
        if self._pending_update is not None and self._pending_update.update_available:
            return self.install_pending_update()
        self._dismissed_update_version = ""
        self._checking_updates = True
        self._update_btn_text = "Checking..."
        self._footer_message = "Checking for updates..."
        threading.Thread(target=lambda: self._check_updates_sync(silent=False), daemon=True).start()
        return self.get_state()

    def dismiss_update_banner(self) -> dict[str, Any]:
        if self._pending_update is not None:
            self._dismissed_update_version = self._pending_update.latest_version
        return self.get_state()

    def dismiss_downgrade_banner(self) -> dict[str, Any]:
        self._dismissed_downgrade = True
        return self.get_state()

    def _verified_update_info(self, info: UpdateInfo) -> UpdateInfo | None:
        """`info` with a SHA-256 to check the download against, or None.

        The backup update check (used when GitHub's API is rate-limited) has no
        hash, so ask the API once more; without one, don't run the download.
        """
        if info.sha256:
            return info
        try:
            fresh = check_for_update(
                current_version=APP_VERSION,
                include_prereleases=is_prerelease_version(info.latest_version),
            )
        except Exception:
            return None
        if fresh.latest_version == info.latest_version and fresh.sha256 and fresh.download_url:
            return fresh
        return None

    def _download_and_install(self, info: UpdateInfo, restore_btn_text: str, verb: str) -> None:
        """Download, verify and launch an installer (runs on a worker thread).

        The installer is launched before anything is shut down: its script waits
        for GD Quiet to exit. If it can't be launched, GD Quiet keeps running
        normally instead of being left with watching and hotkeys stopped.

        Installed with the launcher (6.0.0+), the launcher does the update
        instead: GD Quiet closes, the launcher downloads and checks the new
        version, then opens it again. No setup wizard.

        Clicking Install update always updates straight away, even in a level.
        """
        launcher = launcher_path()
        if launcher is not None:
            try:
                self._update_btn_text = "Restarting to update..."
                self._footer_message = f"Restarting to install v{info.latest_version}..."
                self._save_cfg()
                restart_through_launcher(
                    launcher, os.getpid(), target_tag=info.tag_name if info.is_downgrade else ""
                )
                log().info("Restarting through the launcher to install v%s", info.latest_version)
            except Exception as exc:
                log().warning("Couldn't start the launcher to update: %s", exc)
                self._updating = False
                self._update_btn_text = restore_btn_text
                self._footer_message = f"Update failed: {exc}"
                return
            self._exit_for_update()
            return
        try:
            verified = self._verified_update_info(info)
            if verified is None:
                webbrowser.open(info.release_url)
                self._updating = False
                self._update_btn_text = restore_btn_text
                self._footer_message = (
                    f"Couldn't verify the v{info.latest_version} download, so its release page was opened instead."
                )
                return
            target_exe = current_executable_path()

            def on_prog(done: int, total: int) -> None:
                pct = f"{int(done * 100 / total)}%" if total > 0 else f"{done // 1024} KB"
                self._update_btn_text = f"Downloading {pct}..."
                self._footer_message = f"{verb} v{info.latest_version} ({pct})..."

            staged_file = download_update(verified, target_exe, progress_cb=on_prog)
            self._update_btn_text = "Launching setup..." if verified.is_installer else "Restarting..."
            self._footer_message = "Starting installer..."
            self._save_cfg()
            launch_update_swap_and_restart(
                staged_file,
                target_exe,
                current_pid=os.getpid(),
                is_installer=verified.is_installer,
            )
        except Exception as exc:
            log().warning("Update to v%s failed: %s", info.latest_version, exc)
            self._updating = False
            self._update_btn_text = restore_btn_text
            self._footer_message = f"Update failed: {exc}"
            return
        self._exit_for_update()

    def _keep_launcher_current(self) -> None:
        """Swap in the launcher this update brought, once the old one has closed."""
        launcher = launcher_path()
        if launcher is None:
            return
        app_dir = current_executable_path().parent
        for wait in (20, 60, 60, 120, 300, 600):
            for _ in range(wait):
                if self._closing:
                    return
                time.sleep(1.0)
            try:
                result = update_installed_launcher(launcher, app_dir)
            except Exception as exc:
                log().warning("Couldn't update the launcher: %s", exc)
                return
            if result == "updated":
                log().info("Updated the launcher (%s)", launcher)
            if result != "busy":
                return

    def _exit_for_update(self) -> None:
        """Close GD Quiet (audio restored, settings saved) so the update can run."""
        self._cleanup_sync()
        self._save_cfg()
        self._force_exit = True
        if self.window is not None:
            try:
                self.window.destroy()
            except Exception:
                pass
        threading.Timer(1.2, lambda: os._exit(0)).start()

    def _start_installer_download(self, info: UpdateInfo, restore_btn_text: str, action_word: str) -> dict[str, Any]:
        if not is_packaged_executable():
            webbrowser.open(info.release_url)
            self._footer_message = f"Opened release page for v{info.latest_version}."
            return self.get_state()

        self._updating = True
        self._update_btn_text = "Downloading 0%..."
        self._footer_message = f"{action_word} v{info.latest_version}..."
        threading.Thread(
            target=self._download_and_install, args=(info, restore_btn_text, action_word), daemon=True
        ).start()
        return self.get_state()

    def install_pending_update(self) -> dict[str, Any]:
        info = self._pending_update
        if info is None or not info.update_available or self._updating:
            return self.get_state()
        return self._start_installer_download(
            info,
            restore_btn_text=f"Install v{info.latest_version} update",
            action_word="Downloading",
        )

    def downgrade_to_stable(self) -> dict[str, Any]:
        if self._updating or not self._is_beta_build:
            return self.get_state()

        def resolve_and_install() -> None:
            try:
                info = self._latest_stable or check_latest_stable_release(current_version=APP_VERSION)
            except Exception as exc:
                self._updating = False
                self._update_btn_text = "Check for updates"
                self._footer_message = f"Downgrade failed: {exc}"
                return
            if not info.download_url:
                self._updating = False
                self._update_btn_text = "Check for updates"
                self._footer_message = "No stable release installer found."
                return
            self._latest_stable = info
            if not is_packaged_executable():
                webbrowser.open(info.release_url)
                self._updating = False
                self._update_btn_text = "Check for updates"
                self._footer_message = f"Opened stable release page for v{info.latest_version}."
                return
            self._download_and_install(info, "Check for updates", "Downgrading to")

        if self._latest_stable is not None and not is_packaged_executable():
            webbrowser.open(self._latest_stable.release_url)
            self._footer_message = f"Opened stable release page for v{self._latest_stable.latest_version}."
            return self.get_state()

        self._updating = True
        self._update_btn_text = "Preparing downgrade..."
        self._footer_message = "Checking latest stable release..."
        threading.Thread(target=resolve_and_install, daemon=True).start()
        return self.get_state()

    # ---- Cleanup ----

    def _cleanup_sync(self) -> None:
        if self._closing:
            return
        self._closing = True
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


class _WidgetPage:
    """A heart-rate widget page in a hidden window (see GDQuietWebApp._open_widget_page)."""

    def __init__(self, window: Any) -> None:
        self.window = window

    def evaluate(self, js: str) -> Any:
        return self.window.evaluate_js(js)

    def close(self) -> None:
        self.window.destroy()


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
        return self._app.set_app_mute_volume(app, value, level_key)

    def set_default_mute_volume(self, value: Any) -> dict[str, Any]:
        return self._app.set_default_mute_volume(value)

    def reset_app_mute_volumes(self, level_key: str = "") -> dict[str, Any]:
        return self._app.reset_app_mute_volumes(level_key)

    def preview_mixer(self, level_key: str = "") -> dict[str, Any]:
        return self._app.preview_mixer(level_key)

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
        return self._app.set_target_process(proc)

    def refresh_target_windows(self) -> dict[str, Any]:
        return self._app.refresh_target_windows()

    def set_region_preset(self, preset: str) -> dict[str, Any]:
        return self._app.set_region_preset(preset)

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
        return self._app.set_level_enabled(key, enabled)

    def set_level_threshold(self, key: str, threshold: Any) -> dict[str, Any]:
        return self._app.set_level_threshold(key, threshold)

    def set_level_mute_until(self, key: str, value: Any) -> dict[str, Any]:
        return self._app.set_level_mute_until(key, value)

    def set_level_apps(self, key: str, apps: Any) -> dict[str, Any]:
        return self._app.set_level_apps(key, apps)

    def set_difficulty_start_pct(self, difficulty: str, value: Any) -> dict[str, Any]:
        return self._app.set_difficulty_start_pct(difficulty, value)

    def get_difficulty_icons(self) -> dict[str, str]:
        return self._app.get_difficulty_icons()

    def get_performance(self) -> dict[str, Any]:
        return self._app.get_performance()

    def reset_performance(self) -> dict[str, Any]:
        return self._app.reset_performance()

    def delete_level(self, key: str) -> dict[str, Any]:
        return self._app.delete_level(key)

    def reset_level_stats(self, key: str) -> dict[str, Any]:
        return self._app.reset_level_stats(key)

    def set_level_favorite(self, key: str, favorite: bool) -> dict[str, Any]:
        return self._app.set_level_favorite(key, favorite)

    def set_level_parent(self, key: str, parent: str) -> dict[str, Any]:
        return self._app.set_level_parent(key, parent)

    def get_deaths(self, key: str = "") -> dict[str, Any]:
        return self._app.get_deaths(key)

    def rescan_memory(self) -> dict[str, Any]:
        return self._app.rescan_memory()

    def release_stuck_apps(self) -> dict[str, Any]:
        return self._app.release_stuck_apps()

    def get_memory_report(self) -> str:
        return self._app.get_memory_report()

    def reset_deaths(self, key: str) -> dict[str, Any]:
        return self._app.reset_deaths(key)

    def test_level_detection(self) -> dict[str, Any]:
        return self._app.test_level_detection()

    def sync_levels_now(self) -> dict[str, Any]:
        return self._app.sync_levels_now()

    def get_diagnostics(self) -> str:
        return self._app.get_diagnostics()

    def ui_ready(self) -> None:
        self._app.ui_ready()

    def get_heart(self, level_key: str = "") -> dict[str, Any]:
        return self._app.get_heart(level_key)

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
        return self._app.heart_set_source(source)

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
    # slows its loops while hidden (see pageHidden in app.js).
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

"""Helpers for web_ui.py's app (no state of their own): window icons, report sizing,
hotkey checks, the clipboard and mute levels."""

from __future__ import annotations

import base64
import ctypes
import io
import os
import time
from ctypes import wintypes
from typing import TYPE_CHECKING, Any

from PIL import Image

from common import PERCENT_PRESETS
from config import NUMERIC_BOUNDS as _NUMERIC_BOUNDS  # noqa: F401  (kept here for web_ui)

_PRESET_MAP: dict[str, tuple[float, float, float, float]] = {
    label: (rx, ry, rw, rh) for label, rx, ry, rw, rh in PERCENT_PRESETS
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
# Reset to defaults keeps what isn't a setting: your levels, the renamed-output
# record (so the rename can be undone), and your connections. Wiping the online
# heart-rate copy's key left a public page nothing could delete any more, and the
# Google, Pulsoid and OBS connections were silently dropped (Google's sign-in was
# never even revoked).
RESET_KEEPS_KEYS = (
    "level_profiles", "rules", "tracker_tab_hidden_once", "recording_output_renamed",
    "heart_online_id", "heart_online_key_enc", "google_refresh_enc", "pulsoid_token_enc",
    "obs_ws_password_enc", "heart_widget_url_enc", "heart_widget_host", "heart_ble_address", "heart_ble_name",
    "tracker_sheet_id", "tracker_sheet_title", "tracker_tab", "tracker_memory", "tracker_last_sync",
    "stats_install_id",
)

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


if TYPE_CHECKING:
    class AppPart:
        """For the type checker: a part of GDQuietWebApp (app_*.py) uses everything the
        whole app has (its settings, locks, readers and the other parts' methods)."""

        def __getattr__(self, name: str) -> Any: ...

        def __setattr__(self, name: str, value: Any) -> None: ...
else:
    class AppPart:
        """Base of GDQuietWebApp's parts (app_*.py): adds nothing at run time."""

        __slots__ = ()

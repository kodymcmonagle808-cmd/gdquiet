from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from typing import Any, Callable

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.windll.kernel32

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
ERROR_HOTKEY_ALREADY_REGISTERED = 1409

HOTKEY_MOD_FLAGS = {
    "alt": MOD_ALT,
    "ctrl": MOD_CONTROL,
    "shift": MOD_SHIFT,
}

MODIFIER_VKS = {
    "ctrl": 0x11,   # VK_CONTROL
    "shift": 0x10,  # VK_SHIFT
    "alt": 0x12,    # VK_MENU
}

EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24,  # PageUp, PageDown, End, Home
    0x25, 0x26, 0x27, 0x28,  # Arrow keys
    0x2D, 0x2E,              # Insert, Delete
    0x5B, 0x5C, 0x5D,        # Win, Apps
    0x6F,                    # Numpad Divide
    0x90,                    # NumLock
    0xA3, 0xA5,              # RControl, RMenu
}

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


def _make_key_input(vk: int, key_up: bool = False) -> INPUT:
    flags = KEYEVENTF_KEYUP if key_up else 0
    if vk in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    scan = user32.MapVirtualKeyW(vk, 0) & 0xFFFF
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.union.ki = KEYBDINPUT(
        wVk=vk & 0xFFFF,
        wScan=scan,
        dwFlags=flags,
        time=0,
        dwExtraInfo=0,
    )
    return inp


def send_hotkey(hotkey: dict[str, Any]) -> bool:
    if not hotkey or "vk" not in hotkey:
        return False
    vk = int(hotkey["vk"])
    mods = [MODIFIER_VKS[m] for m in hotkey.get("modifiers", []) if m in MODIFIER_VKS]

    down_inputs = [_make_key_input(m_vk, key_up=False) for m_vk in mods]
    down_inputs.append(_make_key_input(vk, key_up=False))
    up_inputs = [_make_key_input(vk, key_up=True)]
    up_inputs.extend(_make_key_input(m_vk, key_up=True) for m_vk in reversed(mods))

    down_arr = (INPUT * len(down_inputs))(*down_inputs)
    sent_down = user32.SendInput(len(down_inputs), down_arr, ctypes.sizeof(INPUT))
    time.sleep(0.035)
    up_arr = (INPUT * len(up_inputs))(*up_inputs)
    sent_up = user32.SendInput(len(up_inputs), up_arr, ctypes.sizeof(INPUT))
    return sent_down > 0 and sent_up > 0


class DiscordDeafenController:
    """Tracks whether GDQuiet deafened Discord so unmute restores the prior state."""

    def __init__(self, toggle_cooldown_s: float = 0.18, marker_path: Any = None) -> None:
        """`marker_path`: a file that's there while GD Quiet has you deafened, so a
        crash mid-deafen can be noticed on the next start (see left_deafened)."""
        self._lock = threading.Lock()
        self._marker_path = marker_path
        self._deafened_by_us = False
        self._active_hotkey: dict[str, Any] | None = None
        self._toggle_cooldown_s = float(toggle_cooldown_s)
        self._last_toggle_at = 0.0

    def _set_ours(self, deafened: bool) -> None:
        """Track (lock held) whether we deafened Discord, on disk too."""
        self._deafened_by_us = deafened
        if self._marker_path is None:
            return
        try:
            if deafened:
                self._marker_path.write_text("1", encoding="utf-8")
            else:
                self._marker_path.unlink(missing_ok=True)
        except OSError:
            pass

    def left_deafened(self) -> bool:
        """GD Quiet closed unexpectedly while it had Discord deafened (the marker is
        still there). Discord remembers a deafen, so you may still be. It can't be
        undone by pressing the hotkey for you: it's a toggle, and if you already
        undeafened yourself that would deafen you again. Clears the marker."""
        if self._marker_path is None:
            return False
        try:
            if self._marker_path.exists():
                self._marker_path.unlink(missing_ok=True)
                return True
        except OSError:
            pass
        return False

    @property
    def deafened_by_us(self) -> bool:
        with self._lock:
            return self._deafened_by_us

    def set_cooldown_ms(self, cooldown_ms: int | float) -> None:
        with self._lock:
            self._toggle_cooldown_s = max(0.0, min(2.0, float(cooldown_ms) / 1000.0))

    def _send_with_cooldown(self, hotkey: dict[str, Any]) -> bool:
        if self._last_toggle_at > 0.0 and self._toggle_cooldown_s > 0.0:
            remaining = self._toggle_cooldown_s - (time.monotonic() - self._last_toggle_at)
            if remaining > 0.0:
                time.sleep(remaining)
        sent = send_hotkey(hotkey)
        if sent:
            self._last_toggle_at = time.monotonic()
        return sent

    def set_deafened(self, want_deaf: bool, hotkey: dict[str, Any] | None, enabled: bool) -> None:
        with self._lock:
            if not enabled or not hotkey:
                restore_hotkey = self._active_hotkey or hotkey
                if self._deafened_by_us and restore_hotkey and self._send_with_cooldown(restore_hotkey):
                    self._set_ours(False)
                    self._active_hotkey = None
                return

            if want_deaf and not self._deafened_by_us:
                if self._send_with_cooldown(hotkey):
                    self._set_ours(True)
                    self._active_hotkey = {
                        **hotkey,
                        "modifiers": list(hotkey.get("modifiers", [])),
                    }
            elif not want_deaf and self._deafened_by_us:
                restore_hotkey = self._active_hotkey or hotkey
                if self._send_with_cooldown(restore_hotkey):
                    self._set_ours(False)
                    self._active_hotkey = None

    def restore(self, hotkey: dict[str, Any] | None) -> None:
        with self._lock:
            restore_hotkey = self._active_hotkey or hotkey
            if self._deafened_by_us and restore_hotkey and self._send_with_cooldown(restore_hotkey):
                self._set_ours(False)
                self._active_hotkey = None


class GlobalHotkeyWatcher:
    """Listens globally via Win32 RegisterHotKey so a keybind works while GD is focused."""

    HOTKEY_ID = 1
    READY_WAIT_S = 5.0

    def __init__(self, on_trigger: Callable[[], None]) -> None:
        self._on_trigger = on_trigger
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        # Each registration has its own stop flag and thread id: one given up on
        # (or being replaced) can't be revived by the next one resetting a shared flag.
        self._stop_event: threading.Event | None = None
        self._worker_state: dict[str, int] | None = None

    def set_hotkey(self, hotkey: dict[str, Any] | None) -> tuple[bool, str]:
        """Register a new global hotkey, returning (active, status_message)."""
        with self._lock:
            self._stop_locked()
            if not hotkey or "vk" not in hotkey:
                return False, "Inactive"

            vk = int(hotkey["vk"])
            mods = MOD_NOREPEAT
            for name in hotkey.get("modifiers", []):
                mods |= HOTKEY_MOD_FLAGS.get(name, 0)

            ready = threading.Event()
            stop = threading.Event()
            state = {"tid": 0}
            result: dict[str, Any] = {"ok": False, "msg": "Inactive"}

            def worker() -> None:
                tid = int(kernel32.GetCurrentThreadId())
                msg = wintypes.MSG()
                # Ensure the thread has a message queue before RegisterHotKey or PostThreadMessageW.
                user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
                state["tid"] = tid
                if stop.is_set():
                    return

                ctypes.set_last_error(0)
                if not user32.RegisterHotKey(None, self.HOTKEY_ID, mods, vk):
                    err = ctypes.get_last_error()
                    if err == ERROR_HOTKEY_ALREADY_REGISTERED:
                        result["msg"] = "In use by another app"
                    else:
                        result["msg"] = f"Unavailable (err {err})"
                    ready.set()
                    return
                if stop.is_set():
                    # Given up on while registering (Windows was slow): don't keep the key.
                    user32.UnregisterHotKey(None, self.HOTKEY_ID)
                    return

                result["ok"] = True
                result["msg"] = "Active (Global)"
                ready.set()

                try:
                    while not stop.is_set():
                        ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                        if ret <= 0:
                            break
                        if msg.message == WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                            try:
                                self._on_trigger()
                            except Exception:
                                pass
                finally:
                    user32.UnregisterHotKey(None, self.HOTKEY_ID)

            t = threading.Thread(target=worker, daemon=True, name="GDQuiet-Hotkey")
            self._thread, self._stop_event, self._worker_state = t, stop, state
            t.start()
            # Up to a few seconds: right after signing in to Windows (Start with Windows)
            # starting the thread can take over a second. Giving up after 1 s used to
            # leave it running untracked: the key still worked but couldn't be turned
            # off, and setting it again said "In use by another app".
            if not ready.wait(timeout=self.READY_WAIT_S):
                self._stop_locked()
                return False, "Unavailable (Windows didn't answer in time). Try setting it again."
            if not result["ok"]:
                t.join(timeout=0.3)
                self._thread = None
                self._thread_id = 0
                self._stop_event = self._worker_state = None
            else:
                self._thread_id = state["tid"]
            return bool(result["ok"]), str(result["msg"])

    def _stop_locked(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        tid = (self._worker_state or {}).get("tid") or self._thread_id
        if tid:
            user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.5)
        self._thread = None
        self._thread_id = 0
        self._stop_event = self._worker_state = None

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

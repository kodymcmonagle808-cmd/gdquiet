"""Only one GD Quiet at a time.

Two copies (for example one started with Windows and one opened from the Start
menu) would both mute and unmute apps, overwrite each other's settings, and the
second one's crash recovery would unmute apps the first one had muted. So a
second launch shows the copy that's already running and exits.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Any

MUTEX_NAME = "Local\\GDQuiet.SingleInstance"
WINDOW_TITLE = "GD Quiet"
ERROR_ALREADY_EXISTS = 183
WAIT_OBJECT_0 = 0x0
WAIT_ABANDONED = 0x80
# An update relaunches GD Quiet right after the old copy exits; give it a moment.
WAIT_FOR_CLOSING_MS = 3000

_held: Any = None  # the mutex handle, kept open for the life of the process


def claim(kernel32: Any = None) -> bool:
    """True if this is the only GD Quiet (or we can't tell); False if another runs."""
    global _held
    k32 = kernel32 or ctypes.windll.kernel32
    try:
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    except Exception:
        pass
    handle = k32.CreateMutexW(None, True, MUTEX_NAME)
    if not handle:
        return True  # couldn't create it: don't block starting up
    if k32.GetLastError() != ERROR_ALREADY_EXISTS:
        _held = handle
        return True
    if k32.WaitForSingleObject(handle, WAIT_FOR_CLOSING_MS) in (WAIT_OBJECT_0, WAIT_ABANDONED):
        _held = handle  # the other copy was closing
        return True
    try:
        k32.CloseHandle(handle)
    except Exception:
        pass
    return False


def show_running_copy(user32: Any = None) -> None:
    """Bring the running GD Quiet's window forward (also from the tray)."""
    u32 = user32 or ctypes.windll.user32
    # (Titled "GD Quiet (starting)" until its page has loaded: see web_ui.attach_window.)
    hwnd = u32.FindWindowW(None, WINDOW_TITLE) or u32.FindWindowW(None, WINDOW_TITLE + " (starting)")
    if hwnd:
        u32.ShowWindow(hwnd, 5)   # SW_SHOW (it may be hidden in the tray)
        u32.ShowWindow(hwnd, 9)   # SW_RESTORE (it may be minimized)
        u32.SetForegroundWindow(hwnd)
        return
    u32.MessageBoxW(
        None, "GD Quiet is already running. Look for its icon in the system tray.", WINDOW_TITLE, 0x40
    )

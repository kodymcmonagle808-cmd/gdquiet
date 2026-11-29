"""Start GD Quiet with Windows (the "Start with Windows" option).

Adds GD Quiet to the current user's Run key, the same list Task Manager's
Startup tab shows, with --autostart so it opens minimized. Nothing needs admin
rights, and the uninstaller removes the entry.
"""

from __future__ import annotations

from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "GD Quiet"
AUTOSTART_FLAG = "--autostart"


def command_for(exe: Path) -> str:
    return f'"{exe}" {AUTOSTART_FLAG}'


def current_command() -> str | None:
    """The command Windows runs at sign-in for GD Quiet, or None if it isn't set."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, VALUE_NAME)
            return str(value)
    except OSError:
        return None


def set_autostart(enabled: bool, exe: Path | None) -> bool:
    """Add or remove the entry. Returns False if Windows refused."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                if exe is None:
                    return False
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command_for(exe))
            else:
                try:
                    winreg.DeleteValue(key, VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False

"""GD Quiet entry point (bundled as GDQuiet.exe).

The app itself lives in web_ui.py (pywebview + app/ui). `--self-check` is used
to confirm OCR and audio enumeration work in the packaged exe; `--check-imports`
is used by the release build to confirm its libraries load (both open no window).
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys

import single_instance
from screen_reader import WinRtPercentOcr
from window_audio import list_mute_targets

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass


HANDOFF_ENV = "GDQUIET_HANDOFF"


def hand_off_to_launcher() -> bool:
    """Opened directly instead of through the launcher: start the launcher instead.

    Pinning GD Quiet to the taskbar while it's open makes Windows pin the app
    itself (%LOCALAPPDATA%\\GDQuiet\\app\\GDQuietApp.exe), and that pin skips the
    launcher, so it never updated on open. The launcher checks for updates,
    then opens GD Quiet as usual. True if it was handed off (this copy exits).

    Every launcher sets GDQUIET_LAUNCHER when it opens the app, and
    GDQUIET_HANDOFF is passed on too, so this can never go round in a loop.
    """
    from updater import is_packaged_executable, launcher_path

    if not is_packaged_executable() or "GDQUIET_LAUNCHER" in os.environ or os.environ.get(HANDOFF_ENV):
        return False
    launcher = launcher_path()
    if launcher is None:
        return False
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI", "_MEI"))}
    env[HANDOFF_ENV] = "1"
    try:
        subprocess.Popen(
            [str(launcher), *sys.argv[1:]],
            cwd=str(launcher.parent),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except OSError:
        return False   # open normally rather than not at all
    return True


def _check_imports() -> None:
    """The window library, its .NET bridge and the app itself load (no window is opened)."""
    import clr  # noqa: F401
    import webview.platforms.winforms  # noqa: F401
    import web_ui  # noqa: F401


def main() -> None:
    if "--self-check" in sys.argv:
        ocr = WinRtPercentOcr()
        try:
            assert ocr.available(), "Windows.Media.Ocr engine unavailable"
        finally:
            ocr.close()
        _ = list_mute_targets(include_background_audio=False)
        _check_imports()
        return
    if "--check-imports" in sys.argv:   # the release build: its PC has no OCR language or sound
        try:
            _check_imports()
        except BaseException:
            os._exit(1)   # an exit code, not the windowed exe's error box (nobody would close it)
        return

    # Before taking the single-instance lock: the launcher checks it, and the
    # copy it opens has to be able to take it.
    if hand_off_to_launcher():
        return

    if not single_instance.claim():
        single_instance.show_running_copy()
        return

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("gdquiet.desktop.app")
    except Exception:
        pass

    from web_ui import run_web_app

    run_web_app()


if __name__ == "__main__":
    main()

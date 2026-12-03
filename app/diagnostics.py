"""Event log for troubleshooting.

Writes a small rotating log file (%APPDATA%\\GDQuiet\\gdquiet.log, up to ~2 MB)
and keeps the most recent lines in memory for the "Copy diagnostics" button.
Only events are logged (levels detected, muting on/off, sync, errors), never
every frame, and never sign-in tokens.
"""

from __future__ import annotations

from collections import deque
import logging
import os
from logging.handlers import RotatingFileHandler
import platform
import threading
import time
from pathlib import Path
from typing import Any

LOG_NAME = "gdquiet"
_RECENT_MAX = 600

_recent: deque[str] = deque(maxlen=_RECENT_MAX)
_recent_lock = threading.Lock()
_configured = False


class _RecentHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception:
            return
        with _recent_lock:
            _recent.append(line)


def setup_logging(log_dir: Path | None) -> logging.Logger:
    """Configure the app logger once. `log_dir=None` keeps logs in memory only."""
    global _configured
    logger = logging.getLogger(LOG_NAME)
    if _configured:
        return logger
    _configured = True
    logger.setLevel(logging.INFO)
    logger.propagate = False
    fmt = logging.Formatter("%(asctime)s %(levelname)-5s %(message)s", "%Y-%m-%d %H:%M:%S")
    recent = _RecentHandler()
    recent.setFormatter(fmt)
    logger.addHandler(recent)
    if log_dir is not None and not os.environ.get("GDQUIET_NO_LOG_FILE"):
        try:
            handler = RotatingFileHandler(
                log_dir / "gdquiet.log", maxBytes=1_000_000, backupCount=1, encoding="utf-8", delay=True
            )
            handler.setFormatter(fmt)
            logger.addHandler(handler)
        except Exception:
            pass
    return logger


_crash_file: Any = None   # kept open for faulthandler for the life of the process
_crash_path: Path | None = None


def _enable_fault_log(crash_dir: Path) -> None:
    """A hard crash (Python itself, or a library under it, like FFmpeg cutting a
    clip) never reaches the hooks below, so GD Quiet just vanished with nothing
    in its log. faulthandler writes where it was to crash.log instead; the next
    start moves that into the log, so Copy diagnostics shows it.

    On Windows faulthandler also writes down errors that Windows or a library
    catches and survives (COM and .NET use them), so what's in crash.log only
    counts if GD Quiet didn't close normally: a normal close deletes it
    (mark_clean_exit)."""
    global _crash_file, _crash_path
    import faulthandler

    path = crash_dir / "crash.log"
    try:
        previous = path.read_text(encoding="utf-8", errors="replace").strip() if path.is_file() else ""
    except OSError:
        previous = ""
    if previous:
        log().error("GD Quiet didn't close normally last time (a crash, or it was ended). "
                    "What it wrote down last:\n%s", previous[-6000:])
    try:
        _crash_file = open(path, "w", encoding="utf-8")   # emptied: only a new crash writes to it
        faulthandler.enable(file=_crash_file, all_threads=True)
        _crash_path = path
    except Exception:
        _crash_file = None


def mark_clean_exit() -> None:
    """GD Quiet is closing normally: anything faulthandler wrote down this time
    was survived, so crash.log goes (the next start then reports nothing)."""
    global _crash_file, _crash_path
    import faulthandler

    if _crash_file is None:
        return
    try:
        faulthandler.disable()
    except Exception:
        pass
    try:
        _crash_file.close()
    except Exception:
        pass
    _crash_file = None
    if _crash_path is not None:
        try:
            _crash_path.unlink(missing_ok=True)
        except OSError:
            pass
        _crash_path = None


def install_crash_logging(crash_dir: Path | None = None) -> None:
    """Log uncaught exceptions from any thread (they'd otherwise vanish in the windowed
    exe), and with `crash_dir`, hard crashes too (see _enable_fault_log)."""
    import sys

    if crash_dir is not None:
        _enable_fault_log(crash_dir)

    def thread_hook(args: threading.ExceptHookArgs) -> None:
        log().error(
            "Crash in thread %s: %s",
            getattr(args.thread, "name", "?"),
            args.exc_value,
            exc_info=args.exc_value,
        )

    def main_hook(exc_type, exc_value, tb) -> None:
        log().error("Crash: %s", exc_value, exc_info=(exc_type, exc_value, tb))

    threading.excepthook = thread_hook
    sys.excepthook = main_hook


def log() -> logging.Logger:
    return logging.getLogger(LOG_NAME)


def recent_lines(limit: int = 300) -> list[str]:
    with _recent_lock:
        return list(_recent)[-limit:]


def _fmt_levels(profiles: dict[str, Any]) -> list[str]:
    rows = []
    for key, p in sorted(profiles.items()):
        if not isinstance(p, dict):
            continue
        apps = p.get("selected_apps")
        rows.append(
            f"  {key}: name={p.get('name')!r} id={p.get('level_id')} "
            f"{'on' if p.get('enabled', True) else 'off'} %={p.get('mute_at_percent')} "
            f"until={p.get('mute_until_percent')} "
            f"apps={'current' if apps is None else len(apps)} "
            f"best={p.get('best_percent')} attempts={p.get('attempts')}"
        )
    return rows


# Config values that are safe and useful to include. Anything else (paths,
# hotkey details, region coordinates beyond what's listed) is left out.
_CONFIG_KEYS = (
    "watch_enabled", "mute_at_percent", "audio_mode", "ducking_volume", "keep_audio_in_recordings", "fade_in_mode",
    "unmute_at_100", "unmute_on_death", "unmute_on_pause", "missing_timeout_s", "watch_mode", "target_process", "custom_region",
    "auto_deafen", "level_label_enabled", "level_label_region", "level_auto_add",
    "level_only_mute", "obs_overlay_enabled", "auto_check_updates", "mute_until_percent",
    "memory_reading_accepted", "memory_gd_version", "level_demons_only", "mute_only_full_runs",
    "app_mute_volumes", "mute_stages", "pause_apps", "obs_clip_enabled", "obs_clip_rename", "obs_clip_folders",
    "obs_clip_trim", "obs_clip_long_attempts", "hide_game_audio", "obs_clip_on_best", "obs_clip_on_complete",
    "obs_ws_port", "level_group_startpos", "overlay_style",
)


def scrub_paths(text: str) -> str:
    """Replace the user's home folder (it holds their Windows user name) with %USERPROFILE%."""
    home = str(Path.home())
    if len(home) > 3:
        for variant in sorted({home, home.replace("\\", "/")}, key=len, reverse=True):
            text = text.replace(variant, "%USERPROFILE%")
            text = text.replace(variant.lower(), "%USERPROFILE%")
    return text


def build_report(
    app_version: str, cfg: dict[str, Any], extra: dict[str, Any],
    sections: dict[str, list[str]] | None = None,
) -> str:
    """Plain-text report for the "Copy diagnostics" button. `sections` are extra
    titled blocks (audio, game memory) placed before the recent events."""
    lines = [
        "GD Quiet diagnostics",
        f"Version: {app_version}",
        f"Windows: {platform.platform()}",
        f"Time: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "Settings:",
    ]
    for key in _CONFIG_KEYS:
        lines.append(f"  {key}: {cfg.get(key)!r}")
    lines.append(f"  selected_apps: {len(cfg.get('selected_apps') or [])} apps")
    lines.append("")
    lines.append("State:")
    for key, value in extra.items():
        lines.append(f"  {key}: {value}")
    lines.append("")
    lines.append("Levels:")
    lines.extend(_fmt_levels(cfg.get("level_profiles") or {}) or ["  (none)"])
    lines.append("")
    for title, body in (sections or {}).items():
        lines.append(f"{title}:")
        lines.extend(body or ["  (nothing)"])
        lines.append("")
    lines.append("Recent events:")
    lines.extend(recent_lines() or ["  (none yet)"])
    return scrub_paths("\n".join(lines))

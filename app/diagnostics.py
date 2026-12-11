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
import re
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

# Crashes waiting to be sent ("Send crash reports", Settings: off until turned on).
# Only what crashed and where (the traceback), never settings, levels or the log.
_pending_crashes: list[str] = []
_crash_signatures: set[str] = set()
_pending_lock = threading.Lock()
PENDING_CRASHES_MAX = 5
CRASH_TEXT_MAX = 12_000

# What faulthandler writes for a crash that ended GD Quiet. On Windows it also writes
# errors that were caught and survived: those codes alone aren't a crash.
_SURVIVED_CODES = {"0x8001010d", "0xe0434352", "0x406d1388", "0x40010006", "0xe06d7363", "0x4001000a"}
_FAULT_RE = re.compile(r"Windows fatal exception: (?:code )?([^\r\n]+)")


def _looks_like_hard_crash(text: str) -> bool:
    if "Fatal Python error" in text:
        return True
    return any(m.strip().lower() not in _SURVIVED_CODES for m in _FAULT_RE.findall(text))


def _queue_crash(text: str, signature: str) -> None:
    with _pending_lock:
        if signature in _crash_signatures or len(_crash_signatures) >= 50:
            return
        _crash_signatures.add(signature)
        if len(_pending_crashes) < PENDING_CRASHES_MAX:
            _pending_crashes.append(text[-CRASH_TEXT_MAX:])


def take_pending_crashes() -> list[str]:
    """The crashes not sent yet (each is sent once), oldest first."""
    with _pending_lock:
        taken = list(_pending_crashes)
        _pending_crashes.clear()
    return taken


def had_hard_crash() -> bool:
    """GD Quiet crashed (not just closed) the last time it ran."""
    return _last_hard_crash


_last_hard_crash = False


def _enable_fault_log(crash_dir: Path) -> None:
    """A hard crash (Python itself, or a library under it, like FFmpeg cutting a
    clip) never reaches the hooks below, so GD Quiet just vanished with nothing
    in its log. faulthandler writes where it was to crash.log instead; the next
    start moves that into the log, so Copy diagnostics shows it.

    On Windows faulthandler also writes down errors that Windows or a library
    catches and survives (COM and .NET use them), so what's in crash.log only
    counts if GD Quiet didn't close normally: a normal close deletes it
    (mark_clean_exit)."""
    global _crash_file, _crash_path, _last_hard_crash
    import faulthandler

    path = crash_dir / "crash.log"
    try:
        previous = path.read_text(encoding="utf-8", errors="replace").strip() if path.is_file() else ""
    except OSError:
        previous = ""
    if previous:
        log().error("GD Quiet didn't close normally last time (a crash, or it was ended). "
                    "What it wrote down last:\n%s", previous[-6000:])
        if _looks_like_hard_crash(previous):
            _last_hard_crash = True
            _queue_crash("GD Quiet closed unexpectedly last time. What it wrote down:\n" + previous,
                         "hard:" + previous[:300])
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
        note_exception(args.exc_type, args.exc_value, args.exc_traceback, getattr(args.thread, "name", "?"))

    def main_hook(exc_type, exc_value, tb) -> None:
        log().error("Crash: %s", exc_value, exc_info=(exc_type, exc_value, tb))
        note_exception(exc_type, exc_value, tb, "main")

    threading.excepthook = thread_hook
    sys.excepthook = main_hook


def note_exception(exc_type: Any, exc_value: Any, tb: Any, where: str) -> None:
    """An error nothing caught: queued to send (once per place it happened)."""
    import traceback

    try:
        frames = traceback.extract_tb(tb)
        # The same bug from the same line counts once, whatever its message says.
        signature = f"{getattr(exc_type, '__name__', exc_type)}@" + ";".join(
            f"{Path(f.filename).name}:{f.lineno}" for f in frames[-4:])
        text = f"Uncaught error in thread {where}:\n" + "".join(
            traceback.format_exception(exc_type, exc_value, tb))
    except Exception:
        return
    _queue_crash(text, signature)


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


# Any "<drive>:\Users\<name>" path, with / or \ or an escaped \\ (as in a repr), so the
# Windows user name never goes out: other drives, a short 8.3 name (JOHNSM~1) and
# any capitalization included.
_SEP = r"(?:\\\\|\\|/)+"
_USERS_DIR_RE = re.compile(r"\b[A-Za-z]:" + _SEP + r"Users" + _SEP + r"[^\\/:*?\"<>|\r\n',;]{1,64}", re.IGNORECASE)


def scrub_paths(text: str) -> str:
    """Replace the user's home folder (it holds their Windows user name) with %USERPROFILE%."""
    home = str(Path.home())
    if len(home) > 3:
        parts = [re.escape(p) for p in re.split(r"[\\/]+", home) if p]
        if parts:
            text = re.sub(_SEP.join(parts), "%USERPROFILE%", text, flags=re.IGNORECASE)
    return _USERS_DIR_RE.sub("%USERPROFILE%", text)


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

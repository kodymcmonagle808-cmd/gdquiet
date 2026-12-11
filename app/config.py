from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import time
from typing import Any


def app_data_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    path = Path(base) / "GDQuiet"
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_path() -> Path:
    return app_data_dir() / "config.json"


DEFAULT_CONFIG: dict[str, Any] = {
    "selected_apps": [],
    "auto_deafen": False,
    "deafen_hotkey": None,
    "watch_toggle_hotkey": None,
    "mute_at_percent": 50.0,
    # Mute zone: audio comes back once the % reaches this (0 = stay muted to the end).
    "mute_until_percent": 0.0,
    "show_background_audio": False,
    "watch_enabled": True,
    "watch_mode": "auto_window",
    "target_process": "geometrydash.exe",
    "custom_region": None,
    "unmute_at_100": True,
    # Restore audio the moment you die (the % stops moving), not at the respawn.
    "unmute_on_death": True,
    # Restore audio when you pause: the % stays frozen longer than a respawn takes.
    "unmute_on_pause": True,
    "missing_timeout_s": 1.0,
    "remute_interval_s": 0.40,
    # How often the screen is read for the %. 15 / 45 ms (before 6.6.3) kept a
    # CPU core busy and lagged the game on many PCs.
    "scan_interval_playing_ms": 30,
    "scan_interval_idle_ms": 200,
    "preview_interval_ms": 250,
    "discord_cooldown_ms": 180,
    "sound_feedback": False,
    "always_on_top": False,
    "start_minimized": False,
    "auto_check_updates": True,
    "beta_updates": False,
    "level_label_enabled": True,
    "level_label_region": None,
    "level_auto_add": True,
    # Ask Geometry Dash's level server for a level's difficulty and stars by its ID,
    # when game memory isn't reading them (level_lookup.py).
    "online_level_lookup": True,
    # "Share lag stats" (Settings, off until turned on): every few minutes an anonymous
    # summary (read times, GD Quiet's CPU use, FPS) goes to GD Quiet's Cloudflare
    # helper, so lag can be measured across PCs. stats_install_id is a random ID
    # made when it's first turned on (not linked to anything else).
    "share_lag_stats": False,
    "stats_install_id": "",
    # "Send crash reports" (Settings, off until turned on): when GD Quiet crashes or
    # hits an error nothing caught, what crashed and where (the traceback, with folder
    # paths taken out) goes to GD Quiet's Cloudflare helper. Nothing else is sent.
    "send_crash_reports": False,
    # Heart rate tab (beta): Pulsoid. Nothing happens until its terms are accepted.
    # Readings stay on this PC (heart_rate.db) unless "Save online" is clicked.
    "heart_rate_accepted": False,
    "heart_rate_enabled": False,
    "pulsoid_token_enc": "",        # the Pulsoid token, encrypted to this Windows account (DPAPI)
    "heart_overlay": True,          # show BPM on the OBS overlay
    "heart_source": "bluetooth",    # "bluetooth" (free, straight from the monitor) or "pulsoid" (BRO)
    "heart_ble_address": "",        # the Bluetooth monitor picked in the Heart rate tab
    "heart_ble_name": "",
    "heart_widget_url_enc": "",     # a heart-rate widget link (OBS browser-source kind), DPAPI
    "heart_widget_host": "",
    # Tracker (Google Sheets): off until turned on and connected. GD Quiet fills in your
    # levels (name, best from 0, start-position best, attempts, difficulty) in a sheet.
    # Tabs hidden from the sidebar (Settings > Sidebar). Overview and Settings always show.
    # The Tracker starts hidden: turn it on in Settings > Sidebar to use it (7.1.0).
    "hidden_tabs": ["tracker"],
    "tracker_tab_hidden_once": False,   # the 7.1.0 switch above was applied to this config
    # Rules tab: "when / if / do" rules the player makes (see rules.py). Off switch for all of them.
    "rules": [],
    "rules_enabled": True,
    "tracker_enabled": False,
    "google_refresh_enc": "",       # Google sign-in, encrypted to this Windows account (DPAPI)
    "tracker_sheet_id": "",
    "tracker_sheet_title": "",
    "tracker_tab": "",
    "tracker_add": "played",        # which levels get a row: played | demons | beaten | none
    "tracker_fill_best": True,
    "tracker_fill_startpos": True,
    "tracker_fill_attempts": True,
    "tracker_fill_difficulty": True,
    "tracker_when": "after_level",  # after_level | every_10 | manual
    "tracker_memory": {},           # per level: the attempt count last written (new ones are added)
    "tracker_last_sync": 0.0,
    "heart_online_id": "",          # "Save online": the copy's ID...
    "heart_online_key_enc": "",     # ...and the key to update or delete it (DPAPI)
    # Levels tab: list startpos copies under the level they're a copy of (off until turned on).
    "level_group_startpos": False,
    "level_only_mute": False,
    # Levels tab order: name, recent, best, attempts, difficulty or threshold
    # (favorites are always first).
    "levels_sort": "name",
    "levels_filter": "all",
    # Difficulty options (need level reading on the Game memory tab).
    # Only mute on demons: levels known not to be demons never mute.
    "level_demons_only": False,
    # Give auto-added levels a starting % by difficulty (and switch them on).
    "level_difficulty_start": False,
    # Starting % per difficulty (memory_reader.DIFFICULTIES); missing or None: no %.
    "level_difficulty_start_pct": {
        "easy_demon": 60.0,
        "medium_demon": 55.0,
        "hard_demon": 50.0,
        "insane_demon": 40.0,
        "extreme_demon": 30.0,
    },
    # Game memory tab. Nothing is read until the warning is accepted.
    "memory_reading_accepted": False,
    "memory_read_percent": False,
    "memory_read_level_id": False,
    "memory_read_level_name": False,
    # Which Geometry Dash build to read: "auto", "2.206+" (64-bit),
    # "2.200-2.205" or "2.113" (both 32-bit). See memory_reader.GD_VERSIONS.
    "memory_gd_version": "auto",
    # Game memory options (Game memory tab).
    "memory_read_difficulty": True,     # stars and difficulty for the Levels tab
    "memory_read_stats": True,          # GD's own best % and attempts
    "memory_instant_unmute": True,      # unmute the moment you leave a level
    "memory_screen_fallback": True,     # read the screen when memory can't be read
    "memory_read_speed": "normal",      # % reads: "fast" (every 10 ms), "normal" (20 ms), "saver" (50 ms)
    "memory_level_speed": "normal",     # level checks: "fast" (4/s), "normal" (2/s), "saver" (1/s)
    "memory_auto_add_local": True,      # auto-add your own and editor levels (no level ID)
    "overlay_level_info": True,         # OBS overlay shows the level's difficulty and attempts
    # Processing tab: FPS and lag per level (needs game memory reading accepted).
    "perf_enabled": True,
    # Ping Geometry Dash's server (www.boomlings.com) every 30 s. Off until turned on.
    "perf_ping_enabled": False,
    "level_profiles": {},
    "audio_mode": "mute",
    "ducking_volume": 20.0,
    # Audio mixer tab: how loud each app is while GD Quiet is muting, {app.exe: 0-100}.
    # 0 mutes it, 100 leaves it alone; apps not listed follow the Audio action above.
    "app_mute_volumes": {},
    # Steps before the mute %: [{"at": %, "volume": 0-100}], e.g. at 40% turn apps down to 50%.
    "mute_stages": [],
    # OBS auto-clips (off until turned on): save OBS's Replay Buffer through
    # OBS's WebSocket server on a new best and/or when a level is completed.
    "obs_clip_enabled": False,
    "obs_clip_on_best": True,
    "obs_clip_on_complete": True,
    "obs_ws_port": 4455,
    # The OBS WebSocket password, encrypted to this Windows account (DPAPI), base64.
    "obs_ws_password_enc": "",
    # Rename saved clips after the run ("Bloodbath 87% new best ...mkv"),
    # and optionally put them in a folder per level.
    "obs_clip_rename": True,
    "obs_clip_folders": False,
    # Cut each clip to the attempt (from just before it started to just after
    # the new best or completion), and clip attempts longer than the Replay
    # Buffer from OBS's recording (GD Quiet records while you're in a level).
    "obs_clip_trim": True,
    "obs_clip_long_attempts": False,   # beta: needs OBS recording set up, and disk space
    # Audio mixer: apps whose music is paused (not just muted) past the %.
    "pause_apps": [],
    # OBS overlay look (OBS tab). See clean_overlay_style for the keys.
    "overlay_style": {},
    # Mute/duck your output device instead of apps, so recordings keep the audio.
    "keep_audio_in_recordings": True,
    # True once the user has switched the setting above themselves.
    "keep_audio_in_recordings_chosen": False,
    # Output device that muted apps are moved to (and OBS records) when
    # "Keep audio in recordings" is on. Geometry Dash always stays put.
    "recording_output_id": None,
    # Original name of the output GD Quiet renamed to "GD Quiet", to undo it.
    "recording_output_renamed": None,
    # Every recording output used before, and every app GD Quiet moved to one,
    # so apps left behind (after a crash, say) can still be moved back.
    "recording_output_history": [],
    "routed_apps_history": [],
    # Beta, off by default: Geometry Dash plays on the recording output (muted
    # there) instead of your headphones, so OBS still records its sound but you
    # don't hear it. Needs "Keep audio in recordings" set up.
    "hide_game_audio": False,
    "fade_in_mode": "off",
    "close_to_tray": False,
    # Start GD Quiet (minimized) when you sign in to Windows.
    "start_with_windows": False,
    # Don't mute on runs that start part-way into a level (practice checkpoints,
    # start positions); only runs from the beginning mute.
    "mute_only_full_runs": True,
    # Run alerts: a sound on a new best, and pop-ups on the OBS overlay.
    "alert_new_best_sound": True,
    "alert_overlay": True,
    "obs_overlay_enabled": False,
    "test_duration_s": 30.0,
}


def load_config() -> dict[str, Any]:
    data = dict(DEFAULT_CONFIG)
    path = config_path()
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            loaded = None
            problem = str(exc)
        else:
            problem = "" if isinstance(loaded, dict) else "not a settings object"
        if isinstance(loaded, dict):
            data.update(loaded)
            fix_setting_types(data)
        else:
            # The next save would overwrite it with defaults (and lose every
            # level), so keep a copy the user can recover from first.
            _back_up_unreadable_config(path, problem)
    # Removed in 4.4.4: the pause-screen level guessing beta was replaced by
    # reading the Eclipse level-name label.
    for legacy_key in _LEGACY_KEYS:
        data.pop(legacy_key, None)
    # The default for "Keep audio in recordings" changed between releases
    # (on in 4.8.0, off in 4.8.1, on again from 4.8.2). Only a choice made in
    # the app sticks; everyone else follows the current default.
    if not data.get("keep_audio_in_recordings_chosen"):
        data["keep_audio_in_recordings"] = DEFAULT_CONFIG["keep_audio_in_recordings"]
    # Scan speeds still at the old defaults move to the new, lighter ones (6.6.3).
    # A speed someone typed in themselves is kept.
    for key, old in _OLD_SCAN_DEFAULTS.items():
        if data.get(key) == old:
            data[key] = DEFAULT_CONFIG[key]
    # 7.1.0: the Tracker tab is hidden until turned on in Settings > Sidebar. Once, and
    # not for someone who already has a sheet connected (it stays where they use it).
    if not data.get("tracker_tab_hidden_once"):
        hidden = [t for t in data.get("hidden_tabs") or [] if isinstance(t, str)]
        if "tracker" not in hidden and not data.get("tracker_sheet_id"):
            hidden.append("tracker")
        data["hidden_tabs"] = hidden
        data["tracker_tab_hidden_once"] = True
    return data


_OLD_SCAN_DEFAULTS = {"scan_interval_playing_ms": 15, "scan_interval_idle_ms": 45}


_LEGACY_KEYS = ("level_detection_beta", "level_name_corrections")


def _finite_json(value: Any, depth: int = 0) -> bool:
    """No NaN or infinity anywhere inside: one of them made the page's state unsendable."""
    if isinstance(value, float):
        return value == value and value not in (float("inf"), float("-inf"))
    if depth > 4:
        return False
    if isinstance(value, dict):
        return all(isinstance(k, str) and _finite_json(v, depth + 1) for k, v in value.items())
    if isinstance(value, list):
        return all(_finite_json(v, depth + 1) for v in value)
    return value is None or isinstance(value, (str, int, bool))


def _fixed_value(value: Any, default: Any) -> tuple[bool, Any]:
    """(ok, value): `value` as the type of `default`, or not ok."""
    if default is None:
        # No fixed type (unset hotkeys, regions...): empty, or a mapping (or an
        # ID's text) without NaN in it. A list or a number here broke reading.
        if value is None or (isinstance(value, (dict, str)) and _finite_json(value)):
            return True, value
        return False, None
    if isinstance(default, bool):
        if isinstance(value, bool):
            return True, value
        if isinstance(value, int) and value in (0, 1):
            return True, bool(value)
        return False, default
    if isinstance(default, (int, float)):
        if isinstance(value, bool) or value is None:
            return False, default
        try:
            number = float(value)
        except (TypeError, ValueError):
            return False, default
        if number != number or number in (float("inf"), float("-inf")):
            return False, default
        return True, int(number) if isinstance(default, int) and number.is_integer() else number
    if isinstance(default, (str, list, dict)):
        return (True, value) if isinstance(value, type(default)) else (False, default)
    return True, value


# The range each number setting can take, and whether it's a whole number. The
# settings page clamps to these; loading config.json does too, so a hand-edited
# or old file can't set a mute % of 500 (never mutes) or a scan interval of 0
# (a CPU core busy all the time).
NUMERIC_BOUNDS: dict[str, tuple[float, float, bool]] = {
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


def clamp_setting(key: str, value: Any) -> Any:
    """`value` kept inside NUMERIC_BOUNDS for `key` (unchanged for other keys)."""
    bounds = NUMERIC_BOUNDS.get(key)
    if bounds is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    low, high, whole = bounds
    clamped = max(low, min(high, float(value)))
    return int(round(clamped)) if whole else clamped


def checked_setting(key: str, value: Any) -> tuple[bool, Any]:
    """(ok, value) for setting `key`: the same type checks as loading the config file
    (an on/off switch takes True/False, a list stays a list...)."""
    return _fixed_value(value, DEFAULT_CONFIG[key])


# Number fields of a saved level. A value that isn't a real number is dropped
# (as if it was never set), so the level itself is kept.
_LEVEL_INTS = ("attempts", "last_played", "stats_epoch", "gd_attempts", "stars")
_LEVEL_FLOATS = ("mute_at_percent", "mute_until_percent", "best_percent", "gd_best", "gd_practice_best")


def _fix_level(profile: dict[str, Any]) -> dict[str, Any]:
    fixed = dict(profile)
    for key in _LEVEL_INTS + _LEVEL_FLOATS:
        if key not in fixed or fixed[key] is None:
            continue
        ok, value = _fixed_value(fixed[key], 0.0)
        if not ok:
            del fixed[key]
        elif key in _LEVEL_INTS:
            fixed[key] = int(value)
        else:
            fixed[key] = float(value)
    if "app_mute_volumes" in fixed:
        if isinstance(fixed["app_mute_volumes"], dict):
            fixed["app_mute_volumes"] = clean_app_volumes(fixed["app_mute_volumes"])
        else:
            del fixed["app_mute_volumes"]
    if "selected_apps" in fixed:
        apps = fixed["selected_apps"]
        if isinstance(apps, list):
            fixed["selected_apps"] = [a for a in apps if isinstance(a, str) and a.strip()]
        else:
            del fixed["selected_apps"]
    for key in ("name", "level_id", "difficulty"):
        if key in fixed and fixed[key] is not None and not isinstance(fixed[key], (str, int)):
            del fixed[key]
    return fixed


def clean_app_volumes(raw: Any) -> dict[str, int]:
    """The Audio mixer's {app.exe: 0-100} levels, with anything unusable dropped."""
    out: dict[str, int] = {}
    if not isinstance(raw, dict):
        return out
    for name, value in raw.items():
        app = str(name or "").strip().lower()
        if not app or isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number != number or number in (float("inf"), float("-inf")):
            continue
        out[app] = int(round(max(0.0, min(100.0, number))))
    return out


MAX_STAGES = 4

OVERLAY_STYLE_DEFAULTS: dict[str, Any] = {
    "size": "full",            # "full" or "compact"
    "accent": "#82d1e0",
    "background": 100,         # panel opacity, 0-100
    "show_percent": True,
    "show_bar": True,
    "show_level": True,
    "show_best": True,
    "show_attempts": True,
    "show_difficulty": True,
    "show_state": True,
    "show_threshold": True,
    "show_controls": True,
}


def clean_overlay_style(raw: Any) -> dict[str, Any]:
    """The OBS overlay's look with every key present and sensible."""
    style = dict(OVERLAY_STYLE_DEFAULTS)
    if not isinstance(raw, dict):
        return style
    for key, default in OVERLAY_STYLE_DEFAULTS.items():
        value = raw.get(key)
        if isinstance(default, bool):
            if isinstance(value, bool):
                style[key] = value
        elif key == "size":
            if value in ("full", "compact"):
                style[key] = value
        elif key == "accent":
            text = str(value or "").strip()
            if len(text) == 7 and text.startswith("#") and all(c in "0123456789abcdefABCDEF" for c in text[1:]):
                style[key] = text.lower()
        elif key == "background":
            if not isinstance(value, (int, float, str)) or isinstance(value, bool):
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if number == number:
                style[key] = int(round(max(0.0, min(100.0, number))))
    return style


def clean_app_list(raw: Any) -> list[str]:
    """A sorted list of exe names (lowercase), anything else dropped."""
    if not isinstance(raw, list):
        return []
    return sorted({str(a).strip().lower() for a in raw if isinstance(a, str) and a.strip()})


def clean_stages(raw: Any) -> list[dict[str, float | int]]:
    """Mute stages as [{"at": %, "volume": 0-100}] sorted by "at", with anything unusable dropped."""
    out: list[dict[str, float | int]] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            at, volume = float(item["at"]), float(item["volume"])
        except (KeyError, TypeError, ValueError):
            continue
        if at != at or volume != volume or at in (float("inf"), float("-inf")) or volume in (float("inf"), float("-inf")):
            continue
        out.append({"at": round(max(0.0, min(100.0, at)), 2), "volume": int(round(max(0.0, min(100.0, volume))))})
    out.sort(key=lambda st: st["at"])
    return out[:MAX_STAGES]


def fix_setting_types(data: dict[str, Any]) -> list[str]:
    """Put back the default for any setting whose saved value is the wrong type
    (a hand-edited or damaged config.json), so one bad value can't stop GD Quiet
    from opening. Everything else, including your levels, is kept. Returns the
    keys that were reset."""
    reset = []
    for key, default in DEFAULT_CONFIG.items():
        if key not in data:
            continue
        ok, value = _fixed_value(data[key], default)
        data[key] = clamp_setting(key, value)
        if not ok:
            reset.append(key)
    if isinstance(data.get("selected_apps"), list):
        data["selected_apps"] = [a for a in data["selected_apps"] if isinstance(a, str) and a.strip()]
    if isinstance(data.get("app_mute_volumes"), dict):
        data["app_mute_volumes"] = clean_app_volumes(data["app_mute_volumes"])
    if isinstance(data.get("mute_stages"), list):
        data["mute_stages"] = clean_stages(data["mute_stages"])
    if isinstance(data.get("pause_apps"), list):
        data["pause_apps"] = clean_app_list(data["pause_apps"])
    if isinstance(data.get("overlay_style"), dict):
        data["overlay_style"] = clean_overlay_style(data["overlay_style"])
    if isinstance(data.get("rules"), list):
        from rules import clean_rules   # (rules.py needs nothing from here)

        data["rules"] = clean_rules(data["rules"])
    if isinstance(data.get("level_profiles"), dict):
        data["level_profiles"] = {
            str(k): _fix_level(v) for k, v in data["level_profiles"].items() if isinstance(v, dict)
        }
    if reset:
        try:
            from diagnostics import log

            log().warning("Settings with a wrong value were reset to their defaults: %s", ", ".join(reset))
        except Exception:
            pass
    return reset


def _back_up_unreadable_config(path: Path, problem: str) -> None:
    backup = path.with_name(f"config.unreadable-{time.strftime('%Y%m%d-%H%M%S')}.json")
    try:
        shutil.copy2(path, backup)
        saved = f"; a copy was saved as {backup.name}"
    except Exception:
        saved = ""
    try:
        from diagnostics import log

        log().error("config.json couldn't be read (%s), so defaults were loaded%s", problem, saved)
    except Exception:
        pass


def save_config(cfg: dict[str, Any]) -> None:
    path = config_path()
    tmp = path.with_suffix(".tmp")
    text = json.dumps(cfg, indent=2)
    # Antivirus or backup tools can hold config.json open for a moment, and
    # Windows then refuses the replace; retry briefly before giving up.
    for attempt in range(5):
        try:
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.05 * (attempt + 1))

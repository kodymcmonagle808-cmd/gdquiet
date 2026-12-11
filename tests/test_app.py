from __future__ import annotations

import ctypes
import email.message
import os
import sys
import tempfile
import unittest
from pathlib import Path
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access)
from _helpers import fake, some  # noqa: E402

import common  # noqa: E402
import config  # noqa: E402
import discord_hotkey  # noqa: E402
import profiles  # noqa: E402
import screen_reader  # noqa: E402
import updater  # noqa: E402
import window_audio  # noqa: E402


class FakeVolume:
    def __init__(self, muted: int = 0, volume: float = 1.0) -> None:
        self.muted = muted
        self.volume = volume

    def GetMute(self) -> int:
        return self.muted

    def SetMute(self, value: int, _guid) -> None:
        self.muted = int(value)

    def GetMasterVolume(self) -> float:
        return self.volume

    def SetMasterVolume(self, value: float, _guid) -> None:
        self.volume = float(value)


class FakeSession:
    def __init__(
        self,
        name: str,
        pid: int,
        muted: int = 0,
        instance_id: str = "",
        volume: float = 1.0,
    ) -> None:
        self.Process = SimpleNamespace(name=lambda: name, pid=pid)
        self.SimpleAudioVolume = FakeVolume(muted, volume)
        self.InstanceIdentifier = instance_id


@contextmanager
def web_app(cfg: dict | None = None, **extra_patches):
    """A GDQuietWebApp with config, audio enumeration, the screen watcher and the
    tray icon stubbed out. Yields (app, api)."""
    import web_ui

    with (
        patch.object(web_ui, "load_config", return_value=dict(cfg or config.DEFAULT_CONFIG)),
        patch.object(web_ui, "save_config"),
        patch.object(web_ui, "list_mute_targets", return_value=[]),
        patch.object(web_ui, "list_open_window_processes", return_value=["geometrydash.exe"]),
        patch.object(web_ui, "ScreenPercentWatcher"),
        patch.object(web_ui.DiscordAuth, "load"),
        # "Keep audio in recordings" is on by default: never mute the real output device.
        patch.object(window_audio, "_default_output_device", return_value=None),
        patch.object(window_audio, "_output_device_by_id", return_value=None),
        patch.object(window_audio.OutputDeviceMuteController, "restore_from_marker", return_value=False),
    ):
        app = web_ui.GDQuietWebApp()
        try:
            yield app, web_ui.WebApi(app)
        finally:
            app._cleanup_sync()


def reading(percent, should_mute, **kw) -> "screen_reader.ScreenReading":
    return screen_reader.ScreenReading(
        percent=percent,
        raw_text="" if percent is None else f"{percent}%",
        should_mute=should_mute,
        is_playing=percent is not None,
        status_text="Watching",
        preview_image=None,
        **kw,
    )


def wait_until(predicate, timeout: float = 2.0) -> bool:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class GDQuietTests(unittest.TestCase):
    def setUp(self) -> None:
        import web_ui

        tray_start_patch = patch.object(web_ui.GDQuietWebApp, "_start_tray_icon")
        tray_start_patch.start()
        self.addCleanup(tray_start_patch.stop)

    def test_input_struct_size_matches_win32_abi(self) -> None:
        expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
        self.assertEqual(ctypes.sizeof(discord_hotkey.INPUT), expected)

    def test_audio_mute_preserves_manual_mutes(self) -> None:
        chrome = FakeSession("chrome.exe", 101, muted=0)
        spotify_already_muted = FakeSession("spotify.exe", 202, muted=1)
        discord = FakeSession("discord.exe", 303, muted=0)
        sessions = [chrome, spotify_already_muted, discord]

        ctrl = window_audio.AudioMuteController()
        with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=sessions):
            ctrl.apply(["chrome.exe", "spotify.exe"], mute=True)
            self.assertEqual(chrome.SimpleAudioVolume.muted, 1)
            self.assertEqual(spotify_already_muted.SimpleAudioVolume.muted, 1)
            self.assertEqual(discord.SimpleAudioVolume.muted, 0)
            self.assertEqual(ctrl.muted_session_count, 1)

            ctrl.apply(["chrome.exe", "spotify.exe"], mute=False)
            self.assertEqual(chrome.SimpleAudioVolume.muted, 0)
            self.assertEqual(spotify_already_muted.SimpleAudioVolume.muted, 1)
            self.assertEqual(discord.SimpleAudioVolume.muted, 0)
            self.assertEqual(ctrl.muted_session_count, 0)

    def test_audio_mute_unchecks_while_muted(self) -> None:
        chrome = FakeSession("chrome.exe", 101, muted=0)
        discord = FakeSession("discord.exe", 303, muted=0)
        sessions = [chrome, discord]

        ctrl = window_audio.AudioMuteController()
        with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=sessions):
            ctrl.apply(["chrome.exe", "discord.exe"], mute=True)
            self.assertEqual(chrome.SimpleAudioVolume.muted, 1)
            self.assertEqual(discord.SimpleAudioVolume.muted, 1)

            ctrl.apply(["chrome.exe"], mute=True)
            self.assertEqual(chrome.SimpleAudioVolume.muted, 1)
            self.assertEqual(discord.SimpleAudioVolume.muted, 0)

    def test_apps_left_muted_by_a_crash_are_unmuted_on_the_next_start(self) -> None:
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "app_mute.json"
            spotify = FakeSession("spotify.exe", 11)
            chrome = FakeSession("chrome.exe", 22, volume=0.9)
            mine = FakeSession("vlc.exe", 33, muted=1)            # muted by the user: not ours
            sessions = [spotify, chrome, mine]
            ducks = Path(tmp) / "fallback_mute.json"
            with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=sessions):
                muter = window_audio.AudioMuteController(marker)
                muter.apply(["spotify.exe", "vlc.exe"], True)
                self.assertEqual(json.loads(marker.read_text())["muted"], ["spotify.exe"])
                ducker = window_audio.AudioMuteController(ducks)
                ducker.apply(["chrome.exe"], True, duck_to=20)     # turned down: old volume kept
                self.assertEqual(json.loads(ducks.read_text())["ducked"], {"chrome.exe": 0.9})
                # GD Quiet crashes here. On the next start fresh controllers fix it.
                fixed = window_audio.AudioMuteController(marker).restore_from_marker()
                fixed += window_audio.AudioMuteController(ducks).restore_from_marker()
            self.assertEqual(spotify.SimpleAudioVolume.muted, 0)
            self.assertAlmostEqual(chrome.SimpleAudioVolume.volume, 0.9)
            self.assertEqual(mine.SimpleAudioVolume.muted, 1)       # the user's own mute stays
            self.assertEqual(sorted(fixed), ["chrome.exe", "spotify.exe"])
            self.assertFalse(marker.exists())
            self.assertFalse(ducks.exists())

        # Muting and restoring normally leaves no record behind.
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "app_mute.json"
            spotify = FakeSession("spotify.exe", 11)
            with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[spotify]):
                ctl = window_audio.AudioMuteController(marker)
                ctl.apply(["spotify.exe"], True)
                self.assertTrue(marker.exists())
                ctl.restore()
            self.assertFalse(marker.exists())
            self.assertEqual(spotify.SimpleAudioVolume.muted, 0)

    def test_unmute_all_also_fixes_apps_an_earlier_run_left_muted(self) -> None:
        spotify = FakeSession("spotify.exe", 11, muted=1)
        cfg = dict(config.DEFAULT_CONFIG, selected_apps=["spotify.exe"])
        with web_app(cfg) as (app, api):
            with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[spotify]), \
                    patch.object(app, "_release_stuck_apps", return_value=[]):
                st = api.force_restore_all()
            self.assertEqual(spotify.SimpleAudioVolume.muted, 0)
            self.assertIn("Unmuted spotify.exe", st["footer_message"])

    def test_audio_ducking_restores_original_volume_and_preserves_manual_mutes(self) -> None:
        chrome = FakeSession("chrome.exe", 101, volume=0.8)
        manually_muted = FakeSession("spotify.exe", 202, muted=1, volume=0.6)
        ctrl = window_audio.AudioMuteController()
        with patch.object(
            window_audio.AudioUtilities,
            "GetAllSessions",
            return_value=[chrome, manually_muted],
        ):
            ctrl.apply(["chrome.exe", "spotify.exe"], mute=True, duck_to=25.0)
            self.assertEqual(chrome.SimpleAudioVolume.volume, 0.25)
            self.assertEqual(manually_muted.SimpleAudioVolume.volume, 0.6)
            self.assertEqual(manually_muted.SimpleAudioVolume.muted, 1)
            self.assertTrue(ctrl.is_ducking)
            self.assertFalse(ctrl.is_muted)

            ctrl.apply(["chrome.exe", "spotify.exe"], mute=True, duck_to=40.0)
            self.assertEqual(chrome.SimpleAudioVolume.volume, 0.4)
            ctrl.apply(["chrome.exe", "spotify.exe"], mute=True, duck_to=90.0)
            self.assertEqual(chrome.SimpleAudioVolume.volume, 0.8)

            ctrl.apply([], mute=False)
            self.assertEqual(chrome.SimpleAudioVolume.volume, 0.8)
            self.assertEqual(manually_muted.SimpleAudioVolume.muted, 1)
            self.assertFalse(ctrl.is_ducking)

    def test_audio_fade_ramp_restores_before_threshold_mute(self) -> None:
        spotify = FakeSession("spotify.exe", 111, volume=0.8)
        ctrl = window_audio.AudioMuteController()
        with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[spotify]):
            for target in (70.0, 40.0, 10.0):
                ctrl.apply(["spotify.exe"], mute=True, duck_to=target)
            self.assertEqual(spotify.SimpleAudioVolume.volume, 0.1)

            ctrl.apply(["spotify.exe"], mute=True)
            self.assertEqual(spotify.SimpleAudioVolume.volume, 0.8)
            self.assertEqual(spotify.SimpleAudioVolume.muted, 1)

            ctrl.restore()
            self.assertEqual(spotify.SimpleAudioVolume.volume, 0.8)
            self.assertEqual(spotify.SimpleAudioVolume.muted, 0)

    def test_fade_in_volume_respects_speed_threshold_and_action_volume(self) -> None:
        fade = common.fade_volume_for_percent
        self.assertIsNone(fade(30.0, 50.0, "slow"))
        self.assertIsNone(fade(35.0, 50.0, "slow"))
        self.assertEqual(fade(42.5, 50.0, "slow"), 50.0)
        self.assertEqual(fade(50.0, 50.0, "slow"), None)
        self.assertIsNone(fade(44.0, 50.0, "fast"))
        self.assertEqual(fade(47.5, 50.0, "fast"), 50.0)
        self.assertEqual(fade(47.5, 50.0, "fast", end_volume=20.0), 60.0)
        self.assertIsNone(fade(None, 50.0, "slow"))

    def test_screen_reading_fades_before_threshold_then_applies_mute(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, fade_in_mode="slow", mute_at_percent=50.0, audio_mode="mute")
        with web_app(cfg) as (app, _api):
            requests: list[tuple[bool, float | None]] = []
            app._apply_mute_state = fake(lambda muted, **kw: requests.append((muted, kw.get("fade_volume"))))
            app._on_screen_reading(reading(42.5, False))
            app._on_screen_reading(reading(50.0, True))
            self.assertEqual(requests, [(False, 50.0), (True, None)])

    def test_audio_mode_switch_restores_volume_before_muting(self) -> None:
        spotify = FakeSession("spotify.exe", 111, volume=0.7)
        ctrl = window_audio.AudioMuteController()
        with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[spotify]):
            ctrl.apply(["spotify.exe"], mute=True, duck_to=20.0)
            self.assertEqual(spotify.SimpleAudioVolume.volume, 0.2)
            ctrl.apply(["spotify.exe"], mute=True)
            self.assertEqual(spotify.SimpleAudioVolume.volume, 0.7)
            self.assertEqual(spotify.SimpleAudioVolume.muted, 1)
            ctrl.restore()
            self.assertEqual(spotify.SimpleAudioVolume.muted, 0)

    def test_audio_duck_restore_retries_after_volume_api_failure(self) -> None:
        spotify = FakeSession("spotify.exe", 111, volume=0.7)
        ctrl = window_audio.AudioMuteController()
        with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[spotify]):
            ctrl.apply(["spotify.exe"], mute=True, duck_to=20.0)

        attempts = 0

        def restore_volume(value: float, _guid: object) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("WASAPI temporarily unavailable")
            spotify.SimpleAudioVolume.volume = value

        with (
            patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[spotify]),
            patch.object(spotify.SimpleAudioVolume, "SetMasterVolume", side_effect=restore_volume),
        ):
            ctrl.restore()
            self.assertEqual(spotify.SimpleAudioVolume.volume, 0.2)
            self.assertTrue(ctrl.is_ducking)
            ctrl.restore()
            self.assertEqual(spotify.SimpleAudioVolume.volume, 0.7)
            self.assertFalse(ctrl.is_ducking)

    def test_level_profile_round_trip_is_local_and_copies_capture_settings(self) -> None:
        config_data = {
            "mute_at_percent": 67.5,
            "selected_apps": ["Spotify.exe", "chrome.exe"],
            "watch_mode": "custom_region",
            "target_process": "geometrydash.exe",
            "custom_region": {"kind": "screen", "left": 2, "top": 3, "width": 40, "height": 20},
            "auto_deafen": True,
        }
        profile = profiles.build_level_profile("Stereo Madness", config_data)
        self.assertEqual(profiles.profile_key("stereo madness"), "stereomadness")
        self.assertEqual(profile["selected_apps"], ["chrome.exe", "spotify.exe"])
        self.assertEqual(profile["custom_region"], config_data["custom_region"])

        mine = {"kind": "screen", "left": 500, "top": 9, "width": 80, "height": 30}
        updated = profiles.apply_level_profile({"auto_deafen": False, "custom_region": mine}, profile)
        self.assertTrue(updated["auto_deafen"] is False)
        self.assertEqual(updated["mute_at_percent"], 67.5)
        # The capture box isn't taken from a level: its copy is from when it was saved
        # (or from another PC), and playing it put that old box back.
        self.assertEqual(updated["custom_region"], mine)
        profile["custom_region"]["left"] = 99
        self.assertEqual(updated["custom_region"]["left"], 500)

    def test_ocr_diagnostics_flag_missed_reads_and_show_raw_text(self) -> None:
        valid = screen_reader.ScreenReading(
            percent=47.5,
            raw_text=" 47.5% ",
            should_mute=False,
            is_playing=True,
            status_text="Watching",
            preview_image=None,
            scan_ms=12.4,
        )
        text, color = common.format_ocr_diagnostics(valid)
        self.assertIn("12 ms", text)
        self.assertIn("47.5%", text)
        self.assertEqual(color, common.COLORS["green"])

        missed = screen_reader.ScreenReading(
            percent=None,
            raw_text="garbled text",
            should_mute=False,
            is_playing=True,
            status_text="Watching",
            preview_image=None,
            scan_ms=8.1,
            consecutive_missed_reads=9,
        )
        text, color = common.format_ocr_diagnostics(missed)
        self.assertIn("9 consecutive scans", text)
        self.assertIn("garbled text", text)
        self.assertEqual(color, common.COLORS["red"])

        missed_menu = screen_reader.ScreenReading(
            percent=None,
            raw_text="",
            should_mute=False,
            is_playing=False,
            status_text="Watching • no % visible",
            preview_image=None,
            consecutive_missed_reads=10,
        )
        text, color = common.format_ocr_diagnostics(missed_menu)
        self.assertIn("10 consecutive scans", text)
        self.assertEqual(color, common.COLORS["amber"])

    def test_default_config_excludes_supabase_keys(self) -> None:
        self.assertNotIn("supabase_url", config.DEFAULT_CONFIG)
        self.assertNotIn("supabase_anon_key", config.DEFAULT_CONFIG)
        self.assertNotIn("session", config.DEFAULT_CONFIG)
        self.assertTrue(config.DEFAULT_CONFIG["level_label_enabled"])  # out of beta: on by default
        self.assertTrue(config.DEFAULT_CONFIG["level_auto_add"])
        self.assertIsNone(config.DEFAULT_CONFIG["level_label_region"])
        self.assertNotIn("level_detection_beta", config.DEFAULT_CONFIG)

    def test_load_config_drops_removed_level_guessing_keys(self) -> None:
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps({"level_detection_beta": True, "level_name_corrections": {"a": "b"}, "mute_at_percent": 61}),
                encoding="utf-8",
            )
            with patch.object(config, "config_path", return_value=path):
                loaded = config.load_config()
        self.assertNotIn("level_detection_beta", loaded)
        self.assertNotIn("level_name_corrections", loaded)
        self.assertEqual(loaded["mute_at_percent"], 61)

    def test_settings_read_source_picks_are_real_on_off_settings(self) -> None:
        import re

        html = (APP_DIR / "ui" / "index.html").read_text(encoding="utf-8")
        panel = html[html.index('id="src-panel"'):html.index("OCR &amp; screen capture")]
        picks = re.findall(r'data-source-key="([a-z_]+)" data-on="([a-z]+)" data-off="([a-z]+)"', panel)
        self.assertEqual(
            [k for k, _on, _off in picks],
            ["memory_read_percent", "memory_read_level_id", "memory_read_level_name",
             "memory_read_difficulty", "memory_read_stats", "memory_screen_fallback"],
        )
        for key, on, off in picks:
            self.assertIsInstance(config.DEFAULT_CONFIG[key], bool)
            self.assertIn(f'<option value="{on}">', panel)
            self.assertIn(f'<option value="{off}">', panel)
        with web_app() as (app, api):
            api.set_setting("memory_read_percent", True)           # locked: refused
            self.assertFalse(app.cfg["memory_read_percent"])
            app.cfg["memory_reading_accepted"] = True
            api.set_setting("memory_read_percent", True)            # "Game memory"
            self.assertTrue(app.cfg["memory_read_percent"])
            api.set_setting("memory_read_percent", False)           # "Screen (Windows OCR)"
            self.assertFalse(app.cfg["memory_read_percent"])

    def test_a_wrong_value_in_config_json_falls_back_to_its_default(self) -> None:
        import json
        import tempfile

        saved = {
            "selected_apps": 5, "discord_cooldown_ms": "x", "watch_enabled": "yes", "mute_at_percent": "62",
            "level_profiles": {
                "123": {"name": "Bloodbath", "attempts": "lots", "last_played": 1e309, "selected_apps": True,
                        "mute_at_percent": 70, "best_percent": "45.5"},
                "456": "not a level",
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(saved).replace("1e+309", "1e309"), encoding="utf-8")
            with patch.object(config, "config_path", return_value=path):
                loaded = config.load_config()
        self.assertEqual(loaded["selected_apps"], config.DEFAULT_CONFIG["selected_apps"])
        self.assertEqual(loaded["discord_cooldown_ms"], config.DEFAULT_CONFIG["discord_cooldown_ms"])
        self.assertEqual(loaded["watch_enabled"], config.DEFAULT_CONFIG["watch_enabled"])
        self.assertEqual(loaded["mute_at_percent"], 62.0)            # a number written as text is fine
        level = loaded["level_profiles"]["123"]                      # the level is kept...
        self.assertEqual((level["name"], level["mute_at_percent"], level["best_percent"]), ("Bloodbath", 70.0, 45.5))
        for junk in ("attempts", "last_played", "selected_apps"):    # ...without its junk values
            self.assertNotIn(junk, level)
        self.assertNotIn("456", loaded["level_profiles"])
        with web_app(loaded) as (_app, api):
            self.assertIn("cfg", api.get_state())                    # and GD Quiet opens

    def test_live_window_enumeration_runs(self) -> None:
        targets = window_audio.list_mute_targets(include_background_audio=True)
        self.assertIsInstance(targets, list)
        for t in targets:
            self.assertNotEqual(t.process_name, "geometrydash.exe")

    def test_compute_capture_rect_uses_top_10_percent(self) -> None:
        with patch.object(screen_reader, "find_window_client_rect", return_value=(100, 50, 1920, 1080)):
            rect, label = screen_reader.compute_capture_rect("auto_window", "geometrydash.exe", None)
            self.assertEqual(label, "geometrydash.exe")
            self.assertEqual(rect, {"left": 100, "top": 50, "width": 1920, "height": 129})

    def test_parse_percent_variants(self) -> None:
        self.assertEqual(screen_reader.parse_percent_from_text("50%"), 50.0)
        self.assertEqual(screen_reader.parse_percent_from_text("50.24%"), 50.24)
        self.assertEqual(screen_reader.parse_percent_from_text("490/0"), 49.0)
        self.assertEqual(screen_reader.parse_percent_from_text("1000/0"), 100.0)
        self.assertEqual(screen_reader.parse_percent_from_text("542%"), 54.2)
        self.assertEqual(screen_reader.parse_percent_from_text("O%"), 0.0)
        self.assertEqual(screen_reader.parse_percent_from_text("o%"), 0.0)
        self.assertEqual(screen_reader.parse_percent_from_text("00/0"), 0.0)
        self.assertIsNone(screen_reader.parse_percent_from_text("NO%"))
        self.assertIsNone(screen_reader.parse_percent_from_text("Attempt 42"))
        # A dropped point on a 4-digit reading must not lose the leading digit.
        self.assertEqual(screen_reader.parse_percent_from_text("1852%"), 18.52)
        # Letters OCR confuses with digits, inside a % reading.
        self.assertEqual(screen_reader.parse_percent_from_text("l2.5%"), 12.5)
        self.assertEqual(screen_reader.parse_percent_from_text("1O.25%"), 10.25)
        self.assertEqual(screen_reader.parse_percent_from_text("S.4%"), 5.4)
        self.assertEqual(screen_reader.parse_percent_from_text("12 . 42%"), 12.42)
        self.assertIsNone(screen_reader.parse_percent_from_text("BOSS%"))

    def test_parse_percent_uses_known_decimal_format(self) -> None:
        parse = screen_reader.parse_percent_from_text
        # The game shows 2 decimals: a reading without a point dropped it.
        self.assertEqual(parse("476%", decimal_places=2), 4.76)
        self.assertEqual(parse("1316%", decimal_places=2), 13.16)
        self.assertIsNone(parse("44%", decimal_places=2))  # too short to place the point
        self.assertEqual(parse("44%", decimal_places=1), 4.4)
        self.assertEqual(parse("100%", decimal_places=2), 100.0)
        self.assertEqual(parse("13.16%", decimal_places=2), 13.16)
        # Without a known format, the old reading is kept.
        self.assertEqual(parse("44%"), 44.0)
        # A '%' misread as "00" (seen with real Windows OCR), only once the format is known.
        self.assertEqual(parse("0.0000", decimal_places=2), 0.0)
        self.assertEqual(parse("12.3400", decimal_places=2), 12.34)
        self.assertIsNone(parse("0.0000"))
        self.assertIsNone(parse("12.34001", decimal_places=2))

    def test_ocr_learns_and_forgets_decimal_format(self) -> None:
        ocr = screen_reader.WinRtPercentOcr.__new__(screen_reader.WinRtPercentOcr)
        ocr.decimal_places = None
        ocr._seen_places = None
        ocr._seen_streak = 0
        ocr._no_decimal_streak = 0
        for text in ("1.02%", "1.05%", "1.09%", "1.12%"):
            ocr._note_decimals(text)
        self.assertIsNone(ocr.decimal_places)
        ocr._note_decimals("1.15%")
        self.assertEqual(ocr.decimal_places, 2)
        # One misread without a point doesn't forget the format...
        ocr._note_decimals("44%")
        self.assertEqual(ocr.decimal_places, 2)
        # ...but the player switching decimals off does.
        for _ in range(8):
            ocr._note_decimals("45%")
        self.assertIsNone(ocr.decimal_places)

    def test_level_name_from_eclipse_label_skips_stat_labels(self) -> None:
        extract = screen_reader.extract_level_name_from_label_text
        self.assertEqual(extract("Stereo Madness"), "Stereo Madness")
        self.assertEqual(extract("FPS: 240\nCPS: 4/9\nBloodbath by Riot\nAttempt 23\n12:41:07"), "Bloodbath by Riot")
        self.assertEqual(extract("Level: Deadlocked\nNoclip 98.5%"), "Deadlocked")
        self.assertEqual(extract("Testmode\nTime Machine"), "Time Machine")
        self.assertIsNone(extract("FPS 240\nAttempts: 12\n67%\n00:31"))
        self.assertIsNone(extract(""))

    def test_level_label_region_defaults_to_left_30_percent(self) -> None:
        with patch.object(screen_reader, "find_window_client_rect", return_value=(100, 50, 1920, 1080)):
            rect, _label = some(screen_reader.compute_region_rect(
                screen_reader.DEFAULT_LEVEL_LABEL_REGION, "geometrydash.exe"
            ))
        self.assertEqual(rect, {"left": 100, "top": 50, "width": 576, "height": 1080})

    def test_level_name_tracker_requires_stable_candidate_and_ignores_gaps(self) -> None:
        tracker = screen_reader.LevelNameTracker()
        self.assertIsNone(tracker.update("Stereo Madness"))
        self.assertEqual(tracker.update("stereo madness"), "stereo madness")
        self.assertIsNone(tracker.update("Stereo Madness"))
        # A missed OCR read mid-level must not re-trigger the same level.
        self.assertIsNone(tracker.update(None))
        self.assertIsNone(tracker.update("Stereo Madness"))
        # Close misreads count as the same level.
        self.assertIsNone(tracker.update("Stere0 Madnes"))
        self.assertIsNone(tracker.update("Stereo Madness"))
        # A different level needs 2 reads; switching back is reported again.
        self.assertIsNone(tracker.update("Deadlocked"))
        self.assertEqual(tracker.update("Deadlocked"), "Deadlocked")
        self.assertIsNone(tracker.update("Deadlocked"))
        self.assertIsNone(tracker.update("Deadlocked"))
        self.assertIsNone(tracker.update("Deadlocked"))
        self.assertIsNone(tracker.update("Stereo Madness"))
        self.assertEqual(tracker.update("Stereo Madness"), "Stereo Madness")
        tracker.reset()
        self.assertIsNone(tracker.update("Stereo Madness"))
        self.assertEqual(tracker.update("Stereo Madness"), "Stereo Madness")

    def test_level_name_tracker_tolerates_gaps_and_picks_common_spelling(self) -> None:
        tracker = screen_reader.LevelNameTracker()
        self.assertIsNone(tracker.update("clubstep sii@ttpos"))
        self.assertIsNone(tracker.update(None))
        self.assertIsNone(tracker.update("Attempt garbage"))
        reported = tracker.update("clubstep startpos")
        # 2 of the last 5 reads agree, so it's reported despite the gap.
        self.assertIn(reported, {"clubstep startpos", "clubstep sii@ttpos"})
        tracker.reset()
        tracker.update("clubstep startpos")
        tracker.update("clubstep sii@ttpos")
        self.assertIsNone(tracker.update("clubstep startpos"))

    def test_pick_level_name_from_real_eclipse_overlay(self) -> None:
        # OCR lines (text, left x) from a real 1920x1080 frame: Eclipse labels at x~11,
        # another mod's friend list at x~74, and the huge in-game "Attempt 180" text.
        line = screen_reader.OcrLine
        frame = [
            line("FPS: 240", 12),
            line("Attematq 4)", 10.5),
            line("-5\ufffd.550/0", 0),
            line("Best run: 57.914951150/0", 12),
            line("0/0/0 CPS", 11),
            line("clubstep startpos", 11.5),
            line("bread", 74.5),
            line("Cous", 74.5),
            line("LIVE", 200),
        ]
        self.assertEqual(screen_reader.pick_level_name(frame, align_tolerance=11.5), "clubstep startpos")
        # Name unreadable this frame: don't fall back to another overlay's text.
        without_name = [ln for ln in frame if ln.text != "clubstep startpos"]
        self.assertIsNone(screen_reader.pick_level_name(without_name, align_tolerance=11.5))
        # Garbled big "Attempt" text is a stat, not a level name.
        for garbled in ("At+emptl", "AtternpU", "Atiternp", "Atternat", "At+ernztl"):
            self.assertIsNone(
                screen_reader.pick_level_name([line("FPS: 240", 12), line(garbled, 10)], align_tolerance=11.5),
                garbled,
            )
        for stat in ("Bestrun;A7v91-95.159/6", "cess. 240", "o/o/o\ufffdpS", "O/O/OCPS", "From: 57%"):
            self.assertIsNone(screen_reader.extract_level_name_from_label_text(stat), stat)
        # A box drawn tightly around just the label has no stat lines to align to.
        self.assertEqual(screen_reader.pick_level_name([line("clubstep startpos", 3)]), "clubstep startpos")

    def test_ocr_misreads_snap_to_saved_level(self) -> None:
        saved = {
            "clubstepstartpos": {"name": "clubstep startpos"},
            "deadlocked": {"name": "Deadlocked"},
        }
        self.assertEqual(profiles.find_matching_profile(saved, "clubstep sii@ttpos"), "clubstepstartpos")
        self.assertEqual(profiles.find_matching_profile(saved, "c!ubstep startpos"), "clubstepstartpos")
        self.assertEqual(profiles.find_matching_profile(saved, "DEADLOCKED"), "deadlocked")
        self.assertIsNone(profiles.find_matching_profile(saved, "Bloodbath"))
        self.assertIsNone(profiles.find_matching_profile(saved, ""))

    def test_winrt_ocr_reads_level_name_from_stacked_eclipse_labels(self) -> None:
        ocr = screen_reader.WinRtPercentOcr()
        try:
            if not ocr.available():
                self.skipTest("Windows OCR engine unavailable")
            try:
                font = ImageFont.truetype("arialbd.ttf", 26)
            except OSError:
                self.skipTest("Arial Bold unavailable")
            img = Image.new("RGB", (576, 400), (40, 70, 160))
            draw = ImageDraw.Draw(img)
            for i, text in enumerate(["FPS: 240", "CPS: 4/9", "Stereo Madness", "Attempt 12"]):
                draw.text((12, 12 + i * 36), text, font=font, fill=(255, 255, 255), stroke_width=2, stroke_fill=(0, 0, 0))
            raw = ocr.recognize_lines(img.convert("RGBA"))
            self.assertGreaterEqual(raw.count("\n"), 2, raw)
            self.assertEqual(screen_reader.extract_level_name_from_label_text(raw), "Stereo Madness")
        finally:
            ocr.close()

    def test_winrt_ocr_reads_rendered_hud_percentages(self) -> None:
        ocr = screen_reader.WinRtPercentOcr()
        self.assertTrue(ocr.available())
        try:
            font = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 28)
            for label, expected in [("8%", 8.0), ("49%", 49.0), ("50.24%", 50.24), ("100%", 100.0)]:
                bg = Image.new("RGBA", (280, 75), (40, 140, 220, 255))
                d = ImageDraw.Draw(bg)
                d.rectangle([20, 10, 250, 65], fill=(20, 200, 90, 255))
                d.text(
                    (85, 16),
                    label,
                    font=font,
                    fill=(255, 255, 255, 255),
                    stroke_width=2,
                    stroke_fill=(0, 0, 0, 255),
                )
                pct, _raw = ocr.read_percent(bg)
                self.assertEqual(pct, expected)

            # Blank frames should short-circuit before hitting OCR
            blank = Image.new("RGB", (1920, 108), (20, 40, 80))
            self.assertEqual(screen_reader._prepare_ocr_gray(blank, luma_fallback=False), (None, None))

            # Wide 1080p top-10% strip (center, far-left, and colored HUD) + watcher ROI tracking
            watcher = screen_reader.ScreenPercentWatcher(lambda: {}, lambda _r: None)
            wide_cases = [
                ((920, 16), "54.32%", (255, 255, 255), 54.32),
                ((40, 16), "19%", (255, 255, 255), 19.0),
                ((920, 16), "61.50%", (255, 240, 90), 61.5),
            ]
            x_frac = None
            prefer_luma = False
            for pos, label, color, expected in wide_cases:
                strip = Image.new("RGB", (1920, 108), (30, 110, 200))
                d = ImageDraw.Draw(strip)
                d.text(pos, label, font=font, fill=color, stroke_width=2, stroke_fill=(0, 0, 0))
                pct, _txt, x_frac, prefer_luma = watcher._scan_image(
                    ocr,
                    strip,
                    auto_roi=True,
                    last_x_frac=x_frac,
                    prefer_luma=prefer_luma,
                )
                self.assertEqual(pct, expected)
        finally:
            ocr.close()

    def test_percent_debouncer_transitions(self) -> None:
        deb = screen_reader.PercentStateDebouncer(missing_timeout_s=0.6)
        # Smooth ramp across threshold mutes immediately
        self.assertEqual(deb.update(45.0, 50.0, True, now=1.0), (False, True))
        self.assertEqual(deb.update(50.2, 50.0, True, now=1.1), (True, True))
        # 0% death also needs 2 consecutive frames (avoids 1-frame OCR glitch)
        self.assertEqual(deb.update(0.0, 50.0, True, now=1.2), (True, True))
        self.assertEqual(deb.update(0.0, 50.0, True, now=1.25), (False, True))
        # Impossible jump from 0 -> 88 is confirmed on the next frame before muting
        self.assertEqual(deb.update(88.0, 50.0, True, now=1.3), (False, True))
        self.assertEqual(deb.update(88.1, 50.0, True, now=1.35), (True, True))
        self.assertEqual(deb.update(12.0, 50.0, True, now=1.4), (True, True))
        # Already muted, stays muted
        self.assertEqual(deb.update(60.0, 50.0, True, now=1.5), (True, True))
        self.assertEqual(deb.update(61.0, 50.0, True, now=1.6), (True, True))
        # A one-frame "100%" misread mid-run doesn't unmute
        self.assertEqual(deb.update(100.0, 50.0, True, now=1.62), (True, True))
        self.assertEqual(deb.update(61.1, 50.0, True, now=1.64), (True, True))
        # Reaching 100% (2 frames in a row) unmutes if enabled
        self.assertEqual(deb.update(100.0, 50.0, True, now=1.68), (True, True))
        self.assertEqual(deb.update(100.0, 50.0, True, now=1.7), (False, True))
        # Missing percent past timeout unmutes
        self.assertEqual(deb.update(62.0, 50.0, True, now=2.0), (True, True))
        self.assertEqual(deb.update(None, 50.0, True, now=2.2), (True, True))
        self.assertEqual(deb.update(None, 50.0, True, now=4.6), (False, False))

    def test_percent_debouncer_keeps_threshold_confirmation_across_brief_ocr_gap(self) -> None:
        deb = screen_reader.PercentStateDebouncer(missing_timeout_s=0.6)
        self.assertEqual(deb.update(49.0, 50.0, True, now=1.0), (False, True))
        # Above threshold mutes immediately now (1-frame)
        self.assertEqual(deb.update(51.0, 50.0, True, now=1.1), (True, True))
        self.assertEqual(deb.update(None, 50.0, True, now=1.2), (True, True))
        self.assertEqual(deb.update(76.0, 50.0, True, now=1.3), (True, True))

    def test_percent_debouncer_reports_unmuted_after_missing_timeout(self) -> None:
        deb = screen_reader.PercentStateDebouncer(missing_timeout_s=0.6)
        self.assertEqual(deb.update(49.0, 50.0, True, now=1.0), (False, True))
        # Above threshold mutes immediately now (1-frame)
        self.assertEqual(deb.update(51.0, 50.0, True, now=1.1), (True, True))
        self.assertEqual(deb.update(52.0, 50.0, True, now=1.2), (True, True))
        self.assertEqual(deb.update(None, 50.0, True, now=3.8), (False, False))

    def test_percent_debouncer_holds_mute_through_mid_run_ocr_gap(self) -> None:
        deb = screen_reader.PercentStateDebouncer(missing_timeout_s=0.35)
        self.assertEqual(deb.update(4.9, 5.0, True, now=1.0), (False, True))
        self.assertEqual(deb.update(5.02, 5.0, True, now=1.02), (True, True))
        # % unreadable for ~2s mid-run (seen in a real log): stay muted.
        self.assertEqual(deb.update(None, 5.0, True, now=2.2), (True, True))
        self.assertEqual(deb.update(None, 5.0, True, now=3.2), (True, True))
        self.assertEqual(deb.update(8.26, 5.0, True, now=3.3), (True, True))
        # Not muted: a missing % still clears quickly.
        deb.reset()
        self.assertEqual(deb.update(2.0, 5.0, True, now=1.0), (False, True))
        self.assertEqual(deb.update(None, 5.0, True, now=1.4), (False, False))

    def test_screen_test_session_records_milestones_and_finishes(self) -> None:
        sess = screen_reader.ScreenTestSession(duration_s=30.0)
        sess.start(now=100.0)
        self.assertTrue(sess.active)
        self.assertFalse(sess.record(0.0, now=101.0))
        self.assertFalse(sess.record(12.5, now=105.0))
        self.assertFalse(sess.record(12.8, now=105.2))
        self.assertFalse(sess.record(48.2, now=115.0))
        self.assertTrue(sess.record(50.0, now=130.5))
        self.assertFalse(sess.active)
        self.assertTrue(sess.completed)
        passed, headline, _detail = sess.summary()
        self.assertTrue(passed)
        self.assertIn("48.20%", headline)
        self.assertGreaterEqual(len(sess.milestones), 3)

    def test_death_after_passing_percent_always_undeafens(self) -> None:
        import time

        # 1. Passing threshold then dying to 0% unmutes immediately; missing-% past 0.35s also unmutes
        deb = screen_reader.PercentStateDebouncer()
        self.assertEqual(deb.update(48.0, 50.0, True, now=1.0), (False, True))
        self.assertEqual(deb.update(52.0, 50.0, True, now=1.1), (True, True))
        self.assertEqual(deb.update(0.0, 50.0, True, now=1.2), (True, True))
        self.assertEqual(deb.update(0.0, 50.0, True, now=1.25), (False, True))

        self.assertEqual(deb.update(49.0, 50.0, True, now=2.0), (False, True))
        self.assertEqual(deb.update(54.0, 50.0, True, now=2.1), (True, True))
        self.assertEqual(deb.update(None, 50.0, True, now=2.2), (True, True))
        self.assertEqual(deb.update(None, 50.0, True, now=4.7), (False, False))

        # 2. DiscordDeafenController enforces cooldown before toggling back to undeafen
        press_times: list[float] = []
        ctrl = discord_hotkey.DiscordDeafenController(toggle_cooldown_s=0.05)
        hk = {"modifiers": ["ctrl", "shift"], "vk": ord("D"), "label": "Ctrl + Shift + D"}
        with patch.object(discord_hotkey, "send_hotkey", side_effect=lambda _h: press_times.append(time.monotonic()) or True):
            ctrl.set_deafened(True, hk, True)
            self.assertTrue(ctrl.deafened_by_us)
            ctrl.set_deafened(False, hk, True)
            self.assertFalse(ctrl.deafened_by_us)
        self.assertEqual(len(press_times), 2)
        self.assertGreaterEqual(press_times[1] - press_times[0], 0.04)

    def test_discord_restore_uses_hotkey_that_deafened(self) -> None:
        original_hotkey = {"modifiers": ["ctrl", "shift"], "vk": ord("D"), "label": "Ctrl + Shift + D"}
        changed_hotkey = {"modifiers": ["alt"], "vk": ord("F"), "label": "Alt + F"}
        ctrl = discord_hotkey.DiscordDeafenController(toggle_cooldown_s=0)

        with patch.object(discord_hotkey, "send_hotkey", return_value=True) as mock_send:
            ctrl.set_deafened(True, original_hotkey, True)
            ctrl.set_deafened(False, changed_hotkey, True)

        self.assertEqual(mock_send.call_args_list[0].args[0], original_hotkey)
        self.assertEqual(mock_send.call_args_list[1].args[0], original_hotkey)
        self.assertFalse(ctrl.deafened_by_us)

    def test_discord_restore_uses_stored_hotkey_when_cleared_or_disabled(self) -> None:
        original_hotkey = {"modifiers": ["ctrl", "shift"], "vk": ord("D"), "label": "Ctrl + Shift + D"}
        ctrl = discord_hotkey.DiscordDeafenController(toggle_cooldown_s=0)

        with patch.object(discord_hotkey, "send_hotkey", return_value=True) as mock_send:
            ctrl.set_deafened(True, original_hotkey, True)
            ctrl.set_deafened(False, None, False)

        self.assertEqual(mock_send.call_args_list[1].args[0], original_hotkey)
        self.assertFalse(ctrl.deafened_by_us)

    def test_pass_percent_then_death_and_force_restore(self) -> None:
        hotkey = {"modifiers": ["ctrl", "shift"], "vk": ord("D"), "label": "Ctrl + Shift + D"}
        cfg = dict(config.DEFAULT_CONFIG, auto_deafen=True, deafen_hotkey=hotkey)
        with (
            patch("discord_hotkey.send_hotkey", return_value=True) as mock_hotkey,
            patch("window_audio.AudioUtilities.GetAllSessions", return_value=[]),
            web_app(cfg) as (app, api),
        ):
            app.discord_ctrl._toggle_cooldown_s = 0.02

            # Cross the threshold: Discord is deafened.
            app._on_screen_reading(reading(62.0, True))
            self.assertTrue(wait_until(lambda: app.discord_ctrl.deafened_by_us))

            # Die: undeafened via the serialized worker.
            app._on_screen_reading(reading(0.0, False))
            self.assertTrue(wait_until(lambda: not app.discord_ctrl.deafened_by_us))
            self.assertEqual(mock_hotkey.call_count, 2)

            # Pass again, then the "Unmute & undeafen all" failsafe.
            app._on_screen_reading(reading(75.0, True))
            self.assertTrue(wait_until(lambda: app.discord_ctrl.deafened_by_us))
            api.force_restore_all()
            self.assertTrue(wait_until(lambda: not app.discord_ctrl.deafened_by_us))
            self.assertEqual(mock_hotkey.call_count, 4)

            # Paused watching ignores a stale should_mute frame.
            api.set_setting("watch_enabled", False)
            app._on_screen_reading(reading(75.0, True))
            self.assertFalse(app.current_want_mute)

    def test_global_watch_toggle_hotkey(self) -> None:
        import threading

        triggered = threading.Event()

        watcher = discord_hotkey.GlobalHotkeyWatcher(on_trigger=triggered.set)
        hk = {"modifiers": ["ctrl", "shift", "alt"], "vk": 0x7A, "label": "Ctrl + Shift + Alt + F11"}
        try:
            ok, msg = watcher.set_hotkey(hk)
            self.assertTrue(ok, msg)
            self.assertEqual(msg, "Active (Global)")
            # Inject WM_HOTKEY directly into the registered thread message queue
            discord_hotkey.user32.PostThreadMessageW(watcher._thread_id, discord_hotkey.WM_HOTKEY, watcher.HOTKEY_ID, 0)
            self.assertTrue(triggered.wait(timeout=1.5))

            with patch.object(discord_hotkey.user32, "RegisterHotKey", return_value=0), patch.object(
                discord_hotkey.ctypes, "get_last_error", return_value=discord_hotkey.ERROR_HOTKEY_ALREADY_REGISTERED
            ):
                ok_conflict, msg_conflict = watcher.set_hotkey(hk)
                self.assertFalse(ok_conflict)
                self.assertEqual(msg_conflict, "In use by another app")
        finally:
            watcher.stop()

        with web_app() as (app, api):
            spec = {"modifiers": ["ctrl", "shift"], "vk": 0x78, "label": "Ctrl + Shift + F9"}
            with patch.object(app.global_hotkey, "set_hotkey", return_value=(True, "Active (Global)")):
                st = api.set_watch_hotkey(spec)
                self.assertEqual(st["cfg"]["watch_toggle_hotkey"]["label"], "Ctrl + Shift + F9")
                self.assertEqual(st["watch_hotkey_status"], "Active (Global)")
                app._on_global_watch_toggle()
                self.assertFalse(app.cfg["watch_enabled"])
                app._on_global_watch_toggle()
                self.assertTrue(app.cfg["watch_enabled"])
            with patch.object(app.global_hotkey, "set_hotkey", return_value=(False, "Inactive")):
                st = api.clear_watch_hotkey()
                self.assertIsNone(st["cfg"]["watch_toggle_hotkey"])
                self.assertEqual(st["watch_hotkey_status"], "Inactive")

    def test_audio_mute_chrome_multiple_sessions_same_pid_and_reenforce(self) -> None:
        tab1_manual = FakeSession("chrome.exe", 404, muted=1, instance_id="chrome-tab-1")
        tab2_active = FakeSession("chrome.exe", 404, muted=0, instance_id="chrome-tab-2")
        ctrl = window_audio.AudioMuteController()

        with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[tab1_manual, tab2_active]):
            ctrl.apply(["chrome.exe"], mute=True)
            self.assertEqual(tab1_manual.SimpleAudioVolume.muted, 1)
            self.assertEqual(tab2_active.SimpleAudioVolume.muted, 1)

        # Chrome spawns a 3rd audio stream mid-run under the same PID -> re-enforce catches it
        tab3_new = FakeSession("chrome.exe", 404, muted=0, instance_id="chrome-tab-3")
        with patch.object(
            window_audio.AudioUtilities, "GetAllSessions", return_value=[tab1_manual, tab2_active, tab3_new]
        ):
            ctrl.apply(["chrome.exe"], mute=True)
            self.assertEqual(tab3_new.SimpleAudioVolume.muted, 1)

            ctrl.apply(["chrome.exe"], mute=False)
            self.assertEqual(tab1_manual.SimpleAudioVolume.muted, 1)
            self.assertEqual(tab2_active.SimpleAudioVolume.muted, 0)
            self.assertEqual(tab3_new.SimpleAudioVolume.muted, 0)

    def test_debouncer_ignores_one_frame_dip_but_unmutes_at_0_and_2_frames(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        self.assertEqual(deb.update(48.0, 50.0, True, now=1.0), (False, True))
        self.assertEqual(deb.update(52.0, 50.0, True, now=1.1), (True, True))
        # Single-frame OCR dip from 52% -> 12% -> 53% must not blip audio unmuted
        self.assertEqual(deb.update(12.0, 50.0, True, now=1.15), (True, True))
        self.assertEqual(deb.update(53.0, 50.0, True, now=1.20), (True, True))
        # 2 consecutive frames < threshold unmute smoothly
        self.assertEqual(deb.update(14.0, 50.0, True, now=1.25), (True, True))
        self.assertEqual(deb.update(15.0, 50.0, True, now=1.30), (False, True))

    def test_debouncer_ignores_dropped_decimal_point_jump(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        # Real 4.3% then OCR misreads 4.4% as 44% for one frame: no mute.
        self.assertEqual(deb.update(4.3, 10.0, True, now=1.00), (False, True))
        self.assertEqual(deb.update(44.0, 10.0, True, now=1.02), (False, True))
        self.assertEqual(deb.update(4.5, 10.0, True, now=1.04), (False, True))
        self.assertFalse(deb.is_muted)
        # Normal crossing of the threshold still mutes on the first frame.
        self.assertEqual(deb.update(9.9, 10.0, True, now=1.06), (False, True))
        self.assertEqual(deb.update(10.1, 10.0, True, now=1.08), (True, True))

    def test_debouncer_unmutes_after_death_when_percent_reads_on_and_off(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        self.assertEqual(deb.update(29.9, 30.0, True, now=1.00), (False, True))
        self.assertEqual(deb.update(30.1, 30.0, True, now=1.02), (True, True))
        # Death: low, unreadable, low (seen with real Windows OCR).
        self.assertEqual(deb.update(0.6, 30.0, True, now=1.04), (True, True))
        self.assertEqual(deb.update(None, 30.0, True, now=1.06), (True, True))
        self.assertEqual(deb.update(1.2, 30.0, True, now=1.08), (False, True))

    def test_debouncer_confirms_real_jump_on_second_frame(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        # e.g. a new attempt from a start position: 3% -> 50% is real if it holds.
        self.assertEqual(deb.update(3.0, 10.0, True, now=1.00), (False, True))
        self.assertEqual(deb.update(50.0, 10.0, True, now=1.02), (False, True))
        self.assertEqual(deb.update(50.1, 10.0, True, now=1.04), (True, True))

    def test_debouncer_mutes_first_frame_without_recent_context(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        # No previous reading: mute straight away, as before.
        self.assertEqual(deb.update(44.0, 10.0, True, now=1.00), (True, True))
        deb.reset()
        # Previous reading is stale (>1s old): mute straight away.
        self.assertEqual(deb.update(4.0, 10.0, True, now=1.00), (False, True))
        self.assertEqual(deb.update(44.0, 10.0, True, now=2.50), (True, True))

    def test_updater_version_check_download_verify_and_script(self) -> None:
        import hashlib
        import io
        import json
        import tempfile

        self.assertTrue(updater.is_newer_version("v3.0.8", "3.0.7"))
        self.assertFalse(updater.is_newer_version("v3.0.7", "3.0.7"))
        self.assertFalse(updater.is_newer_version("3.0.6", "3.0.7"))
        self.assertTrue(updater.is_newer_version("v4.0.0-beta.1", "3.1.8"))
        self.assertTrue(updater.is_newer_version("v4.0.0-beta.2", "v4.0.0-beta.1"))
        self.assertTrue(updater.is_newer_version("v4.0.0", "v4.0.0-beta.1"))
        self.assertTrue(updater.is_newer_version("v4.0.0", "v4.0.0-beta.2"))
        self.assertFalse(updater.is_newer_version("v4.0.0-beta.1", "v4.0.0"))

        # Setup Wizard asset should be selected cleanly and marked as an installer
        only_setup = updater._select_exe_asset(
            [{"name": "GDQuiet-Setup.exe", "browser_download_url": "https://example.com/setup.exe"}]
        )
        self.assertEqual(some(only_setup)["name"], "GDQuiet-Setup.exe")
        chosen = updater._select_exe_asset(
            [
                {"name": "GDQuiet.exe", "browser_download_url": "https://example.com/GDQuiet.exe"},
                {"name": "GDQuiet-Setup.exe", "browser_download_url": "https://example.com/setup.exe"},
            ]
        )
        self.assertEqual(some(chosen)["name"], "GDQuiet-Setup.exe")

        payload = b"MZ" + b"\x90" * 512
        sha = hashlib.sha256(payload).hexdigest()
        release_json = json.dumps(
            {
                "tag_name": "v9.9.9",
                "html_url": "https://github.com/kodymcmonagle808-cmd/gdquiet/releases/tag/v9.9.9",
                "body": "Test release",
                "assets": [
                    {
                        "name": "GDQuiet-Setup.exe",
                        "browser_download_url": "https://github.com/kodymcmonagle808-cmd/gdquiet/releases/download/v9.9.9/GDQuiet-Setup.exe",
                        "size": len(payload),
                        "digest": f"sha256:{sha}",
                    }
                ],
            }
        ).encode("utf-8")

        class FakeResp(io.BytesIO):
            def __init__(self, data: bytes) -> None:
                super().__init__(data)
                self.headers = {"Content-Length": str(len(data))}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        with patch("urllib.request.urlopen", return_value=FakeResp(release_json)):
            info = updater.check_for_update(current_version="3.0.7")
        self.assertTrue(info.update_available)
        self.assertEqual(info.latest_version, "9.9.9")
        self.assertEqual(info.sha256, sha)
        self.assertTrue(info.is_installer)

        stable_release = {
            "tag_name": "v3.1.8",
            "html_url": "https://github.com/kodymcmonagle808-cmd/gdquiet/releases/tag/v3.1.8",
            "body": "Stable",
            "assets": [],
            "draft": False,
            "prerelease": False,
        }
        beta_release = {
            "tag_name": "v4.0.0-beta.1",
            "html_url": "https://github.com/kodymcmonagle808-cmd/gdquiet/releases/tag/v4.0.0-beta.1",
            "body": "Beta",
            "assets": json.loads(release_json)["assets"],
            "draft": False,
            "prerelease": True,
        }
        with patch("urllib.request.urlopen", return_value=FakeResp(json.dumps([beta_release, stable_release]).encode())):
            beta_info = updater.check_for_update(current_version="3.1.8", include_prereleases=True)
        self.assertEqual(beta_info.latest_version, "4.0.0-beta.1")
        self.assertTrue(beta_info.update_available)

        with tempfile.TemporaryDirectory() as tmp:
            target_exe = Path(tmp) / "GDQuiet.exe"
            with patch("urllib.request.urlopen", return_value=FakeResp(payload)):
                staged = updater.download_update(info, target_exe)
            try:
                self.assertTrue(staged.is_file())
                self.assertEqual(staged.name, "GDQuiet-Setup-9.9.9.exe")
                self.assertEqual(staged.read_bytes(), payload)

                bad_info = updater.UpdateInfo(
                    current_version=info.current_version,
                    latest_version=info.latest_version,
                    tag_name=info.tag_name,
                    update_available=True,
                    download_url=info.download_url,
                    release_url=info.release_url,
                    asset_name=info.asset_name,
                    size_bytes=len(payload),
                    sha256="0" * 64,
                    release_notes="",
                    is_installer=True,
                )
                with patch("urllib.request.urlopen", return_value=FakeResp(payload)):
                    with self.assertRaises(updater.UpdateError):
                        updater.download_update(bad_info, target_exe)

                with patch("subprocess.Popen") as mock_popen:
                    script_path = updater.launch_update_swap_and_restart(
                        staged, target_exe, current_pid=99999, is_installer=True
                    )
                    mock_popen.assert_called_once()
                    popen_cmd = mock_popen.call_args.args[0]
                    self.assertEqual(popen_cmd[0], "powershell.exe")
                    self.assertTrue(script_path.is_file())
                    self.assertEqual(script_path.suffix, ".ps1")
                    script_text = script_path.read_text(encoding="utf-8")
                    self.assertIn("Start-Process", script_text)
                    self.assertIn("-WindowStyle Normal -Wait", script_text)
                    script_path.unlink(missing_ok=True)
            finally:
                staged.unlink(missing_ok=True)

            stale = target_exe.with_name(".GDQuiet.exe.3.0.7.update")
            stale.write_bytes(b"stale")
            updater.cleanup_stale_update_files(target_exe)
            self.assertFalse(stale.exists())

    def test_region_presets_and_capture_coords(self) -> None:
        with web_app() as (app, api):
            st = api.set_region_preset("Top Left")
            self.assertEqual(st["cfg"]["watch_mode"], "custom_region")
            self.assertEqual(st["region_description"], "Preset: Top Left")
            with patch.object(screen_reader, "find_window_client_rect", return_value=(100, 50, 1000, 500)):
                rect, _label = screen_reader.compute_capture_rect(
                    st["cfg"]["watch_mode"], st["cfg"]["target_process"], st["cfg"]["custom_region"]
                )
            self.assertEqual(rect, {"left": 100, "top": 50, "width": 280, "height": 55})
            st = api.set_region_preset("auto")
            self.assertEqual(st["cfg"]["watch_mode"], "auto_window")

    def test_update_banner_shows_and_dismisses(self) -> None:
        import web_ui

        info1 = updater.UpdateInfo(
            current_version="3.0.8",
            latest_version="9.9.9",
            tag_name="v9.9.9",
            update_available=True,
            download_url="https://example.com/GDQuiet-Setup.exe",
            release_url="https://example.com",
            asset_name="GDQuiet-Setup.exe",
            size_bytes=1024,
            sha256="a" * 64,
            release_notes="### What's New\n- Thing",
        )
        info2 = updater.UpdateInfo(**{**info1.__dict__, "latest_version": "9.9.10", "tag_name": "v9.9.10"})
        with web_app() as (app, api):
            self.assertFalse(api.get_state()["show_update_banner"])
            with (
                patch("app_updates.check_for_update", return_value=info1),
                patch.object(app, "_refresh_latest_stable_locked"),
            ):
                app._check_updates_sync(silent=True)
            st = api.get_state()
            self.assertTrue(st["show_update_banner"])
            self.assertEqual(st["pending_update"]["latest_version"], "9.9.9")
            self.assertEqual(st["update_btn_text"], "Install v9.9.9 update")

            st = api.dismiss_update_banner()
            self.assertFalse(st["show_update_banner"])
            # Same version stays dismissed after a background re-check.
            with (
                patch("app_updates.check_for_update", return_value=info1),
                patch.object(app, "_refresh_latest_stable_locked"),
            ):
                app._check_updates_sync(silent=True)
            self.assertFalse(api.get_state()["show_update_banner"])
            # A newer version shows it again.
            with (
                patch("app_updates.check_for_update", return_value=info2),
                patch.object(app, "_refresh_latest_stable_locked"),
            ):
                app._check_updates_sync(silent=True)
            st = api.get_state()
            self.assertTrue(st["show_update_banner"])
            self.assertEqual(st["pending_update"]["latest_version"], "9.9.10")

    def test_logo_icon_and_ui_assets_exist(self) -> None:
        from PIL import Image

        repo_root = Path(__file__).resolve().parent.parent
        logo_path = repo_root / "logo.png"
        ico_path = repo_root / "app" / "assets" / "gdquiet.ico"
        self.assertTrue(logo_path.is_file())
        self.assertTrue(ico_path.is_file())
        with Image.open(logo_path) as im:
            self.assertEqual(im.size, (256, 256))
            self.assertEqual(im.mode, "RGBA")
        for rel in ("ui/index.html", "ui/app.js", "ui/styles.css", "assets/gdquiet.ico"):
            self.assertTrue(common._resource_path(rel).is_file(), rel)
        self.assertTrue(common._resource_path("logo.png").is_file())

    def test_audio_restore_and_expanded_terms(self) -> None:
        fake_session = FakeSession("spotify.exe", 111, muted=0, instance_id="inst1")
        ctrl = window_audio.AudioMuteController()
        with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[fake_session]):
            ctrl.apply(["spotify.exe"], True)
            self.assertEqual(fake_session.SimpleAudioVolume.muted, 1)
            self.assertTrue(ctrl.is_muted)
            ctrl.restore()
            self.assertEqual(fake_session.SimpleAudioVolume.muted, 0)
            self.assertFalse(ctrl.is_muted)

        terms_path = Path(__file__).resolve().parent.parent / "installer" / "TERMS.txt"
        self.assertTrue(terms_path.is_file())
        terms_text = terms_path.read_text(encoding="utf-8")
        self.assertGreater(len(terms_text), 3000)

    def test_audio_restore_keeps_tracking_when_session_enumeration_fails(self) -> None:
        fake_session = FakeSession("spotify.exe", 111, muted=0, instance_id="inst1")
        ctrl = window_audio.AudioMuteController()
        with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[fake_session]):
            ctrl.apply(["spotify.exe"], True)
        with patch.object(
            window_audio.AudioUtilities,
            "GetAllSessions",
            side_effect=[RuntimeError("WASAPI unavailable"), [fake_session]],
        ):
            ctrl.restore()
            self.assertEqual(fake_session.SimpleAudioVolume.muted, 1)
            self.assertTrue(ctrl.is_muted)
            ctrl.restore()
            self.assertEqual(fake_session.SimpleAudioVolume.muted, 0)
            self.assertFalse(ctrl.is_muted)

    def test_audio_restore_keeps_tracking_when_session_unmute_fails(self) -> None:
        fake_session = FakeSession("spotify.exe", 111, muted=0, instance_id="inst1")
        ctrl = window_audio.AudioMuteController()
        with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[fake_session]):
            ctrl.apply(["spotify.exe"], True)

        attempts = 0

        def fail_first_unmute(value: int, _guid: object) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("WASAPI temporarily unavailable")
            fake_session.SimpleAudioVolume.muted = value

        with (
            patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[fake_session]),
            patch.object(fake_session.SimpleAudioVolume, "SetMute", side_effect=fail_first_unmute),
        ):
            ctrl.restore()
            self.assertEqual(fake_session.SimpleAudioVolume.muted, 1)
            self.assertTrue(ctrl.is_muted)
            ctrl.restore()
            self.assertEqual(fake_session.SimpleAudioVolume.muted, 0)
            self.assertFalse(ctrl.is_muted)

    def test_audio_restore_forgets_sessions_of_closed_apps(self) -> None:
        fake_session = FakeSession("spotify.exe", 111, muted=0, instance_id="inst1")
        ctrl = window_audio.AudioMuteController()
        with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[fake_session]):
            ctrl.apply(["spotify.exe"], True)
        self.assertTrue(ctrl.has_active_effect)
        # Spotify exits while muted: its session disappears from the list.
        with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[]):
            ctrl.restore()
        self.assertFalse(ctrl.has_active_effect)
        self.assertFalse(ctrl.is_muted)

    def test_audio_restore_keeps_unseen_session_if_listing_was_partial_and_pid_alive(self) -> None:
        fake_session = FakeSession("spotify.exe", 111, muted=0, instance_id="inst1")
        ctrl = window_audio.AudioMuteController()
        with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[fake_session]):
            ctrl.apply(["spotify.exe"], True)

        class BrokenSession:
            @property
            def Process(self):  # noqa: N802 (pycaw attribute name)
                raise RuntimeError("process query failed")

        with (
            patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[BrokenSession()]),
            patch.object(window_audio.psutil, "pid_exists", return_value=True),
        ):
            ctrl.restore()
        # We couldn't identify every session and the app is still running, so keep tracking it.
        self.assertTrue(ctrl.is_muted)
        with (
            patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[BrokenSession()]),
            patch.object(window_audio.psutil, "pid_exists", return_value=False),
        ):
            ctrl.restore()
        self.assertFalse(ctrl.is_muted)

    def test_apply_worker_retries_failed_audio_restore(self) -> None:
        class FakeAudioController:
            def __init__(self) -> None:
                self.attempts = 0
                self.is_muted = True
                self.is_ducking = False

            @property
            def has_active_effect(self) -> bool:
                return self.is_muted

            def restore(self) -> None:
                self.attempts += 1
                if self.attempts >= 2:
                    self.is_muted = False

            def apply(self, *_a, **_k) -> None:
                pass

            def set_duck_volume(self, *_a, **_k) -> None:
                pass

        with web_app() as (app, _api):
            audio = FakeAudioController()
            app.audio_ctrl = fake(audio)
            app._apply_mute_state(False)
            self.assertTrue(wait_until(lambda: not audio.is_muted))
            self.assertEqual(audio.attempts, 2)

    def test_web_ui_has_no_presets_and_wires_actions(self) -> None:
        import web_ui

        repo_root = Path(__file__).resolve().parent.parent
        html = (repo_root / "app" / "ui" / "index.html").read_text(encoding="utf-8")
        js = "\n".join(p.read_text(encoding="utf-8") for p in sorted((repo_root / "app" / "ui").glob("app*.js")))

        # Ensure mockup preset values were removed from the HTML/JS templates
        for preset_marker in (
            "@Jacob",
            "Extreme Demon Gacha",
            "GEODE PRE-BUILD",
            "Kody McMonagle",
            "4 apps selected",
            "59% THRESHOLD",
            "v4.0.0",
        ):
            self.assertNotIn(preset_marker, html)
            self.assertNotIn(preset_marker, js)

        with (
            patch.object(web_ui, "load_config", return_value=dict(config.DEFAULT_CONFIG)),
            patch.object(web_ui, "save_config"),
            patch.object(web_ui, "list_mute_targets", return_value=[]),
            patch.object(web_ui, "list_open_window_processes", return_value=["geometrydash.exe"]),
            patch.object(web_ui, "ScreenPercentWatcher") as mock_watcher,
        ):
            app = web_ui.GDQuietWebApp()
            try:
                mock_watcher.return_value.start.assert_called_once()
                api = web_ui.WebApi(app)
                st = api.get_state()
                self.assertEqual(st["cfg"]["mute_at_percent"], 50.0)
                self.assertEqual(st["cfg"]["selected_apps"], [])
                self.assertIsNone(st["cfg"]["deafen_hotkey"])
                self.assertIsNone(st["cfg"]["watch_toggle_hotkey"])
                self.assertEqual(st["app_version"], updater.APP_VERSION)

                st = api.set_threshold(72)
                self.assertEqual(st["cfg"]["mute_at_percent"], 72.0)

                st = api.toggle_app("discord.exe")
                self.assertEqual(st["cfg"]["selected_apps"], ["discord.exe"])

                st = api.set_region_preset("Top Left")
                self.assertEqual(st["cfg"]["watch_mode"], "custom_region")
                self.assertEqual(st["region_description"], "Preset: Top Left")

                st = api.toggle_screen_test()
                self.assertTrue(st["test"]["active"])
                st = api.toggle_screen_test()
                self.assertFalse(st["test"]["active"])
                self.assertTrue(st["test"]["completed"])

                st = api.reset_defaults()
                self.assertEqual(st["cfg"]["mute_at_percent"], config.DEFAULT_CONFIG["mute_at_percent"])
                self.assertEqual(st["cfg"]["selected_apps"], [])
            finally:
                app._cleanup_sync()

    def test_web_ui_eclipse_level_label_loads_profiles_and_account_state(self) -> None:
        import web_ui

        with (
            patch.object(web_ui, "load_config", return_value=dict(config.DEFAULT_CONFIG, level_label_enabled=False, level_auto_add=False)),
            patch.object(web_ui, "save_config"),
            patch.object(web_ui, "list_mute_targets", return_value=[]),
            patch.object(web_ui, "list_open_window_processes", return_value=["geometrydash.exe"]),
            patch.object(web_ui, "ScreenPercentWatcher"),
            patch.object(web_ui.DiscordAuth, "load"),
        ):
            app = web_ui.GDQuietWebApp()
            try:
                api = web_ui.WebApi(app)
                st = api.get_state()
                self.assertIn(st["account"]["status"], {"signed_out", "signed_in"})
                self.assertEqual(st["level_detection_status"], "Level label reading is off")

                def reading(name: str | None, raw: str = "") -> screen_reader.ScreenReading:
                    return screen_reader.ScreenReading(
                        percent=3.0,
                        raw_text="3%",
                        should_mute=False,
                        is_playing=True,
                        status_text="",
                        preview_image=None,
                        level_name_candidate=name,
                        level_label_raw=raw,
                    )

                # Ignored while the feature is off.
                app._on_screen_reading(reading("Stereo Madness"))
                self.assertEqual(app._active_level_key, "")

                api.set_setting("level_label_enabled", True)
                # Auto-add is off: an unknown level is shown but not saved.
                app._on_screen_reading(reading("Stereo Madness", "FPS 240\nStereo Madness"))
                st = api.get_state()
                self.assertEqual(st["level_label"]["active_level"], "Stereo Madness")
                self.assertIn("Stereo Madness", st["level_label"]["last_raw"])
                self.assertEqual(st["cfg"]["level_profiles"], {})

                api.add_level("Stereo Madness", 40)
                api.add_level("Deadlocked", 80)
                app._on_screen_reading(reading("Deadlocked"))
                api.save_setup()
                app._on_screen_reading(reading("Stereo Madness"))
                self.assertEqual(api.get_state()["cfg"]["mute_at_percent"], 40.0)
                app._on_screen_reading(reading("Deadlocked"))
                self.assertEqual(api.get_state()["cfg"]["mute_at_percent"], 80.0)

                # The label box is stored separately from the % region.
                app.cfg["level_label_region"] = {"kind": "window_rel", "rx": 0.01, "ry": 0.4, "rw": 0.2, "rh": 0.05}
                st = api.get_state()
                self.assertEqual(st["level_label"]["region_description"], "Custom box (also checks above and below it)")
                self.assertEqual(st["cfg"]["watch_mode"], "auto_window")
                st = api.reset_level_region()
                self.assertIsNone(st["cfg"]["level_label_region"])

                # Levels page: add a level by name, OCR misreads snap to it.
                st = api.add_level("clubstep startpos", "62")
                row = next(r for r in st["levels"] if r["key"] == "clubstepstartpos")
                self.assertEqual(row["threshold"], 62.0)
                self.assertTrue(row["enabled"])
                app._on_screen_reading(reading("clubstep sii@ttpos"))
                st = api.get_state()
                self.assertEqual(st["level_label"]["active_level"], "clubstep startpos")
                self.assertEqual(st["cfg"]["mute_at_percent"], 62.0)
                self.assertNotIn("clubstepsiiattpos", st["cfg"]["level_profiles"])

                # Switched-off levels are recognised but don't change settings.
                api.set_level_enabled("deadlocked", False)
                api.set_threshold(33)
                app._on_screen_reading(reading("Deadlocked"))
                st = api.get_state()
                self.assertEqual(st["level_label"]["active_level"], "Deadlocked")
                self.assertEqual(st["cfg"]["mute_at_percent"], 33.0)
                api.save_setup()
                self.assertFalse(api.get_state()["cfg"]["level_profiles"]["deadlocked"]["enabled"])
                st = api.set_level_enabled("deadlocked", True)
                self.assertEqual(st["cfg"]["mute_at_percent"], 33.0)

                st = api.set_level_threshold("clubstepstartpos", 70)
                self.assertEqual(st["cfg"]["level_profiles"]["clubstepstartpos"]["mute_at_percent"], 70.0)
                st = api.delete_level("deadlocked")
                self.assertNotIn("deadlocked", st["cfg"]["level_profiles"])
                self.assertEqual(st["level_label"]["active_level"], "")
                st = api.add_level("   ")
                self.assertEqual(st["footer_message"], "Type a level name first.")

                # The beta channel is open again.
                with patch.object(app, "_check_updates_sync"):
                    st = api.set_setting("beta_updates", True)
                self.assertTrue(st["cfg"]["beta_updates"])
                self.assertIn("Beta updates are on", st["beta_updates_notice"])
            finally:
                app._cleanup_sync()

    def test_level_scanner_runs_while_muting_is_paused_and_skips_covered_game(self) -> None:
        import threading
        import time

        results: list[tuple] = []
        got = threading.Event()

        def on_level(candidate, raw, error, status="ok"):
            results.append((candidate, raw, error, status))
            if len(results) >= 3:
                got.set()

        cfg = {"watch_enabled": False, "level_label_enabled": True, "target_process": "geometrydash.exe"}
        watcher = screen_reader.ScreenPercentWatcher(
            get_settings=lambda: cfg, on_reading=lambda _r: None, on_level_result=on_level
        )
        scans = iter(
            [
                ("clubstep startpos", "clubstep startpos", "ok"),
                (None, None, "covered"),
                ("clubstep startpos", "clubstep startpos", "ok"),
            ]
        )

        class FakeMss:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        with (
            patch.object(screen_reader.mss, "MSS", FakeMss),
            patch.object(
                screen_reader.ScreenPercentWatcher,
                "_scan_level_label",
                staticmethod(lambda *_a: next(scans, (None, None, "no_window"))),
            ),
            patch.object(screen_reader.ScreenPercentWatcher, "_run", lambda self: None),
        ):
            orig_wait = watcher._stop.wait
            watcher._stop.wait = fake(lambda t=None: orig_wait(0.01))
            watcher.start()
            try:
                self.assertTrue(got.wait(5.0))
            finally:
                watcher.stop()
                time.sleep(0.05)
        statuses = [r[3] for r in results[:3]]
        self.assertEqual(statuses, ["ok", "covered", "ok"])
        # The covered scan didn't break the run: the second good read reports the level.
        self.assertIsNone(results[0][0])
        self.assertEqual(results[2][0], "clubstep startpos")

    def test_scan_level_label_refuses_covered_game_window(self) -> None:
        rect = {"left": 0, "top": 0, "width": 200, "height": 40}
        with (
            patch.object(screen_reader, "compute_region_rect", return_value=(rect, "geometrydash.exe")),
            patch.object(screen_reader, "region_shows_process", return_value=False),
        ):
            name, raw, status = screen_reader.ScreenPercentWatcher._scan_level_label(
                fake(None), fake(None), None, "geometrydash.exe"
            )
        self.assertEqual((name, raw, status), (None, None, "covered"))
        with patch.object(screen_reader, "compute_region_rect", return_value=(None, "Waiting")):
            self.assertEqual(
                screen_reader.ScreenPercentWatcher._scan_level_label(fake(None), fake(None), None, "geometrydash.exe"),
                (None, None, "no_window"),
            )

    def test_web_ui_level_detection_status_and_test_button(self) -> None:
        import web_ui
        from PIL import Image as PILImage

        cfg = dict(config.DEFAULT_CONFIG)
        cfg["watch_enabled"] = False
        cfg["level_label_enabled"] = True
        with (
            patch.object(web_ui, "load_config", return_value=cfg),
            patch.object(web_ui, "save_config"),
            patch.object(web_ui, "list_mute_targets", return_value=[]),
            patch.object(web_ui, "list_open_window_processes", return_value=["geometrydash.exe"]),
            patch.object(web_ui, "ScreenPercentWatcher"),
            patch.object(web_ui.DiscordAuth, "load"),
        ):
            app = web_ui.GDQuietWebApp()
            try:
                api = web_ui.WebApi(app)
                api.add_level("clubstep startpos", 70)

                # Results from the label thread load profiles even with muting paused.
                app._on_level_result(None, None, None, "no_window")
                self.assertEqual(api.get_state()["level_label"]["scan_status"], "Waiting for Geometry Dash to open")
                app._on_level_result(None, None, None, "covered")
                self.assertIn("covering Geometry Dash", api.get_state()["level_label"]["scan_status"])
                app._on_level_result("slubStep Startpos", "slubStep Startpos", None, "ok")
                st = api.get_state()
                self.assertEqual(st["level_label"]["active_level"], "clubstep startpos")
                self.assertEqual(st["cfg"]["mute_at_percent"], 70.0)
                # The level is switched on, so detecting it turned watching back on.
                self.assertTrue(st["cfg"]["watch_enabled"])
                self.assertNotIn("muting is paused", st["level_label"]["scan_status"])

                img =PILImage.new("RGB", (271, 61), (20, 120, 40))
                with patch.object(
                    web_ui,
                    "probe_level_label",
                    return_value=screen_reader.LevelLabelProbe("c!ubstep startpos", "c!ubstep startpos", img),
                ):
                    st = api.test_level_detection()
                test = st["level_label"]["test"]
                self.assertTrue(test["ok"])
                self.assertEqual(test["matched_name"], "clubstep startpos")
                self.assertTrue(test["matched_enabled"])
                self.assertTrue(test["preview"].startswith("data:image/png;base64,"))

                with patch.object(
                    web_ui,
                    "probe_level_label",
                    return_value=screen_reader.LevelLabelProbe(None, "", None, "Another window is covering Geometry Dash"),
                ):
                    st = api.test_level_detection()
                self.assertFalse(st["level_label"]["test"]["ok"])
                self.assertIn("covering", st["level_label"]["test"]["problem"])
            finally:
                app._cleanup_sync()

    def test_level_id_parsing_from_eclipse_label(self) -> None:
        split = screen_reader.split_level_id
        self.assertEqual(split("clubstep startpos (12345678)"), ("clubstep startpos", "12345678"))
        # OCR reading 1 as I/l and dropping the opening bracket.
        self.assertEqual(split("clubstep startpos (I2345678)"), ("clubstep startpos", "12345678"))
        self.assertEqual(split("clubstep startpos 12345678)"), ("clubstep startpos", "12345678"))
        self.assertEqual(split("Sky (00123)"), ("Sky", "123"))
        # A number that's part of the name isn't an ID.
        self.assertEqual(split("Bloodbath 2"), ("Bloodbath 2", None))
        self.assertEqual(split("clubstep startpos"), ("clubstep startpos", None))

        pick = screen_reader.extract_level_name_from_label_text
        # Short names with long IDs must not be mistaken for stats.
        self.assertEqual(pick("FPS: 240\nSky (98765432)"), "Sky (98765432)")
        self.assertEqual(pick("0/0/0 CPS\nclubstep startpos (128)"), "clubstep startpos (128)")
        # A lone short bracketed number is noise.
        self.assertIsNone(pick("(2)"))

        same = screen_reader.same_level_label
        self.assertTrue(same("Startpos (111)", "c!ubstep (111)"))  # same ID, name ignored
        self.assertFalse(same("clubstep startpos (111)", "clubstep startpos (222)"))  # same name, different ID
        self.assertTrue(same("clubstep startpos", "clubstep sii@ttpos"))  # no IDs: names

    def test_level_id_profiles_match_by_id_only(self) -> None:
        saved = {
            "id:111": {"name": "clubstep startpos", "level_id": "111"},
            "id:222": {"name": "clubstep startpos", "level_id": "222"},
            "deadlocked": {"name": "Deadlocked"},
        }
        find = profiles.find_matching_profile
        self.assertEqual(find(saved, "clubstep startpos (222)"), "id:222")
        self.assertEqual(find(saved, "totally misread name (111)"), "id:111")
        # Unknown ID: never fall back to a same-named level.
        self.assertIsNone(find(saved, "clubstep startpos (333)"))
        self.assertIsNone(find(saved, "Deadlocked (444)"))
        # Name-only labels still match by name.
        self.assertEqual(find(saved, "DEADLOCKED"), "deadlocked")
        self.assertEqual(profiles.level_key("x", "00123"), "id:123")
        self.assertEqual(profiles.level_key("Stereo Madness", None), "stereomadness")

    def test_web_ui_levels_with_same_name_are_kept_apart_by_id(self) -> None:
        import web_ui

        cfg = dict(config.DEFAULT_CONFIG)
        cfg["level_label_enabled"] = True
        with (
            patch.object(web_ui, "load_config", return_value=cfg),
            patch.object(web_ui, "save_config"),
            patch.object(web_ui, "list_mute_targets", return_value=[]),
            patch.object(web_ui, "list_open_window_processes", return_value=["geometrydash.exe"]),
            patch.object(web_ui, "ScreenPercentWatcher"),
            patch.object(web_ui.DiscordAuth, "load"),
        ):
            app = web_ui.GDQuietWebApp()
            try:
                api = web_ui.WebApi(app)
                api.add_level("clubstep startpos", 60, "111")
                st = api.add_level("clubstep startpos", 85, "222")
                rows = {r["key"]: r for r in st["levels"]}
                self.assertEqual(set(rows), {"id:111", "id:222"})
                self.assertEqual(rows["id:222"]["level_id"], "222")
                self.assertEqual(rows["id:222"]["name"], "clubstep startpos")
                # "Name (ID)" typed in the name box works too.
                st = api.add_level("Sky (98765432)", 40)
                self.assertIn("id:98765432", st["cfg"]["level_profiles"])
                st = api.add_level("Sky", 40, "12ab")
                self.assertEqual(st["footer_message"], "The level ID can only contain numbers.")

                app._on_level_result("clubstep startpos (222)", "clubstep startpos (222)", None, "ok")
                st = api.get_state()
                self.assertEqual(st["level_label"]["active_level"], "clubstep startpos (222)")
                self.assertEqual(st["cfg"]["mute_at_percent"], 85.0)
                app._on_level_result("clubstep startpos (111)", "clubstep startpos (111)", None, "ok")
                self.assertEqual(api.get_state()["cfg"]["mute_at_percent"], 60.0)

                # A new ID with a known name becomes its own level, keyed by ID (auto-add on).
                api.set_setting("level_auto_add", True)
                app._on_level_result("not saved (444)", "", None, "ok")
                api.set_threshold(33)  # not on a saved level: only the overall % changes
                app._on_level_result("clubstep startpos (333)", "clubstep startpos (333)", None, "ok")
                st = api.get_state()
                added = st["cfg"]["level_profiles"]["id:333"]
                self.assertEqual((added["name"], added["level_id"]), ("clubstep startpos", "333"))
                self.assertFalse(added["enabled"])
                self.assertIsNone(added["mute_at_percent"])
                self.assertEqual(st["cfg"]["mute_at_percent"], 33.0)
                self.assertEqual(st["cfg"]["level_profiles"]["id:111"]["mute_at_percent"], 60.0)

                # Saving keeps the clean name and the ID.
                api.save_setup()
                saved = api.get_state()["cfg"]["level_profiles"]["id:333"]
                self.assertEqual((saved["name"], saved["level_id"], saved["mute_at_percent"]), ("clubstep startpos", "333", 33.0))
            finally:
                app._cleanup_sync()

    def test_web_ui_enabled_level_turns_watching_on_and_auto_add(self) -> None:
        import web_ui

        cfg = dict(config.DEFAULT_CONFIG)
        cfg["level_label_enabled"] = True
        cfg["level_auto_add"] = False
        cfg["watch_enabled"] = False
        cfg["mute_at_percent"] = 50.0
        with (
            patch.object(web_ui, "load_config", return_value=cfg),
            patch.object(web_ui, "save_config"),
            patch.object(web_ui, "list_mute_targets", return_value=[]),
            patch.object(web_ui, "list_open_window_processes", return_value=["geometrydash.exe"]),
            patch.object(web_ui, "ScreenPercentWatcher"),
            patch.object(web_ui.DiscordAuth, "load"),
        ):
            app = web_ui.GDQuietWebApp()
            try:
                api = web_ui.WebApi(app)
                api.add_level("clubstep startpos", 72, "12345556")
                api.set_level_enabled("id:12345556", False)

                # Matched but switched off: watching stays paused, % unchanged.
                app._on_level_result("clubstep startpos (12345556)", "", None, "ok")
                st = api.get_state()
                self.assertFalse(st["cfg"]["watch_enabled"])
                self.assertEqual(st["cfg"]["mute_at_percent"], 50.0)

                # Switching on the level you're playing starts watching with its %.
                st = api.set_level_enabled("id:12345556", True)
                self.assertTrue(st["cfg"]["watch_enabled"])
                self.assertEqual(st["cfg"]["mute_at_percent"], 72.0)

                # Detecting a switched-on level by ID turns watching on.
                api.set_setting("watch_enabled", False)
                app._on_level_result("something else (999)", "", None, "ok")
                api.set_threshold(10)  # not on a saved level: only the overall % changes
                app._on_level_result("misread name (12345556)", "", None, "ok")
                st = api.get_state()
                self.assertTrue(st["cfg"]["watch_enabled"])
                self.assertEqual(st["cfg"]["mute_at_percent"], 72.0)
                self.assertIn("Watching turned on", st["footer_message"])
                # Auto-add was off, so the unknown level wasn't saved.
                self.assertNotIn("id:999", st["cfg"]["level_profiles"])

                # Auto-add: new levels start switched off with an empty %.
                api.set_setting("level_auto_add", True)
                app._on_level_result("Bloodbath (10565740)", "", None, "ok")
                st = api.get_state()
                row = next(r for r in st["levels"] if r["key"] == "id:10565740")
                self.assertEqual((row["name"], row["level_id"]), ("Bloodbath", "10565740"))
                self.assertFalse(row["enabled"])
                self.assertIsNone(row["threshold"])
                self.assertEqual(row["app_count"], 0)
                # A level that isn't switched on uses your overall % (10), not the
                # last switched-on level's (72), which used to stay behind.
                self.assertEqual(st["cfg"]["mute_at_percent"], 10.0)

                # Switched on with no % set: watching starts but the current % is kept.
                api.set_setting("watch_enabled", False)
                st = api.set_level_enabled("id:10565740", True)
                self.assertTrue(st["cfg"]["watch_enabled"])
                self.assertEqual(st["cfg"]["mute_at_percent"], 10.0)
                st = api.set_level_threshold("id:10565740", "65")
                self.assertEqual(st["cfg"]["mute_at_percent"], 65.0)
                st = api.set_level_threshold("id:10565740", "")
                self.assertIsNone(next(r for r in st["levels"] if r["key"] == "id:10565740")["threshold"])
            finally:
                app._cleanup_sync()

    def test_apply_level_profile_skips_empty_threshold(self) -> None:
        cfg = {"mute_at_percent": 55.0, "selected_apps": ["spotify.exe"]}
        auto = profiles.new_auto_added_profile("Bloodbath", "10565740")
        self.assertEqual(profiles.apply_level_profile(cfg, auto), cfg)
        self.assertEqual(profiles.apply_level_profile(cfg, {"mute_at_percent": "70"})["mute_at_percent"], 70.0)

    def test_leaving_a_level_pauses_watching_that_a_level_turned_on(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, watch_enabled=False)
        with web_app(cfg) as (app, api):
            api.add_level("clubstep startpos", 70, "111")
            api.add_level("Off level", 40, "222")
            api.set_level_enabled("id:222", False)

            app._on_level_result("clubstep startpos (111)", "", None, "ok")
            self.assertTrue(app.cfg["watch_enabled"])

            # Switched-off level: watching goes back to paused.
            app._on_level_result("Off level (222)", "", None, "ok")
            self.assertFalse(app.cfg["watch_enabled"])
            self.assertIn("isn't switched on", api.get_state()["footer_message"])

            # Unknown level also pauses it.
            app._on_level_result("clubstep startpos (111)", "", None, "ok")
            self.assertTrue(app.cfg["watch_enabled"])
            app._on_level_result("Never seen (333)", "", None, "ok")
            self.assertFalse(app.cfg["watch_enabled"])

            # Closing the game pauses it too.
            app._on_level_result("clubstep startpos (111)", "", None, "ok")
            self.assertTrue(app.cfg["watch_enabled"])
            app._on_level_result(None, None, None, "no_window")
            self.assertFalse(app.cfg["watch_enabled"])

            # Switching off the level being played pauses it.
            app._on_level_result("clubstep startpos (111)", "", None, "ok")
            self.assertTrue(app.cfg["watch_enabled"])
            api.set_level_enabled("id:111", False)
            self.assertFalse(app.cfg["watch_enabled"])

    def test_manual_watching_is_never_auto_paused(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, watch_enabled=True)
        with web_app(cfg) as (app, api):
            api.add_level("A", 70, "111")
            # Watching was already on (user's choice): leaving levels never pauses it.
            app._on_level_result("A (111)", "", None, "ok")
            app._on_level_result("Unknown (999)", "", None, "ok")
            self.assertTrue(app.cfg["watch_enabled"])

            # A level turns it on, then the user takes over: no auto-pause after that.
            api.set_setting("watch_enabled", False)
            app._on_level_result("A (111)", "", None, "ok")
            self.assertTrue(app.cfg["watch_enabled"])
            api.toggle_watching()
            api.toggle_watching()
            app._on_level_result("Unknown 2 (998)", "", None, "ok")
            self.assertTrue(app.cfg["watch_enabled"])

    def test_per_level_app_picker(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, selected_apps=["chrome.exe"])
        with web_app(cfg) as (app, api):
            api.add_level("A", 70, "111")
            row = next(r for r in api.get_state()["levels"] if r["key"] == "id:111")
            self.assertTrue(row["has_apps"])
            self.assertEqual(row["apps"], ["chrome.exe"])

            st = api.set_level_apps("id:111", ["Spotify.exe", "discord.exe", " "])
            row = next(r for r in st["levels"] if r["key"] == "id:111")
            self.assertEqual(row["apps"], ["discord.exe", "spotify.exe"])
            self.assertEqual(st["cfg"]["selected_apps"], ["chrome.exe"])  # not the active level

            # Applied immediately to the level you're playing.
            app._on_level_result("A (111)", "", None, "ok")
            self.assertEqual(app.cfg["selected_apps"], ["discord.exe", "spotify.exe"])
            st = api.set_level_apps("id:111", ["obs64.exe"])
            self.assertEqual(st["cfg"]["selected_apps"], ["obs64.exe"])

            # "Use my current apps": the level stops changing the selection.
            st = api.set_level_apps("id:111", None)
            row = next(r for r in st["levels"] if r["key"] == "id:111")
            self.assertFalse(row["has_apps"])
            self.assertNotIn("selected_apps", st["cfg"]["level_profiles"]["id:111"])
            api.toggle_app("vlc.exe")
            app._on_level_result("Other (5)", "", None, "ok")
            app._on_level_result("A (111)", "", None, "ok")
            self.assertIn("vlc.exe", app.cfg["selected_apps"])

    def test_synced_levels_replace_local_only_when_unchanged(self) -> None:
        with web_app() as (app, api):
            api.add_level("A", 70, "111")
            expected = app._get_level_profiles()
            new = {**expected, "id:222": {"name": "B", "level_id": "222", "enabled": True, "mute_at_percent": 40.0}}
            self.assertTrue(app._replace_level_profiles(new, expected))
            self.assertIn("id:222", api.get_state()["cfg"]["level_profiles"])
            # Stale snapshot: refused.
            self.assertFalse(app._replace_level_profiles({}, expected))
            self.assertIn("level_sync", api.get_state())

    def test_label_box_is_a_hint_and_the_closest_label_line_wins(self) -> None:
        line = screen_reader.OcrLine
        lines = [
            line("FPS: 240", 11, 80, 20),
            line("Stereo Madness (1)", 11, 200, 20),
            line("0/0/0 CPS", 11, 260, 20),
            line("Back On Track (2)", 11, 300, 20),
        ]
        # Without a box the top-most label wins; with one, the line nearest it.
        self.assertEqual(screen_reader.pick_level_name(lines, 11.5), "Stereo Madness (1)")
        self.assertEqual(screen_reader.pick_level_name(lines, 11.5, prefer_y=330), "Back On Track (2)")
        self.assertEqual(screen_reader.pick_level_name(lines, 11.5, prefer_y=150), "Stereo Madness (1)")

    def test_level_label_scan_area_stretches_custom_box(self) -> None:
        box = {"kind": "window_rel", "rx": 0.00261, "ry": 0.26574, "rw": 0.14122, "rh": 0.05648}
        with patch.object(screen_reader, "find_window_client_rect", return_value=(0, 0, 1920, 1080)):
            area, prefer_y = screen_reader.level_label_scan_area(box, "geometrydash.exe")
            # A tall band around the box (±302 px at 1080p), at least 35% of the width.
            self.assertEqual(area, {"left": 5, "top": 15, "width": 672, "height": 604})
            self.assertAlmostEqual(some(prefer_y), 287 + 61 / 2 - 15, delta=1)
            # Near the top/bottom the band stays inside the window.
            low = {**box, "ry": 0.95}
            area, prefer_y = screen_reader.level_label_scan_area(low, "geometrydash.exe")
            area = some(area)
            self.assertEqual(area["top"] + area["height"], 1080)
            self.assertGreater(some(prefer_y), 500)
            # No custom box: the default left 30%, top-most label wins.
            area, prefer_y = screen_reader.level_label_scan_area(None, "geometrydash.exe")
            self.assertEqual(area, {"left": 0, "top": 0, "width": 576, "height": 1080})
            self.assertIsNone(prefer_y)
        with patch.object(screen_reader, "find_window_client_rect", return_value=None):
            self.assertEqual(screen_reader.level_label_scan_area(box, "geometrydash.exe"), (None, None))

    def test_label_lines_not_drawn_by_the_game_are_dropped(self) -> None:
        from PIL import Image

        class FakeShot:
            size = (100, 400)
            bgra = bytes(100 * 400 * 4)

        class FakeSct:
            def grab(self, _area):
                return FakeShot()

        class FakeOcr:
            def recognize_line_boxes(self, _img, scale=1.0):
                return [
                    screen_reader.OcrLine("clubstep startpos (5)", 10, 100, 20),
                    screen_reader.OcrLine("Cloudy", 10, 380, 20),  # taskbar weather widget
                ]

        area = {"left": 0, "top": 0, "width": 100, "height": 400}
        with patch.object(screen_reader, "point_shows_process", side_effect=lambda x, y, *_a: y < 300):
            lines, img = screen_reader.read_level_label_lines(FakeSct(), fake(FakeOcr()), area, "geometrydash.exe")
        self.assertEqual([l.text for l in lines], ["clubstep startpos (5)"])
        self.assertIsInstance(img, Image.Image)

    def test_winrt_ocr_finds_label_after_the_stack_moves(self) -> None:
        from PIL import ImageFilter

        ocr = screen_reader.WinRtPercentOcr()
        try:
            if not ocr.available():
                self.skipTest("Windows OCR engine unavailable")
            try:
                font = ImageFont.truetype("arialbd.ttf", 26)
            except OSError:
                self.skipTest("Arial Bold unavailable")
            box_center_y = 317.5  # where the user drew their box
            for shift in (0, -38, 38, -76):
                img = Image.new("RGB", (560, 720), (60, 20, 70)).filter(ImageFilter.GaussianBlur(1))
                draw = ImageDraw.Draw(img)
                labels = ["FPS: 240", "Attempt 12", "7.98%", "Best run: 0.00-2.71%", "1/4/2 CPS", "Back On Track (2)"]
                for i, text in enumerate(labels):
                    draw.text((10, 120 + shift + i * 38), text, font=font, fill=(235, 225, 240))
                big, scale = screen_reader.prepare_label_image(img)
                lines = ocr.recognize_line_boxes(big, scale=scale)
                self.assertEqual(
                    screen_reader.pick_level_name(lines, align_tolerance=11.2, prefer_y=box_center_y),
                    "Back On Track (2)",
                    f"shift {shift}: {[l.text for l in lines]}",
                )
        finally:
            ocr.close()

    def test_overall_and_level_percent_stay_in_sync(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, mute_at_percent=5.0)
        with web_app(cfg) as (app, api):
            api.add_level("Stereo Madness", 20, "1")
            api.add_level("Back On Track", 40, "2")
            app._on_level_result("Stereo Madness (1)", "", None, "ok")
            self.assertEqual(app.cfg["mute_at_percent"], 20.0)

            # Overview slider / OBS overlay / Settings all update the level being played.
            api.set_threshold(35)
            self.assertEqual(app.cfg["level_profiles"]["id:1"]["mute_at_percent"], 35.0)
            api.set_setting("mute_at_percent", 37)
            self.assertEqual(app.cfg["level_profiles"]["id:1"]["mute_at_percent"], 37.0)
            app._queue_obs_overlay_control({"action": "threshold", "value": 38})
            self.assertEqual(app.cfg["level_profiles"]["id:1"]["mute_at_percent"], 38.0)
            # Other levels are untouched.
            self.assertEqual(app.cfg["level_profiles"]["id:2"]["mute_at_percent"], 40.0)

            # A switched-off level isn't changed by the overall %.
            api.set_level_enabled("id:2", False)
            app._on_level_result("Back On Track (2)", "", None, "ok")
            api.set_threshold(12)
            self.assertEqual(app.cfg["level_profiles"]["id:2"]["mute_at_percent"], 40.0)

    def test_setting_a_level_percent_switches_it_on_and_applies_it(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, level_auto_add=True, mute_at_percent=5.0, watch_enabled=False)
        with web_app(cfg) as (app, api):
            # Auto-added: switched off, empty %.
            app._on_level_result("Back On Track (2)", "", None, "ok")
            row = next(r for r in api.get_state()["levels"] if r["key"] == "id:2")
            self.assertFalse(row["enabled"])
            self.assertEqual(app.cfg["mute_at_percent"], 5.0)

            # Typing 10% while playing it: switched on, applied, watching starts.
            st = api.set_level_threshold("id:2", "10")
            row = next(r for r in st["levels"] if r["key"] == "id:2")
            self.assertTrue(row["enabled"])
            self.assertEqual(st["cfg"]["mute_at_percent"], 10.0)
            self.assertTrue(st["cfg"]["watch_enabled"])

            # Clearing the % doesn't switch it off.
            st = api.set_level_threshold("id:2", "")
            self.assertTrue(next(r for r in st["levels"] if r["key"] == "id:2")["enabled"])

    def test_only_mute_on_my_levels(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, level_only_mute=True, mute_at_percent=50.0)
        with web_app(cfg) as (app, api):
            requests: list[bool] = []
            app._apply_mute_state = fake(lambda muted, **_kw: (requests.append(muted), setattr(app, "current_want_mute", muted)))
            api.add_level("Stereo Madness", 30, "1")
            api.add_level("Off level", 30, "3")
            api.set_level_enabled("id:3", False)

            # No level detected yet: normal % muting is off.
            app._on_screen_reading(reading(80.0, True))
            self.assertEqual(requests, [])
            self.assertEqual(api.get_state()["level_label"]["mute_gate"], "Not muting: no switched-on level detected")

            # Switched-on level: mutes past its %.
            app._on_level_result("Stereo Madness (1)", "", None, "ok")
            app._on_screen_reading(reading(80.0, True))
            self.assertEqual(requests, [True])
            self.assertEqual(api.get_state()["level_label"]["mute_gate"], "Muting at 30% for Stereo Madness (1)")

            # Switched-off level: unmutes and stays unmuted.
            app._on_level_result("Off level (3)", "", None, "ok")
            app._on_screen_reading(reading(80.0, True))
            self.assertEqual(requests, [True, False])
            self.assertIn("isn't switched on", api.get_state()["level_label"]["mute_gate"])

            # A switched-on level with no % never falls back to the overall %.
            api.add_level("No percent", None, "4")
            api.set_level_threshold("id:4", "")
            app._on_level_result("No percent (4)", "", None, "ok")
            app._on_screen_reading(reading(80.0, True))
            self.assertEqual(requests[-1], False)
            self.assertIn("has no % set", api.get_state()["level_label"]["mute_gate"])

            # Setting off: normal % muting again.
            api.set_setting("level_only_mute", False)
            app._on_screen_reading(reading(80.0, True))
            self.assertEqual(requests[-1], True)
            self.assertEqual(api.get_state()["level_label"]["mute_gate"], "")

    def test_gd_pause_menu_words_are_not_levels(self) -> None:
        for word in ("SFX", "Music", "Resume", "Practice"):
            self.assertIsNone(screen_reader.extract_level_name_from_label_text(word), word)
        self.assertEqual(screen_reader.extract_level_name_from_label_text("Back On Track (2)"), "Back On Track (2)")

    def test_auto_add_only_adds_labels_with_a_level_id(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, level_auto_add=True)
        with web_app(cfg) as (app, api):
            for junk in ("kodycookie", "SFX menu", "Cloudy"):
                app._on_level_result(junk, "", None, "ok")
            self.assertEqual(api.get_state()["cfg"]["level_profiles"], {})
            # Still shown as detected, just not saved.
            self.assertEqual(api.get_state()["level_label"]["active_level"], "Cloudy")
            app._on_level_result("Back On Track (2)", "", None, "ok")
            self.assertEqual(list(api.get_state()["cfg"]["level_profiles"]), ["id:2"])
            # Saved name-only levels still match by name.
            api.add_level("Deadlocked", 40)
            app._on_level_result("DEADLOCKED", "", None, "ok")
            self.assertEqual(api.get_state()["level_label"]["active_level"], "Deadlocked")

    def test_plain_text_is_ignored_when_an_id_label_is_on_screen(self) -> None:
        line = screen_reader.OcrLine
        lines = [
            line("FPS: 240", 11, 80, 20),
            line("kodycookie", 11, 300, 20),  # closest to the box, but no ID
            line("Back On Track (2)", 11, 200, 20),
        ]
        self.assertEqual(screen_reader.pick_level_name(lines, 11.5, prefer_y=300), "Back On Track (2)")
        self.assertEqual(screen_reader.pick_level_name(lines[:2], 11.5, prefer_y=300), "kodycookie")

    def test_plain_text_never_replaces_the_level_once_ids_are_used(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, level_only_mute=True, watch_enabled=False)
        with web_app(cfg) as (app, api):
            api.add_level("Stereo Madness", 5, "1")
            app._on_level_result("Stereo Madness (1)", "", None, "ok")
            self.assertTrue(app.cfg["watch_enabled"])
            # Menu text / username read between attempts: ignored entirely.
            app._on_level_result("kodycookie", "", None, "ok")
            st = api.get_state()
            self.assertEqual(st["level_label"]["active_level"], "Stereo Madness (1)")
            self.assertTrue(st["cfg"]["watch_enabled"])
            self.assertEqual(st["level_label"]["mute_gate"], "Muting at 5% for Stereo Madness (1)")
            # A saved name-only level still matches by name.
            api.add_level("Old Level", 20)
            app._on_level_result("Old Level", "", None, "ok")
            self.assertEqual(api.get_state()["level_label"]["active_level"], "Old Level")

    def test_synced_change_to_the_level_being_played_applies_now(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, mute_at_percent=50.0)
        with web_app(cfg) as (app, _api):
            _api.add_level("Stereo Madness", 5, "1")
            app._on_level_result("Stereo Madness (1)", "", None, "ok")
            self.assertEqual(app.cfg["mute_at_percent"], 5.0)
            before = app._get_level_profiles()
            after = {**before, "id:1": {**before["id:1"], "mute_at_percent": 12.0}}
            self.assertTrue(app._replace_level_profiles(after, before))
            self.assertEqual(app.cfg["mute_at_percent"], 12.0)

    def test_diagnostics_report_has_events_and_no_secrets(self) -> None:
        import diagnostics

        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, mute_at_percent=10.0)
        with web_app(cfg) as (app, api):
            api.add_level("Back On Track", 10, "2")
            app._on_level_result("Back On Track (2)", "Back On Track (2)", None, "ok")
            app.auth._session = {
                "access_token": "SECRET-ACCESS",
                "refresh_token": "SECRET-REFRESH",
                "expires_at": 9e9,
                "user": {"id": "u1", "user_metadata": {"name": "kody"}},
            }
            report = api.get_diagnostics()
        self.assertIn("GD Quiet diagnostics", report)
        self.assertIn("Version: " + updater.APP_VERSION, report)
        self.assertIn("id:2: name='Back On Track' id=2 on %=10", report)
        self.assertIn("Level detected: Back On Track (2)", report)
        self.assertIn("detected level: Back On Track (2)", report)
        self.assertNotIn("SECRET", report)
        self.assertTrue(any("Level detected" in line for line in diagnostics.recent_lines()))

    def test_find_level_label_box_fits_the_label(self) -> None:
        line = screen_reader.OcrLine
        frames = [
            [line("FPS: 240", 11, 80, 22, 90), line("kodycookie", 11, 400, 22, 110),
             line("Back On Track (2)", 11, 280, 22, 200)],
            [line("FPS: 240", 11, 80, 22, 90), line("Back On Track (2)", 11, 282, 22, 201)],
        ]
        calls = iter(frames * 3)

        class FakeOcr:
            def available(self):
                return True

            def close(self):
                pass

        class FakeMss:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        from PIL import Image

        with (
            patch.object(screen_reader, "find_window_client_rect", return_value=(0, 0, 1920, 1080)),
            patch.object(screen_reader, "region_shows_process", return_value=True),
            patch.object(screen_reader, "WinRtPercentOcr", FakeOcr),
            patch.object(screen_reader.mss, "MSS", FakeMss),
            patch.object(screen_reader, "read_level_label_lines",
                         side_effect=lambda *_a: (next(calls), Image.new("RGB", (864, 1080)))),
            patch.object(screen_reader.time, "sleep"),
        ):
            region, label, problem = screen_reader.find_level_label_box("geometrydash.exe")
        self.assertEqual((label, problem), ("Back On Track (2)", ""))
        region = some(region)
        self.assertEqual(region["kind"], "window_rel")
        # Box starts just left/above the label and is wider than the text.
        self.assertAlmostEqual(region["rx"] * 1920, 3, delta=1)
        self.assertAlmostEqual(region["ry"] * 1080, 282 - 11, delta=3)
        self.assertGreaterEqual(region["rw"] * 1920, 200 + 60)

        with (
            patch.object(screen_reader, "find_window_client_rect", return_value=(0, 0, 1920, 1080)),
            patch.object(screen_reader, "region_shows_process", return_value=False),
        ):
            region, _label, problem = screen_reader.find_level_label_box("geometrydash.exe")
        self.assertIsNone(region)
        self.assertIn("covering", problem)

    def test_find_label_box_saves_region(self) -> None:
        import web_ui

        found = {"kind": "window_rel", "rx": 0.001, "ry": 0.25, "rw": 0.15, "rh": 0.04}
        with web_app() as (app, api):
            with patch("app_levels.find_level_label_box", return_value=(found, "Back On Track (2)", "")):
                st = api.find_label_box()
            self.assertEqual(st["cfg"]["level_label_region"], found)
            self.assertTrue(st["level_label"]["find"]["ok"])
            with patch("app_levels.find_level_label_box", return_value=(None, "", "Couldn't find a level label.")):
                st = api.find_label_box()
            self.assertEqual(st["cfg"]["level_label_region"], found)  # unchanged on failure
            self.assertFalse(st["level_label"]["find"]["ok"])

    def test_personal_best_and_attempts(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, level_auto_add=False)
        with web_app(cfg) as (app, api):
            app._apply_mute_state = lambda *_a, **_k: None
            api.add_level("Back On Track", 50, "2")
            app._on_level_result("Back On Track (2)", "", None, "ok")

            def play(*pcts):
                for pct in pcts:
                    app._on_screen_reading(reading(pct, pct >= 50))

            play(0.0, 5.0, 12.0, 18.5, 18.6)   # attempt 1 reaches 18.6
            play(98.0, 98.0)                    # two-frame OCR misread
            play(0.0, 0.0, 3.0, 25.0, 25.2, 25.3)  # death -> attempt 2 reaches 25.3
            play(0.0, 0.0)                      # attempt 3
            app._flush_stats(force=True)
            row = next(r for r in api.get_state()["levels"] if r["key"] == "id:2")
            self.assertEqual(row["best"], 25.0)  # confirmed by three frames; the 98% misread ignored
            self.assertEqual(row["attempts"], 3)
            status = app._get_obs_overlay_status()
            self.assertEqual(status["level"], "Back On Track")
            self.assertEqual(status["best"], 25.0)

            # Unsaved levels aren't tracked.
            app._on_level_result("Unknown (77)", "", None, "ok")
            play(0.0, 40.0, 41.0)
            app._flush_stats(force=True)
            self.assertNotIn("id:77", app.cfg["level_profiles"])

    def test_level_scan_backs_off_when_nothing_is_happening(self) -> None:
        import time as _time

        watcher = screen_reader.ScreenPercentWatcher(get_settings=dict, on_reading=lambda _r: None)
        now = _time.monotonic()
        watcher._debouncer.last_seen_at = 0.0
        self.assertEqual(watcher._level_scan_wait(0.0), 5.0)          # nothing seen: slow
        self.assertEqual(watcher._level_scan_wait(now - 10), 1.0)      # label seen recently
        watcher._debouncer.last_seen_at = now - 1
        self.assertEqual(watcher._level_scan_wait(0.0), 1.0)          # playing (a % was read)

    def test_old_update_installers_are_cleaned_from_temp(self) -> None:
        import os
        import tempfile
        import time as _time

        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as exe_dir:
            temp = Path(tmp)
            old = [temp / "GDQuiet-Setup-4.6.3.exe", temp / "GDQuiet-Setup-4.6.4.exe", temp / "gdquiet_update_3.0.9.exe"]
            fresh = temp / "GDQuiet-Setup-4.7.0.exe"  # installer that may still be running
            other = temp / "SomethingElse-Setup.exe"
            for f in [*old, fresh, other]:
                f.write_bytes(b"x")
            hour_ago = _time.time() - 3600
            for f in [*old, other]:
                os.utime(f, (hour_ago, hour_ago))
            exe = Path(exe_dir) / "GDQuiet.exe"
            exe.write_bytes(b"exe")
            staged = Path(exe_dir) / ".GDQuiet.exe.4.6.4.update"
            staged.write_bytes(b"old")
            updater.cleanup_stale_update_files(exe, temp_dir=temp)
            self.assertFalse(any(f.exists() for f in old))
            self.assertTrue(fresh.exists())
            self.assertTrue(other.exists())
            self.assertFalse(staged.exists())
            self.assertTrue(exe.exists())

    REAL_ID_MISREADS = [
        "clubstep startpos (94600050)", "clubstep startpos (946)", "clubstep startpos (9403050)",
        "clubstep startpos (4623050)", "clUbstep sgartpos (94033050)", "clubstep startpos (9)",
        "clubstep startpos (946330)", "clubste.v tartpos (0 (633050)", "clubstep startpos (9463)",
        "clubS ee eartpos (94680050)", "clubstep startpos (94", "clubstep startpos (94 (33050)",
        "clubstep startpos (946 (3050)", "clubstep-sta tpos (46330)",
    ]

    def test_misread_level_ids_never_become_new_levels(self) -> None:
        import random

        rng = random.Random(7)
        good = "clubstep startpos (94633050)"
        tracker = screen_reader.LevelNameTracker()
        reported = []
        for _ in range(600):
            raw = rng.choice(self.REAL_ID_MISREADS) if rng.random() < 0.4 else good
            label = screen_reader.pick_level_name([screen_reader.OcrLine(raw, 11, 300, 20)], 11.5)
            out = tracker.update(label)
            if out:
                reported.append(out)
        self.assertEqual(reported, [good])

        # Two genuinely different levels that share a name still switch.
        tracker = screen_reader.LevelNameTracker()
        out = [tracker.update(l) for l in [good] * 6 + ["clubstep startpos (72811345)"] * 6]
        self.assertEqual([o for o in out if o], [good, "clubstep startpos (72811345)"])

    def test_malformed_id_labels_are_not_trusted(self) -> None:
        self.assertEqual(screen_reader.split_level_id("clubstep startpos (946 (3050)")[1], None)
        self.assertEqual(screen_reader.split_level_id("clubstep startpos (94633050)")[1], "94633050")
        alike = screen_reader.level_ids_look_alike
        self.assertTrue(alike("94633050", "94600050"))
        self.assertTrue(alike("94633050", "9463"))
        self.assertTrue(alike("94633050", "46330"))
        self.assertFalse(alike("94633050", "72811345"))
        self.assertFalse(alike("1", "2"))

    def test_duplicate_levels_merge_into_the_real_one(self) -> None:
        def auto(name, lid, best, att):
            return {"name": name, "level_id": lid, "enabled": False, "mute_at_percent": None,
                    "auto_added": True, "best_percent": best, "attempts": att}

        levels = {
            "id:94633050": auto("clubstep startpos", "94633050", 81.58, 141),
            "id:94600050": auto("clubstep startpos", "94600050", 66.32, 1),
            "id:9": auto("clubstep startpos", "9", 76.45, 1),
            "id:46330": auto("clubstep-sta tpos", "46330", 81.9, 4),
            "id:72811345": auto("clubstep startpos", "72811345", 12.0, 3),  # a different copy: kept
            "id:1": {"name": "Stereo Madness", "level_id": "1", "enabled": True, "mute_at_percent": 5.0},
            "id:94633051": {**auto("clubstep startpos", "94633051", 1.0, 0), "mute_at_percent": 40.0},  # set up: kept
        }
        merged, removed = profiles.merge_duplicate_levels(levels)
        self.assertEqual(sorted(removed), ["id:46330", "id:9", "id:94600050"])
        self.assertEqual(merged["id:94633050"]["best_percent"], 81.9)
        self.assertEqual(merged["id:94633050"]["attempts"], 147)
        self.assertIn("id:72811345", merged)
        self.assertIn("id:1", merged)
        self.assertIn("id:94633051", merged)

    def test_lookalike_id_read_is_the_saved_level(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, level_auto_add=True)
        with web_app(cfg) as (app, api):
            app._on_level_result("clubstep startpos (94633050)", "", None, "ok")
            app._on_level_result("Stereo Madness (1)", "", None, "ok")
            app._on_level_result("clubstep startpos (94600050)", "", None, "ok")
            st = api.get_state()
            self.assertEqual(st["level_label"]["active_level"], "clubstep startpos (94633050)")
            self.assertEqual(sorted(st["cfg"]["level_profiles"]), ["id:1", "id:94633050"])

    def test_duplicates_are_merged_on_startup_and_by_button(self) -> None:
        dup = {"name": "clubstep startpos", "level_id": "9463", "enabled": False, "mute_at_percent": None,
               "auto_added": True, "attempts": 2}
        real = {**dup, "level_id": "94633050", "attempts": 50}
        cfg = dict(config.DEFAULT_CONFIG, level_profiles={"id:94633050": real, "id:9463": dup})
        with web_app(cfg) as (app, api):
            self.assertEqual(list(app.cfg["level_profiles"]), ["id:94633050"])
            self.assertEqual(app.cfg["level_profiles"]["id:94633050"]["attempts"], 52)
            with app.cfg_lock:
                app.cfg["level_profiles"]["id:946"] = {**dup, "level_id": "946"}
            st = api.clean_up_duplicate_levels()
            self.assertEqual(list(st["cfg"]["level_profiles"]), ["id:94633050"])
            self.assertIn("Merged 1 duplicate level", st["footer_message"])

    def _route_fixture(self):
        """Fake Windows audio for AppRouteController: sessions, devices, policy, processes."""
        import json as _json
        import tempfile

        class Policy:
            def __init__(self):
                self.calls = []

            def set_app_output(self, pid, device_id):
                self.calls.append((pid, device_id))
                return True

        class Vol:
            def __init__(self):
                self.muted = 0

            def GetMute(self):
                return self.muted

            def SetMute(self, v, _g):
                self.muted = int(v)

        class Dev:
            def __init__(self):
                self.EndpointVolume = Vol()

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        marker = Path(tmp.name) / "route.json"
        policy, target = Policy(), Dev()
        sessions = [FakeSession("chrome.exe", 11), FakeSession("geometrydash.exe", 22), FakeSession("spotify.exe", 33)]
        peaks = {11: 0.0, 22: 0.3, 33: 0.0}
        patches = [
            patch.object(window_audio.AppRouteController, "_get_policy", lambda self: policy),
            patch.object(window_audio, "_output_device_by_id", lambda _i: target),
            patch.object(window_audio, "_default_output_device", lambda: SimpleNamespace(id="HEADPHONES")),
            patch.object(window_audio.AudioUtilities, "GetAllSessions", lambda: sessions),
            patch.object(window_audio, "_session_peak", lambda s: peaks[s.Process.pid]),
            patch.object(window_audio.psutil, "process_iter",
                         lambda _a: [SimpleNamespace(info={"name": s.Process.name(), "pid": s.Process.pid}) for s in sessions]),
        ]
        for pt in patches:
            pt.start()
            self.addCleanup(pt.stop)
        return marker, policy, target, sessions, peaks, _json

    def test_route_mode_moves_selected_apps_and_never_geometry_dash(self) -> None:
        marker, policy, target, sessions, peaks, _json = self._route_fixture()
        ctl = window_audio.AppRouteController(marker)
        ctl.target_id = "REC"
        ctl.apply(["chrome.exe", "geometrydash.exe", "spotify.exe"])
        self.assertEqual(sorted(policy.calls), [(11, "REC"), (33, "REC")])  # GD (22) never moved
        self.assertEqual(target.EndpointVolume.muted, 1)                   # recording output muted
        self.assertEqual(ctl.routed_apps, ["chrome.exe", "spotify.exe"])
        self.assertEqual(_json.loads(marker.read_text())["exes"], ["chrome.exe", "spotify.exe"])
        self.assertTrue(ctl.is_muted)

        # Spotify ignored the move and keeps playing on the headphones: mute it normally.
        peaks[33] = 0.4
        for pid in list(ctl._routed):
            exe, _t = ctl._routed[pid]
            ctl._routed[pid] = (exe, 0.0)  # pretend the move happened a while ago
        ctl.apply(["chrome.exe", "spotify.exe"])
        self.assertEqual(sessions[2].SimpleAudioVolume.muted, 1)
        self.assertEqual(sessions[0].SimpleAudioVolume.muted, 0)
        self.assertEqual(sessions[1].SimpleAudioVolume.muted, 0)            # GD untouched

        ctl.restore()
        self.assertIn((11, None), policy.calls)
        self.assertIn((33, None), policy.calls)
        self.assertNotIn((22, None), policy.calls)
        self.assertEqual(target.EndpointVolume.muted, 0)
        self.assertEqual(sessions[2].SimpleAudioVolume.muted, 0)
        self.assertFalse(marker.exists())
        self.assertFalse(ctl.has_active_effect)

    def test_route_mode_lets_go_of_apps_taken_off_the_list_mid_mute(self) -> None:
        marker, policy, _target, sessions, peaks, _json = self._route_fixture()
        ctl = window_audio.AppRouteController(marker)
        ctl.target_id = "REC"
        ctl.apply(["chrome.exe", "spotify.exe"])
        # Spotify kept playing on the headphones, so it was muted directly too.
        peaks[33] = 0.4
        for pid in list(ctl._routed):
            ctl._routed[pid] = (ctl._routed[pid][0], 0.0)
        ctl.apply(["chrome.exe", "spotify.exe"])
        self.assertEqual(sessions[2].SimpleAudioVolume.muted, 1)
        # Unchecked (or a level with other apps loaded) while still muted:
        ctl.apply(["chrome.exe"])
        self.assertIn((33, None), policy.calls)                    # back on the headphones now
        self.assertEqual(ctl.routed_apps, ["chrome.exe"])
        self.assertEqual(sessions[2].SimpleAudioVolume.muted, 0)   # and unmuted
        self.assertEqual(_json.loads(marker.read_text())["exes"], ["chrome.exe"])

    def test_route_mode_never_mutes_the_output_you_listen_on(self) -> None:
        marker, policy, target, sessions, _peaks, _json = self._route_fixture()
        ctl = window_audio.AppRouteController(marker)
        ctl.target_id = "HEADPHONES"   # recording output is also the Windows default
        ctl.apply(["chrome.exe", "geometrydash.exe"])
        self.assertEqual(policy.calls, [])                    # nothing moved
        self.assertEqual(target.EndpointVolume.muted, 0)      # device not muted: GD stays audible
        self.assertEqual(sessions[0].SimpleAudioVolume.muted, 1)   # chrome muted directly
        self.assertEqual(sessions[1].SimpleAudioVolume.muted, 0)   # GD untouched
        ctl.restore()
        self.assertEqual(sessions[0].SimpleAudioVolume.muted, 0)

    def test_apps_stuck_on_the_recording_output_are_moved_back(self) -> None:
        marker, policy, _target, _sessions, _peaks, _json = self._route_fixture()
        # Windows still has Spotify (and an unrelated app the user set themselves) on other outputs.
        assigned = {
            11: "",                                                   # chrome: default
            33: r"\\?\SWD#MMDEVAPI#REC#{e6327cad-dcec-4949-ae8a-991e976a79d2}",   # spotify: stuck
        }
        fake(policy).get_app_output = lambda pid: assigned.get(pid)
        procs = [SimpleNamespace(info={"name": n, "pid": p}) for n, p in
                 (("chrome.exe", 11), ("spotify.exe", 33), ("vlc.exe", 44))]
        assigned[44] = r"\\?\SWD#MMDEVAPI#OTHER#{e6327cad}"          # vlc: the user's own choice
        ctl = window_audio.AppRouteController(marker)
        with patch.object(window_audio.psutil, "process_iter", return_value=procs):
            self.assertEqual(ctl.release_stuck_apps({"REC"}, only_exes={"chrome.exe"}), [])   # not on the list
            self.assertEqual(ctl.release_stuck_apps({"REC"}), ["spotify.exe"])
        self.assertIn((33, None), policy.calls)
        self.assertNotIn((44, None), policy.calls)                    # left alone
        self.assertEqual(ctl.release_stuck_apps(set()), [])

    def test_route_mode_recovers_after_a_crash(self) -> None:
        marker, policy, target, sessions, _peaks, _json = self._route_fixture()
        target.EndpointVolume.muted = 1
        marker.write_text(_json.dumps({"target_id": "REC", "target_was_muted": False, "exes": ["chrome.exe", "obs64.exe"]}))
        ctl = window_audio.AppRouteController(marker)
        self.assertTrue(ctl.restore_from_marker())
        self.assertIn((11, None), policy.calls)                 # running chrome moved back
        self.assertEqual(target.EndpointVolume.muted, 0)        # recording output unmuted
        # OBS wasn't running: it stays on the list until it shows up.
        self.assertEqual(_json.loads(marker.read_text())["exes"], ["obs64.exe"])
        # ...but it doesn't count as audio still being muted (that made the app retry forever).
        self.assertFalse(ctl.has_active_effect)
        self.assertTrue(ctl.has_pending_unroute)

        # Once OBS starts, the idle retry moves it back and clears the marker.
        obs = SimpleNamespace(info={"name": "obs64.exe", "pid": 44})
        with patch.object(window_audio.psutil, "process_iter", return_value=[obs]):
            ctl.retry_pending_unroute()
        self.assertIn((44, None), policy.calls)
        self.assertFalse(ctl.has_pending_unroute)
        self.assertFalse(marker.exists())

    def test_audio_controller_route_mode_and_web_settings(self) -> None:
        ctl = window_audio.AudioController()
        calls = []
        ctl.route.apply = fake(lambda sel: calls.append(("route", sorted(sel))))
        ctl.apps.apply = fake(lambda sel, mute, duck_to=None, force=False: calls.append(("apps", duck_to)))
        ctl.route_mode = True
        ctl.apply(["chrome.exe"], True)
        ctl.apply(["chrome.exe"], True, duck_to=20.0)  # ducking can't be routed: duck the apps
        self.assertEqual(calls, [("route", ["chrome.exe"]), ("apps", 20.0)])

        cfg = dict(config.DEFAULT_CONFIG, keep_audio_in_recordings=True, keep_audio_in_recordings_chosen=True)
        with web_app(cfg) as (app, api):
            self.assertFalse(app.audio_ctrl.route_mode)      # no recording output chosen yet
            self.assertFalse(app.audio_ctrl.device_mode)     # never mutes the whole device (GD too)
            api.set_setting("recording_output_id", "{0.0.0.00000000}.{abc}")
            self.assertTrue(app.audio_ctrl.route_mode)
            self.assertEqual(app.audio_ctrl.route.target_id, "{0.0.0.00000000}.{abc}")
            api.set_setting("keep_audio_in_recordings", False)
            self.assertFalse(app.audio_ctrl.route_mode)

    def test_listening_and_recording_outputs(self) -> None:
        import web_ui

        outputs = [("MIXER", "Speakers (fifine SC3)", True), ("REALTEK", "Speakers (Realtek(R) Audio)", False),
                   ("HEADSET", "Headphones (C30)", False)]
        cfg = dict(config.DEFAULT_CONFIG, keep_audio_in_recordings=True, recording_output_id="REALTEK")
        with (
            web_app(cfg) as (app, api),
            patch("app_audio.list_output_devices", return_value=outputs),
            patch("app_audio.set_default_output", return_value=True) as switch,
            patch("app_audio.rename_output_device", return_value=True) as rename,
            patch("app_audio.get_output_label", return_value="Speakers"),
        ):
            # Can't listen on the recording output.
            st = api.set_listening_output("REALTEK")
            self.assertIn("recording output", st["footer_message"])
            switch.assert_not_called()
            st = api.set_listening_output("HEADSET")
            switch.assert_called_once_with("HEADSET")
            self.assertEqual(st["footer_message"], "Now listening on Headphones (C30).")
            st = api.set_listening_output("NOPE")
            self.assertIn("isn't connected", st["footer_message"])

            # Rename the recording output to "GD Quiet", then undo it.
            st = api.name_recording_output("REALTEK")
            rename.assert_called_with("REALTEK", "GD Quiet")
            self.assertEqual(app.cfg["recording_output_renamed"], {"id": "REALTEK", "name": "Speakers"})
            self.assertTrue(app.audio_ctrl.route_mode)
            st = api.restore_recording_output_name()
            rename.assert_called_with("REALTEK", "Speakers")
            self.assertIsNone(app.cfg["recording_output_renamed"])

    def test_live_percent_feed_holds_short_gaps(self) -> None:
        import time

        import web_ui

        with (
            patch.object(web_ui, "load_config", return_value=dict(config.DEFAULT_CONFIG)),
            patch.object(web_ui, "save_config"),
            patch.object(web_ui, "list_mute_targets", return_value=[]),
            patch.object(web_ui, "list_open_window_processes", return_value=["geometrydash.exe"]),
            patch.object(web_ui, "ScreenPercentWatcher"),
            patch.object(web_ui.DiscordAuth, "load"),
        ):
            app = web_ui.GDQuietWebApp()
            try:
                api = web_ui.WebApi(app)
                self.assertEqual(api.get_live()["percent"], None)
                self.assertIs(api.get_live()["hidden"], False)   # no window in tests
                app._latest_reading = fake(SimpleNamespace(percent=35.12))
                self.assertEqual(api.get_live()["percent"], 35.12)
                # A one-frame gap keeps the last value instead of flashing "--".
                app._last_percent_seen_at, app._last_percent_value = time.monotonic(), 35.12
                app._latest_reading = fake(SimpleNamespace(percent=None))
                self.assertEqual(api.get_live()["percent"], 35.12)
                app._last_percent_seen_at = time.monotonic() - 5
                self.assertEqual(api.get_live()["percent"], None)   # really gone: show "--"
            finally:
                app._cleanup_sync()

    def test_web_ui_keeps_beta_updates_and_memory_reading_needs_the_warning_accepted(self) -> None:
        import web_ui

        cfg = dict(config.DEFAULT_CONFIG)
        cfg["beta_updates"] = True
        cfg["level_label_enabled"] = False
        with (
            patch.object(web_ui, "load_config", return_value=cfg),
            patch.object(web_ui, "save_config") as save,
            patch.object(web_ui, "list_mute_targets", return_value=[]),
            patch.object(web_ui, "list_open_window_processes", return_value=["geometrydash.exe"]),
            patch.object(web_ui, "ScreenPercentWatcher"),
            patch.object(web_ui.DiscordAuth, "load"),
        ):
            app = web_ui.GDQuietWebApp()
            try:
                self.assertTrue(app.cfg["beta_updates"])   # no longer forced off
                self.assertFalse(save.called)
                api = web_ui.WebApi(app)
                # Works in stable builds too, but only after the warning is accepted.
                app._is_beta_build = False
                self.assertFalse(api.get_state()["memory_reading"]["accepted"])
                st = api.set_setting("memory_read_percent", True)
                self.assertFalse(app.cfg["memory_read_percent"])
                self.assertIn("accept", st["footer_message"])
                api.set_setting("memory_reading_accepted", True)   # can't skip the warning
                self.assertFalse(app.cfg["memory_reading_accepted"])

                st = api.accept_memory_reading()
                self.assertTrue(st["memory_reading"]["accepted"])
                api.set_setting("memory_read_percent", True)
                self.assertTrue(app.cfg["memory_read_percent"])
                self.assertEqual(st["memory_reading"]["level_text"], "")
                # Turning on level reading also turns on level detection.
                self.assertFalse(app.cfg["level_label_enabled"])
                st = api.set_setting("memory_read_level_id", True)
                self.assertTrue(app.cfg["level_label_enabled"])
                self.assertIn("game memory", st["level_detection_status"])
                self.assertTrue(web_ui._memory_level_on(app._snapshot_cfg()))

                st = api.withdraw_memory_reading()
                self.assertFalse(st["memory_reading"]["accepted"])
                for key in web_ui.MEMORY_READ_KEYS:
                    self.assertFalse(app.cfg[key])
                self.assertFalse(web_ui._memory_level_on(app._snapshot_cfg()))
            finally:
                app._cleanup_sync()

    def test_downgrade_to_stable_from_beta_and_rate_limit_fallback(self) -> None:
        import io
        import json
        import urllib.error
        import web_ui

        self.assertTrue(updater.is_prerelease_version("4.4.0-beta.1"))
        self.assertFalse(updater.is_prerelease_version("4.3.2"))

        stable_payload = {
            "tag_name": "v4.3.2",
            "html_url": "https://github.com/kodymcmonagle808-cmd/gdquiet/releases/tag/v4.3.2",
            "body": "Stable",
            "assets": [
                {
                    "name": "GDQuiet-Setup.exe",
                    "browser_download_url": "https://github.com/kodymcmonagle808-cmd/gdquiet/releases/download/v4.3.2/GDQuiet-Setup.exe",
                    "size": 1024,
                }
            ],
        }

        class FakeResp(io.BytesIO):
            def __init__(self, data: bytes) -> None:
                super().__init__(data)
                self.headers = {"Content-Length": str(len(data))}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        with patch("urllib.request.urlopen", return_value=FakeResp(json.dumps(stable_payload).encode())):
            stable_info = updater.check_latest_stable_release(current_version="4.4.0-beta.1")
        self.assertEqual(stable_info.latest_version, "4.3.2")
        self.assertFalse(stable_info.update_available)
        self.assertTrue(stable_info.is_downgrade)

        # Verify HTTP 403 rate-limit fallback for stable releases
        http_403 = urllib.error.HTTPError(
            updater.RELEASES_API_URL, 403, "rate limit exceeded", email.message.Message(), None
        )
        web_json = json.dumps({"tag_name": "v4.3.2"}).encode()
        with patch("urllib.request.urlopen", side_effect=[http_403, FakeResp(web_json)]):
            fallback_info = updater.check_for_update(current_version="4.0.0", include_prereleases=False)
        self.assertTrue(fallback_info.update_available)
        self.assertEqual(fallback_info.latest_version, "4.3.2")
        self.assertTrue(fallback_info.download_url.endswith("/v4.3.2/GDQuiet-Setup.exe"))

        with (
            patch.object(web_ui, "APP_VERSION", "4.4.0-beta.1"),
            patch("app_updates.APP_VERSION", "4.4.0-beta.1"),
            patch.object(web_ui, "load_config", return_value=dict(config.DEFAULT_CONFIG, beta_updates=False)),
            patch.object(web_ui, "save_config"),
            patch.object(web_ui, "list_mute_targets", return_value=[]),
            patch.object(web_ui, "list_open_window_processes", return_value=["geometrydash.exe"]),
            patch.object(web_ui, "ScreenPercentWatcher"),
            patch("app_updates.check_for_update", return_value=stable_info),
            patch("app_updates.check_latest_stable_release", return_value=stable_info),
            patch("webbrowser.open") as mock_open,
        ):
            app = web_ui.GDQuietWebApp()
            try:
                app._check_updates_sync(silent=False)
                st = app.get_state()
                self.assertTrue(st["is_beta_build"])
                self.assertEqual(st["latest_stable"]["version"], "4.3.2")
                self.assertTrue(st["latest_stable"]["is_downgrade"])
                self.assertTrue(st["show_downgrade_banner"])

                st = app.downgrade_to_stable()
                mock_open.assert_called_once_with(stable_info.release_url)
                self.assertIn("4.3.2", st["footer_message"])
            finally:
                app._cleanup_sync()


class CombinedPatchNotesTests(unittest.TestCase):
    """Several versions behind: the update banner lists every version's notes."""

    @staticmethod
    def release(tag: str, notes: str, prerelease: bool = False) -> dict:
        body = f"### What's New\r\n\r\n{notes}\r\n\r\n### Earlier updates\n\n#### v0.0.1\n- old\n\n---\n\n### Install GD Quiet\nDownload..."
        return {"tag_name": tag, "body": body, "prerelease": prerelease, "draft": False}

    def test_only_this_releases_own_notes_are_taken(self) -> None:
        self.assertEqual(updater.release_whats_new(self.release("v1.0.1", "- Fix A")["body"]), "- Fix A")
        self.assertEqual(updater.release_whats_new("### What's New\n\n- B\n\n---\n\n### Install GD Quiet\nx"), "- B")

    def test_combines_every_version_since_yours_newest_first(self) -> None:
        releases = [
            self.release("v4.9.7", "- Seven"),
            self.release("v4.9.6", "- Six"),
            self.release("v4.9.6-beta.1", "- Beta", prerelease=True),
            self.release("v4.9.5", "- Five"),
            self.release("v4.9.3", "- Three (already installed)"),
        ]
        notes = updater.combined_release_notes(releases, "4.9.4", "4.9.7", include_prereleases=False)
        self.assertEqual(notes, "### v4.9.7\n- Seven\n\n### v4.9.6\n- Six\n\n### v4.9.5\n- Five")
        self.assertNotIn("old", notes)          # no duplicated "Earlier updates" sections
        # One version behind: nothing to combine, the latest release's notes are used as before.
        self.assertEqual(updater.combined_release_notes(releases, "4.9.6", "4.9.7", False), "")
        # Beta channel includes betas.
        self.assertIn("v4.9.6-beta.1", updater.combined_release_notes(releases, "4.9.5", "4.9.7", True))

    def test_update_check_uses_the_combined_notes(self) -> None:
        import io
        import json

        latest = {
            **self.release("v4.9.7", "- Seven"),
            "html_url": "https://github.com/x/releases/v4.9.7",
            "assets": [{"name": "GDQuiet-Setup.exe", "browser_download_url": "https://github.com/x/GDQuiet-Setup.exe",
                        "size": 10, "digest": "sha256:" + "a" * 64}],
        }
        listing = [latest, self.release("v4.9.6", "- Six"), self.release("v4.9.5", "- Five")]

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()

        responses = [Resp(json.dumps(latest).encode()), Resp(json.dumps(listing).encode())]
        updater._combined_notes_cache.clear()
        with patch("urllib.request.urlopen", side_effect=responses):
            info = updater.check_for_update(current_version="4.9.4")
        self.assertTrue(info.update_available)
        self.assertTrue(info.release_notes.startswith("### v4.9.7\n- Seven"))
        self.assertIn("### v4.9.5\n- Five", info.release_notes)
        # If the list can't be fetched, the latest release's notes are shown as before.
        updater._combined_notes_cache.clear()
        with patch("urllib.request.urlopen", side_effect=[Resp(json.dumps(latest).encode()), OSError("offline")]):
            info = updater.check_for_update(current_version="4.9.4")
        self.assertIn("- Seven", info.release_notes)
        self.assertNotIn("v4.9.5", info.release_notes)
        updater._combined_notes_cache.clear()


class UnmuteOnDeathTests(unittest.TestCase):
    """Dying past the mute % restores audio when the % freezes, not at the respawn."""

    def play(self, deb, start_pct, step, frames, t0, dt=0.016, **kw):
        t, pct, out = t0, start_pct, None
        for _ in range(frames):
            out = deb.update(round(pct, 2), threshold=50.0, unmute_at_100=True, now=t, unmute_on_death=True, **kw)
            pct += step
            t += dt
        return out, t, round(pct - step, 2)

    def frozen(self, deb, pct, t, seconds, dt=0.016):
        out = None
        end = t + seconds
        while t < end:
            out = deb.update(pct, threshold=50.0, unmute_at_100=True, now=t, unmute_on_death=True)
            t += dt
        return out, t

    def test_dying_above_the_threshold_unmutes_once_the_percent_freezes(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        out, t, pct = self.play(deb, 45.0, 0.05, 200, t0=100.0)  # play from 45% to ~55%
        self.assertEqual(out, (True, True))
        out, t = self.frozen(deb, pct, t, 0.2)       # death animation, briefly: still muted
        self.assertEqual(out, (True, True))
        out, t = self.frozen(deb, pct, t, 0.2)       # frozen past 0.3 s: you died, audio back
        self.assertEqual(out, (False, True))
        out, t = self.frozen(deb, pct, t, 0.5)       # stays unmuted for the rest of the death
        self.assertEqual(out, (False, True))
        out = deb.update(0.0, threshold=50.0, unmute_at_100=True, now=t, unmute_on_death=True)
        self.assertEqual(out, (False, True))         # respawn at 0%

    def test_respawning_at_a_checkpoint_above_the_threshold_mutes_again(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        _out, t, pct = self.play(deb, 45.0, 0.05, 200, t0=100.0)
        out, t = self.frozen(deb, pct, t, 0.5)
        self.assertEqual(out, (False, True))
        out, _t, _p = self.play(deb, 52.0, 0.05, 3, t0=t)   # practice checkpoint at 52%, moving again
        self.assertEqual(out, (True, True))

    def test_slow_levels_need_a_longer_freeze(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        # A very long level: the % only ticks every 0.25 s.
        _out, t, pct = self.play(deb, 50.5, 0.01, 40, t0=100.0, dt=0.25)
        out, t = self.frozen(deb, pct, t, 0.6)       # 0.6 s between ticks is normal here
        self.assertEqual(out, (True, True))
        out, t = self.frozen(deb, pct, t, 0.6)       # 1.2 s (about 4x the usual gap): died
        self.assertEqual(out, (False, True))

    def test_off_by_default_in_the_debouncer_and_ignored_until_learned(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        # Moving, but too little seen to know its pace yet: a freeze doesn't count as a death.
        _out, t, pct = self.play(deb, 55.0, 0.05, 3, t0=100.0)
        out, t = self.frozen(deb, pct, t, 1.0)
        self.assertEqual(out, (True, True))
        deb = screen_reader.PercentStateDebouncer()
        _out, t, pct = self.play(deb, 45.0, 0.05, 200, t0=100.0)
        out = None
        for _ in range(60):  # setting off: the old behaviour, muted until the respawn
            out = deb.update(pct, threshold=50.0, unmute_at_100=True, now=t)
            t += 0.016
        self.assertEqual(out, (True, True))


class RobustnessTests(unittest.TestCase):
    """Failures that used to leave GD Quiet stuck, muted, or without your levels."""

    def test_watcher_restarts_after_an_error_and_unmutes(self) -> None:
        readings = []
        watcher = screen_reader.ScreenPercentWatcher(get_settings=lambda: {}, on_reading=readings.append)
        runs = []

        def loop() -> None:
            runs.append(1)
            if len(runs) == 1:
                raise RuntimeError("config.json is locked")
            watcher._stop.set()  # the restarted loop then exits normally

        with patch.object(watcher._stop, "wait"):
            watcher._run_guarded(loop, "screen watcher", unmute=True)
        self.assertEqual(len(runs), 2)
        self.assertEqual(len(readings), 1)
        self.assertFalse(readings[0].should_mute)

    def test_failed_settings_save_is_logged_not_raised(self) -> None:
        import web_ui

        with web_app() as (app, _api):
            with patch.object(web_ui, "save_config", side_effect=PermissionError("in use")):
                app._save_cfg()
            self.assertIn("in use", app._footer_message)

    def test_unreadable_config_is_backed_up_before_defaults_load(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text('{"level_profiles": {"id:1": ', encoding="utf-8")  # cut off mid-write
            with patch.object(config, "config_path", return_value=path):
                loaded = config.load_config()
            backups = list(Path(tmp).glob("config.unreadable-*.json"))
            self.assertEqual(loaded["level_profiles"], {})
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), '{"level_profiles": {"id:1": ')

    def test_reset_keeps_levels_and_stops_routing_to_the_old_output(self) -> None:
        cfg = dict(
            config.DEFAULT_CONFIG,
            mute_at_percent=70.0,
            level_profiles={"id:1": {"name": "Clubstep", "level_id": "1", "mute_at_percent": 60.0}},
            recording_output_id="REC",
            recording_output_renamed={"id": "REC", "name": "Speakers"},
        )
        with web_app(cfg) as (app, api):
            self.assertTrue(app.audio_ctrl.route_mode)
            st = api.reset_defaults()
            self.assertEqual(st["cfg"]["mute_at_percent"], 50.0)
            self.assertIn("id:1", st["cfg"]["level_profiles"])
            self.assertEqual(st["cfg"]["recording_output_renamed"], {"id": "REC", "name": "Speakers"})
            self.assertIsNone(st["cfg"]["recording_output_id"])
            self.assertFalse(app.audio_ctrl.route_mode)
            # Defaults are copied, not shared.
            st["cfg"]["selected_apps"].append("x.exe")
            self.assertEqual(config.DEFAULT_CONFIG["selected_apps"], [])

    def test_game_memory_levels_are_auto_added_like_screen_reading(self) -> None:
        cfg = dict(
            config.DEFAULT_CONFIG,
            level_auto_add=True,
            level_label_enabled=True,
            level_profiles={
                "id:111": {"name": "Clubstep", "level_id": "111", "enabled": False, "mute_at_percent": None},
            },
        )
        with web_app(cfg) as (app, _api):
            levels = lambda: app._snapshot_cfg()["level_profiles"]  # noqa: E731

            # Name and ID from memory: added by ID.
            app._on_level_result("Bloodbath (10565740)", "memory: Bloodbath (10565740)", None, "memory")
            self.assertEqual(levels()["id:10565740"]["name"], "Bloodbath")

            # Name only (ID reading off): still added, even though other levels have IDs.
            # OCR text without an ID would be ignored here.
            app._on_level_result("Clubstep 2", "memory: Clubstep 2", None, "memory")
            self.assertIn("clubstep2", levels())
            self.assertEqual(app._active_level_key, "clubstep2")  # not fuzzy-matched to "Clubstep"

            # The same name again matches the saved level instead of adding a copy.
            app._on_level_result("Clubstep", "memory: Clubstep", None, "memory")
            self.assertEqual(app._active_level_key, "id:111")
            self.assertEqual(len(levels()), 3)

            # A similar ID is a different level from memory (no "misread ID" guess).
            app._on_level_result("Clubstep (112)", "memory: Clubstep (112)", None, "memory")
            self.assertIn("id:112", levels())

            # Brackets in a name read from memory stay part of the name.
            label = screen_reader.memory_level_label("Bloodbath (2019)", 0, True, True)
            app._on_level_result(label, f"memory: {label}", None, "memory")
            self.assertNotIn("id:2019", levels())
            self.assertEqual(levels()["bloodbath2019"]["name"], "Bloodbath (2019)")
            label = screen_reader.memory_level_label("Bloodbath (2019)", 10565740, True, True)
            app._on_level_result(label, f"memory: {label}", None, "memory")
            self.assertEqual(app._active_level_key, "id:10565740")   # the saved Bloodbath, by ID

    def test_difficulty_is_shown_and_options_work(self) -> None:
        cfg = dict(
            config.DEFAULT_CONFIG,
            level_auto_add=True,
            level_label_enabled=True,
            level_profiles={"id:14": {"name": "Clubstep", "level_id": "14", "enabled": True, "mute_at_percent": 50.0}},
        )
        mem = screen_reader.memory_level_label
        with web_app(cfg) as (app, api):
            levels = lambda: app._snapshot_cfg()["level_profiles"]  # noqa: E731

            # A saved level picks up its stars and difficulty, and the Levels tab shows them.
            app._on_level_result(mem("Clubstep", 14, True, True, 14, "medium_demon"), "", None, "memory")
            row = next(r for r in api.get_state()["levels"] if r["key"] == "id:14")
            self.assertEqual((row["stars"], row["difficulty_name"]), (14, "Medium Demon"))

            # Off by default: a new level is added switched off with no %, but with its difficulty.
            app._on_level_result(mem("Bloodbath", 10565740, True, True, 10, "extreme_demon"), "", None, "memory")
            self.assertIsNone(levels()["id:10565740"]["mute_at_percent"])
            self.assertFalse(levels()["id:10565740"]["enabled"])
            self.assertEqual(levels()["id:10565740"]["difficulty"], "extreme_demon")

            # Starting % by difficulty: new levels get it and start switched on.
            api.set_setting("level_difficulty_start", True)
            app._on_level_result(mem("Sonic Wave", 26681070, True, True, 10, "extreme_demon"), "", None, "memory")
            self.assertEqual(levels()["id:26681070"]["mute_at_percent"], 30.0)
            self.assertTrue(levels()["id:26681070"]["enabled"])
            api.set_difficulty_start_pct("insane", "75")
            app._on_level_result(mem("Some insane", 555, True, True, 8, "insane"), "", None, "memory")
            self.assertEqual(levels()["id:555"]["mute_at_percent"], 75.0)
            api.set_difficulty_start_pct("insane", "")               # cleared: no %
            app._on_level_result(mem("Other insane", 556, True, True, 9, "insane"), "", None, "memory")
            self.assertIsNone(levels()["id:556"]["mute_at_percent"])
            self.assertEqual(api.set_difficulty_start_pct("nonsense", 5)["cfg"]["level_difficulty_start_pct"],
                             app._snapshot_cfg()["level_difficulty_start_pct"])

            # Only mute on demons: an insane level never mutes, a demon does, unknown does.
            self.assertTrue(app._level_allows_mute())                 # on the 556 insane level, option off
            api.set_setting("level_demons_only", True)
            self.assertFalse(app._level_allows_mute())
            self.assertIn("not a demon", app._level_mute_gate_text(app._snapshot_cfg()))
            app._on_level_result(mem("Clubstep", 14, True, True, 14, "medium_demon"), "", None, "memory")
            self.assertTrue(app._level_allows_mute())
            app._on_level_result(None, None, None, "no_window")         # GD closed: difficulty forgotten
            self.assertIsNone(app._active_level_difficulty)
            self.assertTrue(app._level_allows_mute())

    def test_best_and_attempts_come_from_geometry_dash(self) -> None:
        import memory_reader as mr

        cfg = dict(
            config.DEFAULT_CONFIG,
            level_label_enabled=True,
            # What GD Quiet had counted before: a practice run taken as a 100% best.
            level_profiles={"id:14": {"name": "Clubstep", "level_id": "14", "best_percent": 100.0, "attempts": 429}},
        )
        mem = screen_reader.memory_level_label
        with web_app(cfg) as (app, api):
            label = mem("Clubstep", 14, True, True, 14, "hard_demon")
            app.watcher.memory_level_info = mr.LevelInfo(
                "Clubstep", 14, 14, "hard_demon", attempts=740, best=62, practice_best=100
            )
            app.watcher.memory_level_label = str(label)
            app._on_level_result(label, "", None, "memory")
            row = next(r for r in api.get_state()["levels"] if r["key"] == "id:14")
            self.assertEqual((row["best"], row["attempts"], row["practice_best"]), (62.0, 740, 100.0))
            self.assertTrue(row["stats_from_game"])
            self.assertEqual(app._overlay_best(), 62.0)

            # Updates as you play (no new label needed).
            app.watcher.memory_level_info = mr.LevelInfo("Clubstep", 14, 14, "hard_demon", 741, 63, 100)
            app._on_level_result(None, "", None, "memory")
            self.assertEqual(app._snapshot_cfg()["level_profiles"]["id:14"]["gd_attempts"], 741)

            # Turned off: GD Quiet's own counts are left alone, nothing more is copied.
            api.set_setting("memory_read_stats", False)
            app.watcher.memory_level_info = mr.LevelInfo("Clubstep", 14, 14, "hard_demon", 800, 70, 100)
            app._on_level_result(None, "", None, "memory")
            self.assertEqual(app._snapshot_cfg()["level_profiles"]["id:14"]["gd_attempts"], 741)

            live = app._memory_reading_state({**app._snapshot_cfg(), "memory_reading_accepted": True})["live"]
            self.assertEqual((live["name"], live["difficulty_name"]), ("Clubstep", "Hard Demon"))
            self.assertIsNone(live["attempts"])   # stats reading is off

    def test_screen_counted_best_ignores_start_positions_and_counts_quick_deaths(self) -> None:
        cfg = dict(
            config.DEFAULT_CONFIG,
            level_profiles={"id:7": {"name": "Jumper", "level_id": "7", "enabled": True, "mute_at_percent": 90.0}},
        )
        with web_app(cfg) as (app, _api):
            app._active_level_key = "id:7"

            def frames(values):
                for v in values:
                    app._track_stats(reading(v, False), testing=False)

            frames([40.0 + i * 0.5 for i in range(80)])        # a start position at 40%, played to 80%
            frames([0.0, 0.0])                                  # restart from the start
            frames([0.2, 0.4, 0.6, 0.0, 0.0])                  # died at 0.6%
            frames([i * 0.5 for i in range(60)])               # a real run to 29.5%
            app._flush_stats(force=True)
            profile = app._snapshot_cfg()["level_profiles"]["id:7"]
            self.assertLess(profile["best_percent"], 30.0)       # the start-position run didn't count
            self.assertGreaterEqual(profile["best_percent"], 28.0)
            # Three runs: the start position, the one that died at 0.6% (missed before), the real run.
            self.assertEqual(profile["attempts"], 3)

    def test_one_version_behind_sees_only_that_versions_notes(self) -> None:
        import io
        import json

        body = "### What's New\r\n\r\n- New thing\r\n\r\n---\r\n\r\n### Install GD Quiet\nx\n\n---\n\n### Earlier updates\n\n#### v4.9.8\n- old"
        latest = {
            "tag_name": "v4.9.9", "body": body, "html_url": "https://github.com/x",
            "assets": [{"name": "GDQuiet-Setup.exe", "browser_download_url": "https://github.com/x/s.exe",
                        "size": 10, "digest": "sha256:" + "a" * 64}],
        }
        listing = [latest, {"tag_name": "v4.9.8", "body": "### What's New\n\n- old"}]

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()

        updater._combined_notes_cache.clear()
        with patch("urllib.request.urlopen", side_effect=[Resp(json.dumps(latest).encode()), Resp(json.dumps(listing).encode())]):
            info = updater.check_for_update(current_version="4.9.8")
        self.assertEqual(info.release_notes, "- New thing")
        updater._combined_notes_cache.clear()

    def test_difficulty_faces_are_cut_from_the_games_sprite_sheet(self) -> None:
        import plistlib
        import tempfile
        import difficulty_icons

        with tempfile.TemporaryDirectory() as tmp:
            res = Path(tmp) / "Resources"
            res.mkdir()
            sheet = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
            sheet.paste((255, 0, 0, 255), (0, 0, 40, 30))      # easy: 40x30 frame
            sheet.paste((0, 0, 255, 255), (50, 0, 80, 40))     # hard demon: 40x30 frame stored rotated (30x40)
            sheet.save(res / "GJ_GameSheet03-uhd.png")
            frames = {
                "diffIcon_01_btn_001.png": {"textureRect": "{{0,0},{40,30}}", "textureRotated": False},
                "diffIcon_06_btn_001.png": {"textureRect": "{{50,0},{40,30}}", "textureRotated": True},
            }
            with (res / "GJ_GameSheet03-uhd.plist").open("wb") as fh:
                plistlib.dump({"frames": frames}, fh)
            icons = difficulty_icons.icons_from_game_folder(Path(tmp))
            self.assertEqual(set(icons), {"easy", "hard_demon"})
            import base64
            import io as _io

            demon = Image.open(_io.BytesIO(base64.b64decode(icons["hard_demon"].split(",", 1)[1])))
            self.assertGreater(demon.width, demon.height)        # turned back the right way
            self.assertEqual(difficulty_icons.icons_from_game_folder(None), {})

    def test_geometry_dash_keys_cant_be_gd_quiet_hotkeys(self) -> None:
        with web_app() as (app, api):
            st = api.set_deafen_hotkey({"vk": 0x20, "modifiers": ["ctrl"], "label": "Ctrl+Space"})
            self.assertIsNone(st["cfg"]["deafen_hotkey"])
            self.assertIn("Space is a Geometry Dash key", st["footer_message"])
            st = api.set_watch_hotkey({"vk": 0x26, "modifiers": [], "label": "Up"})
            self.assertIsNone(st["cfg"]["watch_toggle_hotkey"])
            st = api.set_deafen_hotkey({"vk": 0x7B, "modifiers": ["ctrl", "shift"], "label": "Ctrl+Shift+F12"})
            self.assertEqual(st["cfg"]["deafen_hotkey"]["label"], "Ctrl+Shift+F12")
            self.assertEqual(st["hotkey_warnings"]["deafen"], "")
        # One saved before the check: shown as a warning.
        with web_app(dict(config.DEFAULT_CONFIG, deafen_hotkey={"vk": 0x57, "modifiers": [], "label": "W"})) as (_a, api):
            self.assertIn("W is a Geometry Dash key", api.get_state()["hotkey_warnings"]["deafen"])

    def test_reset_level_stats_survives_sync(self) -> None:
        import level_sync

        cfg = dict(config.DEFAULT_CONFIG, level_profiles={
            "id:14": {"name": "Clubstep", "level_id": "14", "best_percent": 100.0, "attempts": 429, "gd_best": 62}
        })
        with web_app(cfg) as (app, api):
            api.reset_level_stats("id:14")
            profile = app._snapshot_cfg()["level_profiles"]["id:14"]
            for k in ("best_percent", "attempts", "gd_best"):
                self.assertNotIn(k, profile)
            self.assertEqual(profile["stats_epoch"], 1)
        # The cloud still has the old numbers: they must not come back.
        old = {"name": "Clubstep", "level_id": "14", "best_percent": 100.0, "attempts": 429, "updated_at": 100.0}
        base = {"id:14": {"fp": level_sync.edit_fingerprint({k: v for k, v in old.items() if k != "updated_at"}), "t": 100.0}}
        levels, _d, _s = level_sync.merge_levels({"id:14": profile}, base, {}, {"id:14": old}, {}, now=200.0)
        self.assertNotIn("best_percent", levels["id:14"])
        self.assertEqual(levels["id:14"]["stats_epoch"], 1)

    def test_practice_runs_dont_mute_and_deaths_and_bests_are_tracked(self) -> None:
        cfg = dict(
            config.DEFAULT_CONFIG,
            mute_at_percent=50.0,
            level_profiles={"id:14": {"name": "Clubstep", "level_id": "14", "enabled": True,
                                      "mute_at_percent": 50.0, "best_percent": 40.0}},
        )
        with web_app(cfg) as (app, api):
            app._active_level_key, app._active_level_name = "id:14", "Clubstep (14)"
            fake(app.watcher).in_level = None
            # No apps are selected, so muting changes nothing on this PC; current_want_mute
            # is GD Quiet's own decision.
            with patch("ctypes.windll.user32.MessageBeep"):
                # A full run from 0 past 50% mutes, then dies at 60%: a new best and a death.
                for i in range(121):
                    app._on_screen_reading(reading(i * 0.5, i * 0.5 >= 50))
                self.assertTrue(app.current_want_mute)
                app._on_screen_reading(reading(0.0, False))
                app._on_screen_reading(reading(0.0, False))
                self.assertIn("New best on Clubstep: 60%", app._alert["text"])   # no level ID in alerts
                self.assertEqual(some(app.deaths.summary("id:14"))["total"], 1)
                # Practice: die at 70%, respawn at a checkpoint at 55%: past 50% but not muted.
                for i in range(141):
                    app._on_screen_reading(reading(i * 0.5, i * 0.5 >= 50))
                app._on_screen_reading(reading(55.0, True))
                app._on_screen_reading(reading(55.1, True))
                self.assertIs(app.runs.full_run, False)
                self.assertFalse(app._run_allows_mute())
                app._on_screen_reading(reading(55.2, True))
                self.assertFalse(app.current_want_mute)
                self.assertEqual(some(app.deaths.summary("id:14"))["total"], 2)   # 60% and 70%
                # The option off: practice mutes like before.
                api.set_setting("mute_only_full_runs", False)
                self.assertTrue(app._run_allows_mute())
            status = app._get_obs_overlay_status()
            self.assertIn("alert", status)
            self.assertEqual(app.get_deaths("id:14")["summary"]["total"], 2)

    def test_start_with_windows_only_in_the_installed_app(self) -> None:
        import web_ui

        with web_app() as (app, api):
            with patch.object(web_ui, "is_packaged_executable", return_value=False), \
                    patch.object(web_ui.autostart, "set_autostart") as set_auto:
                st = api.set_setting("start_with_windows", True)
            set_auto.assert_not_called()
            self.assertIn("installed GD Quiet", st["footer_message"])
            with patch.object(web_ui, "is_packaged_executable", return_value=True), \
                    patch.object(web_ui, "startup_executable_path", return_value=Path("C:/GD Quiet/GDQuiet.exe")), \
                    patch.object(web_ui.autostart, "set_autostart", return_value=True) as set_auto:
                api.set_setting("start_with_windows", True)
            set_auto.assert_called_once_with(True, Path("C:/GD Quiet/GDQuiet.exe"))

    def test_stuck_apps_check_uses_every_recording_output_and_the_mute_list(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, selected_apps=["spotify.exe"], recording_output_id="NEW",
                   recording_output_history=["OLD"], routed_apps_history=["chrome.exe"])
        with web_app(cfg) as (app, api):
            with patch.object(app.audio_ctrl.route, "release_stuck_apps", return_value=["spotify.exe"]) as rel:
                self.assertEqual(app._release_stuck_apps(everything=False), ["spotify.exe"])
                targets, only = rel.call_args[0]
                self.assertEqual(targets, {"OLD", "NEW"})
                self.assertEqual(only, {"spotify.exe", "chrome.exe"})
                st = api.release_stuck_apps()                     # the button checks every app
                self.assertIsNone(rel.call_args[0][1])
                self.assertIn("Moved spotify.exe back", st["footer_message"])
                app.current_want_mute = True                      # never while muting
                self.assertEqual(app._release_stuck_apps(everything=True), [])
            app._remember_routed_apps(["Discord.exe"])
            self.assertIn("discord.exe", app._snapshot_cfg()["routed_apps_history"])
            api.set_setting("recording_output_id", "NEWER")
            self.assertIn("NEWER", app._snapshot_cfg()["recording_output_history"])

    def test_favorite_levels_last_played_and_sort_setting(self) -> None:
        import level_sync

        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, level_profiles={
            "id:14": {"name": "Clubstep", "level_id": "14", "enabled": True, "mute_at_percent": 55.0},
        })
        with web_app(cfg) as (app, api):
            st = api.set_level_favorite("id:14", True)
            row = next(r for r in st["levels"] if r["key"] == "id:14")
            self.assertTrue(row["favorite"])
            self.assertFalse(next(r for r in api.set_level_favorite("id:14", False)["levels"])["favorite"])
            # Playing a level records when, for "Recently played".
            app._on_level_result(screen_reader.memory_level_label("Clubstep", 14, True, True), "", None, "memory")
            self.assertGreater(app._snapshot_cfg()["level_profiles"]["id:14"]["last_played"], 0)
            self.assertEqual(api.set_setting("levels_sort", "recent")["cfg"]["levels_sort"], "recent")
            self.assertEqual(api.set_setting("levels_sort", "random")["cfg"]["levels_sort"], "recent")
        # last_played isn't an edit: playing on one PC doesn't override a change from another.
        self.assertIn("last_played", level_sync.STAT_FIELDS)

    def test_game_memory_options(self) -> None:
        mem = screen_reader.memory_level_label
        cfg = dict(config.DEFAULT_CONFIG, level_auto_add=True, level_label_enabled=True,
                   memory_reading_accepted=True)
        with web_app(cfg) as (app, api):
            levels = lambda: app._snapshot_cfg()["level_profiles"]  # noqa: E731
            # Your own levels (ID 0) are added by default...
            app._on_level_result(mem("My level", 0, True, True), "", None, "memory")
            self.assertIn("mylevel", levels())
            # ...and not when that option is off (still detected, just not saved).
            api.set_setting("memory_auto_add_local", False)
            app._on_level_result(mem("Editor test", 0, True, True), "", None, "memory")
            self.assertNotIn("editortest", levels())
            self.assertEqual(app._active_level_name, "Editor test")
            app._on_level_result(mem("Bloodbath", 10565740, True, True), "", None, "memory")
            self.assertIn("id:10565740", levels())          # uploaded levels still are

            # Speeds only take the three choices.
            self.assertEqual(api.set_setting("memory_read_speed", "fast")["cfg"]["memory_read_speed"], "fast")
            self.assertEqual(api.set_setting("memory_level_speed", "warp")["cfg"]["memory_level_speed"], "normal")

            # Level info on the overlay can be turned off.
            app._active_level_difficulty = "extreme_demon"
            self.assertEqual(app._get_obs_overlay_status()["difficulty"], "Extreme Demon")
            api.set_setting("overlay_level_info", False)
            self.assertEqual(app._get_obs_overlay_status()["difficulty"], "")
            self.assertIsNone(app._get_obs_overlay_status()["attempts"])

            # Search again and the memory report.
            api.rescan_memory()
            fake(app.watcher).request_memory_rescan.assert_called_once()
            fake(app.watcher).memory_report.return_value = ["% reader: ok - Reading", "  found: ..."]
            report = api.get_memory_report()
            self.assertIn("memory report", report)
            self.assertIn("memory_read_speed: 'fast'", report)
            self.assertIn("% reader: ok", report)

    def test_bad_setting_values_are_rejected_without_an_error(self) -> None:
        with web_app() as (_app, api):
            st = api.set_setting("mute_at_percent", "abc")
            self.assertEqual(st["cfg"]["mute_at_percent"], 50.0)
            st = api.set_setting("not_a_setting", 1)
            self.assertNotIn("not_a_setting", st["cfg"])

    def _update_info(self, sha256: str) -> "updater.UpdateInfo":
        return updater.UpdateInfo(
            current_version="4.9.3", latest_version="5.0.0", tag_name="v5.0.0", update_available=True,
            download_url="https://github.com/x/GDQuiet-Setup.exe", release_url="https://github.com/x/releases/v5.0.0",
            asset_name="GDQuiet-Setup.exe", size_bytes=10, sha256=sha256, release_notes="", is_installer=True,
        )

    def test_with_the_launcher_updates_restart_through_it_without_a_setup_wizard(self) -> None:
        import web_ui

        with web_app() as (app, _api):
            with (
                patch("app_updates.launcher_path", return_value=Path("C:/GD Quiet/GDQuiet.exe")),
                patch("app_updates.restart_through_launcher") as restart,
                patch("app_updates.download_update") as download,
                patch.object(web_ui.threading, "Timer"),
            ):
                app._updating = True
                app._download_and_install(self._update_info("a" * 64), "Install v5.0.0 update", "Downloading")
            download.assert_not_called()                     # the launcher downloads and checks it
            restart.assert_called_once()
            self.assertEqual(restart.call_args.kwargs["target_tag"], "")   # newest
            self.assertTrue(app._closing)                     # audio restored, settings saved

    def test_clicking_install_updates_right_away_even_in_a_level(self) -> None:
        import web_ui

        with web_app() as (app, _api):
            app.watcher = fake(SimpleNamespace(in_level=True))
            app.current_want_mute = True                     # mid-run, muted
            with (
                patch("app_updates.launcher_path", return_value=Path("C:/GD Quiet/GDQuiet.exe")),
                patch("app_updates.restart_through_launcher") as restart,
                patch.object(web_ui.time, "sleep", side_effect=AssertionError("must not wait")),
                patch.object(web_ui.threading, "Timer"),
            ):
                app._updating = True
                app._download_and_install(self._update_info("a" * 64), "Install v5.0.0 update", "Downloading")
            restart.assert_called_once()
            self.assertTrue(app._closing)

    def test_going_back_to_stable_through_the_launcher_names_the_release(self) -> None:
        import web_ui

        info = self._update_info("a" * 64)
        info = updater.UpdateInfo(**{**info.__dict__, "is_downgrade": True, "tag_name": "v4.9.0"})
        with web_app() as (app, _api):
            with (
                patch("app_updates.launcher_path", return_value=Path("C:/GD Quiet/GDQuiet.exe")),
                patch("app_updates.restart_through_launcher") as restart,
                patch.object(web_ui.threading, "Timer"),
            ):
                app._download_and_install(info, "Check for updates", "Downgrading to")
            self.assertEqual(restart.call_args.kwargs["target_tag"], "v4.9.0")

    def test_launcher_is_found_from_the_environment_or_its_note(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            launcher = Path(tmp) / "GDQuiet.exe"
            launcher.write_bytes(b"MZ")
            app_exe = Path(tmp) / "GDQuietApp.exe"
            with (
                patch.object(updater, "is_packaged_executable", return_value=True),
                patch.object(updater, "current_executable_path", return_value=app_exe),
                patch.dict(os.environ, {"GDQUIET_LAUNCHER": str(launcher), "LOCALAPPDATA": tmp}),
            ):
                self.assertEqual(updater.launcher_path(), launcher)
                self.assertEqual(updater.startup_executable_path(), launcher)
            note = Path(tmp) / "GDQuiet" / "launcher.txt"
            note.parent.mkdir()
            note.write_text(str(launcher))
            with (
                patch.object(updater, "is_packaged_executable", return_value=True),
                patch.object(updater, "current_executable_path", return_value=app_exe),
                patch.dict(os.environ, {"GDQUIET_LAUNCHER": "", "LOCALAPPDATA": tmp}),
            ):
                self.assertEqual(updater.launcher_path(), launcher)
            with patch.object(updater, "is_packaged_executable", return_value=False):
                self.assertIsNone(updater.launcher_path())

    def test_update_that_cannot_launch_leaves_the_app_running(self) -> None:
        import web_ui

        with web_app() as (app, _api):
            with (
                patch("app_updates.download_update", return_value=Path("setup.exe")),
                patch("app_updates.current_executable_path", return_value=Path("GDQuiet.exe")),
                patch("app_updates.launch_update_swap_and_restart", side_effect=OSError("PowerShell is blocked")),
            ):
                app._updating = True
                app._download_and_install(self._update_info("a" * 64), "Install v5.0.0 update", "Downloading")
            self.assertFalse(app._closing)  # watching, hotkeys and sync were never stopped
            self.assertFalse(app._updating)
            self.assertIn("PowerShell is blocked", app._footer_message)

    def test_update_without_a_checksum_opens_the_release_page_instead(self) -> None:
        import web_ui

        unverified = self._update_info("")
        with web_app() as (app, _api):
            with (
                patch("app_updates.check_for_update", return_value=unverified),
                patch("app_updates.download_update") as download,
                patch("webbrowser.open") as browser,
            ):
                app._download_and_install(unverified, "Install v5.0.0 update", "Downloading")
            download.assert_not_called()
            browser.assert_called_once_with(unverified.release_url)
            self.assertFalse(app._closing)



class MuteZoneTests(unittest.TestCase):
    def test_debouncer_unmutes_at_the_end_of_the_zone(self) -> None:
        deb = screen_reader.PercentStateDebouncer(missing_timeout_s=0.6)
        self.assertEqual(deb.update(39.0, 40.0, False, now=1.0, mute_until=85.0), (False, True))
        self.assertEqual(deb.update(40.2, 40.0, False, now=1.1, mute_until=85.0), (True, True))
        self.assertEqual(deb.update(84.9, 40.0, False, now=8.0, mute_until=85.0), (True, True))
        # One frame at the end could be a misread: two in a row bring audio back.
        self.assertEqual(deb.update(85.1, 40.0, False, now=8.05, mute_until=85.0), (True, True))
        self.assertEqual(deb.update(85.2, 40.0, False, now=8.1, mute_until=85.0), (False, True))
        self.assertEqual(deb.update(97.0, 40.0, False, now=9.0, mute_until=85.0), (False, True))

    def test_debouncer_ignores_an_end_below_the_threshold(self) -> None:
        deb = screen_reader.PercentStateDebouncer(missing_timeout_s=0.6)
        self.assertEqual(deb.update(49.0, 50.0, False, now=1.0, mute_until=30.0), (False, True))
        self.assertEqual(deb.update(50.5, 50.0, False, now=1.1, mute_until=30.0), (True, True))
        self.assertEqual(deb.update(51.0, 50.0, False, now=1.2, mute_until=30.0), (True, True))

    def test_zone_end_uses_the_level_then_the_overall_setting(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, mute_at_percent=40.0, mute_until_percent=90.0)
        with web_app(cfg) as (app, api):
            self.assertEqual(app._mute_zone_end(app._snapshot_cfg()), 90.0)
            api.add_level("Clubstep", 40, "14")
            app._on_level_result("Clubstep (14)", "", None, "ok")
            self.assertEqual(app._watcher_settings()["mute_zone_end"], 90.0)
            st = api.set_level_mute_until("id:14", "80")
            self.assertEqual(next(r for r in st["levels"] if r["key"] == "id:14")["until"], 80.0)
            self.assertEqual(app._watcher_settings()["mute_zone_end"], 80.0)
            # Must be above the level's mute %.
            api.set_level_mute_until("id:14", "30")
            self.assertEqual(app.cfg["level_profiles"]["id:14"]["mute_until_percent"], 80.0)
            self.assertIn("above the mute %", app._footer_message)
            # Cleared: back to the overall setting; 0 there means no zone.
            api.set_level_mute_until("id:14", "")
            self.assertEqual(app._watcher_settings()["mute_zone_end"], 90.0)
            api.set_setting("mute_until_percent", 0)
            self.assertIsNone(app._watcher_settings()["mute_zone_end"])
            self.assertNotIn("mute_zone_end", app.cfg)

    def test_levels_filter_setting_is_validated(self) -> None:
        with web_app() as (app, api):
            api.set_setting("levels_filter", "demons")
            self.assertEqual(app.cfg["levels_filter"], "demons")
            api.set_setting("levels_filter", "bogus")
            self.assertEqual(app.cfg["levels_filter"], "demons")


class AudioMixerTests(unittest.TestCase):
    """The Audio mixer tab: each app's own volume while GD Quiet is muting."""

    def setUp(self) -> None:
        import web_ui

        tray = patch.object(web_ui.GDQuietWebApp, "_start_tray_icon")
        tray.start()
        self.addCleanup(tray.stop)

    def test_levels_follow_the_default_unless_an_app_has_its_own(self) -> None:
        import web_ui

        cfg = dict(config.DEFAULT_CONFIG, selected_apps=["spotify.exe", "chrome.exe", "discord.exe"],
                   app_mute_volumes={"chrome.exe": 35, "discord.exe": 100})
        # Mute is the default action: spotify is muted, chrome turned down, discord left alone.
        self.assertEqual(web_ui.mute_levels(cfg), {"spotify.exe": None, "chrome.exe": 35.0})
        cfg["audio_mode"], cfg["ducking_volume"] = "duck", 20.0
        self.assertEqual(web_ui.mute_levels(cfg), {"spotify.exe": 20.0, "chrome.exe": 35.0})
        # 0 always mutes, even when the default is Duck.
        cfg["app_mute_volumes"] = {"chrome.exe": 0}
        self.assertEqual(web_ui.mute_levels(cfg)["chrome.exe"], None)

    def test_fade_heads_toward_each_apps_own_level(self) -> None:
        import web_ui

        cfg = dict(config.DEFAULT_CONFIG, selected_apps=["spotify.exe", "chrome.exe"],
                   app_mute_volumes={"chrome.exe": 40})
        self.assertEqual(web_ui.fade_levels(cfg, 100.0), {"spotify.exe": 100.0, "chrome.exe": 100.0})
        self.assertEqual(web_ui.fade_levels(cfg, 50.0), {"spotify.exe": 50.0, "chrome.exe": 70.0})
        self.assertEqual(web_ui.fade_levels(cfg, 0.0), {"spotify.exe": 0.0, "chrome.exe": 40.0})

    def test_controller_mutes_some_apps_and_turns_others_down(self) -> None:
        spotify = FakeSession("spotify.exe", 1, volume=0.9)
        chrome = FakeSession("chrome.exe", 2, volume=0.8)
        obs = FakeSession("obs64.exe", 3, volume=0.5)
        ctrl = window_audio.AudioMuteController()
        with patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[spotify, chrome, obs]):
            ctrl.apply_levels({"spotify.exe": None, "chrome.exe": 30.0})
            self.assertEqual(spotify.SimpleAudioVolume.muted, 1)
            self.assertAlmostEqual(chrome.SimpleAudioVolume.volume, 0.3)
            self.assertEqual(obs.SimpleAudioVolume.volume, 0.5)
            # Levels swap mid-mute: each app comes back from the old one first.
            ctrl.apply_levels({"spotify.exe": 50.0, "chrome.exe": None})
            self.assertEqual(spotify.SimpleAudioVolume.muted, 0)
            self.assertAlmostEqual(spotify.SimpleAudioVolume.volume, 0.5)
            self.assertEqual(chrome.SimpleAudioVolume.muted, 1)
            self.assertAlmostEqual(chrome.SimpleAudioVolume.volume, 0.8)
            ctrl.restore()
        self.assertEqual((spotify.SimpleAudioVolume.muted, spotify.SimpleAudioVolume.volume), (0, 0.9))
        self.assertEqual((chrome.SimpleAudioVolume.muted, chrome.SimpleAudioVolume.volume), (0, 0.8))
        self.assertFalse(ctrl.has_active_effect)

    def test_recording_mode_only_moves_muted_apps(self) -> None:
        audio = window_audio.AudioController()
        audio.route_mode = True
        with (
            patch.object(audio.route, "apply") as route_apply,
            patch.object(audio.apps, "apply_levels") as apps_apply,
        ):
            audio.apply_levels({"spotify.exe": None, "chrome.exe": 30.0})
        route_apply.assert_called_once_with(["spotify.exe"])
        apps_apply.assert_called_once_with({"chrome.exe": 30.0})

    def test_api_saves_levels_and_reapplies_while_muting(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, selected_apps=["spotify.exe"])
        with web_app(cfg) as (app, api):
            st = api.set_app_mute_volume("Spotify.exe", 42.4)
            self.assertEqual(st["cfg"]["app_mute_volumes"], {"spotify.exe": 42})
            channel = st["mixer"]["channels"][0]
            self.assertEqual((channel["process_name"], channel["level"], channel["custom"]), ("spotify.exe", 42, True))
            self.assertIsNone(api.set_app_mute_volume("spotify.exe", "nan")["cfg"]["app_mute_volumes"].get("x"))
            self.assertEqual(app.cfg["app_mute_volumes"], {"spotify.exe": 42})

            applied: list[dict] = []
            app.audio_ctrl.apply_levels = fake(lambda levels: applied.append(dict(levels)))
            app._apply_mute_state(True)
            self.assertTrue(wait_until(lambda: applied == [{"spotify.exe": 42.0}]))
            api.set_app_mute_volume("spotify.exe", 10)
            self.assertTrue(wait_until(lambda: applied[-1:] == [{"spotify.exe": 10.0}]))
            st = api.set_app_mute_volume("spotify.exe", None)   # back to the default (mute)
            self.assertEqual(st["mixer"]["channels"][0]["custom"], False)
            self.assertTrue(wait_until(lambda: applied[-1:] == [{"spotify.exe": None}]))
            app._apply_mute_state(False)

    def test_default_strip_is_the_audio_action(self) -> None:
        with web_app() as (_app, api):
            st = api.set_default_mute_volume(25)
            self.assertEqual((st["cfg"]["audio_mode"], st["cfg"]["ducking_volume"]), ("duck", 25.0))
            self.assertEqual((st["mixer"]["default"], st["mixer"]["default_mode"]), (25, "duck"))
            st = api.set_default_mute_volume(0)
            self.assertEqual(st["cfg"]["audio_mode"], "mute")
            self.assertEqual(st["mixer"]["default_mode"], "mute")
            st = api.reset_app_mute_volumes()
            self.assertEqual(st["cfg"]["app_mute_volumes"], {})

    def test_preview_plays_the_levels_then_restores_without_deafening(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, selected_apps=["spotify.exe"], app_mute_volumes={"spotify.exe": 30})
        with web_app(cfg) as (app, api):
            applied: list[dict] = []
            restored: list[bool] = []
            app.audio_ctrl.apply_levels = fake(lambda levels: applied.append(dict(levels)))
            app.audio_ctrl.restore = fake(lambda: restored.append(True))
            app.discord_ctrl.set_deafened = fake(lambda *a: self.fail("a preview must not touch Discord"))
            app.PREVIEW_S = 0.2
            st = api.preview_mixer()
            self.assertTrue(st["mixer"]["previewing"])
            self.assertEqual(applied, [{"spotify.exe": 30.0}])
            self.assertTrue(wait_until(lambda: not app._previewing and restored))
            app.discord_ctrl.set_deafened = fake(lambda *a: None)

    def test_saved_levels_are_cleaned_when_loaded(self) -> None:
        data = dict(config.DEFAULT_CONFIG, app_mute_volumes={"Spotify.exe": "55", "bad.exe": "x", "": 3,
                                                              "loud.exe": 250, "nan.exe": float("nan"), "b.exe": True})
        config.fix_setting_types(data)
        self.assertEqual(data["app_mute_volumes"], {"spotify.exe": 55, "loud.exe": 100})

    def test_mixer_tab_is_wired(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        html = (repo_root / "app" / "ui" / "index.html").read_text(encoding="utf-8")
        js = "\n".join(p.read_text(encoding="utf-8") for p in sorted((repo_root / "app" / "ui").glob("app*.js")))
        self.assertIn('data-page="mixer"', html)
        self.assertIn('id="view-mixer"', html)
        import web_ui

        for name in ("set_app_mute_volume", "set_default_mute_volume", "reset_app_mute_volumes",
                     "preview_mixer", "stop_mixer_preview", "get_mixer_meters"):
            self.assertIn(name, js)
            self.assertTrue(callable(getattr(web_ui.WebApi, name)))


class StagesLevelsClipsTests(unittest.TestCase):
    """v6.4.0: mute stages, mixer levels per level, OBS auto-clips."""

    def setUp(self) -> None:
        import web_ui

        tray = patch.object(web_ui.GDQuietWebApp, "_start_tray_icon")
        tray.start()
        self.addCleanup(tray.stop)

    def test_stage_volume_is_the_last_step_reached_before_the_threshold(self) -> None:
        import web_ui

        stages = [{"at": 30, "volume": 70}, {"at": 45, "volume": 40}, {"at": 80, "volume": 10}]
        self.assertIsNone(web_ui.stage_volume_for(20.0, 50.0, stages))
        self.assertEqual(web_ui.stage_volume_for(30.0, 50.0, stages), 70.0)
        self.assertEqual(web_ui.stage_volume_for(47.0, 50.0, stages), 40.0)
        # Past the mute % steps no longer apply: after the mute zone, a death or 100%, audio is fully back.
        self.assertIsNone(web_ui.stage_volume_for(85.0, 50.0, stages))
        self.assertIsNone(web_ui.stage_volume_for(50.0, 50.0, stages))
        self.assertIsNone(web_ui.stage_volume_for(None, 50.0, stages))

    def test_stages_never_go_below_an_apps_own_level(self) -> None:
        import web_ui

        cfg = dict(config.DEFAULT_CONFIG, selected_apps=["spotify.exe", "chrome.exe", "obs64.exe"],
                   app_mute_volumes={"chrome.exe": 60, "obs64.exe": 100})
        levels = web_ui.pre_mute_levels(cfg, None, 40.0)
        self.assertEqual(levels, {"spotify.exe": 40.0, "chrome.exe": 60.0})   # obs64 untouched
        # With a fade too, the quieter one wins.
        self.assertEqual(web_ui.pre_mute_levels(cfg, 20.0, 40.0)["spotify.exe"], 20.0)

    def test_screen_reading_steps_down_then_mutes(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, mute_at_percent=50.0, mute_stages=[{"at": 30, "volume": 60}])
        with web_app(cfg) as (app, _api):
            calls: list[tuple] = []
            app._apply_mute_state = fake(lambda muted, **kw: calls.append((muted, kw.get("stage_volume"))))
            app._on_screen_reading(reading(20.0, False))
            app._on_screen_reading(reading(31.0, False))
            app._on_screen_reading(reading(50.5, True))
        self.assertEqual(calls, [(False, 60.0), (True, None)])

    def test_set_mute_stages_cleans_and_sorts(self) -> None:
        with web_app() as (_app, api):
            st = api.set_mute_stages([{"at": "45", "volume": 30}, {"at": 20, "volume": 80}, {"at": "x", "volume": 1}])
        self.assertEqual(st["cfg"]["mute_stages"], [{"at": 20.0, "volume": 80}, {"at": 45.0, "volume": 30}])
        self.assertEqual(st["mixer"]["stages"], st["cfg"]["mute_stages"])

    def test_a_level_can_have_its_own_mixer_levels(self) -> None:
        import web_ui

        cfg = dict(config.DEFAULT_CONFIG, selected_apps=["spotify.exe", "chrome.exe"], level_label_enabled=True,
                   app_mute_volumes={"chrome.exe": 50},
                   level_profiles={"id:1": {"name": "Bloodbath", "level_id": "1", "enabled": True, "mute_at_percent": 40.0}})
        with web_app(cfg) as (app, api):
            st = api.set_app_mute_volume("spotify.exe", 30, "id:1")
            self.assertEqual(st["cfg"]["level_profiles"]["id:1"]["app_mute_volumes"], {"spotify.exe": 30})
            self.assertEqual(st["cfg"]["app_mute_volumes"], {"chrome.exe": 50})   # overall levels untouched
            row = next(lv for lv in st["levels"] if lv["key"] == "id:1")
            self.assertEqual(row["mix"], {"spotify.exe": 30})

            # Only while that level is played.
            self.assertEqual(web_ui.mute_levels(app.cfg, app._mixer_profile()), {"spotify.exe": None, "chrome.exe": 50.0})
            app._active_level_key = "id:1"
            self.assertEqual(web_ui.mute_levels(app.cfg, app._mixer_profile()), {"spotify.exe": 30.0, "chrome.exe": 50.0})
            fake(app.watcher).in_level = True   # "playing" only while you're in the level
            self.assertEqual(app.get_state()["mixer"]["playing_level"], "id:1")
            fake(app.watcher).in_level = False
            self.assertEqual(app.get_state()["mixer"]["playing_level"], "")

            st = api.reset_app_mute_volumes("id:1")
            self.assertNotIn("app_mute_volumes", st["cfg"]["level_profiles"]["id:1"])

    def test_level_mixer_levels_are_cleaned_when_loaded(self) -> None:
        data = dict(config.DEFAULT_CONFIG, level_profiles={
            "a": {"name": "A", "app_mute_volumes": {"Spotify.exe": "40", "bad": "x"}},
            "b": {"name": "B", "app_mute_volumes": "nope"},
        })
        config.fix_setting_types(data)
        self.assertEqual(data["level_profiles"]["a"]["app_mute_volumes"], {"spotify.exe": 40})
        self.assertNotIn("app_mute_volumes", data["level_profiles"]["b"])

    def test_auto_clip_only_when_turned_on(self) -> None:
        with web_app() as (app, api):
            saved: list[tuple] = []
            app.obs_clipper.save_clip = fake(lambda reason, **kw: saved.append((reason, kw)) or True)
            app._active_level_name = "Bloodbath (10565740)"
            app._auto_clip("best", 87.5)
            self.assertEqual(saved, [])          # off by default
            api.set_setting("obs_clip_enabled", True)
            app._auto_clip("best", 87.5)
            api.set_setting("obs_clip_on_complete", False)
            app._auto_clip("complete", 100.0)
            self.assertEqual(saved, [("Bloodbath 87.5% new best", {
                "delay_s": 1.5, "rename_to": "Bloodbath 87.5% new best", "folder": None, "run_started_at": None})])
            api.set_setting("obs_clip_folders", True)
            api.set_setting("obs_clip_on_complete", True)
            app._auto_clip("complete", 100.0)
            self.assertEqual(saved[-1], ("Bloodbath complete", {
                "delay_s": 3.0, "rename_to": "Bloodbath complete", "folder": "Bloodbath", "run_started_at": None}))
            app._auto_clip("best", 90.0, 123.0)
            self.assertEqual(saved[-1][1]["run_started_at"], 123.0)
            api.set_setting("obs_clip_rename", False)
            app._auto_clip("complete", 100.0)
            self.assertEqual((saved[-1][1]["rename_to"], saved[-1][1]["folder"]), (None, None))

    def test_only_a_real_new_best_clips_even_before_the_profile_is_saved(self) -> None:
        with web_app() as (app, api):
            saved: list[str] = []
            app._auto_clip = fake(lambda kind, pct, started_at=None: saved.append(f"{kind} {pct:g}"))
            app._announce = fake(lambda *a, **k: None)
            app._active_level_name = "Bloodbath (10565740)"
            app._run_best_before = 50.0
            run = {"type": "run_end", "level": "id:10565740", "full": True, "completed": False}
            app._on_run_end({**run, "peak": 60.0})     # new best
            app._on_run_end({**run, "peak": 55.0})     # beats the old 50%, not the new 60%
            app._on_run_end({**run, "peak": 70.0, "full": False})   # practice / start position
            app._on_run_end({**run, "peak": 65.0})     # new best again
            self.assertEqual(saved, ["best 60", "best 65"])
            self.assertEqual(app._best_to_beat("id:10565740"), 65.0)

    def test_clip_checklist_state_comes_from_the_last_talk_with_obs(self) -> None:
        with web_app() as (app, api):
            checks = app.get_state()["obs_clips"]["checks"]
            self.assertIsNone(checks["connected"])
            app.obs_clipper._note_failure("OBS refused the password. Check it in OBS.")
            checks = app.get_state()["obs_clips"]["checks"]
            self.assertTrue(checks["connected"])
            self.assertFalse(checks["auth"])
            app.obs_clipper._note_failure("Couldn't reach OBS.")
            self.assertFalse(app.get_state()["obs_clips"]["checks"]["connected"])

    def test_hiding_game_audio_is_off_by_default_and_needs_a_recording_output(self) -> None:
        self.assertFalse(config.DEFAULT_CONFIG["hide_game_audio"])
        self.assertFalse(config.DEFAULT_CONFIG["obs_clip_long_attempts"])
        with web_app() as (app, api):
            calls: list = []
            app.audio_ctrl.hide_game = fake(lambda target: calls.append(("hide", target)))
            app.audio_ctrl.show_game = fake(lambda: calls.append(("show",)))
            api.set_setting("hide_game_audio", True)
            self.assertEqual(calls[-1], ("show",))     # no recording output yet
            self.assertIn("recording output", app.get_state()["recording"]["game_status"])
            api.set_setting("recording_output_id", "{rec}")
            self.assertEqual(calls[-1], ("hide", "{rec}"))
            # Works without "Keep audio in recordings": muted apps then stay silenced, not routed.
            api.set_setting("keep_audio_in_recordings", False)
            self.assertEqual(calls[-1], ("hide", "{rec}"))
            self.assertFalse(app.audio_ctrl.route_mode)
            api.set_setting("hide_game_audio", False)
            self.assertEqual(calls[-1], ("show",))

    def test_game_audio_hand_over_keeps_the_recording_output_muted_correctly(self) -> None:
        ctrl = window_audio.AudioController()
        ctrl.game.apply = fake(lambda target: setattr(ctrl.game, "target_id", target))
        ctrl.game.release = fake(lambda keep_device_muted=False: setattr(ctrl.game, "target_id", None))
        ctrl.route.target_id = "{rec}"
        # A mute is in progress (it muted the device, which was unmuted before).
        ctrl.route._target_was_muted = False
        ctrl.hide_game("{rec}")
        self.assertFalse(ctrl.game.device_was_muted)          # the real "before" is kept
        self.assertIsNone(ctrl.route._target_was_muted)       # so the mute ending won't unmute it
        self.assertTrue(ctrl.route.keep_target_muted())
        ctrl.route._routed = {1: ("spotify.exe", 0.0)}         # still muting when it's turned off
        ctrl.show_game()
        self.assertFalse(ctrl.route._target_was_muted)        # the mute unmutes it when it ends
        self.assertFalse(ctrl.route.keep_target_muted())

    def test_geometry_dash_is_moved_again_if_something_puts_it_back(self) -> None:
        outputs: dict[int, str] = {}

        class Policy:
            available = True

            def set_app_output(self, pid, device_id):
                outputs[pid] = f"\\\\?\\SWD#MMDEVAPI#{device_id}#x" if device_id else ""
                return True

            def get_app_output(self, pid):
                return outputs.get(pid)

        class Volume:
            muted = 0

            def GetMute(self):
                return self.muted

            def SetMute(self, value, _ctx):
                self.muted = value

        device = SimpleNamespace(EndpointVolume=Volume())
        hider = window_audio.GameAudioHider()
        hider._policy = Policy()  # pyright: ignore[reportAttributeAccessIssue]
        with patch.object(window_audio, "_output_device_by_id", return_value=device), \
                patch.object(window_audio, "_is_default_output", return_value=False), \
                patch.object(window_audio.GameAudioHider, "_game_pids", staticmethod(lambda: [42])), \
                patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[]):
            hider.apply("{rec}")
            self.assertIn("{rec}", outputs[42])
            self.assertTrue(device.EndpointVolume.muted)
            hider.apply("{rec}")
            self.assertEqual(hider.reroutes, 0)          # still there: left alone
            outputs[42] = ""                             # Windows put it back on the headphones
            hider.apply("{rec}")
            self.assertIn("{rec}", outputs[42])
            self.assertEqual(hider.reroutes, 1)
            hider.release()
            self.assertEqual(outputs[42], "")
            self.assertFalse(device.EndpointVolume.muted)  # it was unmuted before

    def test_game_audio_is_checked_while_muting_too(self) -> None:
        with web_app() as (app, api):
            calls: list = []
            app.audio_ctrl.hide_game = fake(lambda target: calls.append(target))
            api.set_setting("recording_output_id", "{rec}")
            api.set_setting("hide_game_audio", True)
            calls.clear()
            app._game_audio_checked_at = 0.0
            app._check_game_audio()
            self.assertEqual(calls, ["{rec}"])
            app._check_game_audio()                      # too soon: waits a few seconds
            self.assertEqual(calls, ["{rec}"])

    def test_leaving_a_level_only_counts_after_a_moment(self) -> None:
        with web_app() as (app, api):
            told: list[str] = []
            app.obs_clipper.level_entered = fake(lambda: told.append("enter"))
            app.obs_clipper.level_left = fake(lambda: told.append("leave"))
            app._tell_clipper_level(True)
            app._tell_clipper_level(False)            # a misread / quick retry through the menu
            app._tell_clipper_level(True)
            self.assertEqual(told, ["enter"])         # never stopped, never restarted
            app._tell_clipper_level(False)
            app._clip_out_since = __import__("time").monotonic() - 2.0    # really out for 2 s
            app._tell_clipper_level(False)
            self.assertEqual(told, ["enter", "leave"])
            app._tell_clipper_level(True)
            self.assertEqual(told, ["enter", "leave", "enter"])

    def test_no_recording_when_neither_new_best_nor_complete_clips(self) -> None:
        with web_app() as (app, api):
            api.set_setting("obs_clip_enabled", True)
            api.set_setting("obs_clip_long_attempts", True)
            self.assertTrue(app._obs_clip_options()["long_record"])
            api.set_setting("obs_clip_on_best", False)
            self.assertTrue(app._obs_clip_options()["long_record"])    # completions still clip
            api.set_setting("obs_clip_on_complete", False)
            self.assertFalse(app._obs_clip_options()["long_record"])

    def test_gd_quiets_recording_stops_if_geometry_dash_closes_in_a_level(self) -> None:
        import web_ui

        with web_app() as (app, api):
            left: list = []
            app.obs_clipper.level_left = fake(lambda: left.append(1))
            app.obs_clipper._own_recording = True
            app._clip_in_level = True
            with patch.object(web_ui.psutil, "process_iter", return_value=[SimpleNamespace(info={"name": "GeometryDash.exe"})]):
                app._check_clip_recording()
            self.assertEqual(left, [])                 # still running: nothing to do
            app._clip_recording_checked_at = 0.0
            with patch.object(web_ui.psutil, "process_iter", return_value=[]):
                app._check_clip_recording()
            self.assertEqual(left, [1])
            self.assertFalse(app._clip_in_level)

    def test_stuck_app_cleanup_leaves_a_hidden_geometry_dash_alone(self) -> None:
        with web_app() as (app, api):
            api.set_setting("recording_output_id", "{rec}")
            seen: dict = {}
            app.audio_ctrl.route.release_stuck_apps = fake(lambda targets, only, skip=(): seen.update(skip=set(skip)) or [])
            app._release_stuck_apps(everything=True)
            self.assertEqual(seen["skip"], set())
            app.audio_ctrl.game.target_id = "{rec}"            # Geometry Dash moved there on purpose
            app._release_stuck_apps(everything=True)
            self.assertEqual(seen["skip"], {"geometrydash.exe"})

    def test_obs_password_is_stored_encrypted(self) -> None:
        with web_app() as (app, api):
            st = api.set_obs_password("hunter2")
            self.assertTrue(st["obs_clips"]["has_password"])
            self.assertNotIn("hunter2", app.cfg["obs_ws_password_enc"])
            self.assertEqual(app._obs_password(), "hunter2")
            # Not settable (or readable) as a plain setting.
            api.set_setting("obs_ws_password_enc", "plain")
            self.assertEqual(app._obs_password(), "hunter2")
            self.assertFalse(api.set_obs_password("")["obs_clips"]["has_password"])


class StartposGroupTests(unittest.TestCase):
    """Levels tab: startpos copies are listed under the level they're a copy of."""

    def test_startpos_names_are_recognised(self) -> None:
        for name in ("Bloodbath Startpos", "Bloodbath (start pos)", "Bloodbath SP", "[Start Position] Bloodbath",
                     "bloodbath startpos copy", "Bloodbath start-pos", "BLOODBATH STARTPOSITIONS"):
            self.assertEqual(profiles.startpos_base(name), "bloodbath", name)
        for name in ("Bloodbath", "Spacial Rend", "Space Pirates", "Sp00ky", "Startpos", ""):
            self.assertIsNone(profiles.startpos_base(name), name)

    def test_copies_go_under_their_saved_level(self) -> None:
        saved = {
            "id:1": {"name": "Bloodbath", "attempts": 5},
            "id:2": {"name": "Bloodbath Startpos"},
            "id:3": {"name": "Bloodbath (SP)"},
            "id:4": {"name": "Acu startpos"},        # Acu isn't saved: stays on its own
            "id:5": {"name": "Sonic Wave"},
            "id:6": {"name": "Sonic Wav startpos"},   # one letter off: still Sonic Wave's
            "id:7": {"name": "Bloodbath", "attempts": 99},   # same name, played more
        }
        self.assertEqual(profiles.startpos_parents(saved), {"id:2": "id:7", "id:3": "id:7", "id:6": "id:5"})

    def test_abbreviated_copies_go_under_their_level(self) -> None:
        self.assertEqual(profiles.name_initials("Theory of Everything 2"), "toe2")
        saved = {
            "id:18": {"name": "Theory of Everything 2"},
            "a": {"name": "ToE 2 startpos"},
            "b": {"name": "TOE2 SP"},
            "id:sw": {"name": "Sonic Wave"},
            "c": {"name": "SW startpos"},
            "id:bloodbath": {"name": "Bloodbath"},
            "d": {"name": "B startpos"},       # one letter: too short to guess from
        }
        self.assertEqual(profiles.startpos_parents(saved), {"a": "id:18", "b": "id:18", "c": "id:sw"})

    def test_group_under_picks_or_blocks_a_level(self) -> None:
        saved = {
            "id:bb": {"name": "Bloodbath"},
            "x": {"name": "BB startpos", "startpos_parent": "id:bb"},     # picked by hand
            "y": {"name": "Bloodbath startpos", "startpos_parent": "none"},  # kept on its own
            "z": {"name": "Bloodbath startpos", "startpos_parent": "gone"},  # level removed: automatic again
        }
        self.assertEqual(profiles.startpos_parents(saved), {"x": "id:bb", "z": "id:bb"})

    def test_group_under_api(self) -> None:
        import web_ui

        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, level_group_startpos=True, level_profiles={
            "id:1": {"name": "Bloodbath", "level_id": "1"},
            "id:2": {"name": "BB startpos", "level_id": "2"},
        })
        with patch.object(web_ui.GDQuietWebApp, "_start_tray_icon"), web_app(cfg) as (_app, api):
            rows = {r["key"]: r for r in api.set_level_parent("id:2", "id:1")["levels"]}
            self.assertEqual((rows["id:2"]["parent"], rows["id:2"]["parent_choice"]), ("id:1", "id:1"))
            rows = {r["key"]: r for r in api.set_level_parent("id:2", "none")["levels"]}
            self.assertEqual(rows["id:2"]["parent"], "")
            rows = {r["key"]: r for r in api.set_level_parent("id:2", "")["levels"]}
            self.assertEqual(rows["id:2"]["parent_choice"], "")
            rows = {r["key"]: r for r in api.set_level_parent("id:2", "id:2")["levels"]}   # not under itself
            self.assertEqual(rows["id:2"]["parent_choice"], "")

    def test_levels_state_says_where_each_copy_goes(self) -> None:
        import web_ui

        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True, level_profiles={
            "id:1": {"name": "Bloodbath", "level_id": "1"},
            "id:2": {"name": "Bloodbath Startpos", "level_id": "2"},
        })
        with patch.object(web_ui.GDQuietWebApp, "_start_tray_icon"), web_app(cfg) as (_app, api):
            rows = {r["key"]: r for r in api.get_state()["levels"]}
            # Off until turned on: listed as before.
            self.assertEqual((rows["id:2"]["parent"], rows["id:2"]["startpos"]), ("", False))
            rows = {r["key"]: r for r in api.set_setting("level_group_startpos", True)["levels"]}
        self.assertEqual((rows["id:2"]["parent"], rows["id:2"]["startpos"]), ("id:1", True))
        self.assertEqual((rows["id:1"]["parent"], rows["id:1"]["startpos"]), ("", False))


class PauseAndPlayingNowTests(unittest.TestCase):
    def setUp(self) -> None:
        import web_ui

        tray = patch.object(web_ui.GDQuietWebApp, "_start_tray_icon")
        tray.start()
        self.addCleanup(tray.stop)

    @staticmethod
    def _frozen(death: bool, pause: bool, seconds: float) -> bool:
        deb = screen_reader.PercentStateDebouncer(missing_timeout_s=1.0)
        t, pct = 0.0, 0.0
        while pct < 30:
            pct = round(pct + 0.1, 2)
            t += 1 / 60
            deb.update(pct, 10.0, True, now=t, unmute_on_death=death, unmute_on_pause=pause)
        muted = True
        for _ in range(int(seconds * 60)):
            t += 1 / 60
            muted = deb.update(30.0, 10.0, True, now=t, unmute_on_death=death, unmute_on_pause=pause)[0]
        return muted

    def test_pausing_brings_audio_back_once_it_is_clearly_a_pause(self) -> None:
        self.assertTrue(self._frozen(death=False, pause=True, seconds=1.0))    # could still be a death
        self.assertFalse(self._frozen(death=False, pause=True, seconds=2.5))   # a pause: audio back
        self.assertTrue(self._frozen(death=False, pause=False, seconds=2.5))   # setting off: stays muted
        self.assertTrue(self._frozen(death=True, pause=False, seconds=2.5))    # death on, pause off: mutes again
        self.assertFalse(self._frozen(death=True, pause=True, seconds=2.5))

    def test_pause_setting_is_on_by_default(self) -> None:
        self.assertTrue(config.DEFAULT_CONFIG["unmute_on_pause"])

    def test_playing_now_only_while_in_the_level(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, level_label_enabled=True,
                   level_profiles={"id:18": {"name": "Theory of Everything 2", "level_id": "18"}})
        with web_app(cfg) as (app, api):
            app._active_level_key = "id:18"
            watcher = fake(app.watcher)   # a stand-in (the real watcher isn't started in tests)
            watcher.in_level = True
            self.assertTrue(api.get_state()["levels"][0]["active"])
            watcher.in_level = False                     # back in the menus
            self.assertFalse(api.get_state()["levels"][0]["active"])
            # Without game memory: the % was seen in the last few seconds.
            watcher.in_level = None
            app._last_percent_seen_at = web_ui_time()
            self.assertTrue(api.get_state()["levels"][0]["active"])
            app._last_percent_seen_at = web_ui_time() - 10
            self.assertFalse(api.get_state()["levels"][0]["active"])
            self.assertEqual(app._active_level_key, "id:18")   # still the level its settings come from


def web_ui_time() -> float:
    import time

    return time.monotonic()


class DeathFlickerTests(unittest.TestCase):
    """From a real log: died at 15.72%, the % then read 15%, and GD Quiet muted again
    (Discord: undeafen, deafen, undeafen) until the respawn."""

    @staticmethod
    def _die_at(peak: float):
        deb = screen_reader.PercentStateDebouncer(missing_timeout_s=1.0)
        t, pct = 0.0, 0.0
        while pct < peak:
            pct = round(min(peak, pct + 0.1), 2)
            t += 1 / 60
            deb.update(pct, 5.0, True, now=t, unmute_on_death=True)
        last = (True, True)
        for _ in range(40):
            t += 1 / 60
            last = deb.update(peak, 5.0, True, now=t, unmute_on_death=True)
        return deb, t, last

    def test_a_lower_read_after_dying_does_not_mute_again(self) -> None:
        deb, t, last = self._die_at(15.72)
        self.assertEqual(last, (False, True))          # died: audio back
        for p in (15.0, 15.0, 15.0, 0.01, 0.01, 0.3):  # death screen reads 15%, then the respawn
            t += 1 / 60
            self.assertFalse(deb.update(p, 5.0, True, now=t, unmute_on_death=True)[0], p)

    def test_unpausing_still_mutes_again(self) -> None:
        deb, t, _last = self._die_at(15.72)
        t += 1 / 60
        self.assertTrue(deb.update(15.8, 5.0, True, now=t, unmute_on_death=True)[0])


class DeepReviewTests(unittest.TestCase):
    """Bugs from the v6.4.3 review: steps after the mute %, steps on death, steps re-applied, clip queue."""

    def setUp(self) -> None:
        import web_ui

        tray = patch.object(web_ui.GDQuietWebApp, "_start_tray_icon")
        tray.start()
        self.addCleanup(tray.stop)

    def _calls(self, cfg_extra: dict, frames: list) -> list:
        cfg = dict(config.DEFAULT_CONFIG, mute_at_percent=50.0, **cfg_extra)
        with web_app(cfg) as (app, _api):
            calls: list = []

            def record(muted, force_reapply=False, fade_volume=None, stage_volume=None):
                calls.append((muted, stage_volume, force_reapply))
                app.current_want_mute = muted   # what the real one keeps track of
                app._current_fade_volume = None if muted else fade_volume
                app._current_stage = None if muted else stage_volume

            app._apply_mute_state = fake(record)
            for pct, should, kw in frames:
                app._on_screen_reading(reading(pct, should, **kw))
        return calls

    def test_audio_is_fully_back_after_the_mute_zone(self) -> None:
        calls = self._calls({"mute_until_percent": 80.0, "mute_stages": [{"at": 30, "volume": 60}]},
                            [(55.0, True, {}), (85.0, False, {})])
        self.assertEqual(calls[-1][:2], (False, None))   # it used to come back at only 60%

    def test_a_death_during_a_step_brings_audio_back(self) -> None:
        calls = self._calls({"mute_stages": [{"at": 30, "volume": 60}]},
                            [(35.0, False, {}), (35.0, False, {"stalled": True})])
        self.assertEqual(calls, [(False, 60.0, False), (False, None, False)])
        # Without "restore as soon as you die", the step stays until the respawn.
        calls = self._calls({"mute_stages": [{"at": 30, "volume": 60}], "unmute_on_death": False},
                            [(35.0, False, {}), (35.0, False, {"stalled": True})])
        self.assertEqual(calls, [(False, 60.0, False)])

    def test_a_step_is_reapplied_for_sounds_that_start_during_it(self) -> None:
        import web_ui

        cfg = dict(config.DEFAULT_CONFIG, mute_at_percent=50.0, remute_interval_s=0.1,
                   mute_stages=[{"at": 30, "volume": 60}])
        with web_app(cfg) as (app, _api):
            calls: list = []
            app._apply_mute_state = fake(lambda muted, **kw: calls.append((muted, kw.get("stage_volume"), kw.get("force_reapply", False))))
            app._on_screen_reading(reading(35.0, False))
            app._current_stage = 60.0   # what _apply_mute_state would have stored
            web_ui.time.sleep(0.15)
            app._on_screen_reading(reading(35.5, False))
        self.assertEqual(calls[-1], (False, 60.0, True))

    def test_clips_wait_their_turn_instead_of_being_dropped(self) -> None:
        import obs_clips

        clipper = obs_clips.ObsClipper(lambda: (1, ""))
        done: list[str] = []
        clipper._save_one = fake(lambda job: done.append(job["reason"]))
        self.assertTrue(clipper.save_clip("first", delay_s=0.05))
        self.assertTrue(clipper.save_clip("second", delay_s=0))
        self.assertTrue(wait_until(lambda: done == ["first", "second"]))
        self.assertTrue(wait_until(lambda: not clipper._busy))

    def test_diagnostics_list_the_new_settings_but_not_the_obs_password(self) -> None:
        import diagnostics

        cfg = dict(config.DEFAULT_CONFIG, mute_stages=[{"at": 30, "volume": 60}], obs_ws_password_enc="SECRETBLOB")
        text = diagnostics.build_report("9.9.9", cfg, {}, {})
        self.assertIn("mute_stages: [{'at': 30, 'volume': 60}]", text)
        self.assertNotIn("SECRETBLOB", text)


class BugFixTests(unittest.TestCase):
    def setUp(self) -> None:
        import web_ui

        tray = patch.object(web_ui.GDQuietWebApp, "_start_tray_icon")
        tray.start()
        self.addCleanup(tray.stop)

    def test_undeafen_is_not_lost_when_it_meets_a_reapply(self) -> None:
        # A re-apply (re-enforce tick, app list change) waiting at the same moment as
        # a death used to skip the undeafen, leaving Discord deafened.
        with web_app(dict(config.DEFAULT_CONFIG, auto_deafen=True, deafen_hotkey={"vk": 0x7B, "label": "F12"})) as (app, _api):
            calls: list[bool] = []
            app.discord_ctrl.set_deafened = fake(lambda want, *_a: calls.append(bool(want)))
            app.audio_ctrl.apply_levels = fake(lambda levels: None)
            app.audio_ctrl.restore = fake(lambda: None)
            with app._apply_cond:   # hold the worker so both requests are waiting together
                app._apply_mute_state(True, force_reapply=True)
                app._apply_mute_state(False)
            self.assertTrue(wait_until(lambda: calls[-1:] == [False]))

    def test_threshold_refuses_nan_and_infinity(self) -> None:
        with web_app() as (_app, api):
            api.set_threshold(64)
            for bad in (float("nan"), float("inf"), "abc"):
                self.assertEqual(api.set_threshold(bad)["cfg"]["mute_at_percent"], 64.0)

    def test_setting_rejects_unknown_audio_and_fade_modes(self) -> None:
        with web_app() as (_app, api):
            self.assertEqual(api.set_setting("audio_mode", "loud")["cfg"]["audio_mode"], "mute")
            self.assertEqual(api.set_setting("fade_in_mode", "turbo")["cfg"]["fade_in_mode"], "off")

    def test_overlay_says_ducked_and_reports_the_screen_test(self) -> None:
        with web_app() as (app, api):
            status = app._get_obs_overlay_status()
            self.assertIn("testing", status)
            self.assertFalse(status["testing"])
            api.toggle_screen_test()
            self.assertTrue(app._get_obs_overlay_status()["testing"])
            api.toggle_screen_test()
            with patch.object(type(app.audio_ctrl), "is_ducking", new=property(lambda _s: True)):
                self.assertEqual(app._get_obs_overlay_status()["state_word"], "Ducked")

    def test_chart_tooltip_is_outside_every_page(self) -> None:
        # Inside a page it was hidden with that page, so the Levels tab's
        # "Where you die" chart never showed its tooltip.
        html = (Path(__file__).resolve().parent.parent / "app" / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertGreater(html.index('id="perf-tip"'), html.index("</main>"))

    def test_every_css_variable_used_is_defined(self) -> None:
        import re

        css = (Path(__file__).resolve().parent.parent / "app" / "ui" / "styles.css").read_text(encoding="utf-8")
        defined = set(re.findall(r"(--[\w-]+)\s*:", css))
        used = set(re.findall(r"var\((--[\w-]+)", css))
        self.assertEqual(used - defined, set())


class DiagnosticsTests(unittest.TestCase):
    def test_report_has_audio_section_and_hides_the_home_folder(self) -> None:
        import diagnostics
        from pathlib import Path

        home = str(Path.home())
        diagnostics.log().info("Opened %s\\AppData\\Roaming\\GDQuiet\\config.json", home)
        text = diagnostics.build_report("9.9.9", dict(config.DEFAULT_CONFIG), {"x": 1}, {"Audio": ["  hello"]})
        self.assertIn("Audio:\n  hello", text)
        self.assertNotIn(home, text)
        self.assertIn("%USERPROFILE%", text)

    def test_get_diagnostics_includes_audio(self) -> None:
        with web_app() as (app, api):
            app.audio_ctrl.report = lambda: ["  Apps playing sound: test.exe muted=False"]
            text = api.get_diagnostics()
        self.assertIn("Audio:", text)
        self.assertIn("test.exe muted=False", text)
        self.assertIn("crash-safety files:", text)
        self.assertIn("mute zone now:", text)


if __name__ == "__main__":
    unittest.main()

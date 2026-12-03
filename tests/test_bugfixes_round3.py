"""Third bug hunt, first batch: one test (or more) for each bug fixed."""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access)
from _helpers import fake  # noqa: E402

import config  # noqa: E402
import level_sync  # noqa: E402
import media_control  # noqa: E402
import screen_reader  # noqa: E402
from test_app import web_app  # noqa: E402


class Session:
    def __init__(self, aumid: str) -> None:
        self.source_app_user_model_id = aumid
        self.playing = True
        self.calls: list[str] = []

    def get_playback_info(self):
        return SimpleNamespace(playback_status=media_control.PLAYING if self.playing else 5)

    async def try_pause_async(self) -> bool:
        self.calls.append("pause")
        self.playing = False
        return True

    async def try_play_async(self) -> bool:
        self.calls.append("play")
        self.playing = True
        return True


class MusicTests(unittest.TestCase):
    def test_2_resuming_just_some_apps(self) -> None:
        spotify, chrome = Session("Spotify.exe"), Session("Chrome")

        async def manager():
            return SimpleNamespace(get_sessions=lambda: [spotify, chrome])

        pauser = media_control.MediaPauser(manager_factory=manager)
        self.assertEqual(pauser.pause(["spotify.exe", "chrome.exe"]), ["chrome.exe", "spotify.exe"])
        self.assertEqual(pauser.resume(["chrome.exe"]), ["chrome.exe"])
        self.assertEqual((spotify.calls, chrome.calls), (["pause"], ["pause", "play"]))
        self.assertEqual(pauser.paused_apps, ["spotify.exe"])
        self.assertEqual(pauser.resume(), ["spotify.exe"])

    def test_2_unticking_an_app_mid_run_plays_its_music_again(self) -> None:
        with web_app() as (app, api):
            calls: list = []
            app.media = fake(SimpleNamespace(
                pause=lambda apps: calls.append(("pause", sorted(apps))) or [],
                resume=lambda apps=None: calls.append(("resume", sorted(apps) if apps else None)) or [],
            ))
            app._sync_media_pause(frozenset({"spotify.exe", "chrome.exe"}))
            app._sync_media_pause(frozenset({"spotify.exe"}))          # chrome taken off the list
            self.assertEqual(calls[-1], ("resume", ["chrome.exe"]))
            api.clear_selected_apps()
            self.assertEqual(calls[-1], ("resume", None))               # everything plays again


class ScreenTestTests(unittest.TestCase):
    def test_1_the_headline_uses_the_tests_length(self) -> None:
        with web_app() as (app, api):
            api.set_setting("test_duration_s", 60)
            st = api.toggle_screen_test()
            self.assertEqual(st["status"]["headline"], "TESTING (60S)")
            api.toggle_screen_test()
        with web_app() as (app, api):
            api.set_setting("test_duration_s", 45)
            self.assertIn("Start 45s test", app.get_state()["test"]["verdict"])

    def test_5_a_test_started_while_paused_pauses_watching_again(self) -> None:
        with web_app() as (app, api):
            api.set_setting("watch_enabled", False)
            api.toggle_screen_test()
            self.assertTrue(app.cfg["watch_enabled"])                   # needed to read the screen
            api.toggle_screen_test()                                    # stopped
            self.assertFalse(app.cfg["watch_enabled"])                  # back how it was

    def test_5_a_test_while_watching_leaves_watching_on(self) -> None:
        with web_app() as (app, api):
            api.toggle_screen_test()
            api.toggle_screen_test()
            self.assertTrue(app.cfg["watch_enabled"])

    def test_6_the_chart_gets_a_few_hundred_points_at_most(self) -> None:
        with web_app() as (app, api):
            api.toggle_screen_test()
            app.test_session.samples = [(i / 250, float(i % 100)) for i in range(30000)]
            samples = app.get_state()["test"]["samples"]
            self.assertLessEqual(len(samples), app.TEST_CHART_POINTS)
            self.assertEqual(samples[-1], app.test_session.samples[-1])   # the newest point is kept


class LevelTests(unittest.TestCase):
    def test_3_save_setup_keeps_the_levels_stats_and_extras(self) -> None:
        with web_app() as (app, api):
            app.cfg["level_profiles"] = {"id:14": {
                "name": "Clubstep", "level_id": "14", "enabled": True, "mute_at_percent": 40.0,
                "best_percent": 71.2, "attempts": 705, "gd_best": 72, "favorite": True,
                "mute_until_percent": 80.0, "app_mute_volumes": {"spotify.exe": 20}, "difficulty": "easy_demon",
            }}
            app._active_level_key, app._active_level_name = "id:14", "Clubstep (14)"
            api.set_threshold(45)
            api.save_setup()
            saved = app.cfg["level_profiles"]["id:14"]
            self.assertEqual(saved["mute_at_percent"], 45.0)            # the setup is saved...
            for key, value in {"best_percent": 71.2, "attempts": 705, "gd_best": 72, "favorite": True,
                               "mute_until_percent": 80.0, "difficulty": "easy_demon"}.items():
                self.assertEqual(saved[key], value, key)                # ...and nothing else is lost
            self.assertEqual(saved["app_mute_volumes"], {"spotify.exe": 20})

    def test_4_adding_an_existing_level_with_a_percent_switches_it_on_and_uses_it(self) -> None:
        with web_app() as (app, api):
            app.cfg["level_profiles"] = {"id:14": {"name": "Clubstep", "level_id": "14", "enabled": False}}
            app._active_level_key = "id:14"
            api.add_level("Clubstep", 63, "14")
            self.assertTrue(app.cfg["level_profiles"]["id:14"]["enabled"])
            self.assertEqual(app.cfg["mute_at_percent"], 63.0)          # in use right away

    def test_4_a_percent_that_isnt_a_number_says_so(self) -> None:
        with web_app() as (app, api):
            app.cfg["level_profiles"] = {"id:14": {"name": "Clubstep", "level_id": "14", "mute_at_percent": 40.0}}
            api.add_level("Clubstep", "abc", "14")
            self.assertEqual(app._footer_message, "That needs to be a number.")
            self.assertEqual(app.cfg["level_profiles"]["id:14"]["mute_at_percent"], 40.0)


class SyncTests(unittest.TestCase):
    def test_7_damaged_cloud_or_state_data_doesnt_break_sync(self) -> None:
        local = {"id:1": {"name": "a", "attempts": 3}}
        fp = level_sync.edit_fingerprint(local["id:1"])
        for baseline, remote, deleted in (
            (None, {"id:1": {"name": "a", "stats_epoch": float("inf"), "updated_at": 5}}, {}),
            ({"id:1": {"fp": fp, "t": "abc"}}, {}, {}),
            ({"id:1": "x"}, {}, {}),
            (None, {"id:1": {"name": "a", "updated_at": float("nan")}}, {}),
        ):
            level_sync.merge_levels(local, fake(baseline), {}, remote, deleted, 1000.0)   # no crash

    def test_7_a_bad_number_from_the_cloud_doesnt_get_into_a_level(self) -> None:
        local = {"id:1": {"name": "a", "attempts": 3}}
        remote = {"id:1": {"name": "a", "attempts": float("nan"), "best_percent": "lots", "updated_at": 2000}}
        levels, _deleted, _t = level_sync.merge_levels(local, None, {}, remote, {}, 1000.0)
        self.assertEqual(levels["id:1"]["attempts"], 3)
        self.assertNotIn("best_percent", levels["id:1"])
        self.assertFalse(any(isinstance(v, float) and math.isnan(v) for v in levels["id:1"].values()))

    def test_7_an_infinite_deletion_doesnt_delete_the_level(self) -> None:
        local = {"id:1": {"name": "a"}}
        levels, deleted, _t = level_sync.merge_levels(local, None, {}, {}, {"id:1": float("inf")}, 1000.0)
        self.assertIn("id:1", levels)


class WatcherTests(unittest.TestCase):
    def test_8_a_crash_handling_a_level_reading_is_logged(self) -> None:
        def boom(*_a):
            raise RuntimeError("kaboom")

        watcher = screen_reader.ScreenPercentWatcher(lambda: {}, lambda r: None, on_level_result=boom)
        with self.assertLogs("gdquiet", level="ERROR") as logs:
            watcher._post_level_result("Clubstep", "Clubstep", None, "ok")
        self.assertTrue(any("kaboom" in line for line in logs.output))


class RenameTests(unittest.TestCase):
    def test_9_renaming_a_second_output_gives_the_first_its_name_back(self) -> None:
        import web_ui

        names = {"{a}": "Speakers (Realtek)", "{b}": "Headphones (USB)"}

        def rename(device_id, name):
            names[device_id] = name
            return True

        with web_app() as (app, api), \
                patch.object(web_ui, "rename_output_device", side_effect=rename), \
                patch.object(web_ui, "get_output_label", side_effect=lambda d: names.get(d)):
            api.name_recording_output("{a}")
            self.assertEqual(names["{a}"], "GD Quiet")
            api.name_recording_output("{b}")
            self.assertEqual(names["{a}"], "Speakers (Realtek)")      # its own name is back
            self.assertEqual(names["{b}"], "GD Quiet")
            api.restore_recording_output_name()
            self.assertEqual(names["{b}"], "Headphones (USB)")

    def test_10_renaming_leaves_keep_audio_off_when_only_hiding_the_game(self) -> None:
        import web_ui

        cfg = dict(config.DEFAULT_CONFIG, hide_game_audio=True, keep_audio_in_recordings=False,
                   keep_audio_in_recordings_chosen=True)
        with web_app(cfg) as (app, api), \
                patch.object(web_ui, "rename_output_device", return_value=True), \
                patch.object(web_ui, "get_output_label", return_value="Speakers"):
            api.name_recording_output("{a}")
            self.assertFalse(app.cfg["keep_audio_in_recordings"])
            self.assertEqual(app.cfg["recording_output_id"], "{a}")

    def test_10_without_hiding_the_game_renaming_still_turns_keep_audio_on(self) -> None:
        import web_ui

        cfg = dict(config.DEFAULT_CONFIG, keep_audio_in_recordings=False, keep_audio_in_recordings_chosen=True)
        with web_app(cfg) as (app, api), \
                patch.object(web_ui, "rename_output_device", return_value=True), \
                patch.object(web_ui, "get_output_label", return_value="Speakers"):
            api.name_recording_output("{a}")
            self.assertTrue(app.cfg["keep_audio_in_recordings"])


class PerformanceSaveTests(unittest.TestCase):
    def test_11_a_failed_save_is_tried_again(self) -> None:
        import tempfile

        import perf_monitor

        folder = Path(tempfile.mkdtemp())
        monitor = perf_monitor.PerformanceMonitor(folder / "missing" / "performance.json", lambda: {})
        monitor.stats.add(1.0, 60.0, 0.25, "id:14", "Clubstep", in_level=True)
        monitor.save()
        self.assertTrue(monitor.stats.changed)        # couldn't be written: still to save
        monitor._path = folder / "performance.json"
        monitor.save()
        self.assertFalse(monitor.stats.changed)
        self.assertIn("id:14", (folder / "performance.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

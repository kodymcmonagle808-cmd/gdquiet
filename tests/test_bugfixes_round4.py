"""Bugs found going through 6.5.6 again (v6.5.7): one test (or more) each."""

from __future__ import annotations

import faulthandler
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access)
from _helpers import fake  # noqa: E402

import config  # noqa: E402
import diagnostics  # noqa: E402
import obs_clips  # noqa: E402
import window_audio  # noqa: E402
from test_app import reading, web_app  # noqa: E402
from test_obs_bugfixes import Device, Policy  # noqa: E402
from test_obs_clips import FakeObs, wait_for  # noqa: E402


def stop_worker(app) -> None:
    """Stop the app's audio worker, so a test can set the game's state without it acting on it."""
    with app._apply_cond:
        app._apply_stop = True
        app._apply_cond.notify_all()
    app._apply_thread.join(2.0)


class StartupOrderTests(unittest.TestCase):
    def test_a_reading_as_soon_as_the_watcher_starts_is_handled(self) -> None:
        """The watcher (and the OBS overlay) started before the run tracker and its
        fields existed: 5.4.0 logged "no attribute '_last_menu_at'" and restarted it."""
        import web_ui

        errors: list[BaseException] = []

        def watcher(**kw):
            def start() -> None:
                try:
                    kw["on_reading"](reading(12.5, False))
                except BaseException as exc:   # noqa: BLE001  (the test reports it)
                    errors.append(exc)
            return MagicMock(start=start, in_level=None)

        with (
            patch.object(web_ui, "load_config", return_value=dict(config.DEFAULT_CONFIG)),
            patch.object(web_ui, "save_config"),
            patch.object(web_ui, "list_mute_targets", return_value=[]),
            patch.object(web_ui, "list_open_window_processes", return_value=[]),
            patch.object(web_ui, "ScreenPercentWatcher", side_effect=watcher),
            patch.object(web_ui.DiscordAuth, "load"),
            patch.object(window_audio, "_default_output_device", return_value=None),
            patch.object(window_audio, "_output_device_by_id", return_value=None),
            patch.object(window_audio.OutputDeviceMuteController, "restore_from_marker", return_value=False),
        ):
            app = web_ui.GDQuietWebApp()
            app._cleanup_sync()
        self.assertEqual(errors, [])


class RecordingOutputTests(unittest.TestCase):
    def patch_devices(self, devices: dict[str, Device]) -> None:
        for p in (
            patch.object(window_audio, "_output_device_by_id", side_effect=lambda i: devices.get(i)),
            patch.object(window_audio, "_is_default_output", return_value=False),
            patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[]),
        ):
            p.start()
            self.addCleanup(p.stop)

    def test_switching_the_recording_output_mid_mute_unmutes_the_old_one(self) -> None:
        devices = {"{old}": Device(muted=0), "{new}": Device(muted=0)}
        self.patch_devices(devices)
        route = window_audio.AppRouteController()
        route._policy = fake(Policy())
        route.set_target("{old}")
        route.apply(["chrome.exe"])                   # a mute: the old output is muted
        self.assertTrue(devices["{old}"].muted)
        route.set_target("{new}")                     # the recording output changed mid-mute
        self.assertFalse(devices["{old}"].muted)      # put back how it was (it stayed muted before)
        self.assertFalse(devices["{new}"].muted)      # and the new one isn't touched
        self.assertEqual(route.target_id, "{new}")

    def test_same_output_again_changes_nothing(self) -> None:
        devices = {"{rec}": Device(muted=0)}
        self.patch_devices(devices)
        route = window_audio.AppRouteController()
        route._policy = fake(Policy())
        route.set_target("{rec}")
        route.apply(["chrome.exe"])
        route.set_target("{rec}")
        self.assertTrue(devices["{rec}"].muted)       # the mute carries on

    def test_recording_mode_waits_for_the_audio_worker(self) -> None:
        with web_app() as (app, _api):
            app.apply_lock.acquire()
            try:
                t = threading.Thread(target=app._apply_recording_mode, daemon=True)
                t.start()
                t.join(0.2)
                self.assertTrue(t.is_alive())        # it waits instead of racing a mute
            finally:
                app.apply_lock.release()
            t.join(2.0)
            self.assertFalse(t.is_alive())

    def test_self_test_says_nothing_reached_the_output_when_apps_did_move(self) -> None:
        class Route:
            target_id = "{rec}"

            def __init__(self) -> None:
                self._routed = False

            def apply(self, _apps) -> None:
                self._routed = True

            def restore(self) -> None:
                self._routed = False

            @property
            def routed_apps(self) -> list[str]:
                return ["chrome.exe"] if self._routed else []

        session = SimpleNamespace(Process=SimpleNamespace(name=lambda: "chrome.exe"))
        with (
            patch.object(window_audio, "_output_device_by_id", return_value=SimpleNamespace(FriendlyName="Speakers")),
            patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[session]),
            patch.object(window_audio, "_session_peak", return_value=0.5),
            patch.object(window_audio, "_loopback_peak", return_value=0.0),
            patch.object(window_audio.time, "sleep"),
        ):
            result, message = window_audio.run_route_self_test(fake(Route()), ["chrome.exe"])
        self.assertEqual(result, "fail")
        self.assertIn("Nothing reached Speakers", message)   # not "the apps didn't move"

    def test_self_test_explains_itself_with_only_the_game_hidden(self) -> None:
        with web_app() as (app, api):
            stop_worker(app)
            app.audio_ctrl.route_mode = False
            app.audio_ctrl.game.target_id = "{rec}"   # "Hear Geometry Dash only in recordings" is on
            try:
                api.run_recording_test()
                self.assertTrue(wait_for(lambda: (app._recording_test or {}).get("result") != "running"))
                self.assertIn("This test is for Keep audio in recordings", (app._recording_test or {}).get("message", ""))
            finally:
                app.audio_ctrl.game.target_id = None


class GameAudioTimingTests(unittest.TestCase):
    def test_drifted_notices_the_game_back_on_the_headphones(self) -> None:
        devices = {"{rec}": Device(muted=0)}
        policy = Policy()
        hider = window_audio.GameAudioHider()
        hider._policy = fake(policy)
        for p in (
            patch.object(window_audio, "_output_device_by_id", side_effect=lambda i: devices.get(i)),
            patch.object(window_audio, "_is_default_output", return_value=False),
            patch.object(window_audio.GameAudioHider, "_game_pids", staticmethod(lambda: [42])),
            patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[]),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.assertFalse(hider.drifted())             # nothing moved yet
        hider.apply("{rec}")
        self.assertFalse(hider.drifted())
        policy.outputs[42] = ""                       # Windows put it back (a level starting)
        self.assertTrue(hider.drifted())
        hider.apply("{rec}")
        self.assertFalse(hider.drifted())
        hider.release()
        self.assertFalse(hider.drifted())

    def test_the_quick_check_moves_it_back_within_half_a_second(self) -> None:
        with web_app() as (app, api):
            calls: list = []
            app.audio_ctrl.hide_game = fake(lambda target: calls.append(target))
            api.set_setting("recording_output_id", "{rec}")
            api.set_setting("hide_game_audio", True)
            stop_worker(app)
            calls.clear()
            drifted = [False]
            app.audio_ctrl.game.drifted = fake(lambda: drifted[0])
            app._game_audio_checked_at = time.monotonic()   # a full check just ran
            app._game_audio_quick_at = 0.0
            app._check_game_audio()
            self.assertEqual(calls, [])                      # still there: left alone
            drifted[0] = True
            app._check_game_audio()                          # too soon after the last look
            self.assertEqual(calls, [])
            app._game_audio_quick_at = 0.0
            app._check_game_audio()
            self.assertEqual(calls, ["{rec}"])               # moved back without waiting for the full check

    def test_the_worker_wakes_often_only_while_the_game_is_hidden(self) -> None:
        with web_app() as (app, _api):
            stop_worker(app)
            self.assertEqual(app._worker_wait_s(), app.PENDING_UNROUTE_RETRY_S)
            app.audio_ctrl.game.target_id = "{rec}"
            try:
                self.assertEqual(app._worker_wait_s(), app.GAME_AUDIO_QUICK_S)
            finally:
                app.audio_ctrl.game.target_id = None


class ClipRecordingTests(unittest.TestCase):
    def test_a_failed_stop_keeps_gd_quiets_recording_and_tries_again(self) -> None:
        self.obs = FakeObs()
        clipper = obs_clips.ObsClipper(lambda: (self.obs.port, ""), get_options=lambda: {"long_record": True})
        clipper.level_entered()
        self.assertTrue(wait_for(lambda: self.obs.record_on and not clipper._busy))
        self.assertTrue(clipper._own_recording)
        first = self.obs
        first.close()                                  # OBS doesn't answer as you leave
        clipper.level_left()
        self.assertTrue(wait_for(lambda: not clipper._busy and clipper.status["ok"] is False))
        self.assertTrue(clipper._own_recording)        # not forgotten: OBS would record forever
        self.assertIn("Couldn't stop GD Quiet's recording yet", clipper.status["message"])
        self.obs = FakeObs()                           # OBS answers again (same recording)
        self.addCleanup(self.obs.close)
        self.obs.record_on = True
        clipper.level_left()
        self.assertTrue(wait_for(lambda: not self.obs.record_on and not clipper._busy))
        self.assertFalse(clipper._own_recording)

    def test_a_failed_stop_keeps_the_clips_waiting(self) -> None:
        self.obs = FakeObs()
        clipper = obs_clips.ObsClipper(lambda: (self.obs.port, ""), get_options=lambda: {"long_record": True})
        clipper._pending = [{"reason": "x", "rename_to": None, "folder": None, "start": 0.0, "end": 5.0, "at": time.time()}]
        clipper._own_recording = True
        self.obs.close()
        clipper.level_left()
        self.assertTrue(wait_for(lambda: not clipper._busy and clipper.status["ok"] is False))
        self.assertEqual(len(clipper._pending), 1)
        self.assertIn("tries again when you leave the next level", clipper.status["message"])


class CrashLogTests(unittest.TestCase):
    def test_a_hard_crash_last_time_shows_up_in_the_log(self) -> None:
        was_enabled = faulthandler.is_enabled()
        folder = Path(tempfile.mkdtemp())
        (folder / "crash.log").write_text("Fatal Python error: Segmentation fault\n  File obs_clips.py", encoding="utf-8")
        try:
            with self.assertLogs("gdquiet", level="ERROR") as logs:
                diagnostics._enable_fault_log(folder)
            self.assertIn("Segmentation fault", "\n".join(logs.output))
            self.assertTrue(faulthandler.is_enabled())
            self.assertEqual((folder / "crash.log").read_text(encoding="utf-8"), "")   # ready for a new one
        finally:
            diagnostics.mark_clean_exit()
            if was_enabled:
                faulthandler.enable()

    def test_closing_is_logged(self) -> None:
        with self.assertLogs("gdquiet", level="INFO") as logs:
            with web_app() as (app, _api):
                pass
        self.assertTrue(any("GD Quiet closing" in line for line in logs.output))


if __name__ == "__main__":
    unittest.main()

"""The 10 bugs found going through the OBS clips, the recording beta and
"Hear Geometry Dash only in recordings" (v6.5.6): one test (or more) each."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access)
from _helpers import fake  # noqa: E402

import obs_clips  # noqa: E402
import run_tracker as rt  # noqa: E402
import window_audio  # noqa: E402
from test_app import web_app  # noqa: E402
from test_obs_clips import FakeObs, wait_for  # noqa: E402


class ClipperBugTests(unittest.TestCase):
    def setUp(self) -> None:
        self.obs = FakeObs()
        self.addCleanup(self.obs.close)
        self.dir = Path(tempfile.mkdtemp())
        self.options = {"trim": True, "long_record": True}
        self.clipper = obs_clips.ObsClipper(lambda: (self.obs.port, ""), get_options=lambda: self.options)

    def test_1_closing_mid_cut_still_stops_gd_quiets_recording(self) -> None:
        self.clipper.level_entered()
        self.assertTrue(wait_for(lambda: self.obs.record_on and not self.clipper._busy))
        # A long cut is running (the queue is busy) when GD Quiet closes.
        self.clipper._save_one = fake(lambda job: time.sleep(3.0))
        self.clipper.save_clip("slow", delay_s=0, run_started_at=time.monotonic() - 5)
        self.assertTrue(wait_for(lambda: self.clipper._busy))
        self.clipper.shutdown(timeout=0.3)
        self.assertFalse(self.obs.record_on)            # OBS isn't left recording
        self.assertFalse(self.clipper._own_recording)

    def test_2_a_paused_recording_uses_the_replay_buffer(self) -> None:
        self.obs.record_on, self.obs.record_paused, self.obs.record_seconds = True, True, 300.0
        self.obs.replay_path = str(self.dir / "Replay.mkv")
        (self.dir / "Replay.mkv").write_bytes(b"x")
        real_trim = obs_clips.cut_attempt
        obs_clips.cut_attempt = lambda path, keep, drop_end=0.0: ("cut", str(Path(path).with_name("attempt.mkv")))
        self.addCleanup(setattr, obs_clips, "cut_attempt", real_trim)
        self.clipper.save_clip("x", delay_s=0, run_started_at=time.monotonic() - 20)
        self.assertTrue(wait_for(lambda: "SaveReplayBuffer" in self.obs.requests and not self.clipper._busy))
        self.assertEqual(self.clipper._pending, [])

    def test_5_a_miss_in_recording_mode_starts_recording_not_the_replay_buffer(self) -> None:
        self.obs.replay_on = False
        self.clipper.save_clip("Bloodbath complete", delay_s=0, run_started_at=time.monotonic() - 20)
        self.assertTrue(wait_for(lambda: self.clipper.status["ok"] is False and not self.clipper._busy))
        self.assertIn("OBS wasn't recording", self.clipper.status["message"])
        self.assertTrue(self.obs.record_on)
        self.assertTrue(self.clipper._own_recording)    # so GD Quiet stops it when you leave
        self.assertNotIn("StartReplayBuffer", self.obs.requests)

    def test_5_without_recording_mode_the_replay_buffer_is_still_started(self) -> None:
        self.options["long_record"] = False
        self.obs.replay_on = False
        self.clipper.save_clip("x", delay_s=0, run_started_at=time.monotonic() - 20)
        self.assertTrue(wait_for(lambda: "Replay Buffer was off" in self.clipper.status["message"]))
        self.assertTrue(self.obs.replay_on)

    def test_9_note_skipped_says_so(self) -> None:
        self.clipper.note_skipped("Bloodbath 87% new best")
        self.assertFalse(self.clipper.status["ok"])
        self.assertIn("Skipped the Bloodbath 87% new best clip", self.clipper.status["message"])


class RunTrackerGapTests(unittest.TestCase):
    def test_6_the_same_run_carries_on_after_the_percent_goes_unreadable(self) -> None:
        tr = rt.RunTracker()
        t = 100.0
        for i in range(60):                              # 0% to 29.5%
            tr.update("id:14", i * 0.5, t)
            t += 0.05
        started_at, start = tr.started_at, tr.start
        tr.update("id:14", 34.0, t + 8.0)               # 8 s without a % (alt-tab), then further on
        self.assertEqual(tr.started_at, started_at)     # still the same attempt
        self.assertEqual(tr.start, start)
        self.assertTrue(tr.full_run)

    def test_6_a_lower_percent_after_a_gap_is_still_a_new_run(self) -> None:
        tr = rt.RunTracker()
        t = 100.0
        for i in range(60):
            tr.update("id:14", i * 0.5, t)
            t += 0.05
        tr.update("id:14", 10.0, t + 8.0)               # died during the gap: can't know where it started
        self.assertIsNone(tr.full_run)
        self.assertEqual(tr.started_at, t + 8.0)

    def test_6_a_very_long_gap_starts_fresh(self) -> None:
        tr = rt.RunTracker()
        tr.update("id:14", 0.0, 100.0)
        tr.update("id:14", 5.0, 101.0)
        tr.update("id:14", 6.0, 101.0 + rt.CONTINUE_MAX_S + 5)
        self.assertEqual(tr.started_at, 101.0 + rt.CONTINUE_MAX_S + 5)


class Device:
    def __init__(self, muted: int = 0) -> None:
        self.muted = muted
        self.EndpointVolume = self

    def GetMute(self) -> int:
        return self.muted

    def SetMute(self, value: int, _ctx: object) -> None:
        self.muted = value


class Policy:
    available = True

    def __init__(self) -> None:
        self.outputs: dict[int, str] = {}

    def set_app_output(self, pid: int, device_id: str | None) -> bool:
        self.outputs[pid] = f"#{device_id}#" if device_id else ""
        return True

    def get_app_output(self, pid: int) -> str | None:
        return self.outputs.get(pid)


class GameAudioBugTests(unittest.TestCase):
    def hider(self, devices: dict[str, Device], marker: Path | None = None) -> window_audio.GameAudioHider:
        hider = window_audio.GameAudioHider(marker)
        hider._policy = fake(Policy())
        for p in (
            patch.object(window_audio, "_output_device_by_id", side_effect=lambda i: devices.get(i)),
            patch.object(window_audio, "_is_default_output", return_value=False),
            patch.object(window_audio.GameAudioHider, "_game_pids", staticmethod(lambda: [42])),
            patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[]),
        ):
            p.start()
            self.addCleanup(p.stop)
        return hider

    def test_4_switching_recording_output_puts_the_old_one_back(self) -> None:
        devices = {"{old}": Device(muted=0), "{new}": Device(muted=1)}
        hider = self.hider(devices)
        hider.apply("{old}")
        self.assertTrue(devices["{old}"].muted)
        hider.apply("{new}")
        self.assertFalse(devices["{old}"].muted)         # unmuted again: it was unmuted before
        self.assertTrue(hider.device_was_muted)          # the new one was already muted before
        hider.release()
        self.assertTrue(devices["{new}"].muted)          # so it stays muted

    def test_8_starting_with_the_setting_still_on_doesnt_move_the_game_back(self) -> None:
        marker = Path(tempfile.mkdtemp()) / "game_audio_moved.json"
        marker.write_text(json.dumps({"target_id": "{rec}", "device_was_muted": False}), encoding="utf-8")
        devices = {"{rec}": Device(muted=1)}             # GD Quiet muted it last time
        hider = self.hider(devices, marker)
        self.assertEqual(hider.marker_target(), "{rec}")
        self.assertTrue(hider.adopt_marker())
        hider.apply("{rec}")
        self.assertFalse(hider.device_was_muted)         # remembers it wasn't muted before GD Quiet
        hider.release()
        self.assertFalse(devices["{rec}"].muted)

    def test_8_the_app_adopts_instead_of_restoring(self) -> None:
        import config

        calls: list[str] = []
        cfg = dict(config.DEFAULT_CONFIG, hide_game_audio=True, recording_output_id="{rec}")
        with patch.object(window_audio.GameAudioHider, "marker_target", lambda self: "{rec}"), \
                patch.object(window_audio.GameAudioHider, "adopt_marker", lambda self: calls.append("adopt") or True), \
                patch.object(window_audio.GameAudioHider, "restore_from_marker", lambda self: calls.append("restore") or True):
            with web_app(cfg):
                pass
        self.assertEqual(calls[0], "adopt")
        self.assertNotIn("restore", calls)


class AppBugTests(unittest.TestCase):
    def test_3_turning_recording_clips_on_mid_level_starts_recording(self) -> None:
        with web_app() as (app, api):
            told: list[str] = []
            app.obs_clipper.level_entered = fake(lambda: told.append("enter"))
            app.obs_clipper.level_left = fake(lambda: told.append("leave"))
            api.set_setting("obs_clip_enabled", True)
            app._clip_in_level = True                    # already in a level
            api.set_setting("obs_clip_long_attempts", True)
            self.assertEqual(told[-1], "enter")
            api.set_setting("obs_clip_long_attempts", False)
            self.assertEqual(told[-1], "leave")          # stops GD Quiet's recording now
            app._clip_in_level = False
            count = len(told)
            api.set_setting("obs_clip_long_attempts", True)
            self.assertEqual(len(told), count)           # not in a level: nothing to do yet

    def test_7_without_game_memory_the_percent_says_when_youre_in_a_level(self) -> None:
        with web_app() as (app, api):
            told: list[str] = []
            app.obs_clipper.level_entered = fake(lambda: told.append("enter"))
            app.obs_clipper.level_left = fake(lambda: told.append("leave"))
            app.watcher = fake(SimpleNamespace(in_level=None))
            app._follow_runs(fake(SimpleNamespace(percent=3.0)))
            self.assertEqual(told, ["enter"])
            app._follow_runs(fake(SimpleNamespace(percent=None)))
            app._clip_out_since = time.monotonic() - 3.0  # 3 s: not enough without memory
            app._follow_runs(fake(SimpleNamespace(percent=None)))
            self.assertEqual(told, ["enter"])
            app._clip_out_since = time.monotonic() - 7.0
            app._follow_runs(fake(SimpleNamespace(percent=None)))
            self.assertEqual(told, ["enter", "leave"])

    def test_9_a_clip_that_doesnt_fit_in_the_queue_says_so(self) -> None:
        with web_app() as (app, api):
            api.set_setting("obs_clip_enabled", True)
            app.obs_clipper.save_clip = fake(lambda reason, **kw: False)
            app._active_level_name = "Bloodbath (10565740)"
            app._auto_clip("best", 87.0)
            self.assertIn("Skipped the Bloodbath 87% new best clip", app.obs_clipper.status["message"])

    def test_10_diagnostics_show_the_clip_settings_and_what_the_clipper_is_doing(self) -> None:
        with web_app() as (app, api):
            text = app.get_diagnostics()
        self.assertIn("obs_clip_on_best:", text)
        self.assertIn("obs_clip_on_complete:", text)
        self.assertIn("OBS clips: last:", text)
        self.assertIn("clips waiting: 0", text)


if __name__ == "__main__":
    unittest.main()

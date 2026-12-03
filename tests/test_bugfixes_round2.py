"""Second bug hunt (v6.5.7): one test (or more) for each of the 15 bugs fixed.

Bugs 3, 4 and 13 (and the button part of 10) are in the UI script (app.js),
which has no JavaScript test setup here; what the backend sends them is tested.
"""

from __future__ import annotations

import ctypes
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

import level_sync  # noqa: E402
import obs_clips  # noqa: E402
import run_tracker as rt  # noqa: E402
import window_audio  # noqa: E402
from test_app import web_app  # noqa: E402
from test_obs_bugfixes import Device, Policy  # noqa: E402
from test_obs_clips import FakeObs, wait_for  # noqa: E402


class DeathStatsTests(unittest.TestCase):
    def test_1_a_failed_save_is_tried_again_not_lost(self) -> None:
        folder = Path(tempfile.mkdtemp())
        stats = rt.DeathStats(folder / "deaths.json")
        stats.add("id:14", "Clubstep", 40.0)
        stats._path = folder / "missing-folder" / "deaths.json"   # can't be written
        stats.save()
        self.assertTrue(stats._dirty)                  # still needs saving
        stats._path = folder / "deaths.json"
        stats.save()
        data = json.loads((folder / "deaths.json").read_text(encoding="utf-8"))
        self.assertEqual(sum(data["levels"]["id:14"]["bins"]), 1)

    def test_1_saving_while_deaths_are_added_never_breaks(self) -> None:
        import threading

        stats = rt.DeathStats(Path(tempfile.mkdtemp()) / "deaths.json")
        stop = threading.Event()

        def add_lots() -> None:
            i = 0
            while not stop.is_set():
                stats.add(f"id:{i % 60}", "x", float(i % 99))
                i += 1

        worker = threading.Thread(target=add_lots)
        worker.start()
        try:
            for _ in range(80):
                stats.save()                           # used to raise "dictionary changed size"
        finally:
            stop.set()
            worker.join()
        stats.save()
        self.assertFalse(stats._dirty)


class ClipBugTests(unittest.TestCase):
    def setUp(self) -> None:
        self.obs = FakeObs()
        self.addCleanup(self.obs.close)
        self.dir = Path(tempfile.mkdtemp())
        self.options = {"trim": True, "long_record": False}
        self.clipper = obs_clips.ObsClipper(lambda: (self.obs.port, ""), get_options=lambda: self.options)
        self.trims: list[tuple] = []
        real_trim = obs_clips.trim_to_last
        self.trim_result = "cut"

        def fake_trim(path, keep, drop_end=0.0):
            self.trims.append((round(keep, 1), round(drop_end, 1)))
            return self.trim_result

        obs_clips.trim_to_last = fake_trim
        self.addCleanup(setattr, obs_clips, "trim_to_last", real_trim)
        self.obs.replay_path = str(self.dir / "Replay.mkv")
        (self.dir / "Replay.mkv").write_bytes(b"x")

    def job(self, late_s: float, attempt_s: float) -> dict:
        now = time.monotonic()
        return {"kind": "clip", "due": now - late_s, "reason": "x", "rename_to": None, "folder": None,
                "started_at": now - late_s - attempt_s}

    def test_5_a_replay_shorter_than_the_attempt_says_so(self) -> None:
        self.trim_result = "short"
        self.clipper._save_one(self.job(0.0, 400.0))
        self.assertIn("shorter than this attempt", self.clipper.status["message"])

    def test_9_recording_clips_work_with_cut_clips_off(self) -> None:
        self.options.update(trim=False, long_record=True)
        self.obs.record_on, self.obs.record_seconds = True, 300.0
        self.clipper._save_one(self.job(0.0, 30.0))
        self.assertEqual(len(self.clipper._pending), 1)   # from the recording, not the Replay Buffer
        self.assertNotIn("SaveReplayBuffer", self.obs.requests)

    def test_14_test_connection_leaves_the_replay_buffer_off_in_recording_mode(self) -> None:
        self.options["long_record"] = True
        self.obs.replay_on = False
        status = self.clipper.test()
        self.assertTrue(status["ok"])
        self.assertIn("Clips come from your recording", status["message"])
        self.assertNotIn("StartReplayBuffer", self.obs.requests)
        self.assertFalse(self.obs.replay_on)

    def test_14_without_recording_mode_test_still_starts_it(self) -> None:
        self.obs.replay_on = False
        self.clipper.test()
        self.assertTrue(self.obs.replay_on)

    def test_15_a_late_clip_from_the_recording_still_ends_at_the_moment(self) -> None:
        self.options["long_record"] = True
        self.obs.record_on, self.obs.record_seconds = True, 600.0
        self.clipper._save_one(self.job(10.0, 30.0))   # waited 10 s in the queue
        clip = self.clipper._pending[0]
        self.assertAlmostEqual(clip["end"], 590.0, delta=0.5)
        self.assertAlmostEqual(clip["start"], 558.0, delta=0.5)   # 590 - (30 + 2)

    def test_15_a_late_replay_clip_has_the_extra_end_cut_off(self) -> None:
        self.clipper._save_one(self.job(10.0, 30.0))
        keep, drop_end = self.trims[0]
        self.assertAlmostEqual(keep, 32.0, delta=0.5)
        self.assertAlmostEqual(drop_end, 10.0, delta=0.5)


class GameAudioTests(unittest.TestCase):
    def test_8_the_recording_output_becoming_your_default_is_unmuted(self) -> None:
        devices = {"{rec}": Device(muted=0)}
        hider = window_audio.GameAudioHider()
        policy = Policy()
        hider._policy = fake(policy)
        default = {"on": False}
        with patch.object(window_audio, "_output_device_by_id", side_effect=lambda i: devices.get(i)), \
                patch.object(window_audio, "_is_default_output", side_effect=lambda i: default["on"]), \
                patch.object(window_audio.GameAudioHider, "_game_pids", staticmethod(lambda: [42])), \
                patch.object(window_audio.AudioUtilities, "GetAllSessions", return_value=[]):
            hider.apply("{rec}")
            self.assertTrue(devices["{rec}"].muted)
            default["on"] = True                      # headphones unplugged: Windows switched to it
            hider.apply("{rec}")
            self.assertFalse(devices["{rec}"].muted)  # you can hear things again
            self.assertEqual(policy.outputs[42], "")  # and Geometry Dash plays there normally
            self.assertIn("also where you listen", hider.status)
            default["on"] = False                     # headphones back
            hider.apply("{rec}")
            self.assertTrue(devices["{rec}"].muted)
            hider.release()
            self.assertFalse(devices["{rec}"].muted)  # it wasn't muted before GD Quiet


class AppTests(unittest.TestCase):
    def test_2_the_overlay_shows_the_saved_best(self) -> None:
        with web_app() as (app, api):
            app.cfg["level_profiles"] = {"id:14": {"name": "Clubstep", "level_id": "14", "best_percent": 42.5}}
            app._active_level_key = "id:14"
            self.assertEqual(app._overlay_best(), 42.5)
            app.cfg["level_profiles"]["id:14"]["gd_best"] = 47
            self.assertEqual(app._overlay_best(), 47.0)

    def test_4_the_checklist_knows_when_clips_come_from_the_recording(self) -> None:
        with web_app() as (app, api):
            self.assertFalse(app.get_state()["obs_clips"]["from_recording"])
            api.set_setting("obs_clip_long_attempts", True)
            self.assertTrue(app.get_state()["obs_clips"]["from_recording"])

    def test_6_resetting_or_deleting_a_level_forgets_this_sessions_best(self) -> None:
        with web_app() as (app, api):
            app.cfg["level_profiles"] = {"id:14": {"name": "Clubstep", "level_id": "14", "best_percent": 60.0}}
            app._active_level_key = "id:14"
            app._session_bests["id:14"] = 60.0
            app._run_best_before = 60.0
            api.reset_level_stats("id:14")
            self.assertNotIn("id:14", app._session_bests)
            self.assertEqual(app._best_to_beat("id:14"), 0.0)
            self.assertEqual(app._run_best_before, 0.0)
            app._session_bests["id:14"] = 50.0
            api.delete_level("id:14")
            self.assertNotIn("id:14", app._session_bests)

    def test_7_alerts_dont_show_the_level_id(self) -> None:
        with web_app() as (app, api):
            app._active_level_name = "StriGhtFly (47961892)"
            app._run_best_before = 30.0
            app._on_run_end({"level": "id:47961892", "peak": 40.82, "full": True, "completed": False})
            self.assertEqual(app._alert["text"], "New best on StriGhtFly: 40.82%")

    def test_10_copying_uses_the_windows_clipboard(self) -> None:
        import web_ui

        buf = ctypes.create_string_buffer(256)
        calls: list = []
        user32 = SimpleNamespace(
            OpenClipboard=lambda _h: 1, EmptyClipboard=lambda: 1, CloseClipboard=lambda: calls.append("close") or 1,
            SetClipboardData=lambda fmt, h: calls.append(("set", fmt)) or 1,
        )
        kernel32 = SimpleNamespace(
            GlobalAlloc=lambda flags, size: 1, GlobalLock=lambda h: ctypes.addressof(buf),
            GlobalUnlock=lambda h: 1, GlobalFree=lambda h: 0,
        )
        self.assertTrue(web_ui.set_clipboard_text("GD Quiet diagnostics", fake(user32), fake(kernel32)))
        self.assertEqual(buf.raw[:40].decode("utf-16-le"), "GD Quiet diagnostics")
        self.assertIn(("set", 13), calls)
        self.assertEqual(calls[-1], "close")

    def test_10_a_failed_copy_says_so(self) -> None:
        import web_ui

        busy = SimpleNamespace(OpenClipboard=lambda _h: 0)
        self.assertFalse(web_ui.set_clipboard_text("x", fake(busy), fake(SimpleNamespace())))
        with web_app() as (app, api), patch.object(web_ui, "set_clipboard_text", return_value=False):
            api.copy_obs_url()
            self.assertIn("Couldn't copy", app._footer_message)

    def test_11_geometry_dash_goes_back_only_after_the_audio_worker_stopped(self) -> None:
        seen: list[bool] = []
        with web_app() as (app, api):
            app.audio_ctrl.show_game = fake(lambda: seen.append(app._apply_thread.is_alive()))
        self.assertTrue(seen)
        self.assertEqual(seen, [False] * len(seen))   # never while the worker could still move it

    def test_12_saving_the_best_mid_run_isnt_logged_every_time(self) -> None:
        with web_app() as (app, api):
            app.cfg["level_profiles"] = {"id:14": {"name": "Clubstep", "level_id": "14"}}
            app._stats_pending = {"id:14": {"best": 37.5, "attempts": 0}}
            with self.assertNoLogs("gdquiet", level="INFO"):
                app._flush_stats(force=True)
            self.assertEqual(app.cfg["level_profiles"]["id:14"]["best_percent"], 37.5)


class LevelSyncLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.auth = SimpleNamespace(signed_in=True, access_token=lambda: "t", user_id=lambda: "u")
        self.local = {"id:14": {"name": "Clubstep", "level_id": "14", "mute_at_percent": 40.0, "attempts": 12}}
        self.remote = {"id:14": {"name": "Clubstep", "level_id": "14", "mute_at_percent": 40.0, "attempts": 10,
                                 "updated_at": 1.0}}
        state_dir = Path(tempfile.mkdtemp())
        (state_dir / "level_sync_u.json").write_text(json.dumps({
            "baseline": {"id:14": {"fp": level_sync.edit_fingerprint(self.local["id:14"]), "t": 1.0}},
            "tombstones": {},
        }), encoding="utf-8")
        self.sync = level_sync.LevelSync(fake(self.auth), state_dir, lambda: self.local, lambda new, old: True)

    def run_sync(self) -> None:
        with patch.object(level_sync, "supabase_settings", return_value=("https://x", "k")), \
                patch.object(level_sync, "fetch_remote", return_value=(self.remote, {}, True)), \
                patch.object(level_sync, "push_remote"):
            self.assertTrue(self.sync.sync_once())

    def test_12_only_attempts_going_up_isnt_logged(self) -> None:
        with self.assertNoLogs("gdquiet", level="INFO"):
            self.run_sync()

    def test_12_a_real_change_is_still_logged(self) -> None:
        self.remote["id:14"]["mute_at_percent"] = 55.0
        self.remote["id:14"]["updated_at"] = time.time() + 60
        with self.assertLogs("gdquiet", level="INFO") as logs:
            self.run_sync()
        self.assertTrue(any("Level sync:" in line for line in logs.output))


if __name__ == "__main__":
    unittest.main()

"""Second batch of bugs found going through 6.5.6 (v6.5.7): one test (or more) each."""

from __future__ import annotations

import faulthandler
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, PropertyMock, patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access)
from _helpers import fake  # noqa: E402

import diagnostics  # noqa: E402
import discord_hotkey  # noqa: E402
import obs_clips  # noqa: E402
import perf_monitor  # noqa: E402
from test_app import web_app  # noqa: E402
from test_bugfixes_round4 import stop_worker  # noqa: E402
from test_obs_clips import FakeObs, wait_for  # noqa: E402


class YourRecordingTests(unittest.TestCase):
    """GD Quiet only knew "I started a recording". Stopped in OBS and started
    again by you mid-level, your recording was then stopped and deleted."""

    def setUp(self) -> None:
        self.obs = FakeObs()
        self.addCleanup(self.obs.close)
        self.dir = Path(tempfile.mkdtemp())
        self.clipper = obs_clips.ObsClipper(lambda: (self.obs.port, ""), get_options=lambda: {"long_record": True})
        self.clipper.level_entered()
        self.assertTrue(wait_for(lambda: self.obs.record_on and not self.clipper._busy))
        self.assertTrue(self.clipper._own_recording)
        # Ten minutes later, the recording OBS has running is only 30 s long: it's yours.
        self.clipper._own_started_at = time.monotonic() - 600.0
        self.obs.record_seconds = 30.0
        self.rec = self.dir / "your recording.mkv"
        self.rec.write_bytes(b"yours")
        self.obs.record_path = str(self.rec)

    def test_leaving_the_level_leaves_your_recording_alone(self) -> None:
        self.clipper.level_left()
        self.assertTrue(wait_for(lambda: not self.clipper._busy and "GetRecordStatus" in self.obs.requests[-2:]))
        time.sleep(0.1)
        self.assertTrue(self.obs.record_on)
        self.assertNotIn("StopRecord", self.obs.requests)
        self.assertFalse(self.clipper._own_recording)
        self.assertEqual(self.clipper._to_delete, [])
        self.assertTrue(self.rec.exists())

    def test_closing_gd_quiet_leaves_your_recording_running(self) -> None:
        self.clipper._busy = False
        self.clipper.shutdown(timeout=2.0)
        self.assertTrue(self.obs.record_on)
        self.assertNotIn("StopRecord", self.obs.requests)

    def test_gd_quiets_recording_of_a_completion_is_kept_even_without_a_clip(self) -> None:
        self.clipper._own_started_at = time.monotonic() - 600.0
        self.obs.record_seconds = 599.0
        self.clipper.note_run_worth_keeping()   # a completion, with completion clips switched off
        self.clipper.level_left()
        self.assertTrue(wait_for(lambda: not self.obs.record_on and not self.clipper._busy))
        time.sleep(0.2)
        self.assertEqual(self.clipper._to_delete, [])
        self.assertTrue(self.rec.exists())       # raw footage for list submissions
        self.assertFalse(self.clipper._keep_recording)

    def test_gd_quiets_own_recording_is_still_stopped(self) -> None:
        self.clipper._own_started_at = time.monotonic() - 600.0
        self.obs.record_seconds = 599.0        # about as long as it's been: still GD Quiet's
        self.clipper.level_left()
        self.assertTrue(wait_for(lambda: not self.obs.record_on and not self.clipper._busy))
        self.assertEqual(self.clipper._to_delete, [])   # deleted (it had no clips waiting)
        self.assertFalse(self.rec.exists())


class PongTests(unittest.TestCase):
    def test_a_pong_carries_back_the_pings_exact_bytes(self) -> None:
        payload = b"\xff\x00\xfe ping"       # not text: decoding it changed the bytes sent back
        message = json.dumps({"op": 2, "d": {}}).encode()
        incoming = bytes([0x89, len(payload)]) + payload + bytes([0x81, len(message)]) + message

        class Sock:
            def __init__(self) -> None:
                self.data, self.sent = incoming, b""

            def recv(self, n: int) -> bytes:
                chunk, self.data = self.data[:n], self.data[n:]
                return chunk

            def sendall(self, data: bytes) -> None:
                self.sent += data

        sock = obs_clips.ObsSocket(4455)
        fake_sock = Sock()
        sock._sock = fake_sock  # type: ignore[assignment]
        self.assertEqual(sock._recv_message(), {"op": 2, "d": {}})
        frame = fake_sock.sent
        self.assertEqual(frame[0], 0x8A)                     # a pong
        n = frame[1] & 0x7F
        mask = frame[2:6]
        echoed = bytes(b ^ mask[i % 4] for i, b in enumerate(frame[6:6 + n]))
        self.assertEqual(echoed, payload)


class AudioWorkerTests(unittest.TestCase):
    def test_a_waiting_mute_goes_on_before_the_regular_checks(self) -> None:
        """The game-audio check (several Windows audio calls every 3 s) ran first,
        so a mute arriving at your % waited on it."""
        with web_app() as (app, _api):
            seen: list = []
            app._check_game_audio = lambda: seen.append(app._pending_mute)
            app._check_clip_recording = lambda: None
            app._apply_mute_state(True)
            self.assertTrue(wait_for(lambda: bool(seen)))
            self.assertTrue(all(p is None for p in seen), seen)   # never with the mute still waiting
            app._apply_mute_state(False)

    def test_clearing_the_apps_waits_for_a_mute_in_progress(self) -> None:
        with web_app() as (app, api):
            stop_worker(app)
            calls: list[str] = []
            app.audio_ctrl.restore = lambda: calls.append("restore")
            with patch.object(type(app.audio_ctrl), "has_active_effect", new_callable=PropertyMock, return_value=True):
                app.apply_lock.acquire()
                try:
                    t = threading.Thread(target=api.clear_selected_apps, daemon=True)
                    t.start()
                    t.join(0.2)
                    self.assertEqual(calls, [])   # not while the worker is mid-mute
                finally:
                    app.apply_lock.release()
                t.join(2.0)
            self.assertEqual(calls, ["restore"])

    def test_unticking_an_app_waits_for_a_mute_in_progress(self) -> None:
        with web_app() as (app, api):
            stop_worker(app)
            with app.cfg_lock:
                app.cfg["selected_apps"] = ["chrome.exe"]
            calls: list[str] = []
            app.audio_ctrl.restore_process = fake(lambda name: calls.append(name))
            with patch.object(type(app.audio_ctrl), "has_active_effect", new_callable=PropertyMock, return_value=True):
                app.apply_lock.acquire()
                try:
                    t = threading.Thread(target=api.toggle_app, args=("chrome.exe",), daemon=True)
                    t.start()
                    t.join(0.2)
                    self.assertEqual(calls, [])
                finally:
                    app.apply_lock.release()
                t.join(2.0)
            self.assertEqual(calls, ["chrome.exe"])


class ClosingTests(unittest.TestCase):
    def test_sound_comes_back_before_clips_are_finished(self) -> None:
        with web_app() as (app, _api):
            stop_worker(app)
            order: list[str] = []
            app.audio_ctrl.restore = lambda: order.append("sound back")
            app.obs_clipper.shutdown = fake(lambda: order.append("clips"))
            with patch("web_ui.mark_clean_exit", side_effect=lambda: order.append("clean exit")):
                app._cleanup_sync()
            self.assertEqual(order, ["sound back", "clips", "clean exit"])

    def test_the_window_goes_away_before_the_cleanup(self) -> None:
        with web_app() as (app, _api):
            order: list[str] = []
            app.window = MagicMock()
            app.window.hide.side_effect = lambda: order.append("hidden")
            app._shutdown_and_save = lambda: order.append("cleanup")
            try:
                self.assertTrue(app._on_window_closing())
            finally:
                app.window = None
            self.assertEqual(order, ["hidden", "cleanup"])

    def test_a_cut_still_running_as_gd_quiet_closes_is_stopped_cleanly(self) -> None:
        obs = FakeObs()
        self.addCleanup(obs.close)
        folder = Path(tempfile.mkdtemp())
        rec = folder / "2026-12-03 18-00-00.mkv"
        rec.write_bytes(b"recording")
        obs.record_on, obs.record_seconds, obs.record_path = True, 3600.0, str(rec)
        clipper = obs_clips.ObsClipper(lambda: (obs.port, ""), get_options=lambda: {"long_record": True})
        clipper._own_recording = True
        clipper._pending = [{"reason": "Tidal Wave complete", "rename_to": None, "folder": None,
                             "start": 0.0, "end": 3500.0, "at": time.time()}]
        started = threading.Event()

        def slow_cut(src, dst, start, end=None, cancel=None):
            Path(dst).write_bytes(b"half a clip")    # a long attempt: still copying
            started.set()
            while not (cancel is not None and cancel.is_set()):
                time.sleep(0.01)
            raise obs_clips.CutCancelled("GD Quiet closed before the clip was cut")

        with patch.object(obs_clips, "cut_video", slow_cut):
            clipper.shutdown(timeout=0.3)
        self.assertTrue(started.is_set())
        self.assertFalse(any(p.name.startswith("Tidal Wave") for p in folder.iterdir()))   # no broken clip
        self.assertTrue(rec.exists())                     # the recording it's in is kept
        self.assertIn("GD Quiet closed first", clipper.status["message"])
        self.assertFalse(clipper._busy)


class CrashLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.was_enabled = faulthandler.is_enabled()
        self.folder = Path(tempfile.mkdtemp())

    def tearDown(self) -> None:
        diagnostics.mark_clean_exit()
        if self.was_enabled:
            faulthandler.enable()

    def test_a_normal_close_doesnt_count_as_a_crash(self) -> None:
        """faulthandler also writes down errors Windows catches and survives (COM, .NET):
        after a normal close they mustn't be reported as a crash next time."""
        diagnostics._enable_fault_log(self.folder)
        diagnostics._crash_file.write("Windows fatal exception: code 0x8001010d\n")   # survived
        diagnostics._crash_file.flush()
        diagnostics.mark_clean_exit()
        self.assertFalse((self.folder / "crash.log").exists())
        self.assertFalse(faulthandler.is_enabled())
        with self.assertNoLogs("gdquiet", level="ERROR"):
            diagnostics._enable_fault_log(self.folder)

    def test_not_closing_normally_is_reported_with_what_was_written(self) -> None:
        (self.folder / "crash.log").write_text("Fatal Python error: Segmentation fault", encoding="utf-8")
        with self.assertLogs("gdquiet", level="ERROR") as logs:
            diagnostics._enable_fault_log(self.folder)
        text = "\n".join(logs.output)
        self.assertIn("didn't close normally", text)
        self.assertIn("Segmentation fault", text)


class FpsHistoryTests(unittest.TestCase):
    def test_history_uses_a_clock_that_cant_jump(self) -> None:
        mon = perf_monitor.PerformanceMonitor(Path(tempfile.mkdtemp()) / "performance.json", lambda: {})
        mon.stats.add(time.monotonic() - 10.0, 240.0, 0.25)
        with patch.object(perf_monitor.time, "time", return_value=time.time() - 3600.0):   # clock set back an hour
            snap = mon.snapshot()
        age = snap["history"][0][0]
        self.assertTrue(-11.0 < age < -9.0, age)


class HotkeyTests(unittest.TestCase):
    def test_a_slow_start_doesnt_leave_the_key_registered(self) -> None:
        """Right after signing in to Windows, the hotkey thread can take over a second.
        GD Quiet gave up after 1 s but the thread carried on with the key registered."""
        watcher = discord_hotkey.GlobalHotkeyWatcher(on_trigger=lambda: None)
        watcher.READY_WAIT_S = 0.2
        threads: list[threading.Thread] = []
        unregistered: list[int] = []

        def slow_register(*_args) -> int:
            threads.append(threading.current_thread())
            time.sleep(0.6)
            return 1

        with (
            patch.object(discord_hotkey.user32, "RegisterHotKey", side_effect=slow_register),
            patch.object(discord_hotkey.user32, "UnregisterHotKey", side_effect=lambda *_a: unregistered.append(1)),
        ):
            ok, msg = watcher.set_hotkey({"modifiers": ["ctrl", "shift", "alt"], "vk": 0x7B})
            self.assertFalse(ok)
            self.assertIn("didn't answer in time", msg)
            self.assertTrue(wait_for(lambda: bool(threads) and not threads[0].is_alive(), timeout=3.0))
        self.assertEqual(unregistered, [1])               # the key it got late was let go
        watcher.stop()


if __name__ == "__main__":
    unittest.main()

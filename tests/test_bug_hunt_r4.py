"""Bug hunt, round 4: one test per bug fixed."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401
from _helpers import some  # noqa: E402

import heart_rate as hr  # noqa: E402
import obs_clips  # noqa: E402
from run_tracker import RunTracker  # noqa: E402
from test_bug_hunt import make_app  # noqa: E402


class PulsoidLoginTests(unittest.TestCase):
    def test_1_slow_down_keeps_waiting(self) -> None:
        answers = [(200, {"device_code": "d", "user_code": "U", "verification_uri": "https://pulsoid.net/x", "interval": 0.01}),
                   (400, {"error": "slow_down"}), (400, {"error": "authorization_pending"}), (200, {"access_token": "tok"})]
        got = []
        with patch.object(hr, "_request", side_effect=lambda *a, **k: answers.pop(0)), \
                patch.object(hr.threading.Event, "wait", lambda self, t=None: self.is_set()):
            login = hr.DeviceLogin(client_id="c")
            login.start(got.append)
            deadline = time.monotonic() + 3
            while login.status == "waiting" and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(login.status, "done")      # "slow_down" used to end it as "expired"
        self.assertEqual(got, ["tok"])

    def test_1_a_denied_login_says_so(self) -> None:
        answers = [(200, {"device_code": "d", "interval": 0.01}), (400, {"error": "access_denied"})]
        with patch.object(hr, "_request", side_effect=lambda *a, **k: answers.pop(0)), \
                patch.object(hr.threading.Event, "wait", lambda self, t=None: self.is_set()):
            login = hr.DeviceLogin(client_id="c")
            login.start(lambda _t: None)
            deadline = time.monotonic() + 3
            while login.status == "waiting" and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(login.message, "Not approved on Pulsoid.")


class HeartStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.store = hr.HeartRateStore(self.dir / "hr.db")
        self.addCleanup(self.store.close)

    def test_2_old_attempts_are_deleted_too(self) -> None:
        old = time.time() - 70 * 86400
        for i in range(5):
            self.store.add_sample(old + i, 90, "id:1", float(i), True)
        self.store.add_attempt("id:1", "Old level", old, old + 4, 0.0, 4.0, True, False)
        self.store.prune()
        self.assertEqual(self.store.levels(), [])     # attempts were kept forever

    def test_2_pruned_while_switched_off(self) -> None:
        pruned = threading.Event()
        self.store.prune = lambda now=None: pruned.set()   # type: ignore[method-assign]
        mon = hr.HeartRateMonitor(self.store, lambda: ("", ""), lambda: False, lambda: ("", "", None, False))
        mon.start()
        self.assertTrue(pruned.wait(2))
        mon.stop()

    def test_6_best_only_counts_runs_from_the_start(self) -> None:
        t0 = time.time() - 200
        for i in range(30):
            self.store.add_sample(t0 + i, 100, "id:2", float(i), True)
        self.store.add_attempt("id:2", "L", t0, t0 + 10, 0.0, 40.0, True, False)      # from 0%: 40%
        self.store.add_attempt("id:2", "L", t0 + 11, t0 + 20, 60.0, 100.0, False, True)  # start position: 100%
        self.assertEqual(self.store.levels()[0]["best_pct"], 40.0)


class MonitorStopTests(unittest.TestCase):
    def test_3_no_reader_is_opened_once_stopping(self) -> None:
        opened = []
        store = hr.HeartRateStore(Path(tempfile.mkdtemp()) / "hr.db")
        self.addCleanup(store.close)
        mon = hr.HeartRateMonitor(store, lambda: ("widget", "https://x.example/w"), lambda: True,
                                  lambda: ("", "", None, False), open_page=lambda url: opened.append(url))
        mon._stop.set()
        self.assertIsNone(mon._reader("widget", "https://x.example/w"))
        self.assertIsNone(mon._ble)

    def test_3_the_loop_closes_its_reader_when_it_ends(self) -> None:
        class Page:
            closed = threading.Event()

            def evaluate(self, js):
                return 80

            def close(self):
                Page.closed.set()

        store = hr.HeartRateStore(Path(tempfile.mkdtemp()) / "hr.db")
        self.addCleanup(store.close)
        mon = hr.HeartRateMonitor(store, lambda: ("widget", "https://x.example/w"), lambda: True,
                                  lambda: ("", "", None, False), open_page=lambda url: Page())
        with patch.object(hr, "POLL_S", 0.02), patch.object(hr.WidgetHeartRate, "READ_S", 0.02):
            mon.start()
            deadline = time.monotonic() + 3
            while mon.live_bpm is None and time.monotonic() < deadline:
                time.sleep(0.02)
            mon._stop.set()                 # the loop ends on its own (not through stop())
            some(mon._thread).join(2)
        self.assertTrue(Page.closed.wait(2))
        self.assertIsNone(mon._ble)

    def test_9_waits_for_gd_quiet_to_start_without_an_error(self) -> None:
        calls = []

        def open_page(url):
            calls.append(url)
            if len(calls) < 3:
                raise hr.NotReady("starting")

            class Page:
                def evaluate(self, js):
                    return 77

                def close(self):
                    pass
            return Page()

        statuses = []
        with patch.object(hr.WidgetHeartRate, "READ_S", 0.02), \
                patch.object(hr.threading.Event, "wait", lambda self, t=None: self.is_set() or time.sleep(0.01)):
            w = hr.WidgetHeartRate("https://x.example/w", open_page)
            deadline = time.monotonic() + 3
            while w.latest() is None and time.monotonic() < deadline:
                statuses.append(w.status)
                time.sleep(0.005)
            w.stop()
        self.assertEqual(some(w.latest())[0], 77)
        self.assertNotIn("lost", statuses)       # it said "Couldn't open your widget link" and backed off


class SettingsTests(unittest.TestCase):
    def test_4_wrong_kinds_of_values_are_refused(self) -> None:
        web_ui, app, done = make_app()
        try:
            api = web_ui.WebApi(app)
            for key, value in [("watch_enabled", "false"), ("always_on_top", "yes"), ("memory_gd_version", ["x"]),
                               ("selected_apps", "chrome.exe"), ("level_difficulty_start_pct", "x")]:
                before = app.cfg.get(key)
                api.set_setting(key, value)             # the list for memory_gd_version raised TypeError
                self.assertEqual(app.cfg.get(key), before, key)
            levels = app.cfg.get("level_profiles")
            api.set_setting("level_profiles", {})
            self.assertEqual(app.cfg.get("level_profiles"), levels)   # never set from the page
            api.get_state(False, True)
            api.set_setting("always_on_top", 1)
            self.assertIs(app.cfg["always_on_top"], True)          # stored as a real True
            api.set_setting("always_on_top", False)
            self.assertIs(app.cfg["always_on_top"], False)
        finally:
            done()


class RunTests(unittest.TestCase):
    def test_5_a_completed_run_is_one_attempt_not_a_death(self) -> None:
        web_ui, app, done = make_app()
        try:
            saved = []
            app._heart_on = lambda: True                              # type: ignore[method-assign]
            app.heart.bpm, app.heart.measured_at = 120, time.time()
            app.heart_store.add_attempt = lambda *a, **k: saved.append(a)  # type: ignore[method-assign]
            tracker = RunTracker()
            t = 1000.0
            for pct in [0.0, 30.0, 70.0, 100.0, 100.0, 100.0, 0.0, 0.0]:   # beat it, then restart
                t += 0.5
                for event in tracker.update("id:9", pct, t):
                    app._heart_attempt(event)
            self.assertEqual(len(saved), 1)
            self.assertTrue(saved[0][7])             # completed
            self.assertEqual(saved[0][4], 0.0)       # where it started is known now
        finally:
            done()

    def test_10_a_first_best_keeps_gd_quiets_recording(self) -> None:
        web_ui, app, done = make_app()
        try:
            kept = []
            app.obs_clipper.note_run_worth_keeping = lambda: kept.append(1)   # type: ignore[method-assign]
            app._run_best_before = 0.0
            app._on_run_end({"level": "id:5", "peak": 42.0, "full": True, "completed": False, "started_at": 1.0})
            self.assertEqual(kept, [1])
        finally:
            done()


class ClipKeepTests(unittest.TestCase):
    def test_8_a_new_recording_starts_with_nothing_worth_keeping(self) -> None:
        clipper = obs_clips.ObsClipper(lambda: (1, ""))
        clipper.note_run_worth_keeping()       # a new best long before (Replay Buffer mode)
        clipper._started_own()                  # later, GD Quiet starts its own recording
        self.assertFalse(clipper._keep_recording)


class WorkerTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js isn't installed")
    def test_7_beta_10_is_after_beta_2(self) -> None:
        script = ("import('./src/index.js').then(m => { const c = m.compareTags;"
                  " console.log([c('v6.8.0-beta.10','v6.8.0-beta.2') > 0, c('v6.8.0','v6.8.0-beta.9') > 0,"
                  " c('v6.8.0-rc-2','v6.8.0-rc-1') > 0, c('v6.7.10','v6.7.9') > 0].join(',')); })")
        out = subprocess.run(["node", "-e", script], cwd=APP_DIR.parent / "cloudflare", capture_output=True, text=True,
                             timeout=60)
        self.assertEqual(out.stdout.strip(), "true,true,true,true", out.stderr)


if __name__ == "__main__":
    unittest.main()

"""Send crash reports (Settings, off until turned on): in memory only, nothing is sent."""

from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401

import config  # noqa: E402
import diagnostics  # noqa: E402
from test_bug_hunt import make_app  # noqa: E402


def _reset() -> None:
    diagnostics.take_pending_crashes()
    diagnostics._crash_signatures.clear()


def _raise_in(where: str) -> None:
    try:
        raise ValueError(f"broken in {where}")
    except ValueError as exc:
        diagnostics.note_exception(type(exc), exc, exc.__traceback__, where)


class DetectTests(unittest.TestCase):
    def test_survived_windows_errors_arent_a_crash(self) -> None:
        survived = "Windows fatal exception: code 0x8001010d\n\nThread 0x0001 (most recent call first):\n  File x"
        self.assertFalse(diagnostics._looks_like_hard_crash(survived))
        self.assertTrue(diagnostics._looks_like_hard_crash(survived + "\nWindows fatal exception: access violation"))
        self.assertTrue(diagnostics._looks_like_hard_crash("Windows fatal exception: code 0xc0000409"))
        self.assertTrue(diagnostics._looks_like_hard_crash("Fatal Python error: Aborted"))
        self.assertFalse(diagnostics._looks_like_hard_crash(""))

    def test_a_crash_from_last_time_is_queued_once(self) -> None:
        import tempfile

        _reset()
        folder = Path(tempfile.mkdtemp())
        (folder / "crash.log").write_text("Windows fatal exception: access violation\n\nThread 0x1:\n  File a.py",
                                          encoding="utf-8")
        with patch("faulthandler.enable"), patch("faulthandler.disable"):
            diagnostics._enable_fault_log(folder)
        try:
            self.assertTrue(diagnostics.had_hard_crash())
            pending = diagnostics.take_pending_crashes()
            self.assertEqual(len(pending), 1)
            self.assertIn("access violation", pending[0])
            self.assertEqual(diagnostics.take_pending_crashes(), [])
        finally:
            diagnostics.mark_clean_exit()
            diagnostics._last_hard_crash = False


class QueueTests(unittest.TestCase):
    def setUp(self) -> None:
        _reset()

    def test_the_same_bug_is_queued_once(self) -> None:
        for _ in range(3):
            _raise_in("loop")
        pending = diagnostics.take_pending_crashes()
        self.assertEqual(len(pending), 1)
        self.assertIn("ValueError: broken in loop", pending[0])

    def test_an_uncaught_thread_error_is_queued(self) -> None:
        hook, main_hook = threading.excepthook, sys.excepthook
        diagnostics.install_crash_logging(None)
        try:
            t = threading.Thread(target=lambda: 1 / 0, name="Boom")
            t.start()
            t.join()
        finally:
            threading.excepthook, sys.excepthook = hook, main_hook
        pending = diagnostics.take_pending_crashes()
        self.assertTrue(any("ZeroDivisionError" in p and "Boom" in p for p in pending), pending)

    def test_at_most_a_few_wait(self) -> None:
        for i in range(20):
            diagnostics._queue_crash(f"crash {i}", f"sig {i}")
        self.assertEqual(len(diagnostics.take_pending_crashes()), diagnostics.PENDING_CRASHES_MAX)


class SendTests(unittest.TestCase):
    def setUp(self) -> None:
        _reset()

    def test_off_by_default(self) -> None:
        self.assertIs(config.DEFAULT_CONFIG["send_crash_reports"], False)

    def test_nothing_is_sent_while_off(self) -> None:
        web_ui, app, done = make_app()
        try:
            _raise_in("off")
            with patch.object(web_ui.online_api, "post_json") as post, \
                    patch.object(web_ui.online_api, "allowed", return_value=True):
                self.assertEqual(app._send_crashes(), 0)
            post.assert_not_called()
            self.assertEqual(len(diagnostics.take_pending_crashes()), 1)   # kept, in case it's turned on
        finally:
            done()

    def test_sent_once_turned_on_without_personal_details(self) -> None:
        web_ui, app, done = make_app()
        try:
            home = str(Path.home())
            diagnostics._queue_crash(f'File "{home}\\AppData\\x.py", line 3\nme@example.com\nSigned in as Someone',
                                     "one")
            with app.cfg_lock:
                app.cfg["send_crash_reports"] = True
            with patch.object(web_ui.online_api, "post_json", return_value={"ok": True}) as post, \
                    patch.object(web_ui.online_api, "allowed", return_value=True):
                self.assertEqual(app._send_crashes(), 1)
                self.assertEqual(app._send_crashes(), 0)          # each crash goes once
            body = post.call_args[0][1]
            self.assertEqual(body["kind"], "crash")
            self.assertNotIn(home, body["report"])
            self.assertNotIn("me@example.com", body["report"])
            self.assertNotIn("Someone", body["report"])
            self.assertIn("%USERPROFILE%", body["report"])
        finally:
            done()

    def test_a_bug_in_a_loop_sends_a_few_at_most(self) -> None:
        web_ui, app, done = make_app()
        try:
            with app.cfg_lock:
                app.cfg["send_crash_reports"] = True
            with patch.object(web_ui.online_api, "post_json", return_value={}) as post, \
                    patch.object(web_ui.online_api, "allowed", return_value=True):
                for i in range(4):
                    for j in range(5):
                        diagnostics._queue_crash("x", f"{i}-{j}")
                    app._send_crashes()
            self.assertEqual(post.call_count, app.CRASH_SENDS_MAX)
        finally:
            done()

    def test_the_switch_is_in_settings(self) -> None:
        html = (APP_DIR / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-bool-key="send_crash_reports"', html)


if __name__ == "__main__":
    unittest.main()

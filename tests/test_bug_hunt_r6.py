"""Bug hunt, round 6: one test per bug fixed (in memory only: no windows, sounds or input)."""

from __future__ import annotations

import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
ROOT = APP_DIR.parent
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401
from _helpers import some  # noqa: E402

import heart_rate as hr  # noqa: E402
from test_bug_hunt import make_app  # noqa: E402


class UpdateCheckTests(unittest.TestCase):
    def test_1_asking_while_the_automatic_check_runs_still_answers(self) -> None:
        web_ui, app, done = make_app()
        try:
            info = web_ui.UpdateInfo(current_version="1", latest_version="1", tag_name="v1", update_available=False,
                                     download_url="", release_url="", asset_name="", size_bytes=0, sha256="",
                                     release_notes="")
            app._update_check_lock.acquire()           # the automatic check is running
            threading.Timer(0.3, app._update_check_lock.release).start()
            with patch("app_updates.check_for_update", return_value=info):
                app._checking_updates = True
                app._check_updates_sync(silent=False)
            self.assertFalse(app._checking_updates)
            self.assertIn("up to date", app._footer_message)   # was stuck on "Checking for updates..."
        finally:
            done()


class ReleaseOrderTests(unittest.TestCase):
    def test_2_workflows_keep_the_order(self) -> None:
        for name in ("cloudflare-sync.yml", "release.yml"):
            text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
            self.assertNotIn("unique_by", text, name)
        self.assertIn("function newestFirst", (ROOT / "cloudflare" / "src" / "index.js").read_text(encoding="utf-8"))


class LookupTests(unittest.TestCase):
    def test_3_an_unrated_level_is_updated_once_rated(self) -> None:
        web_ui, app, done = make_app()
        try:
            with app.cfg_lock:
                app.cfg["level_profiles"] = {"id:99": {"name": "New Demon", "level_id": "99", "difficulty": "unrated"}}
            asked = []
            app.level_lookup.request = lambda lid, cb: asked.append(lid) or True   # type: ignore[method-assign]
            app._look_up_level_online("id:99", "99", None, app.cfg["level_profiles"]["id:99"])
            self.assertEqual(asked, ["99"])                         # it was never asked again
            app._on_level_looked_up("id:99", {"difficulty": "extreme_demon", "stars": 10, "name": "New Demon"})
            self.assertEqual(app.cfg["level_profiles"]["id:99"]["difficulty"], "extreme_demon")
        finally:
            done()


class PulsoidClockTests(unittest.TestCase):
    def _run(self, skew_s: float) -> tuple[hr.HeartRateMonitor, hr.HeartRateStore]:
        store = hr.HeartRateStore(Path(tempfile.mkdtemp()) / "hr.db")
        self.addCleanup(store.close)
        ticks = iter(range(1, 100_000))
        # Pulsoid's clock is `skew_s` off this PC's, and a new reading arrives each poll.
        reading = lambda _t: (95, time.time() + skew_s + next(ticks) * 0.001)  # noqa: E731
        mon = hr.HeartRateMonitor(store, lambda: ("pulsoid", "tok"), lambda: True, lambda: ("id:1", "L", 10.0, True))
        with patch.object(hr, "latest_bpm", side_effect=reading), patch.object(hr, "POLL_S", 0.03):
            mon.start()
            deadline = time.monotonic() + 3
            while mon.live_bpm is None and time.monotonic() < deadline:
                time.sleep(0.03)
            time.sleep(0.15)
            mon.stop()
            time.sleep(0.1)
        return mon, store

    def test_4_a_pc_clock_ahead_of_pulsoid(self) -> None:
        mon, store = self._run(-120.0)          # this PC is 2 minutes ahead
        self.assertEqual(mon.live_bpm, 95)      # every reading looked 2 minutes old
        rows = store.recent(60)
        self.assertTrue(rows)                   # stored on this PC's clock
        self.assertTrue(all(-60 <= r[0] <= 1 for r in rows))

    def test_4_a_pc_clock_behind_pulsoid(self) -> None:
        mon, store = self._run(+300.0)
        self.assertEqual(mon.live_bpm, 95)
        self.assertTrue(all(r[0] <= 1 for r in store.recent(600)))   # not stored 5 minutes in the future

    def test_4_one_old_reading_alone_isnt_live(self) -> None:
        store = hr.HeartRateStore(Path(tempfile.mkdtemp()) / "hr.db")
        self.addCleanup(store.close)
        mon = hr.HeartRateMonitor(store, lambda: ("pulsoid", "tok"), lambda: True, lambda: ("", "", None, False))
        with patch.object(hr, "latest_bpm", return_value=(80, 1_000.0)), patch.object(hr, "POLL_S", 0.03):
            mon.start()
            time.sleep(0.3)
            mon.stop()
        self.assertIsNone(mon.live_bpm)          # the monitor stopped sending long ago
        self.assertEqual(store.recent(600), [])


class LagStatsTests(unittest.TestCase):
    def test_5_p95_by_nearest_rank(self) -> None:
        web_ui, app, done = make_app()
        try:
            now = time.monotonic()
            with app._stats_lock:
                app._stats_started = now - 120
                app._stats_scan_ms = [float(v) for v in range(1, 11)]   # 1..10 ms
                app._stats_reads = 10
            summary = app._stats_summary(now)
            self.assertEqual(some(summary)["scan_ms_p95"], 10.0)   # was 9.0 (and the lowest of two samples)
        finally:
            done()


if __name__ == "__main__":
    unittest.main()

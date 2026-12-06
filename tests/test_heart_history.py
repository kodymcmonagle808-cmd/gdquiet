"""Heart rate History: the totals and charts' numbers (in memory only)."""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401

import heart_rate as hr  # noqa: E402
from test_bug_hunt import make_app  # noqa: E402


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.store = hr.HeartRateStore(self.dir / "hr.db")
        self.addCleanup(self.store.close)
        self.now = time.time()
        t0 = self.now - 600
        for i in range(120):                       # 2 minutes in menus at 75
            self.store.add_sample(t0 + i, 75, "", None, False)
        for i in range(60):                        # 1 minute in a level, 110 -> 169
            self.store.add_sample(t0 + 120 + i, 110 + i, "id:1", i * 1.5, True)
        self.store.add_attempt("id:1", "Bloodbath", t0 + 120, t0 + 150, 0.0, 45.0, True, False)
        self.store.add_attempt("id:1", "Bloodbath", t0 + 151, t0 + 179, 0.0, 100.0, True, True)

    def test_overview(self) -> None:
        o = self.store.overview()
        self.assertEqual((o["minutes"], o["level_minutes"]), (3.0, 1.0))
        self.assertEqual((o["attempts"], o["completions"], o["levels_beaten"]), (2, 1, 1))
        self.assertEqual(o["top"]["bpm"], 169)
        self.assertEqual(o["top"]["level"], "Bloodbath")
        self.assertEqual(o["menus_avg"], 75.0)

    def test_timeline_keeps_levels_and_menus_apart(self) -> None:
        tl = self.store.timeline(3600, self.now, points=60)   # 1-minute steps
        self.assertTrue(all(p[0] <= 0 for p in tl))
        menus = [p for p in tl if p[2] is not None]
        levels = [p for p in tl if p[1] is not None]
        self.assertTrue(menus and levels)
        self.assertTrue(all(p[2] == 75.0 for p in menus))
        self.assertTrue(all(p[1] >= 110 for p in levels))

    def test_daily_and_histogram(self) -> None:
        days = self.store.daily(30, self.now)
        self.assertEqual(sum(d["level_minutes"] for d in days), 1.0)
        self.assertEqual(sum(d["attempts"] for d in days), 2)
        hist = self.store.histogram(5)
        self.assertEqual(sum(b["menu_minutes"] for b in hist), 2.0)
        self.assertEqual(next(b for b in hist if b["from"] == 75)["menu_minutes"], 2.0)

    def test_attempt_series(self) -> None:
        s = self.store.attempt_series("id:1")
        self.assertEqual([a["completed"] for a in s["attempts"]], [False, True])   # oldest first
        self.assertEqual(s["totals"]["completions"], 1)
        self.assertEqual(s["totals"]["best_pct"], 100.0)
        self.assertIsNotNone(s["totals"]["death_bpm"])
        self.assertIsNotNone(s["totals"]["complete_bpm"])


class AppTests(unittest.TestCase):
    def test_history_needs_the_terms_and_is_cached(self) -> None:
        web_ui, app, done = make_app()
        try:
            api = web_ui.WebApi(app)
            self.assertEqual(api.get_heart_history("", "24h"), {"accepted": False})
            api.heart_accept(True)
            first = api.get_heart_history("", "nonsense")
            self.assertEqual(first["span"], "24h")
            self.assertIs(api.get_heart_history("", "24h"), first)     # cached
            self.assertIsNot(api.get_heart_history("", "7d"), first)
            api.heart_delete_local()
            self.assertIsNone(getattr(app, "_heart_history_cache", None))
        finally:
            done()


if __name__ == "__main__":
    unittest.main()

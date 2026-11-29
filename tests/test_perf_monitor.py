from __future__ import annotations

import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access)

import perf_monitor as pm  # noqa: E402


def director(frames: int, timer: int, frame_time: float) -> bytes:
    """A director like GD 2.208's: frame time float at 0xA0, a timer-like
    counter at 0xD8 (rises 4x faster) and the total frames at 0xFC."""
    raw = bytearray(0x400)
    struct.pack_into("<f", raw, 0xA0, frame_time)
    struct.pack_into("<I", raw, 0xD8, timer)
    struct.pack_into("<I", raw, 0xFC, frames)
    return bytes(raw)


class FrameCounterTests(unittest.TestCase):
    def test_picks_the_counter_that_matches_the_frame_time(self) -> None:
        # Live GD 2.208 at its 240 FPS cap: frames +120 per 0.5 s, the other counter +480.
        samples = [(i * 0.5, director(3934887 + 120 * i, 1182512344 + 480 * i, 1 / 240)) for i in range(4)]
        self.assertEqual(pm.pick_frame_counter(samples), 0xFC)

    def test_nothing_rising_means_no_counter(self) -> None:
        samples = [(i * 0.5, director(100, 200, 1 / 240)) for i in range(4)]
        self.assertIsNone(pm.pick_frame_counter(samples))
        self.assertIsNone(pm.pick_frame_counter(samples[:2]))


class StatsTests(unittest.TestCase):
    def feed(self, stats, fps_values, level="id:14", name="Clubstep", in_level=True, counted=True, start=1000.0):
        t = start
        for fps in fps_values:
            stats.add(t, fps, 0.25, level, name, in_level, counted)
            t += 0.25
        return t

    def test_lag_is_time_well_below_the_usual_fps(self) -> None:
        stats = pm.PerformanceStats()
        t = self.feed(stats, [240.0] * 40)                  # learns that the game runs at 240
        self.assertEqual(stats.target_fps(), 240.0)
        t = self.feed(stats, [120.0, 110.0, 240.0, 240.0, 150.0], start=t)   # two lag spikes
        row = pm.PerformanceStats.summary(stats.levels["id:14"])
        self.assertEqual(row["spikes"], 2)
        self.assertAlmostEqual(row["lag_pct"], 100 * 0.75 / 11.25, places=2)  # 3 of 45 readings
        self.assertEqual(row["low_fps"], 110.0)
        self.assertEqual(stats.levels["id:14"]["name"], "Clubstep")

    def test_menus_and_background_time_dont_count_toward_levels(self) -> None:
        stats = pm.PerformanceStats()
        self.feed(stats, [240.0] * 40)
        before = dict(stats.levels["id:14"])
        self.feed(stats, [30.0] * 10, in_level=False)          # in the menus
        self.feed(stats, [30.0] * 10, counted=False)           # GD wasn't the active window
        self.assertEqual(stats.levels["id:14"]["seconds"], before["seconds"])
        self.assertEqual(stats.current_fps, 30.0)              # still shown live

    def test_snapshot_ranks_levels_by_lag_and_skips_short_ones(self) -> None:
        stats = pm.PerformanceStats()
        t = self.feed(stats, [240.0] * 60, level="id:1", name="Smooth")
        t = self.feed(stats, [240.0] * 40 + [100.0] * 20, level="id:2", name="Laggy", start=t)
        self.feed(stats, [100.0] * 8, level="id:3", name="Too short", start=t)   # 2 s
        snap = stats.snapshot(now=t + 5)
        self.assertEqual([r["name"] for r in snap["levels"]], ["Laggy", "Smooth"])
        self.assertGreater(snap["levels"][0]["lag_pct"], 30)
        self.assertTrue(all(h[0] <= 0 for h in snap["history"]))

    def test_history_keeps_the_last_three_minutes(self) -> None:
        stats = pm.PerformanceStats()
        self.feed(stats, [240.0] * 1000)                        # 250 s
        self.assertLessEqual(stats.history[-1][0] - stats.history[0][0], pm.PerformanceStats.HISTORY_S)


class MonitorTests(unittest.TestCase):
    def test_saves_and_loads_level_stats_on_this_pc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "performance.json"
            mon = pm.PerformanceMonitor(path, lambda: {})
            for i in range(30):
                mon.stats.add(1000 + i * 0.25, 240.0, 0.25, "id:14", "Clubstep", True, True)
            mon.save()
            again = pm.PerformanceMonitor(path, lambda: {})
            self.assertIn("id:14", again.stats.levels)
            again.reset()
            self.assertEqual(pm.PerformanceMonitor(path, lambda: {}).stats.levels, {})

    def test_off_until_memory_reading_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mon = pm.PerformanceMonitor(Path(tmp) / "p.json", lambda: {"enabled": False})
            with patch.object(pm, "FrameCounter") as counter:
                self.assertIsNone(mon._sample_once(None))
            counter.assert_not_called()
            self.assertEqual(mon.snapshot()["status"], "off")

    def test_ping_measures_a_connection_and_handles_no_reply(self) -> None:
        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with patch.object(pm.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("1.2.3.4", 443))]), \
                patch.object(pm.socket, "create_connection", return_value=Conn()):
            self.assertIsInstance(pm.measure_ping(), float)
        with patch.object(pm.socket, "getaddrinfo", side_effect=OSError("offline")):
            self.assertIsNone(pm.measure_ping())


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access)
from _helpers import some  # noqa: E402

import run_tracker as rt  # noqa: E402


def play(tracker, values, level="id:14", t=100.0, step=0.016, entered=False):
    events = []
    for v in values:
        events += tracker.update(level, v, t, entered_level=entered)
        t += step
    return events, t


class RunTrackerTests(unittest.TestCase):
    def test_a_death_ends_a_full_run(self) -> None:
        tr = rt.RunTracker()
        events, t = play(tr, [0.0 + i * 0.5 for i in range(100)])   # 0% to 49.5%
        self.assertTrue(tr.full_run)
        events, t = play(tr, [0.0, 0.0], t=t)                         # died, back to 0
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["type"], "run_end")
        self.assertAlmostEqual(events[0]["peak"], 49.5)
        self.assertTrue(events[0]["full"])
        self.assertTrue(tr.full_run)                                  # the new run is from 0

    def test_practice_respawn_and_start_positions_are_not_full_runs(self) -> None:
        tr = rt.RunTracker()
        _e, t = play(tr, [i * 0.5 for i in range(120)])              # practice from 0 to 59.5
        events, t = play(tr, [40.0, 40.1, 40.2], t=t)                 # died, back to a checkpoint at 40%
        self.assertEqual(events[0]["type"], "run_end")
        self.assertIs(tr.full_run, False)
        # A start position seen right after entering the level.
        tr = rt.RunTracker()
        play(tr, [35.0, 35.1], entered=True)
        self.assertIs(tr.full_run, False)

    def test_joining_part_way_is_unknown_so_it_still_mutes(self) -> None:
        tr = rt.RunTracker()
        play(tr, [42.0, 42.1, 42.2])                                   # GD Quiet started mid-run
        self.assertIsNone(tr.full_run)

    def test_one_misread_frame_isnt_a_death_and_completion_is_reported(self) -> None:
        tr = rt.RunTracker()
        _e, t = play(tr, [i * 1.0 for i in range(50)])
        events, t = play(tr, [4.9, 50.0, 51.0], t=t)                  # one misread "4.9"
        self.assertEqual(events, [])
        events, _t = play(tr, [i * 1.0 for i in range(52, 101)], t=t)
        self.assertEqual([e["type"] for e in events], ["complete"])

    def test_new_level_or_a_long_gap_starts_fresh_without_a_death(self) -> None:
        tr = rt.RunTracker()
        _e, t = play(tr, [10.0, 11.0, 12.0])
        events, t = play(tr, [0.0, 0.1], level="id:99", t=t)
        self.assertEqual(events, [])
        events, _t = play(tr, [0.0, 0.1], level="id:99", t=t + 10)  # left and came back
        self.assertEqual(events, [])


class DeathStatsTests(unittest.TestCase):
    def test_records_deaths_and_suggests_a_mute_percent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stats = rt.DeathStats(Path(tmp) / "deaths.json")
            for pct in [10] * 5 + [30] * 10 + [47.5] * 12 + [60] * 3:
                stats.add("id:14", "Clubstep", pct)
            stats.add("id:14", "Clubstep", 100.0)        # completions aren't deaths
            s = some(stats.summary("id:14"))
            self.assertEqual(s["total"], 30)
            self.assertEqual(s["spots"][0], {"from": 46, "to": 48, "deaths": 12})
            self.assertEqual(s["suggested"], 48)          # 3 in 4 runs die before 48%
            stats.save()
            again = rt.DeathStats(Path(tmp) / "deaths.json")
            self.assertEqual(again.levels(), [{"key": "id:14", "name": "Clubstep", "deaths": 30}])
            again.reset("id:14")
            self.assertIsNone(again.summary("id:14"))

    def test_no_suggestion_until_enough_deaths(self) -> None:
        stats = rt.DeathStats(Path(tempfile.gettempdir()) / "unused-deaths.json")
        for pct in (5, 6, 7):
            stats.add("id:1", "A", pct)
        self.assertIsNone(some(stats.summary("id:1"))["suggested"])


class AutostartTests(unittest.TestCase):
    def test_adds_and_removes_the_startup_entry(self) -> None:
        import autostart

        store: dict[str, str] = {}

        class Key:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        fake = type("winreg", (), {
            "HKEY_CURRENT_USER": 1, "KEY_SET_VALUE": 2, "REG_SZ": 1,
            "OpenKey": staticmethod(lambda *a: Key()),
            "SetValueEx": staticmethod(lambda _k, name, _r, _t, value: store.__setitem__(name, value)),
            "DeleteValue": staticmethod(
                lambda _k, name: store.pop(name) if name in store else (_ for _ in ()).throw(FileNotFoundError())
            ),
            "QueryValueEx": staticmethod(lambda _k, name: (store[name], 1) if name in store else (_ for _ in ()).throw(OSError())),
        })
        with patch.dict(sys.modules, {"winreg": fake}):
            exe = Path(r"C:\Program Files\GD Quiet\GDQuiet.exe")
            self.assertTrue(autostart.set_autostart(True, exe))
            self.assertEqual(autostart.current_command(), f'"{exe}" --autostart')
            self.assertTrue(autostart.set_autostart(False, None))
            self.assertIsNone(autostart.current_command())
            self.assertTrue(autostart.set_autostart(False, None))   # already gone: fine


if __name__ == "__main__":
    unittest.main()

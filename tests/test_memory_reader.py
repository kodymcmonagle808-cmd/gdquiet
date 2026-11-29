from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
os.environ.setdefault("GDQUIET_NO_LOG_FILE", "1")

import memory_reader as mr  # noqa: E402
import screen_reader as sr  # noqa: E402


class MemoryReaderTests(unittest.TestCase):
    def test_parses_label_bytes(self) -> None:
        self.assertEqual(mr.parse_label_bytes(b"58.55%\x00junk"), 58.55)
        self.assertEqual(mr.parse_label_bytes(b"7%\x00"), 7.0)
        self.assertEqual(mr.parse_label_bytes(b"100.00%\x00"), 100.0)
        self.assertIsNone(mr.parse_label_bytes(b"58.55"))       # no terminator: not the label
        self.assertIsNone(mr.parse_label_bytes(b"250.00%\x00"))  # impossible %
        self.assertIsNone(mr.parse_label_bytes(b""))

    def test_picks_the_spot_that_tracks_the_screen(self) -> None:
        with patch.object(mr, "_kernel32"):
            reader = mr.MemoryPercentReader()
        screen = [3.0 + 0.27 * i for i in range(20)]
        screen[7] = 71.6  # an OCR misread doesn't spoil the match
        reader._screen = list(screen)
        reader._history = {
            0x1000: [round(s + 0.08, 2) for s in screen],    # live label, slightly ahead
            0x2000: [81.58] * 20,                              # stale copy from an old run
            0x3000: [round(s * 2, 2) for s in screen],         # changes, but doesn't match
        }
        reader._history[0x1000][7] = 4.97
        with patch.object(reader, "_regions", return_value=[(0x0, 0x10000)]):
            reader._pick()
        self.assertEqual(reader._address, 0x1000)
        self.assertEqual(reader.status, "locked")
        self.assertEqual(reader._hint, (0x0, 0x10000))

        # Nothing tracks the screen: no lock, search again.
        reader._address = None
        reader._screen = [10.0] * 20
        reader._history = {0x2000: [81.58] * 20}
        reader._pick()
        self.assertIsNone(reader._address)
        self.assertEqual(reader.status, "searching")

    def test_only_used_in_beta_builds_when_switched_on(self) -> None:
        watcher = sr.ScreenPercentWatcher(get_settings=dict, on_reading=lambda _r: None)
        with patch("memory_reader._kernel32"):
            self.assertIsNone(watcher._memory_reader({"memory_reading_beta": True, "_beta_build": False}, "gd.exe"))
            self.assertIsNone(watcher._memory_reader({"memory_reading_beta": False, "_beta_build": True}, "gd.exe"))
            reader = watcher._memory_reader({"memory_reading_beta": True, "_beta_build": True}, "GD.exe")
            self.assertIsInstance(reader, mr.MemoryPercentReader)
            self.assertEqual(reader.process_name, "gd.exe")
            self.assertIs(watcher._memory_reader({"memory_reading_beta": True, "_beta_build": True}, "gd.exe"), reader)
            self.assertIsNone(watcher._memory_reader({"memory_reading_beta": False, "_beta_build": True}, "gd.exe"))
            self.assertIsNone(watcher.memory_status)


if __name__ == "__main__":
    unittest.main()

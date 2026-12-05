"""v6.6.3: less lag - lighter screen reading, memory searches that back off and are shared."""

from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access)

from PIL import Image  # noqa: E402

import config  # noqa: E402
import memory_reader as mr  # noqa: E402
import screen_reader as sr  # noqa: E402


class ScanSpeedDefaultsTests(unittest.TestCase):
    def tearDown(self) -> None:
        config.config_path().unlink(missing_ok=True)

    def _load_with(self, saved: dict) -> dict:
        path = config.config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(saved), encoding="utf-8")
        return config.load_config()

    def test_old_default_speeds_move_to_the_lighter_ones(self) -> None:
        cfg = self._load_with({"scan_interval_playing_ms": 15, "scan_interval_idle_ms": 45})
        self.assertEqual(cfg["scan_interval_playing_ms"], config.DEFAULT_CONFIG["scan_interval_playing_ms"])
        self.assertEqual(cfg["scan_interval_idle_ms"], config.DEFAULT_CONFIG["scan_interval_idle_ms"])
        self.assertGreaterEqual(cfg["scan_interval_playing_ms"], 30)
        self.assertGreaterEqual(cfg["scan_interval_idle_ms"], 200)

    def test_a_speed_you_typed_in_is_kept(self) -> None:
        cfg = self._load_with({"scan_interval_playing_ms": 20, "scan_interval_idle_ms": 100})
        self.assertEqual((cfg["scan_interval_playing_ms"], cfg["scan_interval_idle_ms"]), (20, 100))

    def test_fast_memory_reads_are_not_every_4_ms(self) -> None:
        self.assertGreaterEqual(sr.MEMORY_READ_WAIT_S["fast"], 0.01)


class MemorySearchTests(unittest.TestCase):
    def tearDown(self) -> None:
        mr.forget_found_layouts()

    def test_failed_searches_back_off(self) -> None:
        delays = [mr.retry_delay(n) for n in range(1, 10)]
        self.assertEqual(delays[:4], [5.0, 10.0, 20.0, 40.0])
        self.assertEqual(delays[-1], mr.RETRY_MAX_S)
        self.assertEqual(delays, sorted(delays))

    def test_a_reader_waits_longer_after_each_failed_search(self) -> None:
        with patch.object(mr, "_kernel32"):
            reader = mr.GameLevelReader()
        with patch.object(reader, "_ensure_process", return_value=True), patch.object(
            reader, "_find_layout", return_value=False
        ) as find:
            reader._play_layer()
            reader._play_layer()               # straight after: no second search
            self.assertEqual(find.call_count, 1)
            reader._failed_at = time.monotonic() - 6.0
            reader._play_layer()               # 5 s passed: searches again
            self.assertEqual(find.call_count, 2)
            reader._failed_at = time.monotonic() - 6.0
            reader._play_layer()               # 2 failures: now waits 10 s
            self.assertEqual(find.call_count, 2)

    def test_readers_of_the_same_game_share_one_search(self) -> None:
        readers = []
        for _ in range(2):
            with patch.object(mr, "_kernel32"):
                reader = mr.GameLevelReader()
            reader._pid = 42
            readers.append(reader)
        gm_static, vt = 0x1400, {"GameManager": 0xAAA, "PlayLayer": 0xBBB, "GJGameLevel": 0xCCC}

        def search(self_: mr.GameLevelReader, _base: int, _size: int) -> bool:
            self_._vt, self_._gm_static = dict(vt), gm_static
            return True

        # Real layout: the static slot holds the GameManager's address; the object starts with its vtable.
        gm = 0x7FF6_1234_0000
        memory = {gm_static: gm, gm: 0xAAA}
        with patch.object(mr.GameLevelReader, "_module", return_value=(0x1000, 0x800)), patch.object(
            mr.GameLevelReader, "_search_layout", autospec=True, side_effect=search
        ) as searching, patch.object(mr.GameLevelReader, "_qword", autospec=True, side_effect=lambda _s, a: memory.get(a)):
            self.assertTrue(readers[0]._find_layout())
            self.assertTrue(readers[1]._find_layout())
        self.assertEqual(searching.call_count, 1)
        self.assertEqual(readers[1]._gm_static, gm_static)
        self.assertEqual(readers[1]._vt, vt)

        # The game moved things: the shared result is dropped and searched for again.
        with patch.object(mr.GameLevelReader, "_module", return_value=(0x1000, 0x800)), patch.object(
            mr.GameLevelReader, "_search_layout", autospec=True, side_effect=search
        ) as searching, patch.object(mr.GameLevelReader, "_qword", return_value=0):
            readers[1]._gm_static = None
            readers[1]._find_layout()
        self.assertEqual(searching.call_count, 1)


class FakeOcr:
    def __init__(self) -> None:
        self.widths: list[int] = []
        self.quick: list[bool] = []
        self.luma: list[bool] = []

    def read_percent_with_meta(self, img: Image.Image, last_percent=None, prefer_luma=False, quick=False):
        self.widths.append(img.width)
        self.quick.append(quick)
        self.luma.append(prefer_luma)
        return None, "", None, prefer_luma


class ScreenScanTests(unittest.TestCase):
    def test_menus_read_the_whole_capture_at_most_once_a_second(self) -> None:
        watcher = sr.ScreenPercentWatcher(get_settings=dict, on_reading=lambda _r: None)
        ocr = FakeOcr()
        img = Image.new("RGB", (1920, 108))
        for _ in range(10):
            watcher._scan_image(ocr, img, auto_roi=True, last_x_frac=None, prefer_luma=False)  # type: ignore[arg-type]
        full = [w for w in ocr.widths if w == 1920]
        self.assertEqual(len(full), 1)             # not 10
        self.assertEqual(len(ocr.widths), 11)      # the narrow band every time
        # In the menus each read is one quick OCR pass, alternating the preprocessing.
        self.assertTrue(all(ocr.quick))
        self.assertIn(True, ocr.luma)
        self.assertIn(False, ocr.luma)

    def test_whole_capture_every_frame_while_a_percent_was_just_seen(self) -> None:
        watcher = sr.ScreenPercentWatcher(get_settings=dict, on_reading=lambda _r: None)
        watcher._hit_at = time.monotonic()
        ocr = FakeOcr()
        img = Image.new("RGB", (1920, 108))
        for _ in range(5):
            watcher._scan_image(ocr, img, auto_roi=True, last_x_frac=0.5, prefer_luma=False)  # type: ignore[arg-type]
        self.assertEqual(len([w for w in ocr.widths if w == 1920]), 5)
        self.assertFalse(any(ocr.quick))           # playing: the full read every time


if __name__ == "__main__":
    unittest.main()

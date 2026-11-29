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

    def test_only_used_after_the_warning_is_accepted_and_switched_on(self) -> None:
        watcher = sr.ScreenPercentWatcher(get_settings=dict, on_reading=lambda _r: None)
        on = {"memory_reading_accepted": True, "memory_read_percent": True}
        with patch("memory_reader._kernel32"):
            self.assertIsNone(watcher._memory_reader({**on, "memory_reading_accepted": False}, "gd.exe"))
            self.assertIsNone(watcher._memory_reader({**on, "memory_read_percent": False}, "gd.exe"))
            reader = watcher._memory_reader(on, "GD.exe")
            self.assertIsInstance(reader, mr.MemoryPercentReader)
            self.assertEqual(reader.process_name, "gd.exe")
            self.assertIs(watcher._memory_reader(on, "gd.exe"), reader)
            self.assertIsNone(watcher._memory_reader({**on, "memory_read_percent": False}, "gd.exe"))
            self.assertIsNone(watcher.memory_status)

            # Level reading: off until accepted and level ID or name is switched on.
            lvl = {"memory_reading_accepted": True, "memory_read_level_id": True}
            self.assertIsNone(watcher._level_memory_reader({**lvl, "memory_reading_accepted": False}, "gd.exe"))
            self.assertIsNone(watcher._level_memory_reader({"memory_reading_accepted": True}, "gd.exe"))
            self.assertIsInstance(watcher._level_memory_reader(lvl, "gd.exe"), mr.GameLevelReader)

    def test_level_from_memory_overrules_the_label(self) -> None:
        watcher = sr.ScreenPercentWatcher(get_settings=dict, on_reading=lambda _r: None)
        cfg = {"memory_reading_accepted": True, "memory_read_level_id": True, "memory_read_level_name": True}

        class FakeReader:
            process_name = "gd.exe"
            status = "ok"
            info: object = mr.LevelInfo("Clubstep", 14)

            def read(self):
                return self.info

            def close(self):
                pass

        fake = FakeReader()
        watcher._level_memory = fake
        self.assertEqual(watcher._read_level_from_memory(cfg, "gd.exe"), (True, "Clubstep (14)"))
        self.assertEqual(
            watcher._read_level_from_memory({**cfg, "memory_read_level_name": False}, "gd.exe"), (True, "Level 14 (14)")
        )
        self.assertEqual(
            watcher._read_level_from_memory({**cfg, "memory_read_level_id": False}, "gd.exe"), (True, "Clubstep")
        )
        fake.info, fake.status = None, "menu"
        self.assertEqual(watcher._read_level_from_memory(cfg, "gd.exe"), (True, None))  # in menus: no level
        fake.status = "unavailable"
        self.assertEqual(watcher._read_level_from_memory(cfg, "gd.exe"), (False, None))  # fall back to Eclipse

    def test_reads_gd_strings_and_level_fields(self) -> None:
        import struct

        def inline(text: bytes) -> bytes:
            return text.ljust(16, b"\x00") + struct.pack("<QQ", len(text), 15)

        self.assertEqual(mr.parse_gd_string(inline(b"Clubstep")), "Clubstep")
        heap = {0x20000: b"A very long level name here"}
        long_str = struct.pack("<Q", 0x20000).ljust(16, b"\x00") + struct.pack("<QQ", 27, 31)
        self.assertEqual(
            mr.parse_gd_string(long_str, lambda addr, size: heap[addr][:size]), "A very long level name here"
        )
        self.assertIsNone(mr.parse_gd_string(b"\x00" * 16 + struct.pack("<QQ", 40, 15)))  # size > capacity

        # A GJGameLevel: empty strings first, then the ID triple (a - b == id) and the name.
        raw = bytearray(0x200)
        raw[0x28:0x48] = inline(b"")
        raw[0x148:0x154] = struct.pack("<iii", 247, 233, 14)
        raw[0x158:0x178] = inline(b"Clubstep")
        self.assertEqual(mr.find_level_fields(bytes(raw)), 0x158)
        self.assertEqual(mr.level_from_raw(bytes(raw), 0x158), mr.LevelInfo("Clubstep", 14))
        raw[0x150:0x154] = struct.pack("<i", 15)  # tampered ID: not trusted
        self.assertIsNone(mr.level_from_raw(bytes(raw), 0x158))

    def test_finds_vtables_from_rtti(self) -> None:
        import struct

        base = 0x140000000
        image = bytearray(0x400)
        image[0x110:0x110 + 16] = b".?AVPlayLayer@@\x00"              # TypeDescriptor name at +0x10
        col = 0x200
        struct.pack_into("<IIIIII", image, col, 1, 0, 0, 0x100, 0, col)  # CompleteObjectLocator
        struct.pack_into("<Q", image, 0x300, base + col)                # vtable[-1] -> COL
        self.assertEqual(mr.rtti_vtable(bytes(image), base, "PlayLayer"), base + 0x308)
        self.assertIsNone(mr.rtti_vtable(bytes(image), base, "GJGameLevel"))


if __name__ == "__main__":
    unittest.main()

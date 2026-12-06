"""The launcher's update swap: a folder that's busy for a moment is tried again."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401

import launcher  # noqa: E402


class SwapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.live, self.new = self.tmp / "app", self.tmp / "app.new"
        for folder, version in ((self.live, "6.9.0"), (self.new, "6.10.0")):
            folder.mkdir()
            (folder / "version.txt").write_text(version, encoding="utf-8")
        env = patch.dict(os.environ, {"LOCALAPPDATA": str(self.tmp / "local")})
        env.start()
        self.addCleanup(env.stop)

    def test_busy_for_a_moment_then_it_works(self) -> None:
        real = Path.rename
        tries = {"n": 0}

        def rename(self_path, target):
            if self_path.name == "app" and tries["n"] < 3:   # Defender scanning, say
                tries["n"] += 1
                raise PermissionError(5, "Access is denied")
            return real(self_path, target)

        with patch.object(Path, "rename", rename), patch.object(launcher.time, "sleep"):
            launcher.swap_in(self.new, self.live)
        self.assertEqual((self.live / "version.txt").read_text(encoding="utf-8"), "6.10.0")
        log = (self.tmp / "local" / "GDQuiet" / "launcher.log").read_text(encoding="utf-8")
        self.assertIn("is busy", log)

    def test_still_busy_keeps_the_old_version(self) -> None:
        real = Path.rename

        def rename(self_path, target):
            if self_path.name == "app.new":
                raise PermissionError(5, "Access is denied")
            return real(self_path, target)

        with patch.object(Path, "rename", rename), patch.object(launcher, "SWAP_RETRY_S", 0.0), \
                patch.object(launcher.time, "sleep"):
            with self.assertRaises(launcher.LaunchError):
                launcher.swap_in(self.new, self.live)
        self.assertEqual((self.live / "version.txt").read_text(encoding="utf-8"), "6.9.0")   # put back

    def test_the_log_stays_small(self) -> None:
        path = self.tmp / "local" / "GDQuiet" / "launcher.log"
        path.parent.mkdir(parents=True)
        path.write_text("old line\n" * 20000, encoding="utf-8")    # ~180 KB
        launcher.log_line("new line")
        size = path.stat().st_size
        self.assertTrue(path.read_text(encoding="utf-8").endswith("new line\n"))
        self.assertLess(size, launcher.LOG_MAX_BYTES + 200)


if __name__ == "__main__":
    unittest.main()

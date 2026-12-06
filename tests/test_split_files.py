"""The app is split by feature: web_ui.py + app_*.py (Python) and app*.js (the page).
These check the parts stay wired together."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401

import web_ui  # noqa: E402

UI = APP_DIR / "ui"


class PythonPartsTests(unittest.TestCase):
    def test_every_part_is_in_the_app(self) -> None:
        bases = {b.__module__ for b in web_ui.GDQuietWebApp.__mro__}
        for path in APP_DIR.glob("app_*.py"):
            if path.stem != "app_helpers":
                self.assertIn(path.stem, bases, f"{path.name} isn't one of GDQuietWebApp's parts")

    def test_no_method_is_defined_twice(self) -> None:
        seen: dict[str, str] = {}
        for cls in web_ui.GDQuietWebApp.__mro__[:-1]:
            for name, value in vars(cls).items():
                if name.startswith("__") or not callable(value):
                    continue
                self.assertNotIn(name, seen, f"{name} is in both {seen.get(name)} and {cls.__name__}")
                seen[name] = cls.__name__


class PageScriptTests(unittest.TestCase):
    def _loaded(self) -> list[str]:
        html = (UI / "index.html").read_text(encoding="utf-8")
        return re.findall(r'<script src="([^"]+)"></script>', html)

    def test_every_part_is_loaded_in_order(self) -> None:
        loaded = self._loaded()
        self.assertEqual(sorted(loaded), sorted(p.name for p in UI.glob("app*.js")))
        self.assertEqual(loaded[0], "app.js")          # shared state first
        self.assertEqual(loaded[-1], "app-start.js")   # starts everything once all parts are loaded

    def test_only_app_start_runs_anything_while_loading(self) -> None:
        # The parts share one scope, but a call while loading could reach a part that
        # isn't loaded yet. Only app-start.js (last) may do that.
        for name in self._loaded()[:-1]:
            text = (UI / name).read_text(encoding="utf-8")
            self.assertNotIn('addEventListener("pywebviewready"', text, name)
            for line in text.splitlines():
                if line and not line[0].isspace() and not line.startswith(("//", "}", "function ", "async function ",
                                                                            "let ", "const ", "try {", ")", "]")):
                    self.fail(f"{name}: top-level statement runs while loading: {line!r}")

    @unittest.skipUnless(shutil.which("node"), "Node.js isn't installed")
    def test_each_part_parses(self) -> None:
        for name in self._loaded():
            out = subprocess.run(["node", "--check", str(UI / name)], capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 0, f"{name}: {out.stderr}")



class SidebarTests(unittest.TestCase):
    def test_hidden_tabs_are_cleaned(self) -> None:
        from test_bug_hunt import make_app

        _web_ui, app, done = make_app()
        try:
            api = web_ui.WebApi(app)
            api.set_setting("hidden_tabs", ["heart", "settings", "overview", "<img>", 5, "tracker", "heart"])
            self.assertEqual(app.cfg["hidden_tabs"], ["heart", "tracker"])
            api.set_setting("hidden_tabs", "heart")            # not a list: ignored
            self.assertEqual(app.cfg["hidden_tabs"], ["heart", "tracker"])
        finally:
            done()

    def test_every_tab_can_be_listed(self) -> None:
        html = (UI / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="side-tabs"', html)
        self.assertIn("renderSidebarTabs(cfg);", (UI / "app-state.js").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

"""Bug hunt, round 5: one test per bug fixed (no windows, sounds or input: all in memory)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"
ROOT = APP_DIR.parent
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401
from _helpers import some  # noqa: E402

import heart_rate as hr  # noqa: E402
import obs_overlay  # noqa: E402
import perf_monitor  # noqa: E402
import screen_reader  # noqa: E402
from test_bug_hunt import make_app  # noqa: E402

HAVE_NODE = shutil.which("node") is not None


def node(script: str) -> str:
    out = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT / "cloudflare",
                         capture_output=True, text=True, timeout=60)
    if out.returncode:
        raise AssertionError(out.stderr)
    return out.stdout.strip()


@unittest.skipUnless(HAVE_NODE, "Node.js isn't installed")
class WorkerTests(unittest.TestCase):
    def test_1_and_2_missing_values_stay_missing(self) -> None:
        # cleanHeart and num aren't exported: check the source does what the fix says,
        # and run the same expressions.
        src = (ROOT / "cloudflare" / "src" / "index.js").read_text(encoding="utf-8")
        self.assertEqual(src.count('if (v === null || v === undefined || v === "" || typeof v === "boolean") return null;'), 2)
        got = node('const num=(v,lo,hi)=>{if (v === null || v === undefined || v === "" || typeof v === "boolean") return null;'
                   ' const n=Number(v); return Number.isFinite(n)&&n>=lo&&n<=hi?n:null;};'
                   ' console.log(JSON.stringify([num(null,0,9),num(undefined,0,9),num(0,0,9),num("5",0,9)]))')
        self.assertEqual(got, "[null,null,0,5]")

    def test_12_download_link_checks_the_installer(self) -> None:
        got = node("import('./src/index.js').then(m => console.log(JSON.stringify(m.COMPONENTS.find(c => c[0] === 'download-link'))))")
        self.assertEqual(json.loads(got)[2], ["installer"])

    def test_13_and_15_and_8_in_the_source(self) -> None:
        src = (ROOT / "cloudflare" / "src" / "index.js").read_text(encoding="utf-8")
        self.assertIn("row.updated_at > now - HEART_UPDATE_GAP_S", src)                     # 13
        self.assertIn("status=INVESTIGATING,IDENTIFIED,MONITORING", src)                    # 15
        self.assertIn("releases/tags/installer", src)                                       # 8 (Worker)


class WorkflowTests(unittest.TestCase):
    def test_8_both_workflows_add_the_installer_release(self) -> None:
        for name in ("cloudflare-sync.yml", "release.yml"):
            text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
            self.assertIn('releases/tags/installer', text, name)
            self.assertNotIn("unique_by", text, name)        # it sorted the list oldest first
            self.assertIn("index($inst.id)", text, name)


class ReportTests(unittest.TestCase):
    def test_3_a_big_report_fits_once_sent_as_json(self) -> None:
        web_ui, app, done = make_app()
        try:
            with app.cfg_lock:
                app.cfg["level_profiles"] = {
                    f"id:{100000 + i}": {"name": f'Ünïcödé "Level" №{i}', "level_id": str(100000 + i), "enabled": True,
                                         "mute_at_percent": 50.0, "selected_apps": ["a.exe"], "attempts": 3}
                    for i in range(2500)}
            text = web_ui.fit_report_for_json(app.get_diagnostics(), app.REPORT_MAX_BYTES)
            body = json.dumps({"kind": "bug", "app_version": "x", "note": "n" * 2000, "report": text}).encode()
            self.assertLess(len(body), 200 * 1024)            # was 217 KB: refused by the server
            self.assertIn("taken out here", text)
        finally:
            done()


class HeartTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.store = hr.HeartRateStore(self.dir / "hr.db")
        self.addCleanup(self.store.close)

    def test_10_a_levels_name_not_its_id(self) -> None:
        t0 = time.time() - 300
        for i in range(30):
            self.store.add_sample(t0 + i, 90, "id:7", float(i), True)
        self.store.add_attempt("id:7", "", t0, t0 + 5, 0.0, 5.0, True, False)            # name not known yet
        self.store.add_attempt("id:7", "Bloodbath", t0 + 6, t0 + 12, 0.0, 9.0, True, False)
        self.assertEqual(self.store.levels()[0]["name"], "Bloodbath")              # was "id:7"

    def test_11_readings_at_100_percent_count(self) -> None:
        t0 = time.time() - 300
        for i in range(5):
            self.store.add_sample(t0 + i, 180, "id:8", 100.0, True)
        detail = self.store.level_detail("id:8", bucket=5.0)
        self.assertEqual([b["from"] for b in detail["by_pct"]], [95.0])           # was a 100-100 group nothing drew
        self.assertEqual(detail["by_pct"][0]["max"], 180)

    def test_5_and_14_app_side(self) -> None:
        web_ui, app, done = make_app()
        try:
            api = web_ui.WebApi(app)
            api.heart_accept(True)
            h = api.get_heart("id:gone")
            self.assertIsNone(h["level"])                       # 5: a deleted level isn't shown
            saved = []
            app._heart_on = lambda: True                        # type: ignore[method-assign]
            app.heart.bpm, app.heart.measured_at = None, 0.0    # the reading blipped right at the death
            app.heart_store.add_attempt = lambda *a, **k: saved.append(a)   # type: ignore[method-assign]
            app._heart_attempt({"type": "run_end", "level": "id:1", "started_at": time.monotonic() - 20,
                                "start": 0.0, "peak": 40.0, "full": True, "completed": False})
            self.assertEqual(len(saved), 1)                     # 14: it was dropped
        finally:
            done()

    def test_4_each_source_in_its_own_words(self) -> None:
        js = "\n".join(p.read_text(encoding="utf-8") for p in sorted((APP_DIR / "ui").glob("app*.js")))
        self.assertIn('widget: "Live from your widget link"', js)
        self.assertNotIn('const ble = h.source !== "pulsoid";', js)


class LagStatsTests(unittest.TestCase):
    def test_6_fps_only_while_the_game_is_active(self) -> None:
        stats = perf_monitor.PerformanceStats()
        t = 0.0
        for _ in range(40):
            t += 0.25
            stats.add(t, 240.0, 0.25, "id:1", "L", in_level=True, counted=True)
        for _ in range(40):
            t += 0.25
            stats.add(t, 20.0, 0.25, "id:1", "L", in_level=True, counted=False)   # alt-tabbed: Windows slows it
        avg, low = stats.take_window()
        self.assertEqual((avg, low), (240.0, 240.0))
        self.assertEqual(stats.take_window(), (None, None))     # each summary starts over


class OverlayTests(unittest.TestCase):
    def test_7_no_frozen_bpm_while_offline(self) -> None:
        catch = obs_overlay.OVERLAY_HTML.split("}catch(error){", 1)[1].split("}", 1)[0]
        self.assertIn("byId('bpm').hidden=true", catch)


class RegionTests(unittest.TestCase):
    def test_9_a_damaged_region_falls_back(self) -> None:
        from unittest.mock import patch

        # A pretend game window, so the region's own values are what's read.
        with patch.object(screen_reader, "find_window_client_rect", return_value=(0, 0, 800, 600)):
            for bad in ({"kind": "window_rel"}, {"kind": "window_rel", "rx": "x", "ry": 0, "rw": 1, "rh": 1},
                        {"kind": "screen", "left": "abc"}, {"kind": "screen", "width": None}):
                self.assertIsNone(screen_reader.compute_region_rect(bad, "geometrydash.exe"), bad)   # raised before
            ok = screen_reader.compute_region_rect({"kind": "window_rel", "rx": 0.1, "ry": 0, "rw": 0.5, "rh": 0.1},
                                                   "geometrydash.exe")
            self.assertEqual(some(some(ok)[0])["left"], 80)


if __name__ == "__main__":
    unittest.main()

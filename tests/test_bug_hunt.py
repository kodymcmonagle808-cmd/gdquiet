"""Fixes from the code review: lag sources, the Cloudflare helper, reports and crash safety."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access, no online calls)

import config  # noqa: E402
import launcher  # noqa: E402
import memory_reader as mr  # noqa: E402
import obs_clips  # noqa: E402
import online_api  # noqa: E402
import window_audio  # noqa: E402


def make_app(cfg: dict | None = None):
    import web_ui

    stack = [
        patch.object(web_ui, "load_config", return_value=cfg or dict(config.DEFAULT_CONFIG)),
        patch.object(web_ui, "save_config"),
        patch.object(web_ui, "list_mute_targets", return_value=[]),
        patch.object(web_ui, "list_open_window_processes", return_value=[]),
        patch.object(web_ui, "ScreenPercentWatcher"),
        patch.object(web_ui.DiscordAuth, "load"),
    ]
    for p in stack:
        p.start()
    app = web_ui.GDQuietWebApp()

    def done() -> None:
        app._cleanup_sync()
        for p in stack:
            p.stop()

    return web_ui, app, done


class LagTests(unittest.TestCase):
    def test_sessions_skip_reading_every_speaker_property(self) -> None:
        # pycaw's own version read every property of the speakers (25 ms) on each call.
        from pycaw.pycaw import AudioUtilities

        self.assertIs(AudioUtilities.GetAudioSessionManager, window_audio._fast_session_manager)

    def test_percent_label_search_backs_off_in_the_same_level(self) -> None:
        with patch.object(mr, "_kernel32"):
            reader = mr.GameLevelReader()
        clock = [1000.0]
        with patch.object(reader, "_play_layer", return_value=0x5000), patch.object(
            reader, "_find_label", return_value=None
        ) as search, patch.object(mr.time, "monotonic", side_effect=lambda: clock[0]):
            for _ in range(60):          # a minute of reads, one a second
                reader.read_percent()
                clock[0] += 1.0
            # 1 s, 1 s, 1 s, then 2, 4, 8, 10, 10...: about 9 searches, not 60.
            self.assertLess(search.call_count, 12)
            calls = search.call_count
            # A new level (another PlayLayer) searches straight away again.
            with patch.object(reader, "_play_layer", return_value=0x6000):
                reader.read_percent()
            self.assertEqual(search.call_count, calls + 1)

    def test_the_pages_refresh_leaves_out_the_level_profiles(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG)
        cfg["level_profiles"] = {"id:1": {"name": "A", "level_id": "1", "enabled": True, "mute_at_percent": 50.0}}
        web_ui, app, done = make_app(cfg)
        try:
            api = web_ui.WebApi(app)
            slim = api.get_state(True, True)
            self.assertNotIn("level_profiles", slim["cfg"])
            self.assertEqual([l["key"] for l in slim["levels"]], ["id:1"])   # the page's list is still there
            self.assertIn("level_profiles", api.get_state()["cfg"])           # the full state is unchanged
        finally:
            done()


class HelperTests(unittest.TestCase):
    def setUp(self) -> None:
        self._env = os.environ.pop("GDQUIET_NO_ONLINE_API", None)
        online_api.note_success()
        (launcher.data_dir() / launcher.API_DOWN_FILE).unlink(missing_ok=True)

    def tearDown(self) -> None:
        if self._env is not None:
            os.environ["GDQUIET_NO_ONLINE_API"] = self._env
        online_api.note_success()
        (launcher.data_dir() / launcher.API_DOWN_FILE).unlink(missing_ok=True)

    def test_app_skips_an_unreachable_helper_for_a_while(self) -> None:
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("blocked")):
            with self.assertRaises(urllib.error.URLError):
                online_api.get_json(online_api.LATEST_URL, "t")
        self.assertFalse(online_api.enabled())
        self.assertTrue(online_api.allowed())     # reports are still sent when asked

    def test_launcher_skips_an_unreachable_helper_for_hours(self) -> None:
        seen: list[str] = []

        class Resp:
            def __init__(self, data: bytes) -> None:
                self.data = data

            def read(self) -> bytes:
                return self.data

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(req, timeout=None):
            seen.append(req.full_url)
            if req.full_url.startswith(launcher.API_BASE):
                self.assertLessEqual(float(timeout or 0), launcher.API_TIMEOUT_S)
                raise urllib.error.URLError("blocked")
            return Resp(b"[]")

        with patch("urllib.request.urlopen", side_effect=urlopen):
            launcher.fetch_releases()
            launcher.fetch_releases()   # the next start: straight to GitHub
        self.assertEqual(sum(u.startswith(launcher.API_BASE) for u in seen), 1)
        self.assertEqual(sum(u == launcher.RELEASES_URL for u in seen), 2)


class ReportTests(unittest.TestCase):
    def test_reports_fit_and_drop_the_whole_discord_name(self) -> None:
        web_ui, app, done = make_app()
        sent: list[dict] = []
        diag = "Settings: top\n" + "Levels:\n" + ("  some level 12345678 ...\n" * 20000) + "Discord sign-in: Signed in as J. Smith.\nRecent: end"
        try:
            with patch.dict(os.environ, {}, clear=False), patch.object(app, "get_diagnostics", return_value=diag), \
                    patch.object(online_api, "post_json", side_effect=lambda u, b, ua, timeout_s=15.0: sent.append(b) or {"id": "x"}):
                os.environ.pop("GDQUIET_NO_ONLINE_API", None)
                try:
                    self.assertTrue(app.send_report("bug", "")["ok"])
                finally:
                    os.environ["GDQUIET_NO_ONLINE_API"] = "1"
        finally:
            done()
        report = sent[0]["report"]
        self.assertLessEqual(len(report.encode()), app.REPORT_MAX_BYTES)
        self.assertTrue(report.startswith("Settings: top"))
        self.assertTrue(report.endswith("Recent: end"))     # the recent events are kept
        self.assertNotIn("Smith", report)

    def test_lookup_respects_stars_and_difficulty_off(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG)
        cfg["memory_read_difficulty"] = False
        _web_ui, app, done = make_app(cfg)
        try:
            with patch.object(app.level_lookup, "request") as req:
                app._look_up_level_online("id:1", "10565740", None, None)
            self.assertEqual(req.call_count, 0)
        finally:
            done()


class ObsCrashTests(unittest.TestCase):
    class FakeObs:
        def __init__(self, active: bool, duration_s: float) -> None:
            self.active, self.duration_s, self.requests = active, duration_s, []

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def request(self, kind: str, data=None):
            self.requests.append(kind)
            if kind == "GetRecordStatus":
                return {"outputActive": self.active, "outputDuration": self.duration_s * 1000}
            if kind == "StopRecord":
                self.active = False
                return {"outputPath": "C:/rec/2026-12-05 10-00-00.mkv"}
            return {}

    def _clipper(self, marker: Path) -> obs_clips.ObsClipper:
        return obs_clips.ObsClipper(lambda: (4455, ""), marker_path=marker)

    def test_own_recording_is_marked_while_it_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "obs-recording.json"
            c = self._clipper(marker)
            c._started_own()
            self.assertTrue(marker.exists())
            c._own_recording = False
            c._sync_marker()
            self.assertFalse(marker.exists())

    def test_after_a_crash_gd_quiets_recording_is_stopped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "obs-recording.json"
            marker.write_text(json.dumps({"started": time.time() - 600}), encoding="utf-8")
            obs = self.FakeObs(active=True, duration_s=600)   # running since GD Quiet started it
            c = self._clipper(marker)
            with patch.object(c, "_open", return_value=obs):
                self.assertEqual(c.recover_after_crash(), "stopped")
            self.assertIn("StopRecord", obs.requests)
            self.assertFalse(marker.exists())

    def test_a_recording_you_started_later_is_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "obs-recording.json"
            marker.write_text(json.dumps({"started": time.time() - 3600}), encoding="utf-8")
            obs = self.FakeObs(active=True, duration_s=120)   # started 2 minutes ago: yours
            c = self._clipper(marker)
            with patch.object(c, "_open", return_value=obs):
                self.assertEqual(c.recover_after_crash(), "not ours")
            self.assertNotIn("StopRecord", obs.requests)
            self.assertFalse(marker.exists())

    def test_obs_not_answering_tries_again_next_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "obs-recording.json"
            marker.write_text(json.dumps({"started": time.time() - 60}), encoding="utf-8")
            c = self._clipper(marker)
            with patch.object(c, "_open", side_effect=obs_clips.ObsError("OBS isn't open")):
                self.assertEqual(c.recover_after_crash(), "later")
            self.assertTrue(marker.exists())


if __name__ == "__main__":
    unittest.main()


class RoundTwoTests(unittest.TestCase):
    def test_levels_list_is_reused_until_the_levels_change(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG)
        cfg["level_profiles"] = {"id:1": {"name": "A", "level_id": "1", "enabled": True, "mute_at_percent": 50.0}}
        web_ui, app, done = make_app(cfg)
        try:
            first = app.get_state()["levels"]
            self.assertIs(app.get_state()["levels"], first)            # nothing changed: same list
            with app.cfg_lock:   # any change swaps in a new dict
                app.cfg["level_profiles"] = {**app.cfg["level_profiles"], "id:2": {"name": "B", "level_id": "2"}}
            self.assertEqual(len(app.get_state()["levels"]), 2)
        finally:
            done()

    def test_settings_are_written_outside_the_settings_lock_and_in_order(self) -> None:
        import web_ui

        _web_ui, app, done = make_app()
        try:
            seen: list[tuple[bool, int]] = []

            def fake_save(cfg):
                # The settings lock must be free while the file is written.
                got = app.cfg_lock.acquire(blocking=False)
                if got:
                    app.cfg_lock.release()
                seen.append((got, cfg.get("mute_at_percent")))

            with patch.object(web_ui, "save_config", side_effect=fake_save):
                with app.cfg_lock:
                    app.cfg["mute_at_percent"] = 61.0
                app._save_cfg()
                self.assertEqual(seen[-1], (True, 61.0))
                # An older copy never overwrites a newer one.
                app._saved_seq = app._save_seq + 5
                app._save_cfg()
                self.assertEqual(len(seen), 1)
        finally:
            done()

    def test_a_deafen_left_on_by_a_crash_is_reported_once(self) -> None:
        from discord_hotkey import DiscordDeafenController

        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "discord_deafened.json"
            ctrl = DiscordDeafenController(0.0, marker_path=marker)
            with patch("discord_hotkey.send_hotkey", return_value=True):
                ctrl.set_deafened(True, {"vk": 0x7B}, True)
                self.assertTrue(marker.exists())
                ctrl.set_deafened(False, {"vk": 0x7B}, True)
                self.assertFalse(marker.exists())
                ctrl.set_deafened(True, {"vk": 0x7B}, True)
            # "Crash": a new controller finds the marker, says so once, and never presses the key itself.
            again = DiscordDeafenController(0.0, marker_path=marker)
            with patch("discord_hotkey.send_hotkey") as press:
                self.assertTrue(again.left_deafened())
                self.assertFalse(again.left_deafened())
                press.assert_not_called()

    def test_online_lookup_for_a_misread_id_is_ignored(self) -> None:
        _web_ui, app, done = make_app()
        key = "id:10565748"
        try:
            with app.cfg_lock:
                app.cfg["level_profiles"] = {key: {"name": "Bloodbath", "level_id": "10565748", "enabled": True,
                                                   "mute_at_percent": 50.0}}
            app._on_level_looked_up(key, {"found": True, "name": "Some Easy Level", "difficulty": "easy", "stars": 2})
            self.assertNotIn("difficulty", app.cfg["level_profiles"][key])
            app._on_level_looked_up(key, {"found": True, "name": "BIoodbath", "difficulty": "extreme_demon", "stars": 10})
            self.assertEqual(app.cfg["level_profiles"][key]["difficulty"], "extreme_demon")   # an OCR-ish match is fine
        finally:
            done()

    def test_label_is_read_less_often_mid_level(self) -> None:
        import screen_reader as sr

        w = sr.ScreenPercentWatcher(get_settings=dict, on_reading=lambda _r: None)
        now = time.monotonic()
        w._debouncer.last_seen_at = now - 0.1                      # playing
        self.assertEqual(w._level_scan_wait(now - 0.1), w.PLAYING_LABEL_WAIT_S)   # label just read
        self.assertEqual(w._level_scan_wait(now - 20), 1.0)       # not read yet in this level

    def test_sprite_sheet_isnt_decoded_again_and_again(self) -> None:
        import difficulty_icons as di

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"GDQUIET_NO_GAME_ACCESS": ""}):
            icons = di.DifficultyIcons(Path(tmp))
            with patch("font_reader.game_folder_for_process", return_value=Path(tmp)), patch.object(
                di, "icons_from_game_folder", return_value={"easy": "x"}
            ) as cut:
                for _ in range(5):
                    icons.get()
            self.assertEqual(cut.call_count, 1)

    def test_sync_change_check_doesnt_copy_unchanged_levels(self) -> None:
        import level_sync

        profiles = {"id:1": {"name": "A"}}
        copies = []
        sync = level_sync.LevelSync(
            auth=None, state_dir=Path(tempfile.gettempdir()),  # type: ignore[arg-type]
            get_profiles=lambda: copies.append(1) or dict(profiles), replace_profiles=lambda n, e: True,
            get_profiles_ref=lambda: profiles,
        )
        with patch.object(level_sync, "edits_fingerprint", wraps=level_sync.edits_fingerprint) as fp:
            for _ in range(10):
                sync._current_edits()
            self.assertEqual(fp.call_count, 1)   # same dict: fingerprinted once
        self.assertEqual(copies, [])             # and never copied


class LagStatsTests(unittest.TestCase):
    def test_summary_is_numbers_only(self) -> None:
        from types import SimpleNamespace

        _web_ui, app, done = make_app()
        try:
            start = time.monotonic()
            app._stats_reset(start - 120)            # two minutes of readings
            for i in range(200):
                app._stats_note(SimpleNamespace(scan_ms=10.0 + i % 50, is_playing=i % 2 == 0))  # type: ignore[arg-type]
            s = app._stats_summary(start)
            assert s is not None
            self.assertEqual(set(s), {"app_version", "windows", "cpu_cores", "mode", "minutes", "in_level", "cpu_pct",
                                      "scan_ms_avg", "scan_ms_p95", "reads_per_s", "fps_avg", "fps_low"})
            self.assertAlmostEqual(s["in_level"], 0.5)
            self.assertAlmostEqual(s["minutes"], 2.0, places=1)
            self.assertGreater(s["scan_ms_p95"], s["scan_ms_avg"])
            self.assertIsNone(app._stats_summary(time.monotonic()))   # the window restarted
        finally:
            done()

    def test_install_id_is_random_and_kept(self) -> None:
        _web_ui, app, done = make_app()
        try:
            first = app._stats_install_id()
            self.assertRegex(first, r"^[0-9a-f]{32}$")
            self.assertEqual(app._stats_install_id(), first)
        finally:
            done()

    def test_off_by_default(self) -> None:
        self.assertFalse(config.DEFAULT_CONFIG["share_lag_stats"])


class WorkerSurvivalTests(unittest.TestCase):
    def test_audio_worker_survives_a_failing_audio_call(self) -> None:
        import comtypes

        _web_ui, app, done = make_app()
        try:
            calls = {"n": 0}

            def flaky(levels):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise comtypes.COMError(-2147023728, "Element not found (no output device)", None)

            with patch.object(app.audio_ctrl, "apply_levels", side_effect=flaky), patch.object(
                app.audio_ctrl, "restore"
            ) as restore, patch.object(app, "_mixer_profile", return_value=None), patch(
                "web_ui.mute_levels", return_value={"spotify.exe": None}
            ):
                app._apply_mute_state(True)
                deadline = time.monotonic() + 5
                while calls["n"] < 2 and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertGreaterEqual(calls["n"], 2)        # retried after the failure
                self.assertTrue(app._apply_thread.is_alive())  # and the worker is still there
                app._apply_mute_state(False)
                deadline = time.monotonic() + 3
                while not restore.called and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(restore.called)               # it can still unmute
        finally:
            done()


class ObsClosedTests(unittest.TestCase):
    def test_entering_levels_with_obs_closed_is_quiet(self) -> None:
        notes: list[str] = []
        c = obs_clips.ObsClipper(lambda: (4455, ""), log=lambda fmt, *a: notes.append(fmt % a))
        with patch.dict(os.environ, {"GDQUIET_ASSUME_OBS_RUNNING": ""}), patch.object(
            obs_clips, "obs_running", return_value=False
        ), patch.object(c, "_open", side_effect=AssertionError("tried OBS")) as opened:
            for _ in range(5):
                c._enter_level({})
        opened.assert_not_called()
        self.assertEqual(len(notes), 1)                  # said once, not on every level
        self.assertNotEqual(c.status.get("ok"), False)   # no error shown in the app


class CoveredGameTests(unittest.TestCase):
    def test_percent_isnt_read_from_a_window_covering_the_game(self) -> None:
        import screen_reader as sr

        readings: list = []
        cfg = dict(config.DEFAULT_CONFIG)
        cfg["level_label_enabled"] = False
        w = sr.ScreenPercentWatcher(get_settings=lambda: cfg, on_reading=readings.append)

        class NoGrab:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def grab(self, _rect):
                raise AssertionError("read the screen while the game was covered")

        with patch.object(sr, "compute_capture_rect", return_value=({"left": 0, "top": 0, "width": 1920, "height": 108}, "GD")), \
                patch.object(sr, "region_shows_process", return_value=False), \
                patch.object(sr.mss, "MSS", return_value=NoGrab()), \
                patch.object(sr.WinRtPercentOcr, "available", return_value=True):
            w.start()
            deadline = time.monotonic() + 3
            while not readings and time.monotonic() < deadline:
                time.sleep(0.05)
            w.stop()
            time.sleep(0.3)
        self.assertTrue(readings)
        self.assertIn("covered", readings[0].status_text)
        self.assertFalse(any(r.should_mute for r in readings))

"""v6.4.2: pause music, clips named after the run, overlay look, launcher kept up to date."""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(APP_DIR.parent / "scripts"))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access)
from _helpers import fake  # noqa: E402

import config  # noqa: E402
import media_control  # noqa: E402
import obs_clips  # noqa: E402
import updater  # noqa: E402


class FakeSession:
    def __init__(self, aumid: str, playing: bool = True) -> None:
        self.source_app_user_model_id = aumid
        self.playing = playing
        self.calls: list[str] = []

    def get_playback_info(self):
        return type("Info", (), {"playback_status": media_control.PLAYING if self.playing else 5})()

    async def try_pause_async(self) -> bool:
        self.calls.append("pause")
        self.playing = False
        return True

    async def try_play_async(self) -> bool:
        self.calls.append("play")
        self.playing = True
        return True


def manager_of(sessions):
    async def factory():
        return type("Manager", (), {"get_sessions": lambda _self: sessions})()

    return factory


class PauseMusicTests(unittest.TestCase):
    def test_sessions_are_matched_to_apps(self) -> None:
        apps = ["spotify.exe", "chrome.exe", "msedge.exe"]
        self.assertEqual(media_control.session_matches("Spotify.exe", apps), "spotify.exe")
        self.assertEqual(media_control.session_matches("Chrome", apps), "chrome.exe")
        self.assertEqual(media_control.session_matches("MSEdge", apps), "msedge.exe")
        self.assertIsNone(media_control.session_matches("308046B0AF4A39CB", apps))   # Firefox: muted instead
        self.assertIsNone(media_control.session_matches("", apps))

    def test_pauses_only_what_plays_and_resumes_only_that(self) -> None:
        spotify, chrome, vlc = FakeSession("Spotify.exe"), FakeSession("Chrome", playing=False), FakeSession("VLC")
        pauser = media_control.MediaPauser(manager_factory=manager_of([spotify, chrome, vlc]))
        self.assertEqual(pauser.pause(["spotify.exe", "chrome.exe"]), ["spotify.exe"])
        self.assertEqual((spotify.calls, chrome.calls, vlc.calls), (["pause"], [], []))
        self.assertEqual(pauser.resume(), ["spotify.exe"])
        self.assertEqual(spotify.calls, ["pause", "play"])
        self.assertEqual(chrome.calls, [])      # you'd paused it yourself: it stays paused
        self.assertEqual(pauser.resume(), [])

    def test_no_media_controls_is_harmless(self) -> None:
        async def broken():
            raise OSError("no media controls here")

        pauser = media_control.MediaPauser(manager_factory=broken)
        self.assertEqual(pauser.pause(["spotify.exe"]), [])
        self.assertFalse(pauser.available)

    def test_app_pauses_once_per_mute_and_plays_after(self) -> None:
        import web_ui
        from test_app import web_app, wait_until

        cfg = dict(config.DEFAULT_CONFIG, selected_apps=["spotify.exe", "chrome.exe"])
        with patch.object(web_ui.GDQuietWebApp, "_start_tray_icon"), web_app(cfg) as (app, api):
            calls: list[tuple] = []
            app.media = fake(type("M", (), {
                "pause": lambda _s, apps: calls.append(("pause", sorted(apps))) or [],
                "resume": lambda _s: calls.append(("resume",)) or [],
            })())
            app.audio_ctrl.apply_levels = fake(lambda levels: None)
            st = api.set_app_pause("Spotify.exe", True)
            self.assertEqual(st["cfg"]["pause_apps"], ["spotify.exe"])
            self.assertTrue(next(c for c in st["mixer"]["channels"] if c["process_name"] == "spotify.exe")["pause"])
            app._apply_mute_state(True)
            self.assertTrue(wait_until(lambda: calls == [("pause", ["spotify.exe"])]))
            app._apply_mute_state(True, force_reapply=True)     # re-enforce: no second pause
            time.sleep(0.2)
            self.assertEqual(calls, [("pause", ["spotify.exe"])])
            app._apply_mute_state(False)
            self.assertTrue(wait_until(lambda: calls[-1:] == [("resume",)]))


class ClipNameTests(unittest.TestCase):
    def test_names_are_safe(self) -> None:
        self.assertEqual(obs_clips.safe_file_name('Blood:bath? <87%>'), "Blood bath 87%")
        self.assertEqual(obs_clips.safe_file_name("con"), "clip")
        self.assertEqual(obs_clips.safe_file_name("..."), "clip")

    def test_rename_keeps_the_extension_and_never_overwrites(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "Replay 2026-12-01 16-22-01.mkv"
            first.write_bytes(b"a")
            out = obs_clips.rename_clip(str(first), "Bloodbath 87% new best", folder="Bloodbath")
            self.assertEqual(out, Path(tmp) / "Bloodbath" / "Bloodbath 87% new best.mkv")
            second = Path(tmp) / "Replay 2.mkv"
            second.write_bytes(b"b")
            out2 = obs_clips.rename_clip(str(second), "Bloodbath 87% new best", folder="Bloodbath")
            self.assertEqual(out2.name, "Bloodbath 87% new best (2).mkv")
            self.assertEqual(out.read_bytes(), b"a")


class OverlayStyleTests(unittest.TestCase):
    def test_style_is_cleaned(self) -> None:
        st = config.clean_overlay_style({"size": "huge", "accent": "red", "background": 250, "show_bar": False, "x": 1})
        self.assertEqual((st["size"], st["accent"], st["background"], st["show_bar"]), ("full", "#82d1e0", 100, False))
        self.assertNotIn("x", st)
        self.assertEqual(config.clean_overlay_style({"accent": "#A78BFA"})["accent"], "#a78bfa")

    def test_api_merges_changes_and_the_overlay_gets_them(self) -> None:
        import web_ui
        from test_app import web_app

        with patch.object(web_ui.GDQuietWebApp, "_start_tray_icon"), web_app() as (app, api):
            api.set_overlay_style({"size": "compact"})
            st = api.set_overlay_style({"show_controls": False, "accent": "#4fb06d"})
            self.assertEqual((st["overlay_style"]["size"], st["overlay_style"]["show_controls"]), ("compact", False))
            self.assertEqual(app._get_obs_overlay_status()["style"]["accent"], "#4fb06d")

    def test_preview_url_serves_the_page(self) -> None:
        import json
        import urllib.request

        import obs_overlay

        server = obs_overlay.OverlayServer(get_status=lambda: {"style": {}}, on_control=lambda _p: True, port=0)
        server.start()
        try:
            with urllib.request.urlopen(server.url + "?preview=1", timeout=5) as resp:
                self.assertIn(b"GD QUIET", resp.read())
            with urllib.request.urlopen(server.url + "api/status", timeout=5) as resp:
                self.assertEqual(json.loads(resp.read()), {"style": {}})
        finally:
            server.stop()


class LauncherSelfUpdateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.installed = self.tmp / "Programs" / "GD Quiet" / "GDQuiet.exe"
        self.installed.parent.mkdir(parents=True)
        self.installed.write_bytes(b"MZ old launcher")
        self.app = self.tmp / "app"
        (self.app / "launcher").mkdir(parents=True)

    def ship(self, version: int, data: bytes = b"MZ new launcher") -> None:
        (self.app / "launcher" / "GDQuiet.exe").write_bytes(data)
        (self.app / "launcher" / "version.txt").write_text(str(version), encoding="utf-8")

    def test_newer_launcher_is_swapped_in_once(self) -> None:
        self.ship(2)
        self.assertEqual(updater.update_installed_launcher(self.installed, self.app), "updated")
        self.assertEqual(self.installed.read_bytes(), b"MZ new launcher")
        self.assertEqual((self.installed.parent / "launcher_version.txt").read_text(), "2")
        self.assertEqual(updater.update_installed_launcher(self.installed, self.app), "current")

    def test_same_or_older_is_left_alone(self) -> None:
        self.ship(1)
        self.assertEqual(updater.update_installed_launcher(self.installed, self.app), "current")
        self.assertEqual(self.installed.read_bytes(), b"MZ old launcher")

    def test_running_launcher_is_tried_again_later(self) -> None:
        self.ship(2)
        with patch.object(updater.os, "replace", side_effect=PermissionError("in use")):
            self.assertEqual(updater.update_installed_launcher(self.installed, self.app), "busy")
        self.assertEqual(self.installed.read_bytes(), b"MZ old launcher")
        self.assertFalse(self.installed.with_name("GDQuiet.exe.new").exists())

    def test_nothing_shipped_or_not_an_exe(self) -> None:
        self.assertEqual(updater.update_installed_launcher(self.installed, self.app), "missing")
        self.ship(3, b"not an exe")
        self.assertEqual(updater.update_installed_launcher(self.installed, self.app), "missing")

    def test_package_puts_the_launcher_in_the_app_update(self) -> None:
        import release_tools

        root = self.tmp / "repo"
        (root / "dist" / "launcher").mkdir(parents=True)
        (root / "app").mkdir()
        (root / "dist" / "GDQuietApp.exe").write_bytes(b"MZ app")
        (root / "dist" / "launcher" / "GDQuiet.exe").write_bytes(b"MZ launcher")
        (root / "app" / "launcher.py").write_text("LAUNCHER_VERSION = 7\n", encoding="utf-8")
        with patch.object(release_tools, "ROOT", root):
            release_tools.package("6.4.2")
        with zipfile.ZipFile(root / "dist" / "GDQuiet-App.zip") as zf:
            self.assertEqual(sorted(zf.namelist()),
                             ["GDQuietApp.exe", "launcher/GDQuiet.exe", "launcher/version.txt", "version.txt"])
            self.assertEqual(zf.read("launcher/version.txt"), b"7")
        self.assertTrue((root / "dist" / "bundled" / "launcher" / "GDQuiet.exe").is_file())

    def test_real_launcher_has_a_version(self) -> None:
        import launcher

        self.assertGreaterEqual(launcher.LAUNCHER_VERSION, 2)


if __name__ == "__main__":
    unittest.main()

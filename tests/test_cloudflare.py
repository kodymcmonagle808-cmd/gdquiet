"""GD Quiet's Cloudflare helper (release info, R2 downloads, reports) and the online level lookup."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access, no online calls)

import config  # noqa: E402
import launcher  # noqa: E402
import level_lookup  # noqa: E402
import online_api  # noqa: E402
import updater  # noqa: E402

GITHUB_DL = "https://github.com/kodymcmonagle808-cmd/gdquiet/releases/download/"


class Resp(io.BytesIO):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def release(tag: str, data: bytes, name: str = "GDQuiet-Setup.exe", mirror: bool = True) -> dict:
    asset = {
        "name": name,
        "size": len(data),
        "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
        "browser_download_url": f"{GITHUB_DL}{tag}/{name}",
    }
    if mirror:
        asset["mirror_url"] = f"{online_api.DOWNLOAD_PREFIX}{tag}/{name}"
    return {"tag_name": tag, "html_url": "https://example/r", "body": "notes", "assets": [asset]}


class HelperOn:
    """Turns the Cloudflare helper back on for one test (the tests keep it off)."""

    def __enter__(self):
        self._old = os.environ.pop("GDQUIET_NO_ONLINE_API", None)
        online_api.note_success()                                   # no skip left by another test
        (launcher.data_dir() / launcher.API_DOWN_FILE).unlink(missing_ok=True)

    def __exit__(self, *args):
        if self._old is not None:
            os.environ["GDQUIET_NO_ONLINE_API"] = self._old


class UpdaterTests(unittest.TestCase):
    def test_update_check_asks_the_helper_first(self) -> None:
        exe = b"MZ" + b"x" * 100
        latest = release("v99.0.0", exe)
        seen: list[str] = []

        def urlopen(req, timeout=None):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            seen.append(url)
            return Resp(json.dumps([latest] if url == online_api.RELEASES_URL else latest).encode())

        with HelperOn(), patch("urllib.request.urlopen", side_effect=urlopen):
            info = updater.check_for_update(current_version="1.0.0")
        self.assertEqual(seen[0], online_api.LATEST_URL)
        self.assertFalse(any("api.github.com" in u for u in seen))
        self.assertTrue(info.update_available)
        self.assertEqual(info.mirror_url, latest["assets"][0]["mirror_url"])

    def test_update_check_falls_back_to_github(self) -> None:
        exe = b"MZ" + b"y" * 50
        latest = release("v99.0.0", exe, mirror=False)
        seen: list[str] = []

        def urlopen(req, timeout=None):
            url = req.full_url
            seen.append(url)
            if url.startswith(online_api.API_BASE):
                raise urllib.error.URLError("helper down")
            return Resp(json.dumps(latest).encode())

        with HelperOn(), patch("urllib.request.urlopen", side_effect=urlopen):
            info = updater.check_for_update(current_version="1.0.0")
        self.assertTrue(info.update_available)
        self.assertTrue(any("api.github.com" in u for u in seen))
        self.assertEqual(info.mirror_url, "")

    def test_mirror_urls_from_elsewhere_are_ignored(self) -> None:
        latest = release("v99.0.0", b"MZ1")
        latest["assets"][0]["mirror_url"] = "https://evil.example/dl/GDQuiet-Setup.exe"
        with patch("urllib.request.urlopen", return_value=Resp(json.dumps(latest).encode())):
            info = updater.check_for_update(current_version="1.0.0")
        self.assertEqual(info.mirror_url, "")

    def test_download_uses_the_mirror_and_still_checks_sha256(self) -> None:
        good = b"MZ" + b"z" * 200
        info = updater.UpdateInfo(
            current_version="1.0.0", latest_version="99.0.0", tag_name="v99.0.0", update_available=True,
            download_url=f"{GITHUB_DL}v99.0.0/GDQuiet-Setup.exe", release_url="", asset_name="GDQuiet-Setup.exe",
            size_bytes=len(good), sha256=hashlib.sha256(good).hexdigest(), release_notes="", is_installer=True,
            mirror_url=f"{online_api.DOWNLOAD_PREFIX}v99.0.0/GDQuiet-Setup.exe",
        )
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "GDQuiet.exe"
            seen: list[str] = []

            def urlopen(req, timeout=None):
                seen.append(req.full_url)
                return Resp(good)

            with HelperOn(), patch("urllib.request.urlopen", side_effect=urlopen):
                staged = updater.download_update(info, target)
            self.assertEqual(seen, [info.mirror_url])
            self.assertEqual(staged.read_bytes(), good)

            # A tampered mirror copy fails the check, and GitHub's copy is used instead.
            seen.clear()

            def tampered(req, timeout=None):
                seen.append(req.full_url)
                return Resp(b"MZ" + b"!" * 200 if req.full_url.startswith(online_api.API_BASE) else good)

            with HelperOn(), patch("urllib.request.urlopen", side_effect=tampered):
                staged = updater.download_update(info, target)
            self.assertEqual(seen, [info.mirror_url, info.download_url])
            self.assertEqual(staged.read_bytes(), good)


class LauncherTests(unittest.TestCase):
    def test_launcher_reads_the_helper_then_github(self) -> None:
        releases = [release("v99.0.0", b"PK", name=launcher.APP_ASSET)]
        seen: list[str] = []

        def urlopen(req, timeout=None):
            seen.append(req.full_url)
            return Resp(json.dumps(releases).encode())

        with HelperOn(), patch("urllib.request.urlopen", side_effect=urlopen):
            self.assertEqual(launcher.fetch_releases(), releases)
        self.assertEqual(seen, [launcher.API_RELEASES_URL])

        seen.clear()

        def helper_down(req, timeout=None):
            seen.append(req.full_url)
            if req.full_url.startswith(launcher.API_BASE):
                raise urllib.error.URLError("down")
            return Resp(json.dumps(releases).encode())

        with HelperOn(), patch("urllib.request.urlopen", side_effect=helper_down):
            self.assertEqual(launcher.fetch_releases(), releases)
        self.assertEqual(seen, [launcher.API_RELEASES_URL, launcher.RELEASES_URL])

    def test_launcher_downloads_from_the_mirror_with_the_checksum(self) -> None:
        data = b"PK" + b"a" * 300
        picked = launcher.pick_release([release("v99.0.0", data, name=launcher.APP_ASSET)], "1.0.0", False)
        assert picked is not None
        self.assertTrue(picked["mirror"].startswith(launcher.API_DOWNLOAD_PREFIX))
        with tempfile.TemporaryDirectory() as tmp:
            seen: list[str] = []

            def urlopen(req, timeout=None):
                seen.append(req.full_url)
                return Resp(b"PK" + b"b" * 300 if req.full_url == picked["mirror"] else data)

            with HelperOn(), patch("urllib.request.urlopen", side_effect=urlopen):
                out = launcher.download(picked, Path(tmp) / launcher.APP_ASSET)
            self.assertEqual(seen, [picked["mirror"], picked["url"]])   # bad mirror copy: GitHub's
            self.assertEqual(out.read_bytes(), data)

    def test_mirror_from_elsewhere_is_dropped(self) -> None:
        rel = release("v99.0.0", b"PK", name=launcher.APP_ASSET)
        rel["assets"][0]["mirror_url"] = "https://evil.example/x.zip"
        picked = launcher.pick_release([rel], "1.0.0", False)
        assert picked is not None
        self.assertEqual(picked["mirror"], "")


class LevelLookupTests(unittest.TestCase):
    BLOODBATH = (
        "1:10565740:2:Bloodbath:5:3:6:503085:8:10:9:50:10:200520894:12:0:13:21:14:5708955:17:1:43:6:25::18:10"
        ":19:3206:42:0:45:24746#503085:Riot:37415#1~|~467339"
    )

    def test_parses_gd_answers(self) -> None:
        self.assertEqual(
            level_lookup.parse_level(self.BLOODBATH),
            {"id": 10565740, "name": "Bloodbath", "stars": 10, "difficulty": "extreme_demon"},
        )
        def difficulty(text: str) -> str:
            parsed = level_lookup.parse_level(text)
            assert parsed is not None
            return parsed["difficulty"]

        self.assertEqual(difficulty("1:5:2:Lvl:9:40:17::25::18:7"), "harder")
        self.assertEqual(difficulty("1:5:2:Lvl:9:0:18:0"), "unrated")
        self.assertEqual(difficulty("1:5:2:Lvl:25:1"), "auto")
        self.assertIsNone(level_lookup.parse_level("-1"))

    def test_each_level_is_asked_once_and_cached(self) -> None:
        calls: list[int] = []

        def fetch(level_id: int):
            calls.append(level_id)
            return {"id": level_id, "name": "X", "stars": 10, "difficulty": "extreme_demon"}

        with tempfile.TemporaryDirectory() as tmp:
            lookup = level_lookup.LevelLookup(Path(tmp), fetch=fetch)
            got: list[dict] = []
            self.assertTrue(lookup.request("10565740", got.append))
            for t in __import__("threading").enumerate():
                if t is not __import__("threading").current_thread() and t.daemon:
                    t.join(timeout=2)
            self.assertEqual(got[0]["difficulty"], "extreme_demon")
            # A fresh LevelLookup reads the saved file: no second request.
            again = level_lookup.LevelLookup(Path(tmp), fetch=fetch)
            got2: list[dict] = []
            again.request(10565740, got2.append)
            self.assertEqual(calls, [10565740])
            self.assertEqual(got2[0]["stars"], 10)
            # GD's own levels aren't on the server.
            self.assertFalse(lookup.request(5, got.append))

    def test_no_real_requests_in_the_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(level_lookup.LevelLookup(Path(tmp)).request(10565740, lambda _i: None))


class AppTests(unittest.TestCase):
    def _app(self):
        import web_ui

        stack = [
            patch.object(web_ui, "load_config", return_value=dict(config.DEFAULT_CONFIG)),
            patch.object(web_ui, "save_config"),
            patch.object(web_ui, "list_mute_targets", return_value=[]),
            patch.object(web_ui, "list_open_window_processes", return_value=[]),
            patch.object(web_ui, "ScreenPercentWatcher"),
            patch.object(web_ui.DiscordAuth, "load"),
        ]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)
        app = web_ui.GDQuietWebApp()
        self.addCleanup(app._cleanup_sync)
        return web_ui, app

    def test_send_report_posts_diagnostics_without_the_discord_name(self) -> None:
        web_ui, app = self._app()
        sent: list[dict] = []

        def post(url, body, ua, timeout_s=15.0):
            sent.append({"url": url, **body})
            return {"ok": True, "id": "abcd1234"}

        with HelperOn(), patch.object(app, "get_diagnostics", return_value="x\nDiscord sign-in: Signed in as Cool Name.\ny"), \
                patch.object(online_api, "post_json", side_effect=post):
            res = web_ui.WebApi(app).send_report("lag", "  it lags  ")
        self.assertTrue(res["ok"])
        self.assertIn("abcd1234", res["message"])
        self.assertEqual(sent[0]["url"], online_api.REPORT_URL)
        self.assertEqual((sent[0]["kind"], sent[0]["note"]), ("lag", "it lags"))
        self.assertNotIn("Cool Name", sent[0]["report"])

        err = urllib.error.HTTPError(online_api.REPORT_URL, 429, "slow down", None, None)  # type: ignore[arg-type]
        with HelperOn(), patch.object(online_api, "post_json", side_effect=err):
            res = app.send_report("weird kind", "")
        self.assertFalse(res["ok"])
        self.assertIn("hour", res["message"])

    def test_looked_up_difficulty_fills_the_level_and_its_starting_percent(self) -> None:
        _web_ui, app = self._app()
        key = "id:10565740"
        with app.cfg_lock:
            app.cfg["level_difficulty_start"] = True
            app.cfg["level_difficulty_start_pct"] = {"extreme_demon": 30.0}
            app.cfg["level_profiles"] = {
                key: {"name": "Bloodbath", "level_id": "10565740", "enabled": False,
                      "mute_at_percent": None, "auto_added": True},
            }
        app._active_level_key = key
        app._active_level_difficulty = None
        app._on_level_looked_up(key, {"found": True, "difficulty": "extreme_demon", "stars": 10})
        profile = app.cfg["level_profiles"][key]
        self.assertEqual((profile["difficulty"], profile["stars"]), ("extreme_demon", 10))
        self.assertEqual((profile["mute_at_percent"], profile["enabled"]), (30.0, True))
        self.assertEqual(app._active_level_difficulty, "extreme_demon")

        # A difficulty already known (from game memory) is never replaced.
        app._on_level_looked_up(key, {"found": True, "difficulty": "easy", "stars": 1})
        self.assertEqual(app.cfg["level_profiles"][key]["difficulty"], "extreme_demon")

    def test_lookup_only_without_a_difficulty_and_when_switched_on(self) -> None:
        _web_ui, app = self._app()
        with patch.object(app.level_lookup, "request") as req:
            app._look_up_level_online("id:1", "10565740", "insane", None)       # memory knew it
            app._look_up_level_online("id:1", None, None, None)                 # no level ID
            app._look_up_level_online("id:1", "10565740", None, {"difficulty": "hard", "stars": 4})   # rated
            self.assertEqual(req.call_count, 0)
            app._look_up_level_online("id:1", "10565740", None, {"name": "x"})
            self.assertEqual(req.call_count, 1)
            # A face without stars is unrated (the players' vote): it can still get rated.
            app._look_up_level_online("id:1", "10565740", None, {"difficulty": "hard"})
            self.assertEqual(req.call_count, 2)
            with app.cfg_lock:
                app.cfg["online_level_lookup"] = False
            app._look_up_level_online("id:1", "10565740", None, None)
            self.assertEqual(req.call_count, 2)


if __name__ == "__main__":
    unittest.main()

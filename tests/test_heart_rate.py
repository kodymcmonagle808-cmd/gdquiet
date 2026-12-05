"""Heart rate (beta): Pulsoid readings, local storage and stats, the terms gate, Save online."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access, no online calls)

import config  # noqa: E402
import heart_rate as hr  # noqa: E402
import online_api  # noqa: E402
from test_bug_hunt import make_app  # noqa: E402


class PulsoidTests(unittest.TestCase):
    def test_latest_reading_and_its_answers(self) -> None:
        with patch.object(hr, "_request", return_value=(200, {"measured_at": 1_700_000_000_000, "data": {"heart_rate": 87}})):
            self.assertEqual(hr.latest_bpm("t"), (87, 1_700_000_000.0))
        with patch.object(hr, "_request", return_value=(412, {"error_code": 7000})):
            self.assertIsNone(hr.latest_bpm("t"))                     # no monitor sending
        with patch.object(hr, "_request", return_value=(200, {"measured_at": 1, "data": {"heart_rate": 999}})):
            self.assertIsNone(hr.latest_bpm("t"))                     # a sensor glitch
        with patch.object(hr, "_request", return_value=(401, None)):
            with self.assertRaises(hr.PulsoidError) as err:
                hr.latest_bpm("t")
            self.assertTrue(err.exception.auth)

    def test_a_token_must_be_able_to_read_heart_rate(self) -> None:
        with patch.object(hr, "_request", return_value=(200, {"scopes": ["profile:read"]})):
            with self.assertRaises(hr.PulsoidError):
                hr.validate_token("t")
        with patch.object(hr, "_request", return_value=(200, {"scopes": [hr.SCOPE]})):
            self.assertEqual(hr.validate_token("t")["scopes"], [hr.SCOPE])

    def test_connecting_through_pulsoid_needs_a_client_id(self) -> None:
        login = hr.DeviceLogin(client_id="")
        login.start(lambda _t: None)
        self.assertEqual(login.status, "failed")


class StoreTests(unittest.TestCase):
    def test_attempts_and_stats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = hr.HeartRateStore(Path(tmp) / "hr.db")
            t0 = time.time() - 100
            for i in range(40):   # a run from 0% to 39%, heart rate climbing
                store.add_sample(t0 + i, 80 + i, "id:18", float(i), True)
            for i in range(5):    # menus
                store.add_sample(t0 + 50 + i, 70, "", None, False)
            got = store.add_attempt("id:18", "Theory of Everything 2", t0, t0 + 39, 0.0, 39.0, True, False)
            assert got is not None
            self.assertEqual((got["max_bpm"], got["end_bpm"]), (119, 119))
            self.assertIsNone(store.add_attempt("id:1", "x", t0 + 1000, t0 + 1001, 0.0, 1.0, True, False))   # no readings
            levels = store.levels()
            self.assertEqual(levels[0]["key"], "id:18")
            self.assertEqual(levels[0]["death_bpm"], 119)
            detail = store.level_detail("id:18")
            self.assertEqual(detail["by_pct"][0]["from"], 0.0)
            self.assertLess(detail["by_pct"][0]["avg"], detail["by_pct"][-1]["avg"])
            session = store.session(t0 - 1)
            self.assertEqual(session["menus_avg"], 70.0)
            self.assertGreater(session["playing_avg"], 80)
            up = store.summary_for_upload()
            self.assertNotIn("samples", up)                           # a summary, never every reading
            self.assertEqual(up["levels"][0]["name"], "Theory of Everything 2")
            self.assertEqual(len(store.recent(600, now=t0 + 60)), 45)
            store.delete_all()
            self.assertEqual(store.levels(), [])
            store.close()

    def test_monitor_stores_readings_with_what_was_happening(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = hr.HeartRateStore(Path(tmp) / "hr.db")
            now = time.time()
            mon = hr.HeartRateMonitor(store, lambda: ("pulsoid", "tok"), lambda: True, lambda: ("id:18", "ToE 2", 55.5, True))
            with patch.object(hr, "latest_bpm", return_value=(101, now)), patch.object(hr, "POLL_S", 0.05):
                mon.start()
                deadline = time.monotonic() + 3
                while mon.live_bpm is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                mon.stop()
                time.sleep(0.2)
            self.assertEqual(mon.live_bpm, 101)
            self.assertEqual(store.recent(60)[-1][1:], [101, 1])
            store.close()

    def test_nothing_is_read_while_switched_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = hr.HeartRateStore(Path(tmp) / "hr.db")
            mon = hr.HeartRateMonitor(store, lambda: ("pulsoid", "tok"), lambda: False, lambda: ("", "", None, False))
            with patch.object(hr, "latest_bpm", side_effect=AssertionError("asked Pulsoid while off")):
                mon.start()
                time.sleep(0.3)
                mon.stop()
            self.assertEqual(mon.status, "off")
            store.close()


class BluetoothTests(unittest.TestCase):
    def test_heart_rate_measurement(self) -> None:
        self.assertEqual(hr.parse_hr_measurement(bytes([0x00, 72])), 72)            # 8-bit
        self.assertEqual(hr.parse_hr_measurement(bytes([0x01, 0x8C, 0x00])), 140)   # 16-bit
        self.assertEqual(hr.parse_hr_measurement(bytes([0x16, 95, 0x10, 0x03])), 95)  # with RR intervals after it
        self.assertIsNone(hr.parse_hr_measurement(bytes([0x06, 0])))                 # no contact: 0
        self.assertIsNone(hr.parse_hr_measurement(b""))

    def test_monitor_reads_a_bluetooth_monitor(self) -> None:
        class FakeBT:
            def __init__(self, address: str) -> None:
                self.address, self.status, self.message = address, "live", ""
                self.stopped = False

            def latest(self):
                return 88, time.time()

            def stop(self) -> None:
                self.stopped = True

        with tempfile.TemporaryDirectory() as tmp:
            store = hr.HeartRateStore(Path(tmp) / "hr.db")
            mon = hr.HeartRateMonitor(store, lambda: ("bluetooth", "AA:BB"), lambda: True, lambda: ("", "", None, False))
            with patch.object(hr, "BluetoothHeartRate", FakeBT), patch.object(hr, "POLL_S", 0.05),                     patch.object(hr, "latest_bpm", side_effect=AssertionError("asked Pulsoid")):
                mon.start()
                deadline = time.monotonic() + 3
                while mon.live_bpm is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                mon.stop()
                time.sleep(0.2)
            self.assertEqual(mon.live_bpm, 88)
            self.assertEqual(mon.status, "live")
            self.assertTrue(store.recent(60))
            store.close()


class AppTests(unittest.TestCase):
    def test_terms_first_then_local_only_until_save_online(self) -> None:
        web_ui, app, done = make_app()
        try:
            api = web_ui.WebApi(app)
            h = api.get_heart()
            self.assertFalse(h["accepted"])
            self.assertNotIn("levels", h)                             # nothing before the terms are accepted
            api.heart_set_enabled(True)
            self.assertFalse(app.cfg["heart_rate_enabled"])           # can't switch on before accepting
            api.heart_accept(True)
            # The page can't set the token (or the online key) through set_setting.
            api.set_setting("pulsoid_token_enc", "abc")
            self.assertEqual(app.cfg["pulsoid_token_enc"], "")
            with patch("web_ui.validate_token", return_value={"scopes": [hr.SCOPE]}):
                api.heart_set_token("  secret-token  ")
            self.assertEqual(app._pulsoid_token(), "secret-token")
            self.assertNotIn("secret-token", app.cfg["pulsoid_token_enc"])   # stored encrypted
            self.assertTrue(app.cfg["heart_rate_enabled"])
            self.assertNotIn("pulsoid_token_enc", api.get_state(False, True)["cfg"])
            # Save online: a summary, and the returned key kept encrypted.
            sent = []
            os.environ.pop("GDQUIET_NO_ONLINE_API", None)
            try:
                with patch.object(online_api, "post_json", side_effect=lambda u, b, ua, timeout_s=15.0: sent.append(b) or {"id": "a" * 20, "key": "k" * 48}):
                    h = api.heart_save_online()
            finally:
                os.environ["GDQUIET_NO_ONLINE_API"] = "1"
            self.assertEqual(set(sent[0]), {"summary"})
            self.assertTrue(h["online"]["url"].endswith("/heart/" + "a" * 20))
            self.assertEqual(app._secret("heart_online_key_enc"), "k" * 48)
            # Withdrawing consent switches it off.
            api.heart_accept(False)
            self.assertFalse(app.cfg["heart_rate_enabled"])
        finally:
            done()

    def test_picking_a_bluetooth_monitor(self) -> None:
        web_ui, app, done = make_app()
        try:
            api = web_ui.WebApi(app)
            api.heart_accept(True)
            self.assertEqual(app._heart_source(), ("", ""))                  # nothing picked yet
            with patch("web_ui.scan_heart_monitors", return_value=[{"address": "AA:BB", "name": "Polar H10", "rssi": -60}]):
                h = api.heart_scan()
            self.assertEqual(h["scan"]["devices"][0]["name"], "Polar H10")
            h = api.heart_use_device("AA:BB", "Polar H10")
            self.assertEqual(app._heart_source(), ("bluetooth", "AA:BB"))
            self.assertTrue(app.cfg["heart_rate_enabled"])
            self.assertEqual(h["device"]["name"], "Polar H10")
            api.heart_set_source("pulsoid")
            self.assertEqual(app._heart_source(), ("", ""))                  # no Pulsoid token
            with patch("web_ui.scan_heart_monitors", side_effect=OSError("no adapter")):
                self.assertTrue(api.heart_scan()["scan"]["error"])
        finally:
            done()

    def test_only_known_links_open(self) -> None:
        _web_ui, app, done = make_app()
        try:
            with patch("web_ui.webbrowser.open") as opened:
                self.assertTrue(app.open_url("https://pulsoid.net/ui/keys"))
                self.assertFalse(app.open_url("https://evil.example/"))
                self.assertFalse(app.open_url("file:///C:/Windows/System32/calc.exe"))
            self.assertEqual(opened.call_count, 1)
        finally:
            done()

    def test_bpm_on_the_overlay_only_when_on(self) -> None:
        _web_ui, app, done = make_app()
        try:
            app.heart.bpm, app.heart.measured_at = 99, time.time()
            self.assertIsNone(app._get_obs_overlay_status()["bpm"])   # not accepted / switched on
            with app.cfg_lock:
                app.cfg["heart_rate_accepted"] = app.cfg["heart_rate_enabled"] = True
            self.assertEqual(app._get_obs_overlay_status()["bpm"], 99)
            with app.cfg_lock:
                app.cfg["heart_overlay"] = False
            self.assertIsNone(app._get_obs_overlay_status()["bpm"])
        finally:
            done()


if __name__ == "__main__":
    unittest.main()

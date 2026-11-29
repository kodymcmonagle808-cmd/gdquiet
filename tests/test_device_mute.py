"""Tests for "Keep audio in recordings" (muting the output device instead of apps)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access)

import window_audio  # noqa: E402


class FakeEndpoint:
    def __init__(self, muted: bool = False, volume: float = 0.8) -> None:
        self.muted = int(muted)
        self.volume = volume

    def GetMute(self) -> int:  # noqa: N802 (COM API)
        return self.muted

    def SetMute(self, value: int, _ctx: object) -> None:  # noqa: N802
        self.muted = int(value)

    def GetMasterVolumeLevelScalar(self) -> float:  # noqa: N802
        return self.volume

    def SetMasterVolumeLevelScalar(self, value: float, _ctx: object) -> None:  # noqa: N802
        self.volume = value


class FakeDevice:
    def __init__(self, dev_id: str, muted: bool = False, volume: float = 0.8) -> None:
        self.id = dev_id
        self.EndpointVolume = FakeEndpoint(muted, volume)
        self.FriendlyName = f"Headphones {dev_id}"


class DeviceMuteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.marker = Path(self.tmp.name) / "device_mute.json"
        self.devices = {"A": FakeDevice("A"), "B": FakeDevice("B")}
        self.default = "A"
        for target, fn in (
            ("_default_output_device", lambda: self.devices.get(self.default)),
            ("_output_device_by_id", lambda dev_id: self.devices.get(dev_id)),
        ):
            p = patch.object(window_audio, target, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)

    def test_mute_and_restore_device(self) -> None:
        ctrl = window_audio.OutputDeviceMuteController(self.marker)
        ctrl.mute()
        self.assertEqual(self.devices["A"].EndpointVolume.muted, 1)
        self.assertTrue(ctrl.is_muted)
        self.assertTrue(self.marker.is_file())
        ctrl.restore()
        self.assertEqual(self.devices["A"].EndpointVolume.muted, 0)
        self.assertFalse(ctrl.has_active_effect)
        self.assertFalse(self.marker.exists())

    def test_device_the_user_muted_stays_muted(self) -> None:
        self.devices["A"].EndpointVolume.muted = 1
        ctrl = window_audio.OutputDeviceMuteController(self.marker)
        ctrl.mute()
        ctrl.restore()
        self.assertEqual(self.devices["A"].EndpointVolume.muted, 1)

    def test_restores_the_device_it_muted_after_default_changes(self) -> None:
        ctrl = window_audio.OutputDeviceMuteController(self.marker)
        ctrl.mute()
        self.default = "B"  # user switches output device while muted
        ctrl.mute()  # re-enforce keeps working on A, doesn't also mute B
        ctrl.restore()
        self.assertEqual(self.devices["A"].EndpointVolume.muted, 0)
        self.assertEqual(self.devices["B"].EndpointVolume.muted, 0)

    def test_unplugged_device_clears_state(self) -> None:
        ctrl = window_audio.OutputDeviceMuteController(self.marker)
        ctrl.mute()
        del self.devices["A"]
        ctrl.restore()
        self.assertFalse(ctrl.has_active_effect)
        self.assertFalse(self.marker.exists())

    def test_duck_and_fade_restore_original_volume(self) -> None:
        ctrl = window_audio.OutputDeviceMuteController(self.marker)
        ctrl.duck(20.0)
        self.assertAlmostEqual(self.devices["A"].EndpointVolume.volume, 0.2)
        ctrl.duck(50.0)  # a fade step
        self.assertAlmostEqual(self.devices["A"].EndpointVolume.volume, 0.5)
        ctrl.mute()  # threshold reached: mute, volume back to normal underneath
        self.assertAlmostEqual(self.devices["A"].EndpointVolume.volume, 0.8)
        self.assertEqual(self.devices["A"].EndpointVolume.muted, 1)
        ctrl.restore()
        self.assertAlmostEqual(self.devices["A"].EndpointVolume.volume, 0.8)
        self.assertEqual(self.devices["A"].EndpointVolume.muted, 0)

    def test_duck_never_raises_a_quiet_device(self) -> None:
        self.devices["A"].EndpointVolume.volume = 0.1
        ctrl = window_audio.OutputDeviceMuteController(self.marker)
        ctrl.duck(20.0)
        self.assertAlmostEqual(self.devices["A"].EndpointVolume.volume, 0.1)
        self.assertFalse(ctrl.has_active_effect)

    def test_crash_while_muted_is_undone_on_next_launch(self) -> None:
        crashed = window_audio.OutputDeviceMuteController(self.marker)
        crashed.mute()
        self.assertEqual(self.devices["A"].EndpointVolume.muted, 1)
        # New process: a fresh controller finds the marker and unmutes.
        fresh = window_audio.OutputDeviceMuteController(self.marker)
        self.assertTrue(fresh.restore_from_marker())
        self.assertEqual(self.devices["A"].EndpointVolume.muted, 0)
        self.assertFalse(self.marker.exists())
        self.assertFalse(fresh.restore_from_marker())

    def test_combined_controller_switches_between_apps_and_device(self) -> None:
        ctrl = window_audio.AudioController(self.marker)
        with patch.object(ctrl.apps, "apply") as apps_apply, patch.object(ctrl.apps, "restore") as apps_restore:
            ctrl.apply(["spotify.exe"], True)
            apps_apply.assert_called_once()
            self.assertEqual(self.devices["A"].EndpointVolume.muted, 0)

            ctrl.device_mode = True
            with patch.object(type(ctrl.apps), "has_active_effect", new=True):
                ctrl.apply(["spotify.exe"], True)
            apps_restore.assert_called()
            self.assertEqual(self.devices["A"].EndpointVolume.muted, 1)

            ctrl.apply([], False)
            self.assertEqual(self.devices["A"].EndpointVolume.muted, 0)


class KeepAudioDefaultTests(unittest.TestCase):
    def load(self, saved: dict) -> dict:
        import json

        import config

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(saved), encoding="utf-8")
            with patch.object(config, "config_path", return_value=path):
                return config.load_config()

    def test_on_by_default(self) -> None:
        self.assertTrue(self.load({})["keep_audio_in_recordings"])

    def test_v481_default_off_is_turned_back_on(self) -> None:
        # 4.8.1 saved the setting as off without the user choosing it.
        self.assertTrue(self.load({"keep_audio_in_recordings": False})["keep_audio_in_recordings"])

    def test_users_choice_is_kept(self) -> None:
        cfg = self.load({"keep_audio_in_recordings": False, "keep_audio_in_recordings_chosen": True})
        self.assertFalse(cfg["keep_audio_in_recordings"])
        cfg = self.load({"keep_audio_in_recordings": True, "keep_audio_in_recordings_chosen": True})
        self.assertTrue(cfg["keep_audio_in_recordings"])


if __name__ == "__main__":
    unittest.main()

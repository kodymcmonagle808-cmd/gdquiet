from __future__ import annotations

import array
import ctypes
import json
import math
import os
import struct
import threading
import time
import wave
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import comtypes
import psutil
from pycaw.pycaw import AudioUtilities

EXCLUDED_PROCESSES = {
    "geometrydash.exe",
    "gdquiet.exe",
    "shellexperiencehost.exe",
    "searchhost.exe",
    "startmenuexperiencehost.exe",
    "textinputhost.exe",
    "lockapp.exe",
    "systemsettings.exe",
}

FRIENDLY_APP_NAMES = {
    "chrome.exe": "Google Chrome",
    "msedge.exe": "Microsoft Edge",
    "firefox.exe": "Mozilla Firefox",
    "opera.exe": "Opera",
    "brave.exe": "Brave Browser",
    "discord.exe": "Discord",
    "discordptb.exe": "Discord PTB",
    "discordcanary.exe": "Discord Canary",
    "spotify.exe": "Spotify",
    "vlc.exe": "VLC Media Player",
    "obs64.exe": "OBS Studio",
    "steamwebhelper.exe": "Steam",
    "applemusic.exe": "Apple Music",
}

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
DWMWA_CLOAKED = 14

user32 = ctypes.windll.user32
try:
    dwmapi = ctypes.windll.dwmapi
except OSError:
    dwmapi = None

WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)


@contextmanager
def com_scope():
    initialized = False
    try:
        comtypes.CoInitialize()
        initialized = True
    except OSError:
        pass
    try:
        yield
    finally:
        if initialized:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


@dataclass
class MuteTarget:
    process_name: str
    display_name: str
    window_titles: list[str] = field(default_factory=list)
    has_window: bool = False
    has_audio: bool = False
    currently_muted: bool = False


def _is_window_cloaked(hwnd: int) -> bool:
    if dwmapi is None:
        return False
    cloaked = wintypes.DWORD(0)
    res = dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(hwnd),
        wintypes.DWORD(DWMWA_CLOAKED),
        ctypes.byref(cloaked),
        ctypes.sizeof(cloaked),
    )
    return res == 0 and cloaked.value != 0


def _friendly_name(proc_name: str) -> str:
    lower = proc_name.lower()
    if lower in FRIENDLY_APP_NAMES:
        return FRIENDLY_APP_NAMES[lower]
    stem = os.path.splitext(proc_name)[0]
    return stem[:1].upper() + stem[1:] if stem else proc_name


def _enum_open_windows_by_process() -> dict[str, list[str]]:
    own_pid = os.getpid()
    pid_name_cache: dict[int, str] = {}
    windows_by_proc: dict[str, list[str]] = {}

    def get_proc_name(pid: int) -> str:
        if pid in pid_name_cache:
            return pid_name_cache[pid]
        name = ""
        try:
            name = psutil.Process(pid).name()
        except Exception:
            name = ""
        pid_name_cache[pid] = name
        return name

    def callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if ex_style & WS_EX_TOOLWINDOW:
            return True
        if _is_window_cloaked(hwnd):
            return True

        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or title == "Program Manager":
            return True

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == 0 or pid.value == own_pid:
            return True

        proc_name = get_proc_name(pid.value)
        if not proc_name:
            return True
        lower = proc_name.lower()
        if lower in EXCLUDED_PROCESSES:
            return True

        titles = windows_by_proc.setdefault(lower, [])
        if title not in titles:
            titles.append(title)
        return True

    enum_proc = WNDENUMPROC(callback)
    user32.EnumWindows(enum_proc, 0)
    return windows_by_proc


def list_open_window_processes() -> list[tuple[str, str]]:
    """Return sorted [(process_name, sample_title)] for visible non-system windows."""
    windows_by_proc = _enum_open_windows_by_process()
    items = [
        (proc_name, f"{_friendly_name(proc_name)} — {titles[0][:45]}")
        for proc_name, titles in windows_by_proc.items()
        if titles
    ]
    return sorted(items, key=lambda x: x[1].lower())


def list_mute_targets(include_background_audio: bool = False) -> list[MuteTarget]:
    windows_by_proc = _enum_open_windows_by_process()
    targets: dict[str, MuteTarget] = {}

    for proc_name, titles in windows_by_proc.items():
        targets[proc_name] = MuteTarget(
            process_name=proc_name,
            display_name=_friendly_name(proc_name),
            window_titles=titles,
            has_window=True,
        )

    own_pid = os.getpid()
    with com_scope():
        try:
            sessions = AudioUtilities.GetAllSessions()
        except Exception:
            sessions = []

        for session in sessions:
            try:
                if not session.Process or session.Process.pid == own_pid:
                    continue
                proc_name = session.Process.name().lower()
                if proc_name in EXCLUDED_PROCESSES:
                    continue
                is_muted = bool(session.SimpleAudioVolume.GetMute())
                if proc_name in targets:
                    targets[proc_name].has_audio = True
                    targets[proc_name].currently_muted = (
                        targets[proc_name].currently_muted or is_muted
                    )
                elif include_background_audio:
                    targets[proc_name] = MuteTarget(
                        process_name=proc_name,
                        display_name=_friendly_name(proc_name),
                        window_titles=[],
                        has_window=False,
                        has_audio=True,
                        currently_muted=is_muted,
                    )
            except Exception:
                continue

    return sorted(
        targets.values(),
        key=lambda t: (not t.has_window, not t.has_audio, t.display_name.lower()),
    )


def is_geometry_dash_running() -> bool:
    for proc in psutil.process_iter(["name"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if name == "geometrydash.exe":
                return True
        except Exception:
            continue
    return False


class AudioMuteController:
    """Applies per-app mute or ducking while preserving the previous session state."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._muted_sessions: set[tuple[str, int, str]] = set()
        self._ducked_sessions: dict[tuple[str, int, str], float] = {}
        self._active_mode: str | None = None
        self._is_muted = False

    @property
    def is_muted(self) -> bool:
        with self._lock:
            return self._is_muted

    @property
    def is_ducking(self) -> bool:
        with self._lock:
            return bool(self._ducked_sessions)

    @property
    def has_active_effect(self) -> bool:
        with self._lock:
            return bool(self._muted_sessions or self._ducked_sessions)

    @property
    def muted_session_count(self) -> int:
        with self._lock:
            return len(self._muted_sessions)

    def restore(self) -> None:
        """Unmute any audio sessions previously muted by this controller."""
        self.apply([], mute=False)

    def restore_process(self, proc_name: str) -> None:
        """Restore (unmute/unduck) audio sessions for a single process."""
        target = proc_name.lower().strip()
        if not target:
            return
        with self._lock:
            with com_scope():
                try:
                    sessions = AudioUtilities.GetAllSessions()
                except Exception:
                    return
                for session in sessions:
                    try:
                        if not session.Process:
                            continue
                        name = session.Process.name().lower()
                        if name != target:
                            continue
                        pid = int(session.Process.pid)
                        key = self._session_key(session, name, pid)
                        self._restore_session(key, session.SimpleAudioVolume)
                    except Exception:
                        continue
                self._is_muted = bool(self._muted_sessions)

    def set_duck_volume(
        self,
        selected_processes: Iterable[str],
        volume_percent: float,
        force: bool = False,
    ) -> None:
        """Duck selected apps to `volume_percent` (0-100). Every call re-applies; `force` is kept for API compatibility."""
        self.apply(selected_processes, mute=True, duck_to=volume_percent)

    @staticmethod
    def _session_key(session: Any, proc_name: str, pid: int) -> tuple[str, int, str]:
        inst_id = str(getattr(session, "InstanceIdentifier", "") or "")
        return (proc_name, pid, inst_id)

    def apply(
        self,
        selected_processes: Iterable[str],
        mute: bool,
        duck_to: float | None = None,
        force: bool = False,
    ) -> None:
        selected = {p.lower().strip() for p in selected_processes if p and p.strip()}
        selected -= EXCLUDED_PROCESSES

        with self._lock:
            with com_scope():
                try:
                    sessions = AudioUtilities.GetAllSessions()
                except Exception:
                    return

                mode = "duck" if duck_to is not None else "mute"
                target_volume = max(0.0, min(1.0, float(duck_to or 0.0) / 100.0))
                if mute and self._active_mode not in (None, mode):
                    self._restore_sessions(sessions)
                self._active_mode = mode if mute else None

                if mute:
                    for session in sessions:
                        try:
                            if not session.Process:
                                continue
                            proc_name = session.Process.name().lower()
                            pid = int(session.Process.pid)
                            key = self._session_key(session, proc_name, pid)
                            vol = session.SimpleAudioVolume

                            if proc_name in selected:
                                if mode == "duck":
                                    if int(vol.GetMute()):
                                        continue
                                    original = self._ducked_sessions.get(key)
                                    current = float(vol.GetMasterVolume())
                                    if original is None and current > target_volume:
                                        self._ducked_sessions[key] = current
                                        vol.SetMasterVolume(target_volume, None)
                                    elif original is not None:
                                        vol.SetMasterVolume(min(original, target_volume), None)
                                else:
                                    if key in self._ducked_sessions:
                                        original = self._ducked_sessions[key]
                                        vol.SetMasterVolume(original, None)
                                        self._ducked_sessions.pop(key)
                                    if int(vol.GetMute()) == 0:
                                        vol.SetMute(1, None)
                                        self._muted_sessions.add(key)
                            else:
                                self._restore_session(key, vol)
                        except Exception:
                            continue
                    self._is_muted = bool(self._muted_sessions)
                else:
                    self._restore_sessions(sessions)
                    self._is_muted = bool(self._muted_sessions)

    def _restore_session(self, key: tuple[str, int, str], volume: Any) -> None:
        if key in self._muted_sessions:
            volume.SetMute(0, None)
            self._muted_sessions.discard(key)
        if key in self._ducked_sessions:
            volume.SetMasterVolume(self._ducked_sessions[key], None)
            self._ducked_sessions.pop(key)

    def _restore_sessions(self, sessions: Iterable[Any]) -> None:
        remaining_muted = set(self._muted_sessions)
        remaining_ducked = dict(self._ducked_sessions)
        seen: set[tuple[str, int, str]] = set()
        all_identified = True
        for session in sessions:
            key: tuple[str, int, str] | None = None
            try:
                if not session.Process:
                    continue
                key = self._session_key(
                    session,
                    session.Process.name().lower(),
                    int(session.Process.pid),
                )
                seen.add(key)
                self._restore_session(key, session.SimpleAudioVolume)
                remaining_muted.discard(key)
                remaining_ducked.pop(key, None)
            except Exception:
                if key is None:
                    all_identified = False
                if key in self._muted_sessions:
                    remaining_muted.add(key)
                if key in self._ducked_sessions:
                    remaining_ducked[key] = self._ducked_sessions[key]

        # Forget sessions that no longer exist (e.g. the app was closed while muted).
        # Without this they stay tracked forever, the controller reports "muted",
        # and the apply worker keeps retrying a restore that can never succeed.
        def is_gone(key: tuple[str, int, str]) -> bool:
            if key in seen:
                return False
            if all_identified:
                return True
            try:
                return not psutil.pid_exists(key[1])
            except Exception:
                return False

        remaining_muted = {k for k in remaining_muted if not is_gone(k)}
        remaining_ducked = {k: v for k, v in remaining_ducked.items() if not is_gone(k)}
        self._muted_sessions = remaining_muted
        self._ducked_sessions = remaining_ducked
        self._is_muted = bool(self._muted_sessions)


# ---------------------------------------------------------------------------
# "Keep audio in recordings": mute the output device instead of apps
# ---------------------------------------------------------------------------
#
# Muting an app (its session, like the Windows volume mixer does) also removes
# it from OBS recordings. Muting the output *device* (headphones/speakers
# master mute) usually doesn't: OBS's Desktop Audio and Application Audio
# Capture record the mix before the device's own volume is applied. That's
# device-dependent, so `run_recording_self_test` checks it on the user's PC.


def _default_output_device() -> Any:
    return AudioUtilities.GetSpeakers()


def _output_device_by_id(device_id: str) -> Any | None:
    from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
    from pycaw.constants import CLSID_MMDeviceEnumerator

    try:
        enumerator = comtypes.CoCreateInstance(
            CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER
        )
        return AudioUtilities.CreateDevice(enumerator.GetDevice(device_id))
    except Exception:
        return None


class OutputDeviceMuteController:
    """Mutes or ducks the default output device, so only the player's ears lose audio.

    Remembers which device it changed and how it was before (so a device the
    user had muted themselves stays muted), and keeps that in `marker_path`
    while active: if GD Quiet crashes, `restore_from_marker` on the next launch
    puts the device back instead of leaving the whole PC silent.
    """

    def __init__(self, marker_path: Any = None) -> None:
        self._lock = threading.Lock()
        self._marker_path = marker_path
        self._device_id: str | None = None
        self._was_muted = False
        self._orig_volume: float | None = None
        self._muted_by_us = False

    @property
    def is_muted(self) -> bool:
        with self._lock:
            return self._muted_by_us

    @property
    def is_ducking(self) -> bool:
        with self._lock:
            return self._orig_volume is not None

    @property
    def has_active_effect(self) -> bool:
        with self._lock:
            return self._muted_by_us or self._orig_volume is not None

    def _write_marker(self) -> None:
        if self._marker_path is None:
            return
        try:
            self._marker_path.write_text(
                json.dumps({"device_id": self._device_id, "was_muted": self._was_muted, "orig_volume": self._orig_volume}),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _clear_marker(self) -> None:
        if self._marker_path is None:
            return
        try:
            self._marker_path.unlink(missing_ok=True)
        except Exception:
            pass

    def _claim_device(self) -> Any | None:
        """The device to change: the one already changed, else the current default."""
        if self._device_id:
            dev = _output_device_by_id(self._device_id)
            if dev is not None:
                return dev
        dev = _default_output_device()
        if dev is None:
            return None
        self._device_id = str(dev.id)
        self._was_muted = bool(dev.EndpointVolume.GetMute())
        return dev

    def mute(self) -> None:
        with self._lock, com_scope():
            dev = self._claim_device()
            if dev is None:
                return
            vol = dev.EndpointVolume
            if self._orig_volume is not None:
                vol.SetMasterVolumeLevelScalar(self._orig_volume, None)
                self._orig_volume = None
            if not self._was_muted and not int(vol.GetMute()):
                vol.SetMute(1, None)
            self._muted_by_us = not self._was_muted
            self._write_marker()

    def duck(self, volume_percent: float) -> None:
        target = max(0.0, min(1.0, float(volume_percent) / 100.0))
        with self._lock, com_scope():
            dev = self._claim_device()
            if dev is None:
                return
            vol = dev.EndpointVolume
            if self._muted_by_us:
                vol.SetMute(0, None)
                self._muted_by_us = False
            if self._orig_volume is None:
                current = float(vol.GetMasterVolumeLevelScalar())
                if current <= target:
                    return
                self._orig_volume = current
            vol.SetMasterVolumeLevelScalar(min(self._orig_volume, target), None)
            self._write_marker()

    def restore(self) -> None:
        with self._lock, com_scope():
            if not (self._muted_by_us or self._orig_volume is not None):
                self._device_id = None
                self._clear_marker()
                return
            dev = _output_device_by_id(self._device_id) if self._device_id else None
            if dev is not None:
                try:
                    vol = dev.EndpointVolume
                    if self._orig_volume is not None:
                        vol.SetMasterVolumeLevelScalar(self._orig_volume, None)
                    if self._muted_by_us:
                        vol.SetMute(0, None)
                except Exception:
                    return  # keep state so the apply worker retries
            # Restored, or the device is gone (unplugged): nothing left to undo.
            self._muted_by_us = False
            self._orig_volume = None
            self._device_id = None
            self._clear_marker()

    def restore_from_marker(self) -> bool:
        """Undo a device mute left behind by a crash. Returns True if it restored one."""
        if self._marker_path is None or not self._marker_path.is_file():
            return False
        try:
            data = json.loads(self._marker_path.read_text(encoding="utf-8"))
        except Exception:
            self._clear_marker()
            return False
        with self._lock:
            self._device_id = str(data.get("device_id") or "") or None
            self._was_muted = bool(data.get("was_muted"))
            orig = data.get("orig_volume")
            self._orig_volume = float(orig) if isinstance(orig, (int, float)) else None
            self._muted_by_us = not self._was_muted
        self.restore()
        return True


class AudioController:
    """Per-app muting (the default), or output-device muting when `device_mode` is on."""

    def __init__(self, marker_path: Any = None) -> None:
        self.apps = AudioMuteController()
        self.device = OutputDeviceMuteController(marker_path)
        self.device_mode = False

    @property
    def is_muted(self) -> bool:
        return self.apps.is_muted or self.device.is_muted

    @property
    def is_ducking(self) -> bool:
        return self.apps.is_ducking or self.device.is_ducking

    @property
    def has_active_effect(self) -> bool:
        return self.apps.has_active_effect or self.device.has_active_effect

    @property
    def muted_session_count(self) -> int:
        return self.apps.muted_session_count

    def apply(
        self,
        selected_processes: Iterable[str],
        mute: bool,
        duck_to: float | None = None,
        force: bool = False,
    ) -> None:
        if not mute:
            self.restore()
            return
        if self.device_mode:
            if self.apps.has_active_effect:
                self.apps.restore()
            if duck_to is None:
                self.device.mute()
            else:
                self.device.duck(duck_to)
        else:
            if self.device.has_active_effect:
                self.device.restore()
            self.apps.apply(selected_processes, True, duck_to=duck_to, force=force)

    def set_duck_volume(self, selected_processes: Iterable[str], volume_percent: float, force: bool = False) -> None:
        self.apply(selected_processes, True, duck_to=volume_percent, force=force)

    def restore(self) -> None:
        self.apps.restore()
        self.device.restore()

    def restore_process(self, proc_name: str) -> None:
        self.apps.restore_process(proc_name)


# ---- Self-test: does muting the device keep audio in recordings? ----

_LOOPBACK = 0x00020000
_BUFFER_SILENT = 0x2


class _IAudioCaptureClient(comtypes.IUnknown):
    _iid_ = comtypes.GUID("{C8ADBD64-E71E-48A0-A4DE-185C395CD317}")
    _methods_ = [
        comtypes.COMMETHOD(
            [], comtypes.HRESULT, "GetBuffer",
            (["out"], ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)), "ppData"),
            (["out"], ctypes.POINTER(ctypes.c_uint32), "pNumFramesToRead"),
            (["out"], ctypes.POINTER(ctypes.c_uint32), "pdwFlags"),
            (["out"], ctypes.POINTER(ctypes.c_uint64), "pu64DevicePosition"),
            (["out"], ctypes.POINTER(ctypes.c_uint64), "pu64QPCPosition"),
        ),
        comtypes.COMMETHOD([], comtypes.HRESULT, "ReleaseBuffer", (["in"], ctypes.c_uint32, "NumFramesRead")),
        comtypes.COMMETHOD(
            [], comtypes.HRESULT, "GetNextPacketSize",
            (["out"], ctypes.POINTER(ctypes.c_uint32), "pNumFramesInNextPacket"),
        ),
    ]


def _loopback_peak(device: Any, seconds: float) -> float:
    """Record the device the way OBS's Desktop Audio does and return the peak (0..1)."""
    from pycaw.api.audioclient import IAudioClient

    client = device._dev.Activate(IAudioClient._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(IAudioClient)
    fmt = client.GetMixFormat()
    bits = int(fmt.contents.wBitsPerSample)
    block = int(fmt.contents.nBlockAlign)
    client.Initialize(0, _LOOPBACK, 10_000_000, 0, fmt, None)
    capture = client.GetService(_IAudioCaptureClient._iid_).QueryInterface(_IAudioCaptureClient)
    peak = 0.0
    client.Start()
    try:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            time.sleep(0.02)
            while capture.GetNextPacketSize() > 0:
                data, frames, flags, _pos, _qpc = capture.GetBuffer()
                if frames and not (flags & _BUFFER_SILENT):
                    raw = ctypes.string_at(data, frames * block)
                    if bits == 32:
                        samples = array.array("f", raw)  # the shared-mode mix format is float
                        peak = max(peak, max((abs(s) for s in samples), default=0.0))
                    elif bits == 16:
                        ints = array.array("h", raw)
                        peak = max(peak, max((abs(s) for s in ints), default=0) / 32768.0)
                capture.ReleaseBuffer(frames)
    finally:
        client.Stop()
    return peak


def _write_test_tone(path: Path, seconds: float = 1.6, freq: float = 440.0, amplitude: float = 0.15) -> None:
    rate = 44100
    total = int(rate * seconds)
    frames = bytearray()
    for i in range(total):
        fade = min(1.0, i / 2000, (total - i) / 2000)
        frames += struct.pack("<h", int(32767 * amplitude * fade * math.sin(2 * math.pi * freq * i / rate)))
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(bytes(frames))


def run_recording_self_test(device_ctrl: OutputDeviceMuteController, tone_path: Path) -> tuple[str, str]:
    """Check that muting the output device keeps sound in OBS-style recordings.

    Mutes the device, plays a quiet tone and records it the way OBS does. If
    that recording is silent, a short unmuted check tells "muting also
    silences recordings" apart from "couldn't record at all". Returns
    (result, message) with result "pass", "fail" or "unknown".
    """
    import winsound

    flags = winsound.SND_FILENAME | winsound.SND_ASYNC
    name = "your output device"
    unmuted_peak = 0.0
    try:
        _write_test_tone(tone_path)
        with com_scope():
            device = _default_output_device()
            if device is None:
                return "unknown", "No output device found."
            name = str(device.FriendlyName or name)
            device_ctrl.mute()
            try:
                winsound.PlaySound(str(tone_path), flags)
                muted_peak = _loopback_peak(device, 1.2)
            finally:
                winsound.PlaySound(None, 0)
                device_ctrl.restore()
            if muted_peak > 0.01:
                return "pass", f"Works on {name}: with your sound muted, recordings still had the audio."
            winsound.PlaySound(str(tone_path), flags)
            try:
                unmuted_peak = _loopback_peak(device, 0.5)
            finally:
                winsound.PlaySound(None, 0)
    except Exception as exc:
        try:
            device_ctrl.restore()
        except Exception:
            pass
        return "unknown", f"The self-test couldn't run: {exc}"
    finally:
        try:
            tone_path.unlink(missing_ok=True)
        except Exception:
            pass
    if unmuted_peak > 0.01:
        return "fail", (
            f"Doesn't work on {name}: muting it also silences recordings. "
            "Use per-app muting, or a different output device."
        )
    return "unknown", "Couldn't hear the test sound in a recording at all, so the result is unclear."

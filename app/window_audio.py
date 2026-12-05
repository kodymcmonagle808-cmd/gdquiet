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
from typing import Any, Iterable, Mapping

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


def _fast_session_manager() -> Any:
    """The default output's IAudioSessionManager2, straight from the device.

    pycaw's AudioUtilities.GetAudioSessionManager first wraps the speakers in an
    AudioDevice, which reads every property the device has: about 25 ms each
    time. Every GetAllSessions() paid that (the mixer meters 9 times a second,
    the re-mute every 0.4 s), so it's done directly here instead.
    """
    from pycaw.pycaw import IAudioSessionManager2, IMMDeviceEnumerator
    from pycaw.constants import CLSID_MMDeviceEnumerator

    enumerator = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER)
    device = enumerator.GetDefaultAudioEndpoint(0, 1)  # pyright: ignore[reportAttributeAccessIssue]  (eRender, eMultimedia, as pycaw)
    if device is None:
        return None
    return device.Activate(IAudioSessionManager2._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(IAudioSessionManager2)


# GetAllSessions() (used all through GD Quiet) gets its session manager this way now.
AudioUtilities.GetAudioSessionManager = staticmethod(_fast_session_manager)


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
    """Applies per-app mute or ducking while preserving the previous session state.

    While apps are muted or ducked, which ones (and their old volumes) are kept
    in `marker_path`. Windows remembers an app's mute and volume, so if GD
    Quiet closes or crashes mid-mute they would otherwise stay muted for good;
    `restore_from_marker` undoes it on the next start.
    """

    def __init__(self, marker_path: Any = None) -> None:
        self._lock = threading.Lock()
        self._muted_sessions: set[tuple[str, int, str]] = set()
        self._ducked_sessions: dict[tuple[str, int, str], float] = {}
        self._is_muted = False
        self._marker_path = marker_path
        self._marker_state: Any = None
        # Windows remembers an app's mute and gives it to the app's next audio session.
        # Chrome opens and closes sessions all the time (each tab, each video), so:
        # apps GD Quiet muted in this mute (a new session of one that starts muted got
        # our mute from Windows, not from you), and apps whose muted session ended
        # before the unmute (their next session is unmuted when it appears). Without
        # this Chrome stayed muted after the run, in the menus.
        self._our_apps: set[str] = set()
        self._pending_unmute: set[str] = set()
        # This mute's sessions: None until it starts; sessions already muted when it
        # started (or not adopted) are yours and are never unmuted by GD Quiet.
        self._cycle_keys: set[tuple[str, int, str]] | None = None
        self._user_muted_keys: set[tuple[str, int, str]] = set()

    # ---- crash safety ----

    def _write_marker(self) -> None:
        """Write which apps are muted/ducked (lock held). Only when it changes."""
        if self._marker_path is None:
            return
        muted = sorted({key[0] for key in self._muted_sessions} | self._pending_unmute)
        ducked: dict[str, float] = {}
        for key, volume in self._ducked_sessions.items():
            ducked[key[0]] = max(ducked.get(key[0], 0.0), float(volume))
        state = (tuple(muted), tuple(sorted(ducked.items())))
        if state == self._marker_state:
            return
        self._marker_state = state
        try:
            if muted or ducked:
                self._marker_path.write_text(json.dumps({"muted": muted, "ducked": ducked}), encoding="utf-8")
            else:
                self._marker_path.unlink(missing_ok=True)
        except Exception:
            pass

    def restore_from_marker(self) -> list[str]:
        """Unmute (and un-duck) apps a previous run left muted. Returns the apps fixed."""
        if self._marker_path is None or not self._marker_path.is_file():
            return []
        try:
            data = json.loads(self._marker_path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        muted = {str(n).lower() for n in (data.get("muted") or [])} if isinstance(data, dict) else set()
        raw_ducked = data.get("ducked") if isinstance(data, dict) else None
        ducked = {
            str(n).lower(): float(v) for n, v in (raw_ducked or {}).items() if isinstance(v, (int, float))
        } if isinstance(raw_ducked, dict) else {}
        fixed = self.unmute_apps(muted, ducked)
        try:
            self._marker_path.unlink(missing_ok=True)
        except Exception:
            pass
        self._marker_state = None
        return fixed

    def unmute_apps(self, names: Iterable[str], volumes: dict[str, float] | None = None) -> list[str]:
        """Unmute every audio session of these apps, and put back `volumes` (0-1) for
        apps that were turned down. Used after a crash and by "Unmute & undeafen all"."""
        wanted = {n.lower() for n in names if n}
        volumes = {k.lower(): v for k, v in (volumes or {}).items()}
        fixed: set[str] = set()
        seen: set[str] = set()
        with self._lock, com_scope():
            try:
                sessions = AudioUtilities.GetAllSessions()
            except Exception:
                return []
            for session in sessions:
                try:
                    if not session.Process:
                        continue
                    name = session.Process.name().lower()
                    vol = session.SimpleAudioVolume
                    if name in wanted and int(vol.GetMute()):
                        vol.SetMute(0, None)
                        fixed.add(name)
                    if name in volumes and float(vol.GetMasterVolume()) < volumes[name]:
                        vol.SetMasterVolume(max(0.0, min(1.0, volumes[name])), None)
                        fixed.add(name)
                    key = self._session_key(session, name, int(session.Process.pid))
                    self._muted_sessions.discard(key)
                    self._ducked_sessions.pop(key, None)
                    if name in wanted:
                        seen.add(name)
                except Exception:
                    continue
            # Not running (or silent) now: their next session gets the remembered mute.
            self._pending_unmute |= wanted - seen
            self._is_muted = bool(self._muted_sessions)
            self._write_marker()
        return sorted(fixed)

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
                self._write_marker()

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
        """Mute (or, with `duck_to`, turn down to that %) every selected app."""
        if not mute:
            self.apply_levels({})
            return
        self.apply_levels({p: duck_to for p in selected_processes if p})

    def apply_levels(self, levels: Mapping[str, float | None]) -> None:
        """Give each app its own level while GD Quiet is muting.

        `levels` maps an app (exe name) to None to mute it, or to a volume
        (0-100) to turn it down to. Apps not in `levels` are put back the way
        they were. An app already at or below its level is left alone, and so
        is an app you muted yourself.
        """
        wanted: dict[str, float | None] = {}
        for name, level in levels.items():
            key = str(name or "").lower().strip()
            if key and key not in EXCLUDED_PROCESSES:
                wanted[key] = None if level is None else max(0.0, min(1.0, float(level) / 100.0))

        with self._lock:
            with com_scope():
                try:
                    sessions = AudioUtilities.GetAllSessions()
                except Exception:
                    return

                if not wanted:
                    self._restore_sessions(sessions)
                    self._is_muted = bool(self._muted_sessions)
                    self._write_marker()
                    return

                first_pass = self._cycle_keys is None
                cycle = self._cycle_keys = self._cycle_keys if self._cycle_keys is not None else set()
                for session in sessions:
                    try:
                        if not session.Process:
                            continue
                        proc_name = session.Process.name().lower()
                        pid = int(session.Process.pid)
                        key = self._session_key(session, proc_name, pid)
                        vol = session.SimpleAudioVolume
                        # A session that appeared during this mute (not there when it started).
                        appeared = not first_pass and key not in cycle
                        cycle.add(key)

                        if proc_name not in wanted:
                            self._restore_session(key, vol)
                            continue
                        target_volume = wanted[proc_name]
                        if target_volume is not None:
                            # Turn down. A mute of ours from before (the level changed) comes off first.
                            if key in self._muted_sessions:
                                vol.SetMute(0, None)
                                self._muted_sessions.discard(key)
                            if int(vol.GetMute()):
                                continue  # muted by you: leave it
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
                                self._our_apps.add(proc_name)
                            elif key not in self._muted_sessions:
                                if (appeared and proc_name in self._our_apps) or proc_name in self._pending_unmute:
                                    # Started muted during this mute, in an app GD Quiet muted
                                    # (or left muted last time): Windows carried our mute over
                                    # to it. Ours to unmute after.
                                    self._muted_sessions.add(key)
                                    self._our_apps.add(proc_name)
                                else:
                                    self._user_muted_keys.add(key)   # muted by you: leave it
                    except Exception:
                        continue
                self._is_muted = bool(self._muted_sessions)
                self._write_marker()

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

        gone_apps = {k[0] for k in remaining_muted if is_gone(k)}
        remaining_muted = {k for k in remaining_muted if not is_gone(k)}
        remaining_ducked = {k: v for k, v in remaining_ducked.items() if not is_gone(k)}
        self._muted_sessions = remaining_muted
        self._ducked_sessions = remaining_ducked
        self._is_muted = bool(self._muted_sessions)
        if not remaining_muted and not remaining_ducked:
            # Fully restored: sessions of our apps that got our mute from Windows (never
            # seen while muting) are unmuted too, and apps with no session right now
            # wait for their next one (see retry_pending_unmute).
            ours = self._our_apps | self._pending_unmute
            live: set[str] = set()
            for session in sessions:
                try:
                    if not session.Process:
                        continue
                    name = session.Process.name().lower()
                    if name not in ours:
                        continue
                    live.add(name)
                    key = self._session_key(session, name, int(session.Process.pid))
                    if key not in self._user_muted_keys and int(session.SimpleAudioVolume.GetMute()):
                        session.SimpleAudioVolume.SetMute(0, None)
                except Exception:
                    continue
            self._pending_unmute = (self._pending_unmute | gone_apps | self._our_apps) - live
            self._our_apps = set()
            self._cycle_keys = None
            self._user_muted_keys = set()

    def retry_pending_unmute(self) -> list[str]:
        """Apps whose muted session ended before GD Quiet could unmute it: Windows gives
        their next session that mute. Unmute it once it appears. Call while not muting."""
        if not self._pending_unmute or self._muted_sessions:
            return []
        fixed: list[str] = []
        with self._lock, com_scope():
            try:
                sessions = AudioUtilities.GetAllSessions()
            except Exception:
                return []
            for session in sessions:
                try:
                    if not session.Process:
                        continue
                    name = session.Process.name().lower()
                    if name not in self._pending_unmute:
                        continue
                    if int(session.SimpleAudioVolume.GetMute()):
                        session.SimpleAudioVolume.SetMute(0, None)
                        fixed.append(name)
                    # Seen once: from now on its mute is yours to set.
                    self._pending_unmute.discard(name)
                except Exception:
                    continue
            self._write_marker()
        return sorted(set(fixed))


# ---------------------------------------------------------------------------
# "Keep audio in recordings": mute the output device instead of apps
# ---------------------------------------------------------------------------
#
# Muting an app (its session, like the Windows volume mixer does) also removes
# it from OBS recordings. Muting the output *device* (headphones/speakers
# master mute) usually doesn't: OBS's Desktop Audio and Application Audio
# Capture record the mix before the device's own volume is applied. That's
# device-dependent, so `run_recording_self_test` checks it on the user's PC.


def _bare_device(dev: Any) -> Any:
    """An AudioDevice without its properties. pycaw's CreateDevice reads every
    property a device has (about 20 ms) just to wrap it; GD Quiet only needs its
    ID and volume control (FriendlyName needs with_properties)."""
    from pycaw.utils import AudioDevice, AudioDeviceState

    return AudioDevice(dev.GetId(), AudioDeviceState(dev.GetState()), {}, dev)


def _default_output_device(with_properties: bool = False) -> Any:
    from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
    from pycaw.constants import CLSID_MMDeviceEnumerator

    enumerator = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER)
    dev = enumerator.GetDefaultAudioEndpoint(0, 1)  # pyright: ignore[reportAttributeAccessIssue]
    return AudioUtilities.CreateDevice(dev) if with_properties else _bare_device(dev)


def _is_default_output(device_id: str) -> bool:
    try:
        return str(_default_output_device().id) == device_id
    except Exception:
        return False


def _output_device_by_id(device_id: str, with_properties: bool = False) -> Any | None:
    """The output with this ID (None if Windows doesn't have it). Without
    `with_properties` it isn't wrapped by pycaw's slow CreateDevice: this runs on
    every re-mute (every 0.4 s) in "Keep audio in recordings" mode."""
    from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
    from pycaw.constants import CLSID_MMDeviceEnumerator

    try:
        enumerator = comtypes.CoCreateInstance(
            CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER
        )
        # GetDevice is a COM method comtypes adds at runtime, so type checkers can't see it.
        dev = enumerator.GetDevice(device_id)  # pyright: ignore[reportAttributeAccessIssue]
        return AudioUtilities.CreateDevice(dev) if with_properties else _bare_device(dev)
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


# ---- Per-app output routing ("Keep audio in recordings") ----
#
# Windows lets each app have its own output device (Settings > Sound > Volume
# mixer). There's no public API for it; this uses the same internal WinRT
# factory as the Volume mixer and EarTrumpet. Moving the muted apps to a
# second output (that GD Quiet mutes) silences them in the headphones while
# OBS can still record that output; Geometry Dash never moves.

_E_RENDER, _E_CONSOLE, _E_MULTIMEDIA = 0, 0, 1
_RENDER_INTERFACE = "{e6327cad-dcec-4949-ae8a-991e976a79d2}"
_POLICY_FACTORY_IIDS = ("{ab3d4648-e242-459f-b02f-541c70306324}", "{2a59116d-6c4f-45e0-a74f-707e3fef9258}")
_SET_PERSISTED_SLOT = 25  # IInspectable (6) + 19 unused methods, then SetPersistedDefaultAudioEndpoint
_GET_PERSISTED_SLOT = 26  # GetPersistedDefaultAudioEndpoint


class _AudioPolicyConfig:
    """Thin wrapper over Windows.Media.Internal.AudioPolicyConfig."""

    def __init__(self) -> None:
        self._combase = ctypes.WinDLL("combase")
        self._combase.WindowsCreateString.argtypes = [wintypes.LPCWSTR, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
        self._combase.WindowsDeleteString.argtypes = [ctypes.c_void_p]
        self._combase.RoGetActivationFactory.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(comtypes.GUID), ctypes.POINTER(ctypes.c_void_p)
        ]
        self._factory = self._activate()

    def _hstring(self, text: str) -> ctypes.c_void_p:
        handle = ctypes.c_void_p()
        if text and self._combase.WindowsCreateString(text, len(text), ctypes.byref(handle)) != 0:
            raise OSError("WindowsCreateString failed")
        return handle

    def _activate(self) -> ctypes.c_void_p | None:
        name = self._hstring("Windows.Media.Internal.AudioPolicyConfig")
        try:
            for iid in _POLICY_FACTORY_IIDS:
                ptr = ctypes.c_void_p()
                if self._combase.RoGetActivationFactory(name, ctypes.byref(comtypes.GUID(iid)), ctypes.byref(ptr)) == 0 and ptr.value:
                    return ptr
        finally:
            self._combase.WindowsDeleteString(name)
        return None

    @property
    def available(self) -> bool:
        return self._factory is not None

    def set_app_output(self, pid: int, device_id: str | None) -> bool:
        """Send `pid`'s audio to `device_id` (None = back to the default device)."""
        if self._factory is None:
            return False
        vtbl = ctypes.cast(self._factory, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        proto = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_int, ctypes.c_void_p
        )
        fn = proto(vtbl[_SET_PERSISTED_SLOT])
        full_id = f"\\\\?\\SWD#MMDEVAPI#{device_id}#{_RENDER_INTERFACE}" if device_id else ""
        ok = True
        for role in (_E_CONSOLE, _E_MULTIMEDIA):
            handle = self._hstring(full_id)
            try:
                ok = ok and fn(self._factory, int(pid), _E_RENDER, role, handle) == 0
            finally:
                if handle.value:
                    self._combase.WindowsDeleteString(handle)
        return ok

    def get_app_output(self, pid: int) -> str | None:
        """The output Windows has `pid`'s app set to ("" = the default device), or
        None if Windows has nothing for it (apps that never played sound)."""
        if self._factory is None:
            return None
        vtbl = ctypes.cast(self._factory, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        proto = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)
        )
        fn = proto(vtbl[_GET_PERSISTED_SLOT])
        self._combase.WindowsGetStringRawBuffer.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        self._combase.WindowsGetStringRawBuffer.restype = ctypes.c_wchar_p
        found: str | None = None
        for role in (_E_CONSOLE, _E_MULTIMEDIA):
            handle = ctypes.c_void_p()
            if fn(self._factory, int(pid), _E_RENDER, role, ctypes.byref(handle)) != 0:
                continue
            text = ""
            if handle.value:
                text = self._combase.WindowsGetStringRawBuffer(handle, None) or ""
                self._combase.WindowsDeleteString(handle)
            if text:
                return text
            found = ""
        return found


def list_output_devices() -> list[tuple[str, str, bool]]:
    """Active output devices as (id, name, is_default).

    Asks Windows for active outputs only and reads just their name: pycaw's
    GetAllDevices wraps every device (unplugged ones and microphones too, 29 on one
    test PC) by reading all its properties, about 350 ms, every 10 s while the
    window was open."""
    from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
    from pycaw.constants import CLSID_MMDeviceEnumerator

    out: list[tuple[str, str, bool]] = []
    with com_scope():
        try:
            enumerator = comtypes.CoCreateInstance(
                CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER
            )
            # eRender (outputs only), DEVICE_STATE_ACTIVE
            collection = enumerator.EnumAudioEndpoints(0, 1)  # pyright: ignore[reportAttributeAccessIssue]
            count = collection.GetCount()
        except Exception:
            return out
        try:
            default_id = str(enumerator.GetDefaultAudioEndpoint(0, 1).GetId())  # pyright: ignore[reportAttributeAccessIssue]
        except Exception:
            default_id = ""
        name_key = _property_key(_FRIENDLY_NAME_KEY)
        for i in range(count):
            try:
                dev = collection.Item(i)
                dev_id = str(dev.GetId())
                value = dev.OpenPropertyStore(0).GetValue(ctypes.byref(name_key))
                name = str(value.GetValue() or "")
                value.clear()
            except Exception:
                continue
            if dev_id:
                out.append((dev_id, name or dev_id, dev_id == default_id))
    return out


_FRIENDLY_NAME_KEY = ("{a45c254e-df1c-4efd-8020-67d146a850e0}", 14)  # PKEY_Device_FriendlyName


def _property_key(spec: tuple[str, int]) -> Any:
    from pycaw.api.mmdeviceapi.depend import PROPERTYKEY

    key = PROPERTYKEY()
    key.fmtid = comtypes.GUID(spec[0])
    key.pid = spec[1]
    return key


_DEVICE_DESC_KEY = ("{a45c254e-df1c-4efd-8020-67d146a850e0}", 2)  # PKEY_Device_DeviceDesc
_VT_LPWSTR = 31


def _device_desc_key() -> Any:
    from pycaw.api.mmdeviceapi.depend import PROPERTYKEY

    key = PROPERTYKEY()
    key.fmtid = comtypes.GUID(_DEVICE_DESC_KEY[0])
    key.pid = _DEVICE_DESC_KEY[1]
    return key


def get_output_label(device_id: str) -> str | None:
    """The renamable part of an output's name ("Speakers" in "Speakers (Realtek(R) Audio)")."""
    with com_scope():
        dev = _output_device_by_id(device_id)
        if dev is None:
            return None
        try:
            return str(dev._dev.OpenPropertyStore(0).GetValue(ctypes.byref(_device_desc_key())).GetValue() or "")
        except Exception:
            return None


def rename_output_device(device_id: str, label: str) -> bool:
    """Rename an output the way Sound settings does (no admin needed). Windows keeps
    the hardware name in brackets, e.g. "GD Quiet (Realtek(R) Audio)"."""
    from pycaw.api.mmdeviceapi.depend import PROPVARIANT

    label = (label or "").strip()[:64]
    if not label:
        return False
    with com_scope():
        dev = _output_device_by_id(device_id)
        if dev is None:
            return False
        try:
            store = dev._dev.OpenPropertyStore(2)  # STGM_READWRITE
            value = PROPVARIANT()
            value.vt = _VT_LPWSTR
            text = ctypes.create_unicode_buffer(label)
            value.union.pwszVal = ctypes.cast(text, ctypes.c_wchar_p)
            store.SetValue(ctypes.byref(_device_desc_key()), ctypes.byref(value))
            store.Commit()
            return True
        except Exception:
            return False


_CLSID_POLICY_CONFIG = "{870af99c-171d-4f9e-af0d-e63df40c2bc9}"
_IID_POLICY_CONFIG = "{f8679f50-850a-41cf-9c72-430f290290c8}"
_SET_DEFAULT_ENDPOINT_SLOT = 13  # IUnknown (3) + 10 methods, then SetDefaultEndpoint


def set_default_output(device_id: str) -> bool:
    """Make `device_id` the Windows default output for media, system sounds and
    calls, the same as choosing it from the Windows volume menu."""
    if not device_id:
        return False
    with com_scope():
        ptr = ctypes.c_void_p()
        try:
            ctypes.OleDLL("ole32").CoCreateInstance(
                ctypes.byref(comtypes.GUID(_CLSID_POLICY_CONFIG)), None, 1,  # CLSCTX_INPROC_SERVER
                ctypes.byref(comtypes.GUID(_IID_POLICY_CONFIG)), ctypes.byref(ptr),
            )
        except OSError:
            return False
        if not ptr.value:
            return False
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        set_default = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int)(
            vtbl[_SET_DEFAULT_ENDPOINT_SLOT]
        )
        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
        try:
            return all(set_default(ptr, device_id, role) == 0 for role in (0, 1, 2))
        finally:
            release(ptr)


def _session_peak(session: Any) -> float:
    try:
        from pycaw.pycaw import IAudioMeterInformation

        return float(session._ctl.QueryInterface(IAudioMeterInformation).GetPeakValue())
    except Exception:
        return 0.0


def app_peak_levels(names: Iterable[str]) -> dict[str, float]:
    """How loud each of these apps is playing right now (0-1, after its volume),
    for the Audio mixer's meters. Apps with no sound playing are left out. Read-only."""
    wanted = {str(n).lower() for n in names if n}
    peaks: dict[str, float] = {}
    if not wanted:
        return peaks
    with com_scope():
        try:
            sessions = AudioUtilities.GetAllSessions()
        except Exception:
            return peaks
        for session in sessions:
            try:
                if not session.Process:
                    continue
                name = session.Process.name().lower()
                if name not in wanted:
                    continue
                peak = _session_peak(session)
                if peak > peaks.get(name, 0.0):
                    peaks[name] = round(max(0.0, min(1.0, peak)), 4)
            except Exception:
                continue
    return peaks


class AppRouteController:
    """Moves the selected apps to a recording output while muted.

    The recording output is muted at the device level, so nothing plays out of
    it, but OBS's Audio Output Capture of that device still records it. Apps
    that don't follow the move (still sounding on the default device a moment
    later) are muted the normal way so the headphones always go quiet.

    Windows remembers per-app outputs, so what was moved is written to
    `marker_path` until it's moved back; `restore_from_marker` undoes it after
    a crash, including for apps that weren't running at the time.
    """

    FALLBACK_AFTER_S = 0.6

    def __init__(self, marker_path: Any = None, fallback: "AudioMuteController | None" = None) -> None:
        self._lock = threading.Lock()
        self._marker_path = marker_path
        self._policy: _AudioPolicyConfig | None = None
        self.fallback = fallback or AudioMuteController()
        self.target_id: str | None = None
        self._routed: dict[int, tuple[str, float]] = {}  # pid -> (exe, routed_at)
        self._exes: set[str] = set()                     # exes whose output we changed
        self._pending_unroute: set[str] = set()          # from a crash: move back when seen
        self._target_was_muted: bool | None = None
        self._fallback_exes: set[str] = set()
        # True while Geometry Dash plays on the recording output (GameAudioHider):
        # then the device must stay muted when a mute ends.
        self.keep_target_muted: Any = lambda: False

    @property
    def available(self) -> bool:
        with self._lock:
            return self._get_policy() is not None

    def _get_policy(self) -> _AudioPolicyConfig | None:
        if self._policy is None:
            try:
                policy = _AudioPolicyConfig()
                self._policy = policy if policy.available else None
            except Exception:
                self._policy = None
        return self._policy

    @property
    def is_muted(self) -> bool:
        with self._lock:
            return bool(self._routed) or self.fallback.is_muted

    @property
    def has_active_effect(self) -> bool:
        # Apps waiting to be moved back (they weren't running) don't count: they
        # can't be fixed until they start, and counting them made GD Quiet
        # retry a restore forever. retry_pending_unroute() handles them.
        with self._lock:
            return bool(self._routed) or self.fallback.has_active_effect

    @property
    def has_pending_unroute(self) -> bool:
        with self._lock:
            return bool(self._pending_unroute)

    def set_target(self, target_id: str | None) -> None:
        """Use a different recording output. Apps moved to the old one (and its mute)
        are put back first: restoring after the switch unmuted the new output
        instead and left the old one muted for good."""
        with self._lock:
            changed = target_id != self.target_id
            busy = bool(self._routed) or self._target_was_muted is not None
        if changed and (busy or self.fallback.has_active_effect):
            self.restore()
        with self._lock:
            self.target_id = target_id

    def _move_back(self, policy: _AudioPolicyConfig, exes: set[str]) -> set[str]:
        """Point every running process of `exes` back at the default output. Returns the exes moved."""
        moved_back: set[str] = set()
        for proc in psutil.process_iter(["name", "pid"]):
            name = (proc.info.get("name") or "").lower()
            if name in exes and policy.set_app_output(int(proc.info["pid"]), None):
                moved_back.add(name)
        return moved_back

    def release_stuck_apps(
        self, targets: Iterable[str], only_exes: Iterable[str] | None = None, skip: Iterable[str] = (),
    ) -> list[str]:
        """Move apps that Windows still has set to a recording output back to the default.

        An app can be left there if GD Quiet was closed, crashed or updated while
        it was muting, or the recording output changed meanwhile: it then stays
        silent for the player (while e.g. Discord screen share still hears it).
        `only_exes` limits it to those apps (None = every running app). Does
        nothing while GD Quiet is muting. Returns the apps moved back.
        """
        wanted = {t.lower() for t in targets if t}
        allowed = {e.lower() for e in only_exes} if only_exes is not None else None
        skipped = {e.lower() for e in skip}
        if not wanted:
            return []
        moved: set[str] = set()
        with self._lock, com_scope():
            if self._routed:
                return []
            policy = self._get_policy()
            if policy is None:
                return []
            for proc in psutil.process_iter(["name", "pid"]):
                name = (proc.info.get("name") or "").lower()
                if not name or name in skipped or (allowed is not None and name not in allowed):
                    continue
                try:
                    current = (policy.get_app_output(int(proc.info["pid"])) or "").lower()
                except Exception:
                    continue
                if current and any(t in current for t in wanted):
                    if policy.set_app_output(int(proc.info["pid"]), None):
                        moved.add(name)
            if moved:
                self._pending_unroute -= moved
                self._write_marker()
        return sorted(moved)

    def retry_pending_unroute(self) -> None:
        """Move back apps left on the recording output that have started since."""
        with self._lock, com_scope():
            policy = self._get_policy()
            if policy is None or not self._pending_unroute:
                return
            moved = self._move_back(policy, set(self._pending_unroute))
            if moved:
                self._pending_unroute -= moved
                self._write_marker()

    @property
    def routed_apps(self) -> list[str]:
        with self._lock:
            return sorted({exe for exe, _t in self._routed.values()})

    # ---- marker (crash safety) ----

    def _write_marker(self) -> None:
        if self._marker_path is None:
            return
        try:
            data = {
                "target_id": self.target_id,
                "target_was_muted": self._target_was_muted,
                "exes": sorted(self._exes | self._pending_unroute),
            }
            if data["exes"] or self._target_was_muted is not None:
                self._marker_path.write_text(json.dumps(data), encoding="utf-8")
            else:
                self._marker_path.unlink(missing_ok=True)
        except Exception:
            pass

    # ---- muting ----

    def _mute_target_device(self) -> None:
        if self._target_was_muted is not None or not self.target_id:
            return
        dev = _output_device_by_id(self.target_id)
        if dev is None:
            return
        try:
            vol = dev.EndpointVolume
            self._target_was_muted = bool(vol.GetMute())
            if not self._target_was_muted:
                vol.SetMute(1, None)
        except Exception:
            self._target_was_muted = None

    def _restore_target_device(self) -> None:
        if self._target_was_muted is None:
            return
        try:
            keep = bool(self.keep_target_muted())
        except Exception:
            keep = False
        if keep:
            self._target_was_muted = None   # GameAudioHider owns the device's mute now
            return
        dev = _output_device_by_id(self.target_id) if self.target_id else None
        if dev is not None:
            try:
                if not self._target_was_muted:
                    dev.EndpointVolume.SetMute(0, None)
            except Exception:
                return
        self._target_was_muted = None

    def apply(self, selected_processes: Iterable[str]) -> None:
        """Move selected apps to the recording output (call again to catch new streams)."""
        selected = {p.lower().strip() for p in selected_processes if p and p.strip()} - EXCLUDED_PROCESSES
        with self._lock, com_scope():
            policy = self._get_policy()
            if (
                policy is None or not self.target_id or _output_device_by_id(self.target_id) is None
                or _is_default_output(self.target_id)
            ):
                # Can't route (or the recording output is what you listen on, where muting
                # the device would silence Geometry Dash too): mute the apps themselves.
                self._restore_target_device()
                self.fallback.apply(selected, True)
                return
            self._mute_target_device()
            try:
                sessions = AudioUtilities.GetAllSessions()  # sessions on the default device
            except Exception:
                sessions = []
            now = time.monotonic()
            still_loud: set[str] = set()
            for session in sessions:
                try:
                    if not session.Process:
                        continue
                    exe = session.Process.name().lower()
                    pid = int(session.Process.pid)
                except Exception:
                    continue
                if exe not in selected:
                    continue
                if pid not in self._routed:
                    if policy.set_app_output(pid, self.target_id):
                        self._routed[pid] = (exe, now)
                        self._exes.add(exe)
                    else:
                        still_loud.add(exe)
                elif now - self._routed[pid][1] >= self.FALLBACK_AFTER_S and _session_peak(session) > 0.01:
                    still_loud.add(exe)  # moved, but this app kept playing on the headphones
            # Apps taken off the list mid-mute (unchecked, or a level with other
            # apps loaded) go back to the headphones now, not when the mute ends.
            dropped = {exe for exe, _t in self._routed.values() if exe not in selected}
            if dropped:
                moved = self._move_back(policy, dropped)
                self._routed = {pid: v for pid, v in self._routed.items() if v[0] not in moved}
                self._exes -= moved
                self._pending_unroute |= dropped - moved
            self._fallback_exes = (self._fallback_exes | still_loud) & selected
            if self._fallback_exes or self.fallback.has_active_effect:
                self.fallback.apply(self._fallback_exes, True)
            self._write_marker()

    def restore(self) -> None:
        with self._lock, com_scope():
            policy = self._get_policy()
            exes = self._exes | self._pending_unroute
            if policy is not None and exes:
                # Apps that aren't running (or have no audio yet) stay pending until seen.
                self._pending_unroute = exes - self._move_back(policy, exes)
            self._routed.clear()
            self._exes.clear()
            self._restore_target_device()
            self._fallback_exes.clear()
            self.fallback.restore()
            self._write_marker()

    def restore_from_marker(self) -> bool:
        """Undo routing left behind by a crash. Returns True if there was any."""
        if self._marker_path is None or not self._marker_path.is_file():
            return False
        try:
            data = json.loads(self._marker_path.read_text(encoding="utf-8"))
        except Exception:
            return False
        with self._lock:
            self.target_id = self.target_id or (str(data.get("target_id") or "") or None)
            was = data.get("target_was_muted")
            self._target_was_muted = bool(was) if isinstance(was, bool) else None
            self._pending_unroute = {str(e).lower() for e in data.get("exes") or []}
        self.restore()
        return True


GAME_EXES = frozenset({"geometrydash.exe"})


class GameAudioHider:
    """Plays Geometry Dash on the recording output instead of your headphones.

    The recording output is kept muted while this is on, so you don't hear
    Geometry Dash, but OBS's Audio Output Capture of that device still records
    it (music and sound effects: Windows can't split them, they're one app).

    Windows remembers the output per app, so what was moved is written to
    `marker_path`; `restore_from_marker` moves Geometry Dash back after a crash.
    """

    def __init__(self, marker_path: Any = None) -> None:
        self._lock = threading.Lock()
        self._marker_path = marker_path
        self._policy: _AudioPolicyConfig | None = None
        self.target_id: str | None = None
        self._routed: dict[int, float] = {}     # pid -> when it was moved
        self.device_was_muted: bool | None = None
        self.status = ""                        # why it isn't working, for Settings ("" = fine or off)
        self.reroutes = 0                       # times Geometry Dash had to be moved again (diagnostics)
        self.last_reroute_at = 0.0

    @property
    def active(self) -> bool:
        with self._lock:
            return self.target_id is not None

    def _get_policy(self) -> _AudioPolicyConfig | None:
        if self._policy is None:
            try:
                policy = _AudioPolicyConfig()
                self._policy = policy if policy.available else None
            except Exception:
                self._policy = None
        return self._policy

    def _write_marker(self) -> None:
        if self._marker_path is None:
            return
        try:
            if self.target_id or self.device_was_muted is not None:
                self._marker_path.write_text(json.dumps({
                    "target_id": self.target_id, "device_was_muted": self.device_was_muted,
                }), encoding="utf-8")
            else:
                self._marker_path.unlink(missing_ok=True)
        except Exception:
            pass

    @staticmethod
    def _game_pids() -> list[int]:
        pids = []
        for proc in psutil.process_iter(["name", "pid"]):
            if (proc.info.get("name") or "").lower() in GAME_EXES:
                pids.append(int(proc.info["pid"]))
        return pids

    def apply(self, target_id: str) -> None:
        """Keep Geometry Dash on `target_id`, muted there. Call now and then: it catches a
        restarted Geometry Dash, and re-mutes the device if something unmuted it."""
        with self._lock, com_scope():
            policy = self._get_policy()
            if policy is None:
                self.status = "Windows didn't let GD Quiet change Geometry Dash's output."
                return
            dev = _output_device_by_id(target_id)
            if dev is None:
                self.status = "Your recording output isn't connected."
                return
            if _is_default_output(target_id):
                # It's where you listen now: never keep it muted (everything would go
                # silent). Geometry Dash plays there normally until it isn't the default.
                self._move_back(policy)
                if self.target_id == target_id:
                    self._unmute_if_ours(target_id)
                self.status = "Your recording output is also where you listen now, so Geometry Dash plays normally. Pick a different listening output."
                self._write_marker()
                return
            if self.target_id and self.target_id != target_id:
                # A different recording output: put the old one back how it was first.
                self._move_back(policy)
                self._unmute_if_ours(self.target_id)
                self.device_was_muted = None
            self.target_id = target_id
            try:
                vol = dev.EndpointVolume
                if self.device_was_muted is None:
                    self.device_was_muted = bool(vol.GetMute())
                if not vol.GetMute():
                    vol.SetMute(1, None)
            except Exception:
                pass
            now = time.monotonic()
            pids = self._game_pids()
            self._routed = {pid: t for pid, t in self._routed.items() if pid in pids}
            moved_back = False
            for pid in pids:
                if pid in self._routed:
                    # Check it's still there: Windows (or a device change, or the game
                    # restarting its sound) can put it back on the default output.
                    try:
                        current = policy.get_app_output(pid)
                    except Exception:
                        current = None
                    if current is None or target_id.lower() in current.lower():
                        continue
                    moved_back = True
                if policy.set_app_output(pid, target_id):
                    self._routed[pid] = now
            if moved_back:
                self.reroutes += 1
                self.last_reroute_at = time.time()
            self.status = ""
            # Moved, but still playing in your headphones a moment later: Geometry
            # Dash only picks up the new output when it starts its sound again.
            try:
                for session in AudioUtilities.GetAllSessions():   # sessions on the default output
                    proc = session.Process
                    if proc and proc.pid in self._routed and now - self._routed[proc.pid] > 2.0 and _session_peak(session) > 0.01:
                        self.status = "Restart Geometry Dash so its sound moves to the recording output."
                        break
            except Exception:
                pass
            self._write_marker()

    def drifted(self) -> bool:
        """A quick look (a few ms): has Windows put a Geometry Dash it moved back on
        another output? apply() does the full check and moves it again."""
        with self._lock:
            target = (self.target_id or "").lower()
            pids = list(self._routed)
            if not target or not pids:
                return False
            with com_scope():
                policy = self._get_policy()
                if policy is None:
                    return False
                for pid in pids:
                    try:
                        current = policy.get_app_output(pid)
                    except Exception:
                        continue
                    if current is not None and target not in current.lower():
                        return True
        return False

    def _move_back(self, policy: _AudioPolicyConfig) -> None:
        for pid in self._game_pids():
            policy.set_app_output(pid, None)
        self._routed.clear()

    def _unmute_if_ours(self, target_id: str) -> None:
        """Unmute `target_id` if it wasn't muted before GD Quiet muted it."""
        if self.device_was_muted is not False:
            return
        dev = _output_device_by_id(target_id)
        if dev is not None:
            try:
                dev.EndpointVolume.SetMute(0, None)
            except Exception:
                pass

    def release(self, keep_device_muted: bool = False) -> None:
        """Put Geometry Dash back on your headphones and unmute the recording output
        (unless `keep_device_muted`: something else is using it muted right now)."""
        with self._lock, com_scope():
            policy = self._get_policy()
            if policy is not None:
                self._move_back(policy)
            if self.target_id and not keep_device_muted:
                self._unmute_if_ours(self.target_id)
            self.target_id = None
            self.device_was_muted = None
            self.status = ""
            self._write_marker()

    def marker_target(self) -> str | None:
        """The recording output the crash-safety file says Geometry Dash was moved to."""
        if self._marker_path is None or not self._marker_path.is_file():
            return None
        try:
            return str(json.loads(self._marker_path.read_text(encoding="utf-8")).get("target_id") or "") or None
        except Exception:
            return None

    def adopt_marker(self) -> bool:
        """Starting with the setting still on, for the same output: carry on from the
        crash-safety file (what the output was before) without moving anything back."""
        if self._marker_path is None or not self._marker_path.is_file():
            return False
        try:
            data = json.loads(self._marker_path.read_text(encoding="utf-8"))
        except Exception:
            return False
        with self._lock:
            was = data.get("device_was_muted")
            self.device_was_muted = bool(was) if isinstance(was, bool) else None
        return True

    def restore_from_marker(self) -> bool:
        """After a crash: move Geometry Dash back and unmute the device. True if there was anything."""
        if self._marker_path is None or not self._marker_path.is_file():
            return False
        try:
            data = json.loads(self._marker_path.read_text(encoding="utf-8"))
        except Exception:
            return False
        with self._lock:
            self.target_id = str(data.get("target_id") or "") or None
            was = data.get("device_was_muted")
            self.device_was_muted = bool(was) if isinstance(was, bool) else None
        self.release()
        return True


class AudioController:
    """Per-app muting (the default); routing muted apps to a recording output
    when `route_mode` is on; or the older output-device muting (`device_mode`)."""

    def __init__(
        self, marker_path: Any = None, route_marker_path: Any = None,
        apps_marker_path: Any = None, fallback_marker_path: Any = None, game_marker_path: Any = None,
    ) -> None:
        self.apps = AudioMuteController(apps_marker_path)
        self.device = OutputDeviceMuteController(marker_path)
        self.route = AppRouteController(route_marker_path, fallback=AudioMuteController(fallback_marker_path))
        self.game = GameAudioHider(game_marker_path)
        self.route.keep_target_muted = lambda: self.game.active and self.game.target_id == self.route.target_id
        self.device_mode = False
        self.route_mode = False

    def hide_game(self, target_id: str) -> None:
        """Geometry Dash plays on the recording output (muted): recorded, not heard."""
        route = self.route
        if not self.game.active and route._target_was_muted is not None and route.target_id == target_id:
            # A mute has the device muted right now: what it was before that is the real "before".
            self.game.device_was_muted = route._target_was_muted
            route._target_was_muted = None
        self.game.apply(target_id)

    def show_game(self) -> None:
        """Geometry Dash back to your headphones."""
        if not self.game.active and self.game.device_was_muted is None:
            return
        route = self.route
        keep = route.has_active_effect and route.target_id == self.game.target_id
        if keep and self.game.device_was_muted is not None:
            route._target_was_muted = self.game.device_was_muted   # the mute in progress unmutes it when it ends
        self.game.release(keep_device_muted=keep)

    @property
    def is_muted(self) -> bool:
        return self.apps.is_muted or self.device.is_muted or self.route.is_muted

    @property
    def is_ducking(self) -> bool:
        return self.apps.is_ducking or self.device.is_ducking

    @property
    def has_active_effect(self) -> bool:
        return self.apps.has_active_effect or self.device.has_active_effect or self.route.has_active_effect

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
        if self.route_mode and duck_to is None:
            # Mute by moving apps to the recording output (GD stays on the headphones).
            if self.apps.has_active_effect:
                self.apps.restore()
            if self.device.has_active_effect:
                self.device.restore()
            self.route.apply(selected_processes)
            return
        if self.route.has_active_effect:
            self.route.restore()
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

    def apply_levels(self, levels: Mapping[str, float | None]) -> None:
        """Mute some apps and turn others down, each to its own level (the Audio
        mixer tab). None mutes an app; a number (0-100) turns it down to that %.

        With "Keep audio in recordings", muted apps move to the recording output
        as usual; apps that are only turned down stay where they are.
        """
        if not levels:
            self.restore()
            return
        muted = [app for app, level in levels.items() if level is None]
        lowered = {app: level for app, level in levels.items() if level is not None}
        if self.device_mode:
            # The older whole-device mode has one level: mute if anything mutes.
            if self.apps.has_active_effect:
                self.apps.restore()
            if self.route.has_active_effect:
                self.route.restore()
            if muted:
                self.device.mute()
            else:
                self.device.duck(min(lowered.values()))
            return
        if self.device.has_active_effect:
            self.device.restore()
        if self.route_mode and muted:
            self.route.apply(muted)
            # Apps that were turned down (a fade, say) and now move are put back first.
            self.apps.apply_levels(lowered)
            return
        if self.route.has_active_effect:
            self.route.restore()
        self.apps.apply_levels(levels)

    def restore(self) -> None:
        self.apps.restore()
        self.device.restore()
        self.route.restore()

    def restore_process(self, proc_name: str) -> None:
        self.apps.restore_process(proc_name)

    def report(self) -> list[str]:
        """Audio section of "Copy diagnostics": outputs, and every app playing sound
        with its mute, volume and the output Windows sends it to. Read-only."""
        lines = [
            f"  mode: {'route to recording output' if self.route_mode else 'device' if self.device_mode else 'per-app'}",
            f"  GD Quiet effect active: apps={self.apps.has_active_effect} device={self.device.has_active_effect} "
            f"route={self.route.has_active_effect} (routed now: {', '.join(self.route.routed_apps) or 'none'})",
        ]
        outputs = list_output_devices()
        lines.append("  Outputs:")
        with com_scope():
            for dev_id, name, is_default in outputs:
                state = ""
                if is_default:
                    try:
                        vol = _default_output_device().EndpointVolume
                        state = (
                            f" muted={bool(vol.GetMute())} volume={round(float(vol.GetMasterVolumeLevelScalar()) * 100)}%"
                        )
                    except Exception:
                        pass
                lines.append(f"    {'* ' if is_default else '  '}{name}{state}")
            lines.append("  Apps playing sound (name, mute, volume, output):")
            with self.route._lock:
                policy = self.route._get_policy()
            try:
                sessions = AudioUtilities.GetAllSessions()
            except Exception as exc:
                lines.append(f"    (couldn't list: {exc})")
                sessions = []
            seen = 0
            for session in sessions:
                try:
                    if not session.Process:
                        continue
                    name = session.Process.name()
                    pid = int(session.Process.pid)
                    vol = session.SimpleAudioVolume
                    where = "?"
                    if policy is not None:
                        out = policy.get_app_output(pid)
                        if out is None or out == "":
                            where = "default"
                        else:
                            where = next((n for i, n, _d in outputs if i and i in out), "another output")
                    lines.append(
                        f"    {name}: muted={bool(vol.GetMute())} volume={round(float(vol.GetMasterVolume()) * 100)}% "
                        f"output={where}"
                    )
                    seen += 1
                except Exception:
                    continue
            if not seen:
                lines.append("    (none)")
        return lines


# ---- Self-test: does muting the device keep audio in recordings? ----

_LOOPBACK = 0x00020000
_BUFFER_SILENT = 0x2


class _IAudioCaptureClient(comtypes.IUnknown):
    _iid_ = comtypes.GUID("{C8ADBD64-E71E-48A0-A4DE-185C395CD317}")
    _methods_ = [
        comtypes.COMMETHOD(
            [], ctypes.HRESULT, "GetBuffer",
            (["out"], ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)), "ppData"),
            (["out"], ctypes.POINTER(ctypes.c_uint32), "pNumFramesToRead"),
            (["out"], ctypes.POINTER(ctypes.c_uint32), "pdwFlags"),
            (["out"], ctypes.POINTER(ctypes.c_uint64), "pu64DevicePosition"),
            (["out"], ctypes.POINTER(ctypes.c_uint64), "pu64QPCPosition"),
        ),
        comtypes.COMMETHOD([], ctypes.HRESULT, "ReleaseBuffer", (["in"], ctypes.c_uint32, "NumFramesRead")),
        comtypes.COMMETHOD(
            [], ctypes.HRESULT, "GetNextPacketSize",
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


_CHIMES = {
    # GD Quiet's own sounds: two short soft notes. Windows' "Asterisk" / "Default
    # Beep" (MessageBeep) played before, and on many PCs those are its error sounds.
    "best": (784.0, 1175.0),    # up: a new best or a level completed
    "mute": (659.0, 523.0),     # down: apps muted (Play sound chime on audio change)
    "unmute": (523.0, 659.0),   # up: audio back
}


def _write_chime(path: Path, notes: tuple[float, float], amplitude: float = 0.12) -> None:
    rate, note_s = 44100, 0.11
    frames = bytearray()
    for freq in notes:
        total = int(rate * note_s)
        for i in range(total):
            # Quick fade in, longer fade out: a soft "ding", no clicks.
            env = min(1.0, i / 300) * (1.0 - i / total) ** 1.5
            frames += struct.pack("<h", int(32767 * amplitude * env * math.sin(2 * math.pi * freq * i / rate)))
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(bytes(frames))


def play_chime(kind: str) -> None:
    """Play one of GD Quiet's chimes without waiting. Never Windows' error sound:
    with SND_NODEFAULT a missing file plays nothing instead of the default beep."""
    notes = _CHIMES.get(kind)
    if notes is None or os.environ.get("GDQUIET_NO_SOUNDS"):
        return   # (the tests: no sounds on the developer's PC)
    try:
        import tempfile
        import winsound

        path = Path(tempfile.gettempdir()) / f"gdquiet_chime_{kind}.wav"
        if not path.is_file():
            _write_chime(path, notes)
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except Exception:
        pass


def run_route_self_test(route_ctrl: AppRouteController, selected: Iterable[str]) -> tuple[str, str]:
    """Check the recording output on this PC with a real app.

    Moves the muted apps that are playing right now to the recording output for
    a moment and checks they went quiet in the headphones while the recording
    output (what OBS records) still had their sound. Returns (result, message).
    """
    selected_set = {p.lower().strip() for p in selected if p and p.strip()} - EXCLUDED_PROCESSES
    if not route_ctrl.target_id:
        return "unknown", "Pick a recording output first."
    with com_scope():
        target = _output_device_by_id(route_ctrl.target_id, with_properties=True)   # its name
        if target is None:
            return "unknown", "The recording output isn't connected."
        target_name = str(target.FriendlyName or "the recording output")

        def playing_peak() -> float:
            best = 0.0
            end = time.monotonic() + 0.8
            while time.monotonic() < end:
                for s in AudioUtilities.GetAllSessions():
                    try:
                        if s.Process and s.Process.name().lower() in selected_set:
                            best = max(best, _session_peak(s))
                    except Exception:
                        continue
                time.sleep(0.05)
            return best

        if playing_peak() < 0.01:
            return "unknown", "Play something in one of your muted apps (like a YouTube video), then press Test."
    moved: list[str] = []
    try:
        route_ctrl.apply(selected_set)
        time.sleep(0.9)
        route_ctrl.apply(selected_set)
        # Before restore() below, which empties it (read after, it was always empty,
        # so every failure said the apps didn't move).
        moved = route_ctrl.routed_apps
        with com_scope():
            heard = playing_peak()
            recorded = _loopback_peak(_output_device_by_id(route_ctrl.target_id), 1.0)
    finally:
        route_ctrl.restore()
    if recorded > 0.01 and heard < 0.01:
        return "pass", f"Works: muted apps went quiet in your headphones and OBS can record them from {target_name}."
    if recorded > 0.01:
        return "pass", (
            f"Mostly works: OBS can record {target_name}, but an app kept playing in your headphones, "
            "so GD Quiet will mute it the normal way."
        )
    return "fail", (
        f"The apps didn't move to {target_name}, so GD Quiet will mute them the normal way "
        "(they won't be in recordings). Try another recording output."
    ) if not moved else f"Nothing reached {target_name}. Try another recording output."


def run_recording_self_test(device_ctrl: OutputDeviceMuteController, tone_path: Path) -> tuple[str, str]:
    """Check that muting the output device keeps sound in OBS-style recordings.

    Mutes the device, plays a quiet tone and records it the way OBS does. If
    that recording is silent, a short unmuted check tells "muting also
    silences recordings" apart from "couldn't record at all". Returns
    (result, message) with result "pass", "fail" or "unknown".
    """
    import winsound

    # SND_NODEFAULT: if the tone can't be played, silence (not Windows' error sound).
    flags = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
    name = "your output device"
    unmuted_peak = 0.0
    try:
        _write_test_tone(tone_path)
        with com_scope():
            device = _default_output_device(with_properties=True)   # its name, for the message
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

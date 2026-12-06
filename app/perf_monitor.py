"""Processing tab: FPS and lag per level, and ping to Geometry Dash's servers.

FPS comes from Geometry Dash's own frame counter (read-only, like the rest of
game memory reading): cocos2d's director counts every frame it draws. Reading
that counter a few times a second gives the exact frame rate.

Lag is time spent well below the level's usual frame rate: a window counts as
lagging when its FPS is under LAG_RATIO of what the game normally runs at (the
90th percentile of recent readings, e.g. 240 with a 240 FPS cap). Per-level
numbers are kept on this PC only (performance.json): they describe this PC,
so they aren't synced with the levels.

Ping is a timed connection to Geometry Dash's server (www.boomlings.com), off
unless turned on. It has nothing to do with the level being played: GD only
goes online to download levels, leaderboards and so on.
"""

from __future__ import annotations

from collections import deque
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import socket
import struct
import threading
import time
from typing import Any, Callable

from memory_reader import SEARCH_PAUSE_EVERY, GameLevelReader, retry_delay, rtti_vtable, writable_sections

LIBCOCOS = "libcocos2d.dll"
DIRECTOR_CLASSES = ("CCDisplayLinkDirector@cocos2d", "CCDirector@cocos2d")
PING_HOST = "www.boomlings.com"
PING_PORT = 443


# ---------------------------------------------------------------------------
# Finding the frame counter
# ---------------------------------------------------------------------------


def pick_frame_counter(samples: list[tuple[float, bytes]]) -> int | None:
    """Offset of the total-frames counter in a few reads of the director.

    The counter is a 32-bit number that goes up steadily, at the same rate as
    one over the frame time (a float the director keeps next to it). Other
    steadily rising numbers (timers, accumulators) don't match that.
    """
    if len(samples) < 3:
        return None
    t0, t1 = samples[0][0], samples[-1][0]
    if t1 - t0 <= 0.05:
        return None
    last = samples[-1][1]
    size = min(len(raw) for _, raw in samples)
    frame_times = [
        struct.unpack_from("<f", last, off)[0]
        for off in range(0, size - 3, 4)
        if 0.0002 < struct.unpack_from("<f", last, off)[0] < 0.25
    ]
    best: tuple[float, int] | None = None
    for off in range(0, size - 3, 4):
        values = [struct.unpack_from("<I", raw, off)[0] for _, raw in samples]
        steps = [b - a for a, b in zip(values, values[1:])]
        if not all(s > 0 for s in steps):
            continue
        rate = (values[-1] - values[0]) / (t1 - t0)
        if not 5.0 <= rate <= 5000.0:
            continue
        for ft in frame_times:
            miss = abs(rate * ft - 1.0)
            if miss < 0.3 and (best is None or miss < best[0]):
                best = (miss, off)
    return best[1] if best else None


class FrameCounter:
    """Reads cocos2d's total-frames counter from Geometry Dash's director."""

    RETRY_S = 5.0
    SCAN = 0x400

    def __init__(self, process_name: str = "geometrydash.exe", version: str = "auto") -> None:
        self.reader = GameLevelReader(process_name, version)
        self.process_name = self.reader.process_name
        self.version = self.reader.version
        self._director: int | None = None
        self._vtable: int | None = None
        self._offset: int | None = None
        self._failed_at = 0.0
        self._failures = 0   # failed searches in a row while the game was open
        self.message = ""

    def close(self) -> None:
        self.reader.close()
        self._director = self._offset = None

    @property
    def pid(self) -> int | None:
        return self.reader._pid

    def _locate(self) -> bool:
        r = self.reader
        if not r._ensure_process():
            self.message = r.message
            return False
        module = r._module(LIBCOCOS)
        if module is None:
            self.message = "Couldn't find Geometry Dash's engine (libcocos2d.dll)."
            return False
        base, size = module
        image = r._read(base, size) or b""
        if len(image) < size:
            self.message = "Couldn't read Geometry Dash's engine."
            return False
        bits = r.bits or 64
        vtable = next((v for v in (rtti_vtable(image, base, c, bits) for c in DIRECTOR_CLASSES) if v), None)
        if vtable is None:
            self.message = "Couldn't find Geometry Dash's frame counter."
            return False
        layout = r.layout
        director = None
        checked = 0
        for rva, length in writable_sections(image):
            chunk = image[rva:rva + length]
            for (value,) in struct.iter_unpack(layout.ptr_fmt, chunk[: len(chunk) // layout.ptr * layout.ptr]):
                if not (value and value % layout.ptr == 0 and layout.is_user_ptr(value)) or base <= value < base + size:
                    continue
                checked += 1
                if checked % SEARCH_PAUSE_EVERY == 0:
                    time.sleep(0.001)   # let the game have the CPU now and then
                if r._qword(value) == vtable:
                    director = value
                    break
            if director:
                break
        if director is None:
            self.message = "Couldn't find Geometry Dash's frame counter."
            return False
        samples = []
        for i in range(4):
            raw = r._read(director, self.SCAN)
            if not raw:
                return False
            samples.append((time.perf_counter(), raw))
            if i < 3:
                time.sleep(0.08)
        offset = pick_frame_counter(samples)
        if offset is None:
            self.message = "Couldn't find Geometry Dash's frame counter."
            return False
        self._director, self._vtable, self._offset = director, vtable, offset
        self.message = ""
        return True

    def frames(self) -> int | None:
        """The total number of frames drawn so far, or None if it can't be read."""
        if self._director is None:
            if self._failures and time.monotonic() - self._failed_at < retry_delay(self._failures, self.RETRY_S):
                return None
            if not self._locate():
                self._failed_at = time.monotonic()
                # Only a search that ran counts (backing off when the game isn't open
                # would just make it slower to notice once it is).
                self._failures = self._failures + 1 if self.reader._pid is not None else 1
                return None
            self._failures = 0
        director = self._director
        if director is None:
            return None
        r = self.reader
        if not r._ensure_process() or r._qword(director) != self._vtable:
            self._director = None
            self._failed_at = 0.0
            return None
        raw = r._read(director + (self._offset or 0), 4)
        return struct.unpack("<I", raw)[0] if raw and len(raw) == 4 else None


def _foreground_pid() -> int | None:
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value) or None
    except Exception:
        return None


def measure_ping(host: str = PING_HOST, port: int = PING_PORT, timeout: float = 3.0) -> float | None:
    """Milliseconds to open a connection to the server, or None if it can't be reached."""
    try:
        address = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0][4]
        start = time.perf_counter()
        with socket.create_connection((str(address[0]), int(address[1])), timeout=timeout):
            pass
        return round((time.perf_counter() - start) * 1000.0, 1)
    except OSError:
        return None


# ---------------------------------------------------------------------------
# Stats
# ---------------------------------------------------------------------------


class PerformanceStats:
    """FPS history and per-level totals. No threads or game access: easy to test."""

    HISTORY_S = 180.0
    LAG_RATIO = 0.8
    MIN_TARGET_SAMPLES = 20

    def __init__(self, levels: dict[str, dict[str, Any]] | None = None) -> None:
        self.history: deque[tuple[float, float, bool]] = deque()   # (time, fps, in a level)
        self.levels: dict[str, dict[str, Any]] = levels or {}
        self.session = {"seconds": 0.0, "fps_time": 0.0, "lag_seconds": 0.0, "low": None}
        self.current_fps: float | None = None
        self._win_seconds, self._win_fps_time, self._win_low = 0.0, 0.0, None   # for take_window
        self._lagging = False
        self.changed = False

    def target_fps(self) -> float | None:
        """What the game normally runs at: the 90th percentile of recent in-level readings."""
        values = sorted(fps for _t, fps, playing in self.history if playing) or sorted(fps for _t, fps, _p in self.history)
        if len(values) < self.MIN_TARGET_SAMPLES:
            return None
        return values[int(len(values) * 0.9) - 1]

    def add(self, now: float, fps: float, dt: float, level_key: str = "", level_name: str = "",
            in_level: bool = False, counted: bool = True) -> None:
        """One reading. `counted` is False when the game isn't the active window
        (Windows can slow a game in the background; that isn't the level lagging)."""
        self.current_fps = fps
        self.history.append((now, fps, in_level))
        while self.history and now - self.history[0][0] > self.HISTORY_S:
            self.history.popleft()
        if in_level and counted and 0 < dt <= 2.0:
            self._win_seconds += dt
            self._win_fps_time += fps * dt
            self._win_low = fps if self._win_low is None else min(self._win_low, fps)
        if not (in_level and level_key and counted and 0 < dt <= 2.0):
            self._lagging = False
            return
        target = self.target_fps()
        lagging = target is not None and fps < self.LAG_RATIO * target
        level = self.levels.setdefault(
            level_key, {"name": level_name, "seconds": 0.0, "fps_time": 0.0, "lag_seconds": 0.0,
                        "low": None, "spikes": 0, "last_played": 0.0}
        )
        if level_name:
            level["name"] = level_name
        for bucket in (level, self.session):
            bucket["seconds"] += dt
            bucket["fps_time"] += fps * dt
            if lagging:
                bucket["lag_seconds"] += dt
            bucket["low"] = fps if bucket["low"] is None else min(bucket["low"], fps)
        if lagging and not self._lagging:
            level["spikes"] = int(level.get("spikes") or 0) + 1
        level["last_played"] = time.time()
        self._lagging = lagging
        self.changed = True

    def take_window(self) -> tuple[float | None, float | None]:
        """(average, lowest) FPS of the counted in-level readings since the last call."""
        seconds, fps_time, low = self._win_seconds, self._win_fps_time, self._win_low
        self._win_seconds, self._win_fps_time, self._win_low = 0.0, 0.0, None
        if seconds <= 0:
            return None, None
        return round(fps_time / seconds, 1), round(low, 1) if low is not None else None

    @staticmethod
    def summary(bucket: dict[str, Any]) -> dict[str, Any]:
        seconds = float(bucket.get("seconds") or 0.0)
        return {
            "seconds": round(seconds, 1),
            "avg_fps": round(bucket["fps_time"] / seconds, 1) if seconds > 0 else None,
            "low_fps": round(bucket["low"], 1) if isinstance(bucket.get("low"), (int, float)) else None,
            "lag_pct": round(100.0 * bucket["lag_seconds"] / seconds, 2) if seconds > 0 else None,
            "spikes": int(bucket.get("spikes") or 0),
        }

    def snapshot(self, now: float, min_level_s: float = 10.0) -> dict[str, Any]:
        levels = []
        for key, bucket in self.levels.items():
            row = self.summary(bucket)
            if row["seconds"] < min_level_s:
                continue
            levels.append({"key": key, "name": str(bucket.get("name") or key), **row})
        levels.sort(key=lambda r: (r["lag_pct"] or 0.0, r["spikes"]), reverse=True)
        return {
            "current_fps": round(self.current_fps, 1) if self.current_fps is not None else None,
            "target_fps": round(target, 1) if (target := self.target_fps()) is not None else None,
            "history": [[round(t - now, 2), round(fps, 1), playing] for t, fps, playing in self.history],
            "session": self.summary(self.session),
            "levels": levels,
        }

    def reset(self) -> None:
        self.levels = {}
        self.session = {"seconds": 0.0, "fps_time": 0.0, "lag_seconds": 0.0, "low": None}
        self.changed = True


# ---------------------------------------------------------------------------
# Background monitor
# ---------------------------------------------------------------------------


class PerformanceMonitor:
    """Samples the frame counter 4 times a second and, when on, pings GD's server.

    `get_context()` returns {"enabled", "process", "version", "level_key",
    "level_name", "in_level", "ping"} each time.
    """

    SAMPLE_S = 0.25
    SAVE_S = 30.0
    PING_EVERY_S = 30.0
    PING_KEEP = 60

    def __init__(self, state_path: Path, get_context: Callable[[], dict[str, Any]]) -> None:
        self._path = Path(state_path)
        self._get_context = get_context
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.stats = PerformanceStats(self._load())
        self.pings: deque[tuple[float, float | None]] = deque(maxlen=self.PING_KEEP)
        self._counter: FrameCounter | None = None
        self._status = "off"
        self._message = ""
        self._saved_at = time.monotonic()
        self._threads: list[threading.Thread] = []
        self._rescan = False

    def request_rescan(self) -> None:
        """Find the frame counter again on the next sample."""
        self._rescan = True

    def report(self) -> list[str]:
        counter = self._counter
        if counter is None:
            return [f"FPS counter: {self._status} {self._message}".rstrip()]
        director = counter._director
        found = director is not None
        return [
            f"FPS counter: {'found' if found else 'not found'} ({self._status}) {counter.message}".rstrip(),
            f"  director {hex(director) if director is not None else '-'}, frames at +"
            f"{hex(counter._offset) if counter._offset is not None else '-'}",
        ]

    # ---- storage ----

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        levels = data.get("levels") if isinstance(data, dict) else None
        if not isinstance(levels, dict):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for key, value in levels.items():
            if not isinstance(value, dict):
                continue
            try:
                # Totals are added to every sample: a missing or broken one is skipped
                # here instead of failing on every frame.
                entry = dict(value)
                for field in ("seconds", "fps_time", "lag_seconds"):
                    entry[field] = max(0.0, float(value.get(field) or 0.0))
                low = value.get("low")
                entry["low"] = float(low) if isinstance(low, (int, float)) else None
            except (TypeError, ValueError):
                continue
            out[str(key)] = entry
        return out

    def save(self) -> None:
        with self._lock:
            if not self.stats.changed:
                return
            text = json.dumps({"levels": self.stats.levels})   # a snapshot, while the sampler can't change it
            self.stats.changed = False
        try:
            # Its own temp name: two saves at once (the watcher and the UI or shutdown) wrote
            # one ".tmp" together, which could corrupt the file and lose everything in it.
            tmp = self._path.with_name(f"{self._path.name}.{threading.get_ident()}.tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(self._path)
        except Exception:
            with self._lock:
                self.stats.changed = True   # try again at the next save

    # ---- threads ----

    def start(self) -> None:
        for target in (self._sample_loop, self._ping_loop):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()
        self.save()
        if self._counter is not None:
            self._counter.close()

    def _context(self) -> dict[str, Any]:
        try:
            return self._get_context() or {}
        except Exception:
            return {}

    def _sample_loop(self) -> None:
        previous: tuple[int, float] | None = None
        while not self._stop.is_set():
            try:
                previous = self._sample_once(previous)
            except Exception as exc:  # never let the thread die
                previous = None
                self._status, self._message = "error", str(exc)
            if time.monotonic() - self._saved_at >= self.SAVE_S:
                self._saved_at = time.monotonic()
                self.save()
            self._stop.wait(self.SAMPLE_S)

    def _sample_once(self, previous: tuple[int, float] | None) -> tuple[int, float] | None:
        ctx = self._context()
        if not ctx.get("enabled") or os.environ.get("GDQUIET_NO_GAME_ACCESS"):
            if self._counter is not None:
                self._counter.close()
                self._counter = None
            self._status, self._message = "off", ""
            return None
        process, version = str(ctx.get("process") or "geometrydash.exe"), str(ctx.get("version") or "auto")
        if self._rescan and self._counter is not None:
            self._rescan = False
            self._counter.close()
            self._counter = None
        counter = self._counter
        if counter is None or counter.process_name != process.lower() or counter.version != version:
            if counter is not None:
                counter.close()
            counter = self._counter = FrameCounter(process, version)
        frames = counter.frames()
        now = time.perf_counter()
        if frames is None:
            self._status, self._message = "waiting", counter.message or "Waiting for Geometry Dash..."
            with self._lock:
                self.stats.current_fps = None
            return None
        self._status, self._message = "ok", ""
        if previous is not None:
            dt = now - previous[1]
            drawn = (frames - previous[0]) & 0xFFFFFFFF
            if 0 < dt <= 2.0 and drawn < 100_000:
                counted = counter.pid is not None and _foreground_pid() == counter.pid
                with self._lock:
                    # time.monotonic, not the wall clock: Windows setting its clock back
                    # stopped the history being trimmed, and it grew for that long.
                    self.stats.add(
                        time.monotonic(), drawn / dt, dt,
                        str(ctx.get("level_key") or ""), str(ctx.get("level_name") or ""),
                        bool(ctx.get("in_level")), counted,
                    )
        return frames, now

    def _ping_loop(self) -> None:
        while not self._stop.is_set():
            if self._context().get("ping"):
                ms = measure_ping()
                with self._lock:
                    self.pings.append((time.time(), ms))
                self._stop.wait(self.PING_EVERY_S)
            else:
                self._stop.wait(1.0)

    # ---- UI ----

    def snapshot(self, ping_on: bool = False) -> dict[str, Any]:
        now = time.time()   # the pings' clock
        with self._lock:
            data = self.stats.snapshot(time.monotonic())   # the FPS history's clock (see _sample_once)
            pings = list(self.pings)
        good = [ms for _t, ms in pings if ms is not None]
        data.update({
            "status": self._status,
            "message": self._message,
            "ping": {
                "on": bool(ping_on),
                "current_ms": pings[-1][1] if pings else None,
                "avg_ms": round(sum(good) / len(good), 1) if good else None,
                "history": [[round(t - now, 1), ms] for t, ms in pings],
                "host": PING_HOST,
            },
        })
        return data

    def reset(self) -> None:
        with self._lock:
            self.stats.reset()
        self.save()

    def take_lag_window(self) -> tuple[float | None, float | None]:
        """(average FPS, lowest FPS) in levels, with the game active, since the last call."""
        with self._lock:
            return self.stats.take_window()

"""Beta: read the progress % straight from Geometry Dash's memory (read-only).

Geometry Dash keeps the text of its % label (e.g. "58.55%") in memory. Rather
than hard-coding where (which changes with every GD update), this finds it:

1. Scan the game's writable memory for every "NN.NN%" string (skipping huge
   areas like textures).
2. Watch those spots alongside the screen reading (OCR) for a few seconds; the
   one that keeps changing and agrees with the screen is the live label.
3. Lock onto it and read just those bytes every frame: exact and instant.

It never writes to the game. If the spot stops making sense (the level ended,
GD updated) or drifts from the screen, it searches again and OCR covers the gap.
"""

from __future__ import annotations

import ctypes
import re
import threading
import time
from ctypes import wintypes

import psutil

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
MEM_COMMIT = 0x1000
MEM_PRIVATE = 0x20000
PAGE_READWRITE = 0x04
MAX_REGION = 32 * 1024 * 1024

_SCAN_RE = re.compile(rb"(?<![\d.])\d{1,3}(?:\.\d{1,2})?%\x00")
_VALUE_RE = re.compile(rb"(\d{1,3}(?:\.\d{1,2})?)%\x00")


class _MBI(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wintypes.DWORD), ("PartitionId", wintypes.WORD),
        ("RegionSize", ctypes.c_size_t), ("State", wintypes.DWORD),
        ("Protect", wintypes.DWORD), ("Type", wintypes.DWORD),
    ]


def _kernel32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.VirtualQueryEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(_MBI), ctypes.c_size_t]
    k32.VirtualQueryEx.restype = ctypes.c_size_t
    k32.ReadProcessMemory.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)
    ]
    k32.ReadProcessMemory.restype = wintypes.BOOL
    return k32


def parse_label_bytes(raw: bytes) -> float | None:
    match = _VALUE_RE.match(raw)
    if match is None:
        return None
    value = float(match.group(1))
    return value if 0.0 <= value <= 100.0 else None


class MemoryPercentReader:
    """Finds and reads GD's live % label text. Thread-safe; scanning runs in the background."""

    WATCH_SAMPLES = 20          # OCR readings to compare candidates against
    MIN_AGREEMENT = 0.8         # share of samples a candidate must match the screen
    MIN_CHANGES = 4             # ...and it must actually change during the watch
    AGREE_WITHIN = 0.8          # % points (memory runs slightly ahead of the screen)
    RECHECK_DRIFT = 3.0         # locked value this far from the screen counts as wrong
    MAX_BAD_CHECKS = 3
    RESCAN_COOLDOWN_S = 5.0

    def __init__(self, process_name: str = "geometrydash.exe") -> None:
        self.process_name = process_name.lower()
        self._k32 = _kernel32()
        self._lock = threading.Lock()
        self._pid: int | None = None
        self._handle = None
        self._address: int | None = None
        self._hint: tuple[int, int] | None = None  # region where it was last found
        self._candidates: list[int] = []
        self._history: dict[int, list[float | None]] = {}
        self._screen: list[float | None] = []
        self._scanning = False
        self._last_scan_at = 0.0
        self._bad_checks = 0
        self._proc_checked_at = 0.0
        self.status = "idle"   # idle | searching | watching | locked | unavailable
        self.message = ""

    # ---- process access ----

    def _ensure_process(self) -> bool:
        # Listing processes is slow: trust an open handle for a few seconds.
        if self._handle and time.monotonic() - self._proc_checked_at < 5.0:
            return True
        self._proc_checked_at = time.monotonic()
        pid = None
        for proc in psutil.process_iter(["name"]):
            if (proc.info.get("name") or "").lower() == self.process_name:
                pid = proc.pid
                break
        if pid is None:
            self._close()
            self.status, self.message = "unavailable", "Geometry Dash isn't running."
            return False
        if pid != self._pid:
            self._close()
            handle = self._k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
            if not handle:
                self.status, self.message = "unavailable", "Couldn't open Geometry Dash for reading."
                return False
            self._pid, self._handle = pid, handle
        return True

    def _close(self) -> None:
        if self._handle:
            try:
                self._k32.CloseHandle(self._handle)
            except Exception:
                pass
        self._pid = self._handle = None
        self._address = None

    def close(self) -> None:
        with self._lock:
            self._close()

    def _read(self, address: int, size: int) -> bytes | None:
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t()
        if not self._k32.ReadProcessMemory(self._handle, ctypes.c_void_p(address), buf, size, ctypes.byref(got)):
            return None
        return buf.raw[: got.value]

    # ---- scanning ----

    def _regions(self):
        mbi = _MBI()
        address = 0
        while self._k32.VirtualQueryEx(self._handle, ctypes.c_void_p(address), ctypes.byref(mbi), ctypes.sizeof(mbi)):
            base, size = mbi.BaseAddress or 0, mbi.RegionSize
            if (
                mbi.State == MEM_COMMIT and mbi.Type == MEM_PRIVATE and mbi.Protect == PAGE_READWRITE
                and size <= MAX_REGION
            ):
                yield base, size
            address = base + size
            if address >= 0x7FFFFFFFFFFF or size == 0:
                break

    def _scan(self) -> None:
        """Background: collect every "%"-label string, searching last time's region first."""
        found: list[int] = []
        try:
            regions = list(self._regions())
            if self._hint:
                regions.sort(key=lambda r: r != self._hint)
            for base, size in regions:
                data = self._read(base, size)
                if not data:
                    continue
                hits = [base + m.start() for m in _SCAN_RE.finditer(data)]
                if hits:
                    found.extend(hits)
                    if self._hint and (base, size) == self._hint and len(hits) >= 1:
                        # Found strings where the label was last time: try those first.
                        with self._lock:
                            self._candidates = list(hits)
                            self._history = {a: [] for a in hits}
                            self._screen = []
                            self.status = "watching"
            with self._lock:
                if self.status != "locked":
                    self._candidates = found
                    self._history = {a: [] for a in found}
                    self._screen = []
                    self.status = "watching" if found else "searching"
                    self.message = f"Checking {len(found)} spots in Geometry Dash's memory..."
        finally:
            self._scanning = False

    def _start_scan(self) -> None:
        if self._scanning or time.monotonic() - self._last_scan_at < self.RESCAN_COOLDOWN_S:
            return
        self._scanning = True
        self._last_scan_at = time.monotonic()
        self.status, self.message = "searching", "Searching Geometry Dash's memory for the %..."
        threading.Thread(target=self._scan, daemon=True, name="gd-memory-scan").start()

    # ---- public ----

    def read(self) -> float | None:
        """The exact % while locked onto the live label, else None (use OCR)."""
        with self._lock:
            if self._address is None or not self._handle:
                return None
            raw = self._read(self._address, 12)
        value = parse_label_bytes(raw or b"")
        if value is None:
            with self._lock:
                self._address = None
                self.status, self.message = "searching", "Lost the % in memory (level ended?)."
        return value

    @property
    def locked(self) -> bool:
        with self._lock:
            return self._address is not None

    def feed_screen(self, screen_pct: float | None) -> None:
        """Give the reader the latest OCR value: it calibrates and keeps the lock honest."""
        with self._lock:
            if not self._ensure_process():
                return
            if self._address is not None:
                if screen_pct is None:
                    return
                raw = self._read(self._address, 12)
                value = parse_label_bytes(raw or b"")
                if value is None or abs(value - screen_pct) > self.RECHECK_DRIFT:
                    self._bad_checks += 1
                    if self._bad_checks >= self.MAX_BAD_CHECKS:
                        self._address = None
                        self._bad_checks = 0
                        self.status, self.message = "searching", "Memory and screen disagreed; searching again."
                else:
                    self._bad_checks = 0
                return
            if screen_pct is None:
                return
            if self.status == "watching" and self._candidates:
                self._screen.append(screen_pct)
                for address in self._candidates:
                    self._history[address].append(parse_label_bytes(self._read(address, 12) or b""))
                if len(self._screen) >= self.WATCH_SAMPLES:
                    self._pick()
                return
        self._start_scan()

    def _pick(self) -> None:
        best: tuple[float, int] | None = None
        for address, values in self._history.items():
            pairs = [(v, s) for v, s in zip(values, self._screen) if v is not None and s is not None]
            changes = sum(1 for a, b in zip(values, values[1:]) if a is not None and b is not None and a != b)
            if not pairs or changes < self.MIN_CHANGES:
                continue
            agree = sum(1 for v, s in pairs if abs(v - s) <= self.AGREE_WITHIN) / len(pairs)
            if agree >= self.MIN_AGREEMENT and (best is None or agree > best[0]):
                best = (agree, address)
        self._candidates, self._history, self._screen = [], {}, []
        if best is None:
            self.status, self.message = "searching", "Didn't find the % in memory yet; trying again."
            self._last_scan_at = 0.0  # allow an immediate retry
            return
        self._address = best[1]
        self._bad_checks = 0
        for base, size in self._regions():
            if base <= self._address < base + size:
                self._hint = (base, size)
                break
        self.status, self.message = "locked", f"Reading the exact % from memory ({best[0]:.0%} match)."

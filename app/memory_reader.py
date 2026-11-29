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

The level (GameLevelReader) is found by class name, not hard-coded offsets, so
it keeps working after GD updates. GD is built with MSVC, which stores each
class's name (".?AVPlayLayer@@") next to its vtable. From that:
GD's static GameManager pointer -> its PlayLayer (null in menus) -> the
GJGameLevel being played -> its name and level ID.
"""

from __future__ import annotations

import ctypes
import re
import struct
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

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


# ---- level ID and name ----

IMAGE_SCN_MEM_WRITE = 0x80000000
_USER_MIN, _USER_MAX = 0x10000, 0x7FFFFFFFFFFF


def rtti_vtable(image: bytes, image_base: int, class_name: str) -> int | None:
    """Address of `class_name`'s primary vtable in an MSVC x64 image, from its RTTI."""
    tag = f".?AV{class_name}@@".encode() + b"\x00"
    at = image.find(tag)
    if at < 0x10:
        return None
    type_rva = at - 0x10  # TypeDescriptor: vftable ptr, spare ptr, then the name
    pattern = struct.pack("<I", type_rva)
    pos = image.find(pattern)
    while pos >= 0:
        col = pos - 12  # CompleteObjectLocator: signature, offset, cdOffset, typeRVA, hierRVA, selfRVA
        if (
            col >= 0 and col + 24 <= len(image)
            and struct.unpack_from("<I", image, col)[0] == 1
            and struct.unpack_from("<I", image, col + 4)[0] == 0      # the object itself, not a base part
            and struct.unpack_from("<I", image, col + 20)[0] == col   # selfRVA points back at itself
        ):
            meta = image.find(struct.pack("<Q", image_base + col))
            if meta >= 0:
                return image_base + meta + 8
        pos = image.find(pattern, pos + 1)
    return None


def writable_sections(image: bytes) -> list[tuple[int, int]]:
    """(rva, size) of the image's writable sections (.data and friends)."""
    try:
        pe = struct.unpack_from("<I", image, 0x3C)[0]
        if image[pe:pe + 4] != b"PE\x00\x00":
            return []
        count = struct.unpack_from("<H", image, pe + 6)[0]
        opt_size = struct.unpack_from("<H", image, pe + 20)[0]
        table = pe + 24 + opt_size
        out = []
        for i in range(count):
            vsize, rva = struct.unpack_from("<II", image, table + i * 40 + 8)
            flags = struct.unpack_from("<I", image, table + i * 40 + 36)[0]
            if flags & IMAGE_SCN_MEM_WRITE:
                out.append((rva, vsize))
        return out
    except struct.error:
        return []


def parse_gd_string(raw: bytes, read_heap: Any = None) -> str | None:
    """Decode an MSVC std::string (inline buffer or heap pointer, then size, capacity)."""
    if len(raw) < 32:
        return None
    size, cap = struct.unpack_from("<QQ", raw, 16)
    if cap < 15 or size > cap or size > 1 << 22:
        return None
    if cap == 15:
        data = raw[:size]
    else:
        if read_heap is None:
            return None
        ptr = struct.unpack_from("<Q", raw, 0)[0]
        if not _USER_MIN <= ptr <= _USER_MAX:
            return None
        want = min(size, 256)
        data = read_heap(ptr, want) or b""
        if len(data) < want:
            return None
    text = data.decode("utf-8", errors="replace")
    return text if text.isprintable() else None


def find_level_fields(raw: bytes, read_heap: Any = None) -> int | None:
    """Offset of the level name in a GJGameLevel. GD stores the level ID just
    before it as an anti-cheat triple (a, b, id) with a - b == id."""
    for off in range(0x40, len(raw) - 31, 8):
        a, b, level_id = struct.unpack_from("<iii", raw, off - 16)
        if level_id <= 0 or a - b != level_id:
            continue
        name = parse_gd_string(raw[off:off + 32], read_heap)
        if name and name.strip():
            return off
    return None


@dataclass(frozen=True)
class LevelInfo:
    name: str
    level_id: int  # 0 for levels that aren't uploaded (editor levels)


def level_from_raw(raw: bytes, name_offset: int, read_heap: Any = None) -> LevelInfo | None:
    if name_offset < 16 or name_offset + 32 > len(raw):
        return None
    a, b, level_id = struct.unpack_from("<iii", raw, name_offset - 16)
    if a - b != level_id or level_id < 0:
        return None
    name = parse_gd_string(raw[name_offset:name_offset + 32], read_heap)
    if name is None:
        return None
    name = re.sub(r"\s+", " ", name).strip()[:80]
    return LevelInfo(name, level_id) if name or level_id else None


class GameLevelReader:
    """Reads the level being played (name and ID) from Geometry Dash's memory.

    Use it from one thread. read() is a few small reads once everything has
    been found; finding it the first time takes about half a second.
    """

    GM_SCAN = 0x1000       # bytes of GameManager searched for the PlayLayer pointer
    PLAY_SCAN = 0x4000     # bytes of PlayLayer searched for the level pointer
    LEVEL_SCAN = 0x600     # bytes of GJGameLevel searched for the name and ID
    RETRY_S = 5.0

    def __init__(self, process_name: str = "geometrydash.exe") -> None:
        self.process_name = process_name.lower()
        self._k32 = _kernel32()
        self._pid: int | None = None
        self._handle = None
        self._proc_checked_at = 0.0
        self._failed_at = 0.0
        self._forget_layout()
        self.status = "idle"   # idle | unavailable | menu | ok
        self.message = ""

    def _forget_layout(self) -> None:
        self._vt: dict[str, int] = {}
        self._gm_static: int | None = None
        self._play_off: int | None = None
        self._level_off: int | None = None
        self._name_off: int | None = None

    # ---- process access ----

    def _read(self, address: int, size: int) -> bytes | None:
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t()
        if not self._k32.ReadProcessMemory(self._handle, ctypes.c_void_p(address), buf, size, ctypes.byref(got)):
            return None
        return buf.raw[: got.value]

    def _qword(self, address: int) -> int | None:
        raw = self._read(address, 8)
        return struct.unpack("<Q", raw)[0] if raw and len(raw) == 8 else None

    def _is(self, address: int | None, cls: str) -> bool:
        return bool(address) and _USER_MIN <= address <= _USER_MAX and self._qword(address) == self._vt.get(cls)

    def _close(self) -> None:
        if self._handle:
            try:
                self._k32.CloseHandle(self._handle)
            except Exception:
                pass
        self._pid = self._handle = None
        self._forget_layout()

    def close(self) -> None:
        self._close()

    def _ensure_process(self) -> bool:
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

    def _module(self) -> tuple[int, int] | None:
        psapi = ctypes.WinDLL("psapi")
        mods = (ctypes.c_void_p * 1024)()
        needed = wintypes.DWORD()
        if not psapi.EnumProcessModulesEx(self._handle, mods, ctypes.sizeof(mods), ctypes.byref(needed), 3):
            return None
        name = ctypes.create_unicode_buffer(260)
        info = (ctypes.c_void_p * 3)()
        for module in mods[: min(1024, needed.value // ctypes.sizeof(ctypes.c_void_p))]:
            psapi.GetModuleBaseNameW(self._handle, ctypes.c_void_p(module), name, 260)
            if name.value.lower() == self.process_name:
                if psapi.GetModuleInformation(self._handle, ctypes.c_void_p(module), info, ctypes.sizeof(info)):
                    return int(info[0] or 0), int(info[1] or 0)
        return None

    # ---- finding things ----

    def _find_layout(self) -> bool:
        """Find GD's classes and its GameManager pointer. False means try again later."""
        module = self._module()
        if module is None:
            return False
        base, size = module
        image = self._read(base, size) or b""
        if len(image) < size:
            return False
        vt = {cls: rtti_vtable(image, base, cls) for cls in ("GameManager", "PlayLayer", "GJGameLevel")}
        if not all(vt.values()):
            return False
        self._vt = {k: int(v) for k, v in vt.items() if v}
        seen: set[int] = set()
        for rva, length in writable_sections(image):
            chunk = image[rva:rva + length]
            for index, (ptr,) in enumerate(struct.iter_unpack("<Q", chunk[: len(chunk) // 8 * 8])):
                if ptr in seen or ptr % 8 or not _USER_MIN <= ptr <= _USER_MAX or base <= ptr < base + size:
                    continue
                seen.add(ptr)
                if self._qword(ptr) == self._vt["GameManager"]:
                    self._gm_static = base + rva + index * 8
                    return True
        return False

    def _find_pointer(self, owner: int, scan: int, cls: str) -> int | None:
        raw = self._read(owner, scan) or b""
        for off in range(0, len(raw) - 7, 8):
            if self._is(struct.unpack_from("<Q", raw, off)[0], cls):
                return off
        return None

    def read(self) -> LevelInfo | None:
        """The level being played, or None (in menus, or unreadable: see .status)."""
        if not self._ensure_process():
            return None
        if self._gm_static is None:
            if time.monotonic() - self._failed_at < self.RETRY_S:
                return None
            if not self._find_layout():
                self._failed_at = time.monotonic()
                self.status, self.message = "unavailable", "Couldn't find the level in Geometry Dash's memory yet."
                return None
        gm = self._qword(self._gm_static) if self._gm_static is not None else None
        if gm is None or not self._is(gm, "GameManager"):
            self._forget_layout()
            self.status, self.message = "unavailable", "Geometry Dash's memory changed; looking again."
            return None
        if self._play_off is None:
            self._play_off = self._find_pointer(gm, self.GM_SCAN, "PlayLayer")
            if self._play_off is None:
                self.status, self.message = "menu", "Not in a level."
                return None
        play = self._qword(gm + self._play_off)
        if not play:
            self.status, self.message = "menu", "Not in a level."
            return None
        if not self._is(play, "PlayLayer"):
            self._play_off = self._level_off = None
            self.status, self.message = "menu", "Not in a level."
            return None
        if self._level_off is None or not self._is(self._qword(play + self._level_off), "GJGameLevel"):
            self._level_off = self._find_pointer(play, self.PLAY_SCAN, "GJGameLevel")
            if self._level_off is None:
                self.status, self.message = "menu", "Loading the level..."
                return None
        level = self._qword(play + self._level_off) or 0
        raw = self._read(level, self.LEVEL_SCAN) or b""
        if self._name_off is None:
            self._name_off = find_level_fields(raw, self._read)
        info = level_from_raw(raw, self._name_off, self._read) if self._name_off is not None else None
        if info is None:
            self._name_off = None
            self.status, self.message = "unavailable", "Couldn't read this level's name and ID."
            return None
        self.status = "ok"
        self.message = f"Reading {info.name}" + (f" ({info.level_id})" if info.level_id else "") + " from memory."
        return info

"""Beta: read the %, level ID and level name straight from Geometry Dash's memory
(read-only: nothing is ever written to the game, and the screen isn't used).

Everything is found by class name, not hard-coded offsets, so it keeps working
after GD updates. GD is built with MSVC, which stores each class's name
(".?AVPlayLayer@@") next to its vtable. From that:

GD's static GameManager pointer -> its PlayLayer (null in menus)
  -> the GJGameLevel being played -> its name and level ID
  -> the % label the PlayLayer shows (text like "58.55%")

Two builds of the game exist on Windows, and both are supported:
  - 64-bit: GD 2.206 and newer (8-byte pointers, 32-byte std::string,
    RTTI addresses stored as image offsets)
  - 32-bit: GD 2.200-2.205 and 2.113 (4-byte pointers, 24-byte std::string,
    or 28 bytes in older MSVC builds; RTTI addresses stored in full)
Which one is running is detected from the process; the user can also pick
their version in Settings.
"""

from __future__ import annotations

import ctypes
import re
import struct
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, replace
from typing import Any

import psutil

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010

_VALUE_RE = re.compile(rb"(\d{1,3}(?:\.\d{1,3})?)%\x00")

# GD versions the user can pick in Settings ("auto" detects 32/64-bit).
GD_VERSIONS: dict[str, tuple[str, int | None]] = {
    "auto": ("Auto-detect", None),
    "2.206+": ("2.206 or newer (64-bit)", 64),
    "2.200-2.205": ("2.200 to 2.205 (32-bit)", 32),
    "2.113": ("2.113 (32-bit)", 32),
}


def _kernel32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.ReadProcessMemory.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)
    ]
    k32.ReadProcessMemory.restype = wintypes.BOOL
    k32.IsWow64Process.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    k32.IsWow64Process.restype = wintypes.BOOL
    return k32


def parse_label_bytes(raw: bytes) -> float | None:
    match = _VALUE_RE.match(raw)
    if match is None:
        return None
    value = float(match.group(1))
    return value if 0.0 <= value <= 100.0 else None


# ---- memory layouts ----


@dataclass(frozen=True)
class Layout:
    """How pointers and MSVC std::string look in one build of the game."""

    bits: int          # 64 or 32
    string_pad: int    # bytes before the string's buffer (4 in old 32-bit MSVC builds)

    @property
    def ptr(self) -> int:
        return 8 if self.bits == 64 else 4

    @property
    def ptr_fmt(self) -> str:
        return "<Q" if self.bits == 64 else "<I"

    @property
    def string_size(self) -> int:
        # buffer/pointer (16) + size + capacity, plus any leading pad
        return self.string_pad + 16 + 2 * self.ptr

    @property
    def user_max(self) -> int:
        return 0x7FFFFFFFFFFF if self.bits == 64 else 0xFFFEFFFF

    def is_user_ptr(self, value: int) -> bool:
        return _USER_MIN <= value <= self.user_max

    def unpack_ptr(self, raw: bytes, offset: int = 0) -> int:
        return struct.unpack_from(self.ptr_fmt, raw, offset)[0]

    def string_header(self, raw: bytes, offset: int = 0) -> tuple[int, int]:
        """(size, capacity) of the std::string at `offset`."""
        fmt = "<QQ" if self.bits == 64 else "<II"
        return struct.unpack_from(fmt, raw, offset + self.string_pad + 16)


X64 = Layout(64, 0)
X86 = Layout(32, 0)
X86_OLD = Layout(32, 4)   # MSVC 2010's std::string keeps its allocator first

# Layouts to try for each build, most likely first.
_LAYOUTS = {64: (X64,), 32: (X86, X86_OLD)}


# ---- level ID and name ----

IMAGE_SCN_MEM_WRITE = 0x80000000
_USER_MIN, _USER_MAX = 0x10000, 0x7FFFFFFFFFFF


def rtti_vtable(image: bytes, image_base: int, class_name: str, bits: int = 64) -> int | None:
    """Address of `class_name`'s primary vtable in an MSVC image, from its RTTI."""
    tag = f".?AV{class_name}@@".encode() + b"\x00"
    ptr = 8 if bits == 64 else 4
    at = image.find(tag)
    if at < 2 * ptr:
        return None
    type_rva = at - 2 * ptr  # TypeDescriptor: vftable ptr, spare ptr, then the name
    if bits == 64:
        # CompleteObjectLocator: signature 1, offset, cdOffset, typeRVA, hierRVA, selfRVA
        pattern = struct.pack("<I", type_rva)
    else:
        # CompleteObjectLocator: signature 0, offset, cdOffset, pTypeDescriptor, pClassHierarchy
        pattern = struct.pack("<I", image_base + type_rva)
    pos = image.find(pattern)
    while pos >= 0:
        col = pos - 12
        if col >= 0 and col + 20 <= len(image):
            signature, offset = struct.unpack_from("<II", image, col)
            if bits == 64:
                ok = (
                    signature == 1 and offset == 0  # the object itself, not a base part
                    and col + 24 <= len(image)
                    and struct.unpack_from("<I", image, col + 20)[0] == col   # selfRVA points back
                )
            else:
                ok = signature == 0 and offset == 0
            if ok:
                fmt = "<Q" if bits == 64 else "<I"
                meta = image.find(struct.pack(fmt, image_base + col))
                while meta >= 0 and meta % ptr:
                    meta = image.find(struct.pack(fmt, image_base + col), meta + 1)
                if meta >= 0:
                    return image_base + meta + ptr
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


def parse_gd_string(raw: bytes, read_heap: Any = None, layout: Layout = X64) -> str | None:
    """Decode an MSVC std::string (inline buffer or heap pointer, then size, capacity)."""
    if len(raw) < layout.string_size:
        return None
    size, cap = layout.string_header(raw)
    if cap < 15 or size > cap or size > 1 << 22:
        return None
    start = layout.string_pad
    if cap == 15:
        data = raw[start:start + size]
    else:
        if read_heap is None:
            return None
        ptr = layout.unpack_ptr(raw, start)
        if not layout.is_user_ptr(ptr):
            return None
        want = min(size, 256)
        data = read_heap(ptr, want) or b""
        if len(data) < want:
            return None
    text = data.decode("utf-8", errors="replace")
    return text if text.isprintable() else None


def _level_id_at(raw: bytes, offset: int) -> int | None:
    """The level ID from GD's anti-cheat triple (a, b, id) with a - b == id, or None."""
    if offset < 0 or offset + 12 > len(raw):
        return None
    a, b, level_id = struct.unpack_from("<iii", raw, offset)
    return level_id if level_id >= 0 and a - b == level_id else None


def _plausible_level_id(raw: bytes, offset: int) -> bool:
    """A level-ID triple worth checking: a real ID, or ID 0 (a local or editor
    level) whose random part isn't zero, so plain zeroed memory doesn't count."""
    level_id = _level_id_at(raw, offset)
    if level_id is None:
        return False
    return level_id > 0 or struct.unpack_from("<i", raw, offset)[0] != 0


def find_level_layout(raw: bytes, read_heap: Any = None, layout: Layout = X64) -> tuple[int, int] | None:
    """(name offset, ID offset) in a GJGameLevel. GD stores the level ID just
    before the name as an anti-cheat triple (a, b, id) with a - b == id; there
    may be 4 bytes of padding between them."""
    size = layout.string_size
    # GJGameLevel is a CCNode, so its own fields start well past 0x40.
    for off in range(0x40, len(raw) - size + 1, layout.ptr):
        for gap in (4, 0):
            id_off = off - 12 - gap
            if not _plausible_level_id(raw, id_off):
                continue
            name = parse_gd_string(raw[off:off + size], read_heap, layout)
            if name and name.strip():
                return off, id_off
    return None


def find_level_fields(raw: bytes, read_heap: Any = None, layout: Layout = X64) -> int | None:
    """Offset of the level name in a GJGameLevel (see find_level_layout)."""
    found = find_level_layout(raw, read_heap, layout)
    return found[0] if found else None


# Difficulty keys, easiest first (the Levels tab and Settings show DIFFICULTY_NAMES).
DIFFICULTIES = (
    "auto", "easy", "normal", "hard", "harder", "insane",
    "easy_demon", "medium_demon", "hard_demon", "insane_demon", "extreme_demon",
)
DIFFICULTY_NAMES = {
    "auto": "Auto", "easy": "Easy", "normal": "Normal", "hard": "Hard", "harder": "Harder",
    "insane": "Insane", "easy_demon": "Easy Demon", "medium_demon": "Medium Demon",
    "hard_demon": "Hard Demon", "insane_demon": "Insane Demon", "extreme_demon": "Extreme Demon",
    "unrated": "Unrated",
}
# GD's demon tier number -> difficulty (0 is the default "Demon" face: Hard Demon).
_DEMON_TIERS = {0: "hard_demon", 1: "hard_demon", 2: "hard_demon", 3: "easy_demon",
                4: "medium_demon", 5: "insane_demon", 6: "extreme_demon"}
# The official main levels (IDs 1-22) aren't rated by stars the way online levels
# are, so their non-demon difficulty comes from this list.
_MAIN_LEVELS = {
    1: "easy", 2: "easy", 3: "normal", 4: "normal", 5: "hard", 6: "hard", 7: "harder",
    8: "harder", 9: "harder", 10: "insane", 11: "insane", 12: "insane", 13: "insane",
    15: "insane", 16: "insane", 17: "harder", 19: "harder", 21: "insane", 22: "insane",
}


# GD's own demons all show the same plain Demon face in the game, so that face
# says nothing about how hard they are. GD Quiet counts all three as Easy Demons.
_MAIN_DEMONS = {14: "easy_demon", 18: "easy_demon", 20: "easy_demon"}  # Clubstep, ToE 2, Deadlocked

# GD's difficulty faces 1-5 (its GJDifficulty value, and ratingsSum / ratings).
_FACES = {1: "easy", 2: "normal", 3: "hard", 4: "harder", 5: "insane"}


def level_difficulty(
    level_id: int, stars: int, demon: bool, demon_tier: int, auto: bool,
    gd_difficulty: int | None = None, ratings: int = 0, ratings_sum: int = 0,
) -> str:
    """The difficulty key for a level, worked out the way Geometry Dash picks its face.

    - Online levels have ratings: demons use their demon tier, others the
      average rating (ratingsSum / ratings, 0 = no rating yet).
    - GD's own levels (main levels, The Tower) have no ratings; their face is
      stored directly (`gd_difficulty`), where 6 is the plain Demon face that
      GD shows for them, the Hard Demon face. Its three demons (Clubstep,
      Theory of Everything 2, Deadlocked) count as Easy Demons.
    Without those fields (older versions), stars and a list of main levels are used.
    """
    if auto:
        return "auto"
    if ratings <= 0 and level_id in _MAIN_DEMONS and (demon or gd_difficulty == 6):
        return _MAIN_DEMONS[level_id]
    if ratings > 0:
        if demon:
            return _DEMON_TIERS.get(demon_tier, "hard_demon")
        average = ratings_sum // ratings
        if average in _FACES:
            return _FACES[average]
        if stars <= 0:
            return "unrated"
    elif gd_difficulty is not None and 1 <= gd_difficulty <= 6:
        return "hard_demon" if gd_difficulty == 6 else _FACES[gd_difficulty]
    elif gd_difficulty is not None and demon_tier == 0 and not demon and stars <= 0:
        return "unrated"  # a local or editor level
    if demon:
        return _DEMON_TIERS.get(demon_tier, "hard_demon")
    if gd_difficulty is None and 0 < level_id in _MAIN_LEVELS:
        return _MAIN_LEVELS[level_id]
    if stars <= 0:
        return "unrated"
    if stars <= 2:
        return "easy"
    if stars == 3:
        return "normal"
    if stars <= 5:
        return "hard"
    if stars <= 7:
        return "harder"
    return "insane"


def is_demon_difficulty(difficulty: str | None) -> bool:
    return bool(difficulty) and str(difficulty).endswith("_demon")


@dataclass(frozen=True)
class LevelInfo:
    name: str
    level_id: int  # 0 for levels that aren't uploaded (editor levels)
    stars: int | None = None
    difficulty: str | None = None   # a DIFFICULTIES key or "unrated"; None if not found
    # Geometry Dash's own stats for the level (None if they couldn't be found)
    attempts: int | None = None
    best: int | None = None            # normal-mode best %
    practice_best: int | None = None   # practice-mode best %


def _triple_value(raw: bytes, offset: int, low: int, high: int) -> int | None:
    """An anti-cheat triple's value when it's in range and its random part isn't 0."""
    if offset < 0 or offset + 12 > len(raw):
        return None
    a, b, value = struct.unpack_from("<iii", raw, offset)
    if a == 0 or a - b != value or not low <= value <= high:
        return None
    return value


def _meta_at(raw: bytes, offset: int) -> tuple[bool, int, int, bool] | None:
    """(demon, demon tier, stars, auto) when GD's run of difficulty fields starts at `offset`:
    demon (triple, 0/1), demon tier (int 0-6), stars (triple), auto (bool), coins (int 0-3)."""
    demon = _triple_value(raw, offset, 0, 1)
    if demon is None or offset + 36 > len(raw):
        return None
    tier = struct.unpack_from("<i", raw, offset + 12)[0]
    stars = _triple_value(raw, offset + 16, 0, 30)
    auto = raw[offset + 28]
    coins = struct.unpack_from("<i", raw, offset + 32)[0]
    if stars is None or not 0 <= tier <= 6 or auto not in (0, 1) or not 0 <= coins <= 3:
        return None
    return bool(demon), tier, stars, bool(auto)


def _vsr_value(raw: bytes, offset: int, low: int, high: int) -> int | None:
    """Like _triple_value for GD's other order (value, seed, random)."""
    if offset < 0 or offset + 12 > len(raw):
        return None
    value, seed, rand = struct.unpack_from("<iii", raw, offset)
    if rand == 0 or rand - seed != value or not low <= value <= high:
        return None
    return value


_BIG = 2_000_000_000


def find_face_field(raw: bytes, after: int = 0x40) -> int | None:
    """Offset of GD's own difficulty face (GJDifficulty): it follows the
    user ID and account ID triples and comes before the object count triple."""
    for off in range(max(0x40, after) + 24, len(raw) - 44, 4):
        if not 0 <= struct.unpack_from("<i", raw, off)[0] <= 10:
            continue
        if (
            _triple_value(raw, off - 24, 0, _BIG) is not None
            and _triple_value(raw, off - 12, 0, _BIG) is not None
            and _triple_value(raw, off + 20, 0, _BIG) is not None
        ):
            return off
    return None


def _face_at(raw: bytes, offset: int) -> tuple[int, int, int] | None:
    """(GJDifficulty, ratings, ratingsSum) at a face field found by find_face_field."""
    if offset + 44 > len(raw):
        return None
    face = struct.unpack_from("<i", raw, offset)[0]
    ratings, ratings_sum = struct.unpack_from("<ii", raw, offset + 36)
    if not 0 <= face <= 10 or not 0 <= ratings <= 1_000_000 or not 0 <= ratings_sum <= 100_000_000:
        return None
    return face, ratings, ratings_sum


def find_stats_block(raw: bytes, after: int = 0x40) -> int | None:
    """Offset of GD's normal-mode best % in a GJGameLevel. Around it: attempts,
    jumps, clicks and attempt time (triples) before it, the orb and second
    best-% triples after it, then the practice best %."""
    for off in range(max(0x40, after) + 56, len(raw) - 40, 4):
        if _vsr_value(raw, off, 0, 100) is None:
            continue
        if (
            _triple_value(raw, off + 12, 0, 100) is not None
            and _triple_value(raw, off + 24, 0, 100) is not None
            and all(_triple_value(raw, off - back, 0, _BIG) is not None for back in (56, 44, 32, 20))
        ):
            return off
    return None


def _stats_at(raw: bytes, offset: int) -> tuple[int, int, int] | None:
    """(attempts, normal best %, practice best %) at a block found by find_stats_block."""
    best = _vsr_value(raw, offset, 0, 100)
    attempts = _triple_value(raw, offset - 56, 0, _BIG)
    if best is None or attempts is None or offset + 40 > len(raw):
        return None
    practice = struct.unpack_from("<i", raw, offset + 36)[0]
    return attempts, best, practice if 0 <= practice <= 100 else 0


def find_level_meta(raw: bytes, after: int = 0x40) -> int | None:
    """Offset of a GJGameLevel's difficulty fields (they come after the name)."""
    for off in range(max(0x40, after), len(raw) - 35, 4):
        if _meta_at(raw, off) is not None:
            return off
    return None


def level_from_raw(
    raw: bytes, name_offset: int, read_heap: Any = None, layout: Layout = X64, id_offset: int | None = None
) -> LevelInfo | None:
    id_offset = name_offset - 16 if id_offset is None else id_offset
    if name_offset + layout.string_size > len(raw):
        return None
    level_id = _level_id_at(raw, id_offset)
    if level_id is None:
        return None
    name = parse_gd_string(raw[name_offset:name_offset + layout.string_size], read_heap, layout)
    if name is None:
        return None
    name = re.sub(r"\s+", " ", name).strip()[:80]
    return LevelInfo(name, level_id) if name or level_id else None


# Finding GameManager means reading the whole game exe and checking every pointer in
# its data section: hundreds of thousands of reads, seconds of CPU. Every reader of
# the same game (the % reader, the level reader) shares what one of them found, and
# only one searches at a time, so it's done once instead of once per reader.
_SEARCH_LOCK = threading.Lock()
_FOUND_LAYOUTS: dict[tuple[int, int], tuple[dict[str, int], int]] = {}   # (pid, exe base) -> (vtables, GM static)

RETRY_MAX_S = 60.0
SEARCH_PAUSE_EVERY = 4096   # reads between short pauses during a big search


def retry_delay(failures: int, first: float = 5.0) -> float:
    """How long to wait before searching again after `failures` failed searches in a
    row: 5 s, 10 s, 20 s, 40 s, then once a minute. Searching every 5 s forever (an
    unsupported Geometry Dash, say) kept a CPU core busy and lagged the game."""
    return min(RETRY_MAX_S, first * (2 ** max(0, min(failures, 8) - 1)))


def forget_found_layouts() -> None:
    """"Search again": the next search starts from scratch."""
    with _SEARCH_LOCK:
        _FOUND_LAYOUTS.clear()


class GameLevelReader:
    """Reads the level being played (name and ID) from Geometry Dash's memory.

    Use it from one thread. read() is a few small reads once everything has
    been found; finding it the first time takes about half a second.
    """

    GM_SCAN = 0x1000       # bytes of GameManager searched for the PlayLayer pointer
    PLAY_SCAN = 0x4000     # bytes of PlayLayer searched for the level pointer
    LEVEL_SCAN = 0x600     # bytes of GJGameLevel searched for the name and ID
    RETRY_S = 5.0
    PLAY_SEARCH_S = 0.2    # in the menus, look for a PlayLayer this often (not every frame)

    def __init__(self, process_name: str = "geometrydash.exe", version: str = "auto") -> None:
        self.process_name = process_name.lower()
        self.version = version if version in GD_VERSIONS else "auto"
        self._k32 = _kernel32()
        self._pid: int | None = None
        self._handle = None
        self._proc_checked_at = 0.0
        self._failed_at = 0.0
        self._failures = 0   # failed searches in a row (see retry_delay)
        self.layout = X64
        self._layouts: tuple[Layout, ...] = (X64,)
        self.bits: int | None = None   # 32 or 64 once the game is open
        self._forget_layout()
        self.status = "idle"   # idle | unavailable | menu | ok
        self.message = ""
        # True while a level is open, False when Geometry Dash has no PlayLayer
        # (you're in the menus), None when that can't be told (game not read).
        # False is certain, so muting can end the moment you leave a level.
        self.in_level: bool | None = None

    def _forget_layout(self) -> None:
        self._vt: dict[str, int] = {}
        self._gm_static: int | None = None
        self._play_off: int | None = None
        self._level_off: int | None = None
        self._name_off: int | None = None
        self._id_off: int | None = None
        self._meta_off: int | None = None
        self._face_off: int | None = None
        self._stats_off: int | None = None
        self._label: tuple[int, int] | None = None   # (PlayLayer offset, string offset) of the % label
        self._label_search_at = 0.0
        self._label_misses = 0            # failed % label searches in a row, in this level
        self._label_play: int | None = None   # the PlayLayer those searches were in
        self._play_search_at = 0.0

    # ---- process access ----

    def _read(self, address: int, size: int) -> bytes | None:
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t()
        if not self._k32.ReadProcessMemory(self._handle, ctypes.c_void_p(address), buf, size, ctypes.byref(got)):
            return None
        return buf.raw[: got.value]

    def _qword(self, address: int) -> int | None:
        """A pointer-sized value (8 bytes in 64-bit GD, 4 in 32-bit GD)."""
        size = self.layout.ptr
        raw = self._read(address, size)
        return self.layout.unpack_ptr(raw) if raw and len(raw) == size else None

    def _is(self, address: int | None, cls: str) -> bool:
        return bool(address) and self.layout.is_user_ptr(address) and self._qword(address) == self._vt.get(cls)

    def _close(self) -> None:
        if self._handle:
            try:
                self._k32.CloseHandle(self._handle)
            except Exception:
                pass
        self._pid = self._handle = None
        self.bits = None
        self._failures = 0
        self._forget_layout()

    def close(self) -> None:
        self._close()

    def _process_bits(self) -> int:
        """32 for a 32-bit Geometry Dash (2.205 and older), else 64."""
        wow64 = wintypes.BOOL(False)
        try:
            if self._k32.IsWow64Process(self._handle, ctypes.byref(wow64)) and wow64.value:
                return 32
        except Exception:
            pass
        return 64

    def _ensure_process(self) -> bool:
        if self._handle and time.monotonic() - self._proc_checked_at < 5.0:
            return self.bits is not None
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
            bits = self._process_bits()
            wanted = GD_VERSIONS[self.version][1]
            if wanted is not None and wanted != bits:
                picked = GD_VERSIONS[self.version][0]
                self.status, self.message = "unavailable", (
                    f"You picked GD {picked}, but the Geometry Dash running is {bits}-bit. "
                    "Pick your version (or Auto-detect) in Settings."
                )
                return False
            self.bits = bits
            self._layouts = _LAYOUTS[bits]
            self.layout = self._layouts[0]
        return self.bits is not None

    def _module(self, module_name: str | None = None) -> tuple[int, int] | None:
        """(base, size) of the game's exe, or of another module it loaded (e.g. libcocos2d.dll)."""
        wanted = (module_name or self.process_name).lower()
        psapi = ctypes.WinDLL("psapi")
        mods = (ctypes.c_void_p * 1024)()
        needed = wintypes.DWORD()
        if not psapi.EnumProcessModulesEx(self._handle, mods, ctypes.sizeof(mods), ctypes.byref(needed), 3):
            return None
        name = ctypes.create_unicode_buffer(260)
        info = (ctypes.c_void_p * 3)()
        for module in mods[: min(1024, needed.value // ctypes.sizeof(ctypes.c_void_p))]:
            psapi.GetModuleBaseNameW(self._handle, ctypes.c_void_p(module), name, 260)
            if name.value.lower() == wanted:
                if psapi.GetModuleInformation(self._handle, ctypes.c_void_p(module), info, ctypes.sizeof(info)):
                    # MODULEINFO: base pointer, then a 32-bit SizeOfImage.
                    return int(info[0] or 0), int(info[1] or 0) & 0xFFFFFFFF
        return None

    # ---- finding things ----

    def _find_layout(self) -> bool:
        """Find GD's classes and its GameManager pointer. False means try again later."""
        module = self._module()
        if module is None:
            return False
        base, size = module
        key = (int(self._pid or 0), base)
        with _SEARCH_LOCK:   # another reader searching: wait for it and use what it found
            found = _FOUND_LAYOUTS.get(key)
            if found is not None:
                vt, gm_static = found
                # gm_static holds the GameManager's address; the object starts with its vtable.
                gm = self._qword(gm_static)
                if gm and self.layout.is_user_ptr(gm) and self._qword(gm) == vt.get("GameManager"):
                    self._vt, self._gm_static = dict(vt), gm_static
                    return True
                _FOUND_LAYOUTS.pop(key, None)   # the game moved things: search again
            if not self._search_layout(base, size):
                return False
            if self._gm_static is not None:
                _FOUND_LAYOUTS[key] = (dict(self._vt), self._gm_static)
            return True

    def _search_layout(self, base: int, size: int) -> bool:
        image = self._read(base, size) or b""
        if len(image) < size:
            return False
        bits = self.bits or 64
        vt = {cls: rtti_vtable(image, base, cls, bits) for cls in ("GameManager", "PlayLayer", "GJGameLevel")}
        if not all(vt.values()):
            return False
        self._vt = {k: int(v) for k, v in vt.items() if v}
        ptr, fmt = self.layout.ptr, self.layout.ptr_fmt
        seen: set[int] = set()
        for rva, length in writable_sections(image):
            chunk = image[rva:rva + length]
            for index, (value,) in enumerate(struct.iter_unpack(fmt, chunk[: len(chunk) // ptr * ptr])):
                if value in seen or value % ptr or not self.layout.is_user_ptr(value) or base <= value < base + size:
                    continue
                seen.add(value)
                if len(seen) % SEARCH_PAUSE_EVERY == 0:
                    time.sleep(0.001)   # let the game have the CPU now and then
                if self._qword(value) == self._vt["GameManager"]:
                    self._gm_static = base + rva + index * ptr
                    return True
        return False

    def _find_pointer(self, owner: int, scan: int, cls: str) -> int | None:
        raw = self._read(owner, scan) or b""
        ptr = self.layout.ptr
        for off in range(0, len(raw) - ptr + 1, ptr):
            if self._is(self.layout.unpack_ptr(raw, off), cls):
                return off
        return None

    def _play_layer(self) -> int | None:
        """The PlayLayer while a level is open, else None (.status says why)."""
        self.in_level = None
        if not self._ensure_process():
            return None
        if self._gm_static is None:
            if self._failures and time.monotonic() - self._failed_at < retry_delay(self._failures, self.RETRY_S):
                return None
            if not self._find_layout():
                self._failed_at = time.monotonic()
                self._failures += 1
                self.status, self.message = "unavailable", "Couldn't find the level in Geometry Dash's memory yet."
                return None
            self._failures = 0
        gm = self._qword(self._gm_static) if self._gm_static is not None else None
        if gm is None or not self._is(gm, "GameManager"):
            self._forget_layout()
            self.status, self.message = "unavailable", "Geometry Dash's memory changed; looking again."
            return None
        if self._play_off is None:
            # Until a level has been opened this means searching GameManager
            # (hundreds of reads), so in the menus only do it a few times a second.
            now = time.monotonic()
            if now - self._play_search_at >= self.PLAY_SEARCH_S:
                self._play_search_at = now
                self._play_off = self._find_pointer(gm, self.GM_SCAN, "PlayLayer")
            if self._play_off is None:
                self.in_level = False
                self.status, self.message = "menu", "Not in a level."
                return None
        play = self._qword(gm + self._play_off)
        if not play:
            self.in_level = False
            self.status, self.message = "menu", "Not in a level."
            return None
        if not self._is(play, "PlayLayer"):
            self._play_off = self._level_off = self._label = None
            self.in_level = False
            self.status, self.message = "menu", "Not in a level."
            return None
        self.in_level = True
        return play

    def _find_level_fields(self, raw: bytes) -> tuple[int, int] | None:
        """Find the name and ID, trying each string layout this build might use."""
        for layout in self._layouts:
            found = find_level_layout(raw, self._read, layout)
            if found is not None:
                self.layout = layout
                return found
        return None

    def read(self) -> LevelInfo | None:
        """The level being played, or None (in menus, or unreadable: see .status)."""
        play = self._play_layer()
        if play is None:
            return None
        if self._level_off is None or not self._is(self._qword(play + self._level_off), "GJGameLevel"):
            self._level_off = self._find_pointer(play, self.PLAY_SCAN, "GJGameLevel")
            if self._level_off is None:
                self.status, self.message = "menu", "Loading the level..."
                return None
        level = self._qword(play + self._level_off) or 0
        raw = self._read(level, self.LEVEL_SCAN) or b""
        if self._name_off is None:
            found = self._find_level_fields(raw)
            if found is not None:
                self._name_off, self._id_off = found
        info = (
            level_from_raw(raw, self._name_off, self._read, self.layout, self._id_off)
            if self._name_off is not None
            else None
        )
        if info is None:
            self._name_off = self._id_off = None
            self.status, self.message = "unavailable", "Couldn't read this level's name and ID."
            return None
        info = self._with_details(info, raw)
        self.status = "ok"
        self.message = f"Reading {info.name}" + (f" ({info.level_id})" if info.level_id else "") + " from memory."
        return info

    def _with_details(self, info: LevelInfo, raw: bytes) -> LevelInfo:
        """Add the stars, difficulty and GD's own stats, where their fields can be found.

        Each field set is found once by its pattern (after the name), then read
        at the same spot; if a read stops matching, it's searched for again.
        """
        after = (self._name_off or 0) + self.layout.string_size
        meta = _meta_at(raw, self._meta_off) if self._meta_off is not None else None
        if meta is None:
            self._meta_off = find_level_meta(raw, after)
            meta = _meta_at(raw, self._meta_off) if self._meta_off is not None else None
        face = _face_at(raw, self._face_off) if self._face_off is not None else None
        if face is None:
            self._face_off = find_face_field(raw, after)
            face = _face_at(raw, self._face_off) if self._face_off is not None else None
        stats = _stats_at(raw, self._stats_off) if self._stats_off is not None else None
        if stats is None:
            self._stats_off = find_stats_block(raw, after)
            stats = _stats_at(raw, self._stats_off) if self._stats_off is not None else None
        if stats is not None:
            info = replace(info, attempts=stats[0], best=stats[1], practice_best=stats[2])
        if meta is None:
            return info
        demon, tier, stars, auto = meta
        gd_face, ratings, ratings_sum = face if face is not None else (None, 0, 0)
        difficulty = level_difficulty(info.level_id, stars, demon, tier, auto, gd_face, ratings, ratings_sum)
        return replace(info, stars=stars, difficulty=difficulty)

    # Kept for older callers and tests.
    _with_difficulty = _with_details

    # ---- percentage ----

    LABEL_OBJ_SCAN = 0x800   # bytes of each PlayLayer child searched for the % text
    LABEL_RETRY_S = 1.0
    # A search costs about 0.1 s of CPU. When it keeps failing in the same level (the
    # most common reason: "Show Percentage" is off in Geometry Dash) it waits longer
    # each time, up to this, instead of searching every second for the whole level.
    LABEL_RETRY_MAX_S = 10.0

    def _label_text(self, play: int, label: tuple[int, int]) -> float | None:
        obj = self._qword(play + label[0])
        if not obj or not self.layout.is_user_ptr(obj):
            return None
        raw = self._read(obj + label[1], self.layout.string_size) or b""
        text = parse_gd_string(raw, self._read, self.layout)
        return parse_label_bytes(text.encode() + b"\x00") if text else None

    def _find_label(self, play: int) -> tuple[int, int] | None:
        """The PlayLayer's % label: a child object holding text like "58.55%"."""
        raw = self._read(play, self.PLAY_SCAN) or b""
        for layout in self._layouts:
            ptr, size = layout.ptr, layout.string_size
            for off in range(0, len(raw) - ptr + 1, ptr):
                obj = layout.unpack_ptr(raw, off)
                if not layout.is_user_ptr(obj) or obj % ptr:
                    continue
                data = self._read(obj, self.LABEL_OBJ_SCAN) or b""
                for soff in range(0, len(data) - size + 1, ptr):
                    length, cap = layout.string_header(data, soff)
                    if not (2 <= length <= 8 and cap >= 15 and length <= cap):
                        continue
                    text = parse_gd_string(data[soff:soff + size], self._read, layout)
                    if text and parse_label_bytes(text.encode() + b"\x00") is not None:
                        self.layout = layout
                        return off, soff
        return None

    def read_percent(self) -> float | None:
        """The exact % shown in the level, or None (in menus, or unreadable: see .status)."""
        play = self._play_layer()
        if play is None:
            return None
        value = self._label_text(play, self._label) if self._label else None
        if value is None:
            if play != self._label_play:   # a new level: search straight away again
                self._label_play, self._label_misses = play, 0
            # Every second for the first few tries (the label can show up a moment after
            # the level loads), then 2, 4, 8, 10 s.
            wait = min(self.LABEL_RETRY_MAX_S, self.LABEL_RETRY_S * (2 ** max(0, self._label_misses - 3)))
            if self._label_misses and time.monotonic() - self._label_search_at < wait:
                self.status, self.message = "menu", "Waiting for the % to show up..."
                return None
            self._label_search_at = time.monotonic()
            self._label = self._find_label(play)
            value = self._label_text(play, self._label) if self._label else None
            if value is None:
                self._label_misses += 1
                self.status, self.message = "menu", "Waiting for the % to show up..."
                return None
            self._label_misses = 0
        self.status, self.message = "ok", f"Reading the exact % from memory ({value:g}%)."
        return value

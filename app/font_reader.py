"""Read the progress % by matching character shapes instead of guessing with OCR.

Windows OCR sometimes reads GD's outlined digits wrong (7 as 1) or drops the
decimal point. This reader compares each character on screen with known shapes:

1. Seed shapes from Geometry Dash's own font (bigFont / Pusab), loaded at
   runtime from the player's GD install, so GD Quiet never ships RobTop's font.
2. Learned shapes from the player's own screen. Mods, texture packs and Eclipse
   can change the % font, so whenever OCR reads the % and the value continues
   smoothly from the previous frame (so it's almost certainly right), the shape
   of each character is saved. Learned shapes match the real font, size and
   outline exactly and take over from the seed shapes.

It only answers when every character matches confidently and the result is a
valid percentage; otherwise it returns None and the caller uses OCR instead.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

GLYPHS = "0123456789.%"
_NORM_W, _NORM_H = 24, 30
_FONT_FILES = ("bigFont-uhd", "bigFont-hd", "bigFont")
_PERCENT_TEXT_RE = re.compile(r"^(\d{1,3})(?:\.(\d{1,2}))?%$")
_FILL_LUM = 200
_FILL_ALPHA = 200


def _normalise(mask: Image.Image) -> Image.Image:
    return mask.resize((_NORM_W, _NORM_H), Image.Resampling.BILINEAR)


def _agreement(a: Image.Image, b: Image.Image) -> float:
    """1.0 for identical masks, lower the more pixels differ."""
    return 1.0 - ImageStat.Stat(ImageChops.difference(a, b)).mean[0] / 255.0


@dataclass
class _Shape:
    mask: Image.Image   # normalised 'L' mask, 255 = character fill
    aspect: float       # width / height of the fill
    rel_height: float   # fill height / digit height


@dataclass
class _Piece:
    x0: int
    x1: int
    y0: int
    y1: int
    mask: Image.Image   # cropped fill mask (not normalised)

    @property
    def height(self) -> int:
        return self.y1 - self.y0


@dataclass
class FontPercentReader:
    seeds: dict[str, _Shape] = field(default_factory=dict)
    learned: dict[str, list[_Shape]] = field(default_factory=dict)

    MAX_LEARNED = 6         # examples kept per character
    MIN_SEED_SCORE = 0.80   # a seed (GD font) match must be at least this good
    MIN_LEARNED_SCORE = 0.86
    MIN_MARGIN = 0.03       # ...and beat the next-best character by this much

    def __post_init__(self) -> None:
        self._lock = threading.Lock()

    # ---- loading the GD font ----

    @classmethod
    def from_font_files(cls, fnt_path: Path, png_path: Path) -> "FontPercentReader":
        reader = cls()
        try:
            atlas = Image.open(png_path).convert("RGBA")
            chars: dict[str, dict[str, int]] = {}
            for line in fnt_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("char id="):
                    fields = {k: int(v) for k, v in re.findall(r"(\w+)=(-?\d+)", line)}
                    if chr(fields["id"]) in GLYPHS:
                        chars[chr(fields["id"])] = fields
            masks: dict[str, Image.Image] = {}
            for ch, f in chars.items():
                glyph = atlas.crop((f["x"], f["y"], f["x"] + f["width"], f["y"] + f["height"]))
                lum = glyph.convert("L").point([255 if v > _FILL_LUM else 0 for v in range(256)])
                alpha = glyph.getchannel("A").point([255 if v > _FILL_ALPHA else 0 for v in range(256)])
                fill = ImageChops.multiply(lum, alpha)
                box = fill.getbbox()
                if box:
                    masks[ch] = fill.crop(box)
            digits = [masks[d].height for d in "0123456789" if d in masks]
            digit_h = sum(digits) / len(digits) if digits else 1.0
            reader.seeds = {
                ch: _Shape(_normalise(m), m.width / max(1, m.height), m.height / digit_h) for ch, m in masks.items()
            }
        except Exception:
            reader.seeds = {}
        return reader

    @classmethod
    def from_game_folder(cls, game_dir: Path | None) -> "FontPercentReader":
        if game_dir is not None:
            resources = game_dir / "Resources"
            for name in _FONT_FILES:
                fnt, png = resources / f"{name}.fnt", resources / f"{name}.png"
                if fnt.is_file() and png.is_file():
                    reader = cls.from_font_files(fnt, png)
                    if reader.seeds:
                        return reader
        return cls()

    # ---- segmenting the screen ----

    @staticmethod
    def _pieces(ink: Image.Image) -> list[_Piece]:
        """Split the text into characters by gaps between their fills."""
        binary = ink.point([255 if v < 128 else 0 for v in range(256)])  # 255 = text fill
        columns = binary.resize((binary.width, 1), Image.Resampling.BOX).tobytes()
        spans: list[tuple[int, int]] = []
        start = None
        for x, v in enumerate(columns):
            if v > 0 and start is None:
                start = x
            elif v == 0 and start is not None:
                spans.append((start, x))
                start = None
        if start is not None:
            spans.append((start, binary.width))
        pieces = []
        for x0, x1 in spans:
            column = binary.crop((x0, 0, x1, binary.height))
            box = column.getbbox()
            if box is None:
                continue
            mask = column.crop((0, box[1], x1 - x0, box[3]))
            if mask.width * mask.height >= 6:
                pieces.append(_Piece(x0, x1, box[1], box[3], mask))
        return pieces

    @staticmethod
    def _number_run(pieces: list[_Piece]) -> tuple[list[_Piece], float]:
        """The right-most run of text-like pieces (the % reading) and the digit height."""
        texty = [p for p in pieces if p.mask.width <= 2.6 * max(p.height, 1)]
        if not texty:
            return [], 0.0
        tallest = max(p.height for p in texty)
        tall = sorted(p.height for p in texty if p.height >= 0.5 * tallest)
        digit_h = float(tall[len(tall) // 2])
        texty = [p for p in texty if p.height <= 1.6 * digit_h]
        run: list[_Piece] = []
        for p in reversed(texty):
            if run and run[-1].x0 - p.x1 > 0.9 * digit_h:
                break
            if run and p.height >= 0.5 * digit_h and abs(p.y1 - run[-1].y1) > 0.35 * digit_h:
                break  # not on the same baseline
            run.append(p)
        run.reverse()
        return run, digit_h

    # ---- matching ----

    def _classify(self, piece: _Piece, digit_h: float) -> tuple[str, float, float, bool]:
        """(char, score, margin over the next-best char, matched a learned shape)."""
        norm = _normalise(piece.mask)
        aspect = piece.mask.width / max(1, piece.mask.height)
        rel_h = piece.height / max(1.0, digit_h)
        per_char: dict[str, tuple[float, bool]] = {}
        with self._lock:
            learned = {ch: list(shapes) for ch, shapes in self.learned.items() if shapes}
        for ch in GLYPHS:
            shapes = learned.get(ch)
            from_learned = bool(shapes)
            if not shapes:
                seed = self.seeds.get(ch)
                if seed is None:
                    continue
                shapes = [seed]
            best = max(
                _agreement(norm, s.mask)
                - 0.25 * abs(aspect - s.aspect) / max(s.aspect, 0.3)
                - 0.5 * abs(rel_h - s.rel_height)
                for s in shapes
            )
            per_char[ch] = (best, from_learned)
        if len(per_char) < 2:
            return "", 0.0, 0.0, False
        ranked = sorted(per_char.items(), key=lambda kv: kv[1][0], reverse=True)
        ch, (score, from_learned) = ranked[0]
        score2 = ranked[1][1][0]
        return ch, score, score - score2, from_learned

    def read(self, ink: Image.Image) -> tuple[str, tuple[int, int, int, int]] | None:
        """Read "12.34%" from an ink image (dark text on white, as made by
        screen_reader._extract_ink). Returns (text, bbox) or None when unsure."""
        if ink.width < 8 or ink.height < 6 or not (self.seeds or self.learned):
            return None
        run, digit_h = self._number_run(self._pieces(ink))
        if len(run) < 2 or digit_h < 6:
            return None
        chars = []
        for piece in run:
            ch, score, margin, from_learned = self._classify(piece, digit_h)
            floor = self.MIN_LEARNED_SCORE if from_learned else self.MIN_SEED_SCORE
            if not ch or score < floor or margin < self.MIN_MARGIN:
                return None
            chars.append(ch)
        text = "".join(chars)
        if _PERCENT_TEXT_RE.match(text) is None or float(text[:-1]) > 100.0:
            return None
        bbox = (min(p.x0 for p in run), min(p.y0 for p in run), max(p.x1 for p in run), max(p.y1 for p in run))
        return text, bbox

    # ---- learning the on-screen font ----

    def learn(self, ink: Image.Image, text: str) -> bool:
        """Save the on-screen shape of each character of a reading known to be right."""
        if _PERCENT_TEXT_RE.match(text) is None:
            return False
        run, digit_h = self._number_run(self._pieces(ink))
        if len(run) != len(text) or digit_h < 6:
            return False
        with self._lock:
            for piece, ch in zip(run, text):
                shapes = self.learned.setdefault(ch, [])
                shapes.append(
                    _Shape(_normalise(piece.mask), piece.mask.width / max(1, piece.mask.height), piece.height / digit_h)
                )
                del shapes[: -self.MAX_LEARNED]
        return True

    def forget_learned(self) -> None:
        with self._lock:
            self.learned = {}

    @property
    def learned_chars(self) -> str:
        with self._lock:
            return "".join(ch for ch in GLYPHS if self.learned.get(ch))


# ---- finding the game's font ----

_cache_lock = threading.Lock()
_seed_cache: dict[str, FontPercentReader] = {}


def game_folder_for_process(process_name: str) -> Path | None:
    try:
        import psutil

        target = (process_name or "").strip().lower()
        for proc in psutil.process_iter(["name", "exe"]):
            if (proc.info.get("name") or "").lower() == target and proc.info.get("exe"):
                return Path(proc.info["exe"]).parent
    except Exception:
        pass
    return None


def reader_for_process(process_name: str) -> FontPercentReader:
    """A fresh reader seeded from the running game's font (seed shapes are cached)."""
    folder = game_folder_for_process(process_name)
    key = str(folder) if folder else ""
    with _cache_lock:
        if key not in _seed_cache:
            _seed_cache[key] = FontPercentReader.from_game_folder(folder)
        seeded = _seed_cache[key]
    return FontPercentReader(seeds=dict(seeded.seeds))

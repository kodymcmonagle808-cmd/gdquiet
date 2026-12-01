from __future__ import annotations

import random
import sys
import tempfile
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access)
from _helpers import some  # noqa: E402

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

import font_reader as fr  # noqa: E402
import screen_reader as sr  # noqa: E402

try:
    FONT = ImageFont.truetype("arialbd.ttf", 34)
except OSError:  # not on Windows
    FONT = None


def frame(text: str, bg=(40, 90, 170)) -> Image.Image:
    """A HUD-like frame: progress bar on the left, outlined % text on the right."""
    img = Image.new("RGB", (700, 57), bg)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((20, 8, 360, 35), radius=10, outline=(255, 255, 255), width=3, fill=(30, 30, 90))
    d.text((430, 6), text, font=FONT, fill=(255, 255, 255), stroke_width=3, stroke_fill=(0, 0, 0))
    return img


def ink(img: Image.Image) -> Image.Image:
    return sr._extract_ink(img)


@unittest.skipIf(FONT is None, "Arial Bold not available")
class FontReaderTests(unittest.TestCase):
    def learned_reader(self) -> fr.FontPercentReader:
        reader = fr.FontPercentReader()
        for text in ("10.23%", "45.67%", "89.01%", "100.00%"):
            self.assertTrue(reader.learn(ink(frame(text)), text), text)
        return reader

    def test_learns_the_on_screen_font_then_reads_it(self) -> None:
        reader = self.learned_reader()
        self.assertEqual(reader.learned_chars, "0123456789.%")
        rng = random.Random(3)
        for _ in range(25):
            text = f"{rng.uniform(0, 100):.2f}%"
            found = reader.read(ink(frame(text, bg=(rng.randint(10, 90), rng.randint(40, 160), 180))))
            self.assertIsNotNone(found, text)
            self.assertEqual(some(found)[0], text)

    def test_unsure_or_unknown_text_is_not_read(self) -> None:
        reader = fr.FontPercentReader()
        self.assertIsNone(reader.read(ink(frame("12.34%"))))  # nothing known yet: leave it to OCR
        reader = self.learned_reader()
        self.assertIsNone(reader.read(ink(frame("Attempt 12"))))
        self.assertIsNone(reader.read(Image.new("L", (300, 50), 255)))
        # The progress bar alone (no text) isn't a reading.
        bar_only = Image.new("RGB", (700, 57), (40, 90, 170))
        ImageDraw.Draw(bar_only).rounded_rectangle((20, 8, 360, 35), radius=10, outline=(255, 255, 255), width=3)
        self.assertIsNone(reader.read(ink(bar_only)))

    def test_learning_needs_the_right_number_of_characters(self) -> None:
        reader = fr.FontPercentReader()
        self.assertFalse(reader.learn(ink(frame("12.34%")), "2.34%"))
        self.assertFalse(reader.learn(ink(frame("12.34%")), "not a percent"))
        self.assertEqual(reader.learned_chars, "")

    def test_loads_glyphs_from_a_bmfont(self) -> None:
        # A tiny BMFont (.fnt + .png) like GD's bigFont, drawn with Arial.
        with tempfile.TemporaryDirectory() as tmp:
            res = Path(tmp) / "Resources"
            res.mkdir()
            atlas = Image.new("RGBA", (40 * 12, 60), (0, 0, 0, 0))
            d = ImageDraw.Draw(atlas)
            lines = ["info face=\"Test\" size=34", "common lineHeight=40 base=30 scaleW=480 scaleH=60 pages=1",
                     "page id=0 file=\"bigFont-uhd.png\"", "chars count=12"]
            for i, ch in enumerate(fr.GLYPHS):
                d.text((i * 40 + 4, 6), ch, font=FONT, fill=(255, 255, 255, 255), stroke_width=3, stroke_fill=(0, 0, 0, 255))
                lines.append(f"char id={ord(ch)} x={i * 40} y=0 width=40 height=60 xoffset=0 yoffset=0 xadvance=30 page=0")
            atlas.save(res / "bigFont-uhd.png")
            (res / "bigFont-uhd.fnt").write_text("\n".join(lines), encoding="utf-8")
            reader = fr.FontPercentReader.from_game_folder(Path(tmp))
            self.assertEqual(set(reader.seeds), set(fr.GLYPHS))
            self.assertEqual(fr.FontPercentReader.from_game_folder(Path(tmp) / "missing").seeds, {})

    def test_ocr_uses_shapes_first_and_learns_from_smooth_readings(self) -> None:
        ocr = sr.WinRtPercentOcr()
        try:
            ocr.font = fr.FontPercentReader()
            ocr.decimal_places = 2
            # Before anything is learned, readings come from OCR (if available) and teach the matcher.
            last = None
            for v in (12.10, 12.25, 12.40, 12.61, 12.80, 13.05, 13.33, 13.69, 14.02, 14.47):
                pct, _text, _bbox, _l = ocr.read_percent_with_meta(frame(f"{v:.2f}%"), last_percent=last)
                last = pct if pct is not None else last
            if not ocr.available():
                self.skipTest("Windows OCR unavailable")
            self.assertTrue(set("1234.%") <= set(ocr.font.learned_chars), ocr.font.learned_chars)
            # A jump (likely misread) is never learned from.
            before = {k: len(v) for k, v in ocr.font.learned.items()}
            ocr._learn_font(frame("88.88%"), 88.88, last_percent=14.47, prefer_luma=False)
            self.assertEqual({k: len(v) for k, v in ocr.font.learned.items()}, before)
        finally:
            ocr.close()


if __name__ == "__main__":
    unittest.main()

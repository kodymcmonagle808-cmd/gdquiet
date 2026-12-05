"""Difficulty faces for the Levels tab, taken from the player's own Geometry Dash.

GD Quiet doesn't ship Geometry Dash's art. The faces are cut from the game's
sprite sheet (Resources/GJ_GameSheet03*.png and its .plist) on this PC, the
same way the % font is read from the game folder, and kept in GD Quiet's app
data folder so they still show when the game isn't running.
"""

from __future__ import annotations

import base64
import io
import json
import os
import plistlib
import re
import threading
import time
from pathlib import Path

from PIL import Image

# Difficulty key -> GD's sprite frame (faces without the name under them).
ICON_FRAMES = {
    "unrated": "diffIcon_00_btn_001.png",
    "easy": "diffIcon_01_btn_001.png",
    "normal": "diffIcon_02_btn_001.png",
    "hard": "diffIcon_03_btn_001.png",
    "harder": "diffIcon_04_btn_001.png",
    "insane": "diffIcon_05_btn_001.png",
    "hard_demon": "diffIcon_06_btn_001.png",
    "easy_demon": "diffIcon_07_btn_001.png",
    "medium_demon": "diffIcon_08_btn_001.png",
    "insane_demon": "diffIcon_09_btn_001.png",
    "extreme_demon": "diffIcon_10_btn_001.png",
    "auto": "diffIcon_auto_btn_001.png",
}
SHEETS = ("GJ_GameSheet03-uhd", "GJ_GameSheet03-hd", "GJ_GameSheet03")
ICON_SIZE = 48
CACHE_FILE = "difficulty_icons.json"


def _rect(frame: dict) -> tuple[int, int, int, int, bool] | None:
    """(x, y, w, h, rotated) of a sprite frame (plist format 2 or 3)."""
    rect = frame.get("textureRect") or frame.get("frame")
    if not isinstance(rect, str):
        return None
    nums = [int(n) for n in re.findall(r"-?\d+", rect)]
    if len(nums) != 4:
        return None
    rotated = bool(frame.get("textureRotated", frame.get("rotated", False)))
    return nums[0], nums[1], nums[2], nums[3], rotated


def _data_url(img: Image.Image) -> str:
    img = img.copy()
    img.thumbnail((ICON_SIZE, ICON_SIZE), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def icons_from_game_folder(game_dir: Path | None) -> dict[str, str]:
    """{difficulty: PNG data URL} cut from the game's sprite sheet, or {} if not found."""
    if game_dir is None:
        return {}
    resources = Path(game_dir) / "Resources"
    for sheet in SHEETS:
        plist_path, png_path = resources / f"{sheet}.plist", resources / f"{sheet}.png"
        if not (plist_path.is_file() and png_path.is_file()):
            continue
        try:
            with plist_path.open("rb") as fh:
                frames = plistlib.load(fh).get("frames") or {}
            with Image.open(png_path) as im:
                atlas = im.convert("RGBA")
        except Exception:
            continue
        icons: dict[str, str] = {}
        for key, frame_name in ICON_FRAMES.items():
            found = _rect(frames.get(frame_name) or {})
            if found is None:
                continue
            x, y, w, h, rotated = found
            # A rotated frame is stored turned 90 degrees clockwise in the sheet.
            tile = atlas.crop((x, y, x + (h if rotated else w), y + (w if rotated else h)))
            if rotated:
                tile = tile.rotate(90, expand=True)
            icons[key] = _data_url(tile)
        if icons:
            return icons
    return {}


class DifficultyIcons:
    """Loads the faces once (from the running game, else from the saved copy)."""

    def __init__(self, cache_dir: Path) -> None:
        self._path = Path(cache_dir) / CACHE_FILE
        self._lock = threading.Lock()
        self._icons: dict[str, str] = {}
        self._loaded_cache = False
        # When each game folder was last cut from. Reading the sprite sheet means decoding
        # a 4096x4096 PNG (~0.4 s): with a face missing (an older GD naming it
        # differently) the page asked every 10 s, and it was decoded every time.
        self._tried: dict[str, float] = {}

    RETRY_SAME_FOLDER_S = 600.0

    def get(self, process_name: str = "geometrydash.exe") -> dict[str, str]:
        with self._lock:
            if len(self._icons) >= len(ICON_FRAMES):
                return dict(self._icons)
            if not self._loaded_cache:
                self._loaded_cache = True
                try:
                    saved = json.loads(self._path.read_text(encoding="utf-8"))
                    if isinstance(saved, dict):
                        self._icons = {k: v for k, v in saved.items() if k in ICON_FRAMES and isinstance(v, str)}
                except Exception:
                    pass
            if len(self._icons) < len(ICON_FRAMES) and not os.environ.get("GDQUIET_NO_GAME_ACCESS"):
                try:
                    from font_reader import game_folder_for_process

                    folder = game_folder_for_process(process_name)
                    key = str(folder or "")
                    now = time.monotonic()
                    if folder is None or now - self._tried.get(key, -1e9) < self.RETRY_SAME_FOLDER_S:
                        fresh = {}
                    else:
                        self._tried[key] = now
                        fresh = icons_from_game_folder(folder)
                except Exception:
                    fresh = {}
                if len(fresh) > len(self._icons):
                    self._icons = fresh
                    try:
                        self._path.write_text(json.dumps(fresh), encoding="utf-8")
                    except Exception:
                        pass
            return dict(self._icons)

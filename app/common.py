"""Helpers shared by the GD Quiet app: % region presets, bundled-resource lookup,
OCR diagnostics text, and the fade curve. (The drag-a-box picker is in
region_picker.py.)"""

from __future__ import annotations

from pathlib import Path
import sys

from screen_reader import ScreenReading


PERCENT_PRESETS: tuple[tuple[str, float, float, float, float], ...] = (
    ("Top Center", 0.34, 0.00, 0.32, 0.11),
    ("Top Left", 0.00, 0.00, 0.28, 0.11),
    ("Top Right", 0.72, 0.00, 0.28, 0.11),
    ("Bottom Center", 0.34, 0.88, 0.32, 0.12),
)


# Status colours for OCR diagnostics text.
COLORS = {
    "green": "#22c55e",
    "red": "#ef4444",
    "amber": "#facc15",
    "subtext": "#a1a1aa",
}


def _resource_path(rel_path: str) -> Path:
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(str(meipass)) / rel_path)
    app_dir = Path(__file__).resolve().parent
    candidates.append(app_dir / rel_path)
    candidates.append(app_dir.parent / rel_path)
    for cand in candidates:
        if cand.exists():
            return cand
    return candidates[0]


def format_ocr_diagnostics(reading: ScreenReading) -> tuple[str, str]:
    raw_text = " ".join(reading.raw_text.split())
    if len(raw_text) > 100:
        raw_text = raw_text[:97] + "..."
    if reading.percent is not None:
        return f"OCR valid • {reading.scan_ms:.0f} ms • raw: {raw_text or '(empty)'}", COLORS["green"]
    if reading.is_playing or reading.consecutive_missed_reads > 0:
        text = (
            f"No valid % in {reading.consecutive_missed_reads} consecutive scans • "
            f"{reading.scan_ms:.0f} ms • raw: {raw_text or '(empty)'}"
        )
        if reading.is_playing and reading.consecutive_missed_reads >= 8:
            color = COLORS["red"]
        elif reading.consecutive_missed_reads >= 8:
            color = COLORS["amber"]
        else:
            color = COLORS["amber"] if reading.is_playing else COLORS["subtext"]
        return text, color
    return (
        f"Capture status • {reading.status_text} • raw: {raw_text or '(empty)'}",
        COLORS["subtext"],
    )


def fade_volume_for_percent(
    percent: float | None,
    threshold: float,
    mode: str,
    end_volume: float = 0.0,
) -> float | None:
    if percent is None or mode not in {"slow", "fast"} or threshold <= 0 or percent >= threshold:
        return None

    fade_width = 15.0 if mode == "slow" else 5.0
    fade_start = max(0.0, threshold - fade_width)
    if percent <= fade_start:
        return None

    progress = min(1.0, (percent - fade_start) / (threshold - fade_start))
    end = max(0.0, min(100.0, end_volume))
    return 100.0 - progress * (100.0 - end)

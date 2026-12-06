"""Game memory reading (opt-in, behind its warning).

Methods of GDQuietWebApp (web_ui.py), kept in their own file by feature."""

from __future__ import annotations

from typing import Any

from app_helpers import AppPart, MEMORY_READ_KEYS, _memory_level_on
from diagnostics import log
from memory_reader import DIFFICULTY_NAMES, GD_VERSIONS
from updater import APP_VERSION


class MemoryMixin(AppPart):
    """Game memory reading (opt-in, behind its warning). Part of GDQuietWebApp (web_ui.py)."""

    def _memory_reading_state(self, cfg_copy: dict[str, Any]) -> dict[str, Any]:
        watcher = getattr(self, "watcher", None)

        def status_of(prop: str) -> tuple[str, str] | None:
            try:
                value = getattr(watcher, prop) if watcher is not None else None
            except Exception:
                return None
            ok = isinstance(value, tuple) and len(value) == 2 and all(isinstance(v, str) for v in value)
            return value if ok else None

        accepted = bool(cfg_copy.get("memory_reading_accepted", False))
        pct_text = level_text = ""
        if accepted and cfg_copy.get("memory_read_percent", False):
            pct = status_of("memory_status")
            pct_text = pct[1] if pct and pct[1] else "Waiting for you to play a level..."
        if accepted and _memory_level_on(cfg_copy):
            lvl = status_of("level_memory_status")
            level_text = lvl[1] if lvl and lvl[1] else "Waiting for Geometry Dash..."
        elif accepted and (cfg_copy.get("memory_read_level_id") or cfg_copy.get("memory_read_level_name")):
            level_text = "Turn on level detection (Settings) to use this."
        bits = None
        try:
            bits = watcher.memory_bits if watcher is not None else None
        except Exception:
            bits = None
        if not isinstance(bits, int):
            bits = None
        version = str(cfg_copy.get("memory_gd_version") or "auto")
        detected = ""
        if accepted and bits:
            detected = (
                "Detected: 64-bit Geometry Dash (2.206 or newer)" if bits == 64
                else "Detected: 32-bit Geometry Dash (2.205 or older)"
            )
        return {
            "accepted": accepted,
            "percent_text": pct_text,
            "level_text": level_text,
            "gd_version": version if version in GD_VERSIONS else "auto",
            "gd_versions": [{"id": k, "label": v[0]} for k, v in GD_VERSIONS.items()],
            "detected": detected,
            "live": self._memory_live(cfg_copy, watcher) if accepted else None,
        }

    def _memory_live(self, cfg_copy: dict[str, Any], watcher: Any) -> dict[str, Any] | None:
        """What game memory is reading right now, for the Game memory tab."""
        info = getattr(watcher, "memory_level_info", None)
        if info is None or not isinstance(getattr(info, "name", None), str):
            return None
        with self.reading_lock:
            reading = self._latest_reading
        pct = reading.percent if reading is not None and cfg_copy.get("memory_read_percent", False) else None
        difficulty = getattr(info, "difficulty", None) if cfg_copy.get("memory_read_difficulty", True) else None
        stats = cfg_copy.get("memory_read_stats", True)

        def number(value: Any) -> Any:
            return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None

        return {
            "name": info.name,
            "level_id": number(getattr(info, "level_id", None)),
            "stars": number(getattr(info, "stars", None)) if difficulty else None,
            "difficulty": difficulty if isinstance(difficulty, str) else None,
            "difficulty_name": DIFFICULTY_NAMES.get(str(difficulty), "") if difficulty else "",
            "attempts": number(getattr(info, "attempts", None)) if stats else None,
            "best": number(getattr(info, "best", None)) if stats else None,
            "practice_best": number(getattr(info, "practice_best", None)) if stats else None,
            "percent": number(pct),
        }

    def rescan_memory(self) -> dict[str, Any]:
        """"Search again": find everything in Geometry Dash's memory from scratch."""
        watcher = getattr(self, "watcher", None)
        if watcher is not None:
            try:
                watcher.request_memory_rescan()
            except Exception:
                pass
        self.perf.request_rescan()
        log().info("Game memory: searching again")
        self._footer_message = "Searching Geometry Dash's memory again..."
        return self.get_state()

    def get_memory_report(self) -> str:
        """Text for "Copy memory report": what memory reading found, for bug reports."""
        with self.cfg_lock:
            cfg = {k: self.cfg.get(k) for k in self.cfg if k.startswith("memory_") or k.startswith("perf_")}
        lines = [f"GD Quiet {APP_VERSION} memory report", ""]
        lines += [f"{k}: {v!r}" for k, v in sorted(cfg.items())]
        lines.append("")
        watcher = getattr(self, "watcher", None)
        try:
            if watcher is None:
                raise RuntimeError("not started")
            lines += [str(line) for line in watcher.memory_report()]
        except Exception as exc:
            lines.append(f"(readers unavailable: {exc})")
        try:
            lines += self.perf.report()
        except Exception:
            pass
        return "\n".join(str(line) for line in lines)

    def accept_memory_reading(self) -> dict[str, Any]:
        """The player read the warning (it may count as a hack; records may be rejected) and accepted it."""
        with self.cfg_lock:
            self.cfg["memory_reading_accepted"] = True
        self._save_cfg()
        log().info("Memory reading warning accepted")
        self._footer_message = "Memory reading unlocked. Pick what to read."
        return self.get_state()

    def withdraw_memory_reading(self) -> dict[str, Any]:
        with self.cfg_lock:
            self.cfg["memory_reading_accepted"] = False
            for key in MEMORY_READ_KEYS:
                self.cfg[key] = False
        self._save_cfg()
        log().info("Memory reading turned off and warning withdrawn")
        self._footer_message = "Memory reading is off. GD Quiet reads the screen only."
        return self.get_state()

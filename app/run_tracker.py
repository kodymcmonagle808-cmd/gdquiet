"""Runs (attempts) and where you die.

RunTracker follows the % readings and splits them into runs: a run ends when
the % falls back (you died or restarted) and the next one starts where the %
picks up. A run that starts at the beginning of the level (3% or less) is a
"full run"; one that starts part-way in is a practice checkpoint or a start
position. GD Quiet can skip muting on those, and only full runs count toward
"Where you die" and new bests.

DeathStats keeps, per level, how many full runs ended at each % (on this PC,
in deaths.json).
"""

from __future__ import annotations

import json
from pathlib import Path
import threading
from typing import Any

FULL_RUN_MAX_START = 3.0     # a run starting at or below this % started from the beginning
GAP_S = 2.0                  # no % for this long: the next reading starts a new context
CONTINUE_MAX_S = 60.0        # ...unless it picks up where it left off within this long: the same run
DROP = 1.0                   # the % falling this far below the run's peak means a new run
COMPLETE = 99.95
MAX_JUMP = 5.0               # a rise bigger than this (plus MAX_RISE_PER_S a second) between
MAX_RISE_PER_S = 10.0        # two readings isn't real play: it needs a second reading


class RunTracker:
    """Splits % readings into runs. Feed it every reading; read `full_run`."""

    def __init__(self) -> None:
        self.level = ""
        self.start: float | None = None    # where the run started; None = unknown (joined mid-run)
        self.started_at = 0.0              # when it started (the `now` clock): clips are cut from here
        self.peak = 0.0
        self.origin = 0.0
        self._last_pct: float | None = None
        self.completed = False
        self._low = 0
        self._last_at = 0.0
        self._started = False

    @property
    def full_run(self) -> bool | None:
        """True from the beginning, False from a checkpoint or start position, None if unknown."""
        if self.start is None:
            return None
        return self.start <= FULL_RUN_MAX_START

    def _begin(self, pct: float, start_known: bool, now: float = 0.0) -> None:
        self.start = pct if start_known else None
        self.origin = pct   # where the % picked up, known or not
        self._last_pct = pct
        self.started_at = now
        self.peak = pct
        self.completed = pct >= COMPLETE
        self._low = 0

    def update(self, level: str, pct: float | None, now: float, entered_level: bool = False) -> list[dict[str, Any]]:
        """Returns the events this reading caused: {"type": "run_end" | "complete", ...}.

        `entered_level` is True when game memory saw the menus a moment ago, so
        the first % of this level is where the run really started.
        """
        if pct is None:
            return []
        gap = now - self._last_at
        new_context = not self._started or level != self.level or gap > GAP_S
        self._last_at = now
        if (
            new_context and self._started and level == self.level and gap <= CONTINUE_MAX_S
            and not self.completed and pct >= self.peak - DROP
        ):
            # The % went unreadable for a while (alt-tab, a covered window) and came
            # back where it was: the same run carries on, keeping where and when it
            # started, so its clip still starts at the beginning of the attempt.
            new_context = False
        if new_context:
            self._started = True
            self.level = level
            # Joining part-way through a run (GD Quiet just started, or watching was
            # paused) looks like a start position; only trust a start from 0%, or one
            # seen right after entering the level.
            self._begin(pct, start_known=pct <= FULL_RUN_MAX_START or entered_level, now=now)
            return []
        events: list[dict[str, Any]] = []
        # Back to where the run started counts too (a death right after a start
        # position respawns there, less than DROP below the peak).
        dropped = pct < self.peak - DROP or (pct <= self.origin + 0.05 and self.peak >= self.origin + 0.3)
        if dropped:
            self._low += 1
            if self._low < 2:   # one low frame can be a misread
                self._last_pct = pct
                return []
            events.append({"type": "run_end", "level": self.level, "start": self.start,
                           "peak": self.peak, "full": self.full_run, "completed": self.completed,
                           "started_at": self.started_at})
            self._begin(pct, start_known=True, now=now)
            return events
        self._low = 0
        # A jump too big for real play counts once a second reading agrees: one misread
        # frame ("85" for 45) became the peak, so a death was recorded there, with a
        # "new best" alert and clip (and a one-frame "100" announced the level complete).
        last = self._last_pct
        if last is None or pct <= last + MAX_JUMP + MAX_RISE_PER_S * max(0.0, gap):
            confirmed = pct
        else:
            confirmed = min(pct, last)
        self._last_pct = pct
        self.peak = max(self.peak, confirmed)
        if self.peak >= COMPLETE and not self.completed:
            self.completed = True
            events.append({"type": "complete", "level": self.level, "full": self.full_run,
                           "start": self.start, "peak": self.peak, "started_at": self.started_at})
        return events


class DeathStats:
    """Deaths per level by %, from full runs only. Kept on this PC."""

    BINS = 100

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._levels: dict[str, dict[str, Any]] = self._load()
        self._dirty = False

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        out = {}
        for key, value in (data.get("levels") or {}).items() if isinstance(data, dict) else []:
            bins = value.get("bins") if isinstance(value, dict) else None
            if isinstance(bins, list) and len(bins) == self.BINS:
                try:
                    counts = [max(0, int(b)) for b in bins]
                except (TypeError, ValueError):
                    continue  # a damaged entry is skipped, not a crash at startup
                out[str(key)] = {"name": str(value.get("name") or key), "bins": counts}
        return out

    def save(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            text = json.dumps({"levels": self._levels})   # a snapshot, taken while nothing can change it
            self._dirty = False
        try:
            # Its own temp name: two saves at once (the watcher and the UI or shutdown) wrote
            # one ".tmp" together, which could corrupt the file and lose everything in it.
            tmp = self._path.with_name(f"{self._path.name}.{threading.get_ident()}.tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(self._path)
        except Exception:
            with self._lock:
                self._dirty = True   # try again next time instead of losing these deaths

    def add(self, key: str, name: str, pct: float) -> None:
        if not key or not 0 <= pct < COMPLETE:
            return
        with self._lock:
            level = self._levels.setdefault(key, {"name": name or key, "bins": [0] * self.BINS})
            if name:
                level["name"] = name
            level["bins"][min(self.BINS - 1, int(pct))] += 1
            self._dirty = True

    def reset(self, key: str) -> None:
        with self._lock:
            if self._levels.pop(key, None) is not None:
                self._dirty = True

    def levels(self) -> list[dict[str, Any]]:
        with self._lock:
            return sorted(
                ({"key": k, "name": v["name"], "deaths": sum(v["bins"])} for k, v in self._levels.items()),
                key=lambda r: r["name"].casefold(),
            )

    def summary(self, key: str) -> dict[str, Any] | None:
        """Deaths in 2% groups, the worst spots and a suggested mute %."""
        with self._lock:
            level = self._levels.get(key)
            bins = list(level["bins"]) if level else None
            name = level["name"] if level else ""
        if not bins:
            return None
        total = sum(bins)
        groups = [bins[i] + bins[i + 1] for i in range(0, self.BINS, 2)]
        worst = sorted(range(len(groups)), key=lambda i: groups[i], reverse=True)
        spots = [{"from": i * 2, "to": i * 2 + 2, "deaths": groups[i]} for i in worst[:5] if groups[i]]
        suggested = None
        if total >= 20:
            # The % that 3 in 4 runs die before: muting from there means you're only
            # muted in your best quarter of runs.
            need, seen = 0.75 * total, 0
            for pct, count in enumerate(bins):
                seen += count
                if seen >= need:
                    suggested = pct + 1
                    break
        return {"key": key, "name": name, "total": total, "groups": groups, "spots": spots,
                "suggested": suggested}

"""Pause music instead of muting it (Audio mixer: an app's pause button).

Uses Windows' media controls, the same ones your keyboard's play/pause key and
the volume flyout use (Windows.Media.Control). Past your %, GD Quiet pauses the
chosen apps' media that's playing, and when the run ends it presses play again,
only on what it paused itself, so a song you paused stays paused.

Apps set to pause still get their mixer level too: if an app has no media
controls (or pausing fails), it's muted the normal way instead.
"""

from __future__ import annotations

import asyncio
import os
import threading
from typing import Any, Iterable

PLAYING = 4   # GlobalSystemMediaTransportControlsSessionPlaybackStatus.Playing


def _stem(app: str) -> str:
    return os.path.splitext(str(app or "").strip().lower())[0]


def session_matches(aumid: str, apps: Iterable[str]) -> str | None:
    """The app (exe name) a media session belongs to, from its AppUserModelID.

    Desktop apps use their exe name ("Spotify.exe") or a name containing it
    ("Chrome", "Microsoft.MicrosoftEdge..."), so the exe's name without ".exe"
    is matched loosely. Returns the matching app, or None.
    """
    text = str(aumid or "").lower()
    if not text:
        return None
    for app in apps:
        stem = _stem(app)
        if stem and len(stem) >= 3 and stem in text:
            return str(app).lower()
    aliases = {"msedge": "microsoftedge", "applemusic": "applemusic"}
    for app in apps:
        alias = aliases.get(_stem(app))
        if alias and alias in text:
            return str(app).lower()
    return None


class MediaPauser:
    """Pauses playing media of some apps and resumes exactly what it paused."""

    def __init__(self, manager_factory: Any = None) -> None:
        """`manager_factory` is for tests: an async callable returning a session manager."""
        self._lock = threading.Lock()
        self._factory = manager_factory
        self._paused: list[tuple[Any, str]] = []   # (session, app) GD Quiet paused
        self.paused_apps: list[str] = []
        self.available: bool | None = None    # None until first tried

    async def _manager(self) -> Any:
        if self._factory is not None:
            return await self._factory()
        from winrt.windows.media.control import (  # pyright: ignore[reportMissingImports]  (installed by the build)
            GlobalSystemMediaTransportControlsSessionManager,
        )

        return await GlobalSystemMediaTransportControlsSessionManager.request_async()

    def _run(self, coro: Any) -> Any:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(asyncio.wait_for(coro, timeout=3.0))
        finally:
            loop.close()

    async def _pause(self, apps: list[str]) -> tuple[list[Any], list[str]]:
        manager = await self._manager()
        paused, names = [], []
        for session in list(manager.get_sessions()):
            try:
                app = session_matches(session.source_app_user_model_id, apps)
                if app is None:
                    continue
                if int(session.get_playback_info().playback_status) != PLAYING:
                    continue   # not playing (or paused by you): leave it
                if await session.try_pause_async():
                    paused.append(session)
                    names.append(app)
            except Exception:
                continue
        return paused, names

    async def _resume(self, sessions: list[Any]) -> None:
        for session in sessions:
            try:
                await session.try_play_async()
            except Exception:
                continue

    def pause(self, apps: Iterable[str]) -> list[str]:
        """Pause what these apps are playing (anything already paused by us stays so). Returns the apps paused."""
        wanted = sorted({str(a).lower() for a in apps if a})
        with self._lock:
            if not wanted:
                return list(self.paused_apps)
            try:
                paused, names = self._run(self._pause(wanted))
                self.available = True
            except Exception:
                self.available = False
                return list(self.paused_apps)
            self._paused += list(zip(paused, names))
            self.paused_apps = sorted(set(self.paused_apps) | set(names))
            return list(self.paused_apps)

    def resume(self, apps: Iterable[str] | None = None) -> list[str]:
        """Press play on what this paused (only these apps' music, if given). Returns the apps resumed."""
        with self._lock:
            only = None if apps is None else {str(a).lower() for a in apps}
            chosen = [(s, a) for s, a in self._paused if only is None or a in only]
            self._paused = [(s, a) for s, a in self._paused if not (only is None or a in only)]
            self.paused_apps = sorted({a for _s, a in self._paused})
            if not chosen:
                return []
            try:
                self._run(self._resume([s for s, _a in chosen]))
            except Exception:
                pass
            return sorted({a for _s, a in chosen})

    @property
    def active(self) -> bool:  # noqa: D401
        with self._lock:
            return bool(self._paused)

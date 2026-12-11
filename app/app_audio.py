"""The per-app mixer and keeping audio in recordings.

Methods of GDQuietWebApp (web_ui.py), kept in their own file by feature."""

from __future__ import annotations

import threading
import time
from typing import Any

from app_helpers import AppPart, _finite_pct, app_mute_level, default_mute_level, mute_levels
from config import clean_stages
from diagnostics import log
from window_audio import (
    GAME_EXES,
    _friendly_name,
    app_peak_levels,
    get_output_label,
    list_output_devices,
    rename_output_device,
    run_route_self_test,
    set_default_output,
)


class AudioMixin(AppPart):
    """The per-app mixer and keeping audio in recordings. Part of GDQuietWebApp (web_ui.py)."""

    # ---- Audio mixer ----

    PREVIEW_S = 4.0

    def _mixer_state(self, cfg: dict[str, Any]) -> dict[str, Any]:
        """The Audio mixer tab: the default level and one channel per selected app."""
        default = default_mute_level(cfg)
        custom = cfg.get("app_mute_volumes") or {}
        pause = {str(a).lower() for a in cfg.get("pause_apps") or []}
        targets = {t.process_name.lower(): t for t in self._all_targets}
        channels = []
        for app in sorted({str(a).lower() for a in cfg.get("selected_apps") or []}):
            target = targets.get(app)
            level = app_mute_level(cfg, app)
            channels.append({
                "process_name": app,
                "display_name": target.display_name if target else _friendly_name(app),
                "icon_data_url": self._icon_cache.get(app),
                "level": 0 if level is None else int(round(level)),
                "custom": app in custom,
                "pause": app in pause,
                "open": target is not None,
                "has_audio": bool(target and target.has_audio),
            })
        return {
            "default": 0 if default is None else int(round(default)),
            "default_mode": "mute" if default is None else "duck",
            "channels": channels,
            "keep_recordings": bool(self.audio_ctrl.route_mode),
            "engaged": bool(self.current_want_mute),
            "fading": self._pre_active(),
            "previewing": bool(self._previewing),
            "playing_level": self._active_level_key
            if self._mixer_profile(cfg) is not None and self._in_level_now() else "",
            "stages": list(cfg.get("mute_stages") or []),
        }

    def set_app_mute_volume(self, app: str, value: Any, level_key: str = "") -> dict[str, Any]:
        """One app's level while muting (0 mutes it, 100 leaves it alone). An empty
        value (or None) takes its own level away, so it follows the default again.

        With `level_key`, it's that saved level's own mixer level instead: used
        only while that level is played, and synced with the level. Taking it
        away there means the level uses the overall mixer level again.
        """
        self._clear_input_error()
        name = str(app or "").strip().lower()
        if not name:
            return self.get_state()
        clear = value is None or str(value).strip() == ""
        pct = None if clear else _finite_pct(value)
        if not clear and pct is None:
            self._footer_message = "That needs to be a number."
            return self.get_state()
        with self.cfg_lock:
            profiles = dict(self.cfg.get("level_profiles") or {})
            profile = profiles.get(level_key) if level_key else None
            if level_key and not isinstance(profile, dict):
                return self.get_state()
            updated = dict(profile) if isinstance(profile, dict) else {}
            source = updated.get("app_mute_volumes") if level_key else self.cfg.get("app_mute_volumes")
            levels = dict(source or {})
            if clear:
                levels.pop(name, None)
            else:
                levels[name] = int(round(pct or 0.0))
            if level_key:
                if levels:
                    updated["app_mute_volumes"] = levels
                else:
                    updated.pop("app_mute_volumes", None)
                profiles[level_key] = updated
                self.cfg["level_profiles"] = profiles
            else:
                self.cfg["app_mute_volumes"] = levels
        self._save_cfg()
        log().info("Mixer%s: %s set to %s", f" ({level_key})" if level_key else "", name, levels.get(name, "default"))
        if not level_key or level_key == self._active_level_key or level_key == self._preview_level_key:
            self._reapply_if_active()
        return self.get_state()

    def set_app_pause(self, app: str, on: bool) -> dict[str, Any]:
        """Pause this app's music past the % (instead of only muting it)."""
        name = str(app or "").strip().lower()
        if not name:
            return self.get_state()
        with self.cfg_lock:
            apps = {str(a).lower() for a in self.cfg.get("pause_apps") or []}
            if on:
                apps.add(name)
            else:
                apps.discard(name)
            self.cfg["pause_apps"] = sorted(apps)
        self._save_cfg()
        log().info("Mixer: %s %s", name, "pauses its music" if on else "no longer pauses its music")
        self._reapply_if_active()
        return self.get_state()

    def set_default_mute_volume(self, value: Any) -> dict[str, Any]:
        """The default level for apps without their own: 0 means Mute (the Audio
        action), above 0 means Duck to that %. Same as Settings > Audio action."""
        self._clear_input_error()
        pct = _finite_pct(value)
        if pct is None:
            self._footer_message = "That needs to be a number."
            return self.get_state()
        level = int(round(pct))
        with self.cfg_lock:
            if level <= 0:
                self.cfg["audio_mode"] = "mute"
            else:
                self.cfg["audio_mode"] = "duck"
                self.cfg["ducking_volume"] = float(level)
        self._save_cfg()
        log().info("Mixer: default set to %s", "mute" if level <= 0 else f"{level}%")
        self._reapply_if_active()
        return self.get_state()

    def reset_app_mute_volumes(self, level_key: str = "") -> dict[str, Any]:
        """Every app follows the default level again (with `level_key`: that level
        drops its own mixer levels and uses the overall ones)."""
        with self.cfg_lock:
            if level_key:
                profiles = dict(self.cfg.get("level_profiles") or {})
                profile = profiles.get(level_key)
                if isinstance(profile, dict):
                    profiles[level_key] = {k: v for k, v in profile.items() if k != "app_mute_volumes"}
                    self.cfg["level_profiles"] = profiles
            else:
                self.cfg["app_mute_volumes"] = {}
        self._save_cfg()
        log().info("Mixer%s: levels reset", f" ({level_key})" if level_key else "")
        self._footer_message = (
            "This level uses your overall mixer levels again." if level_key
            else "Every app follows the default level again."
        )
        self._reapply_if_active()
        return self.get_state()

    def _apply_preview_levels(self) -> None:
        with self.cfg_lock:
            profile = None
            if self._preview_level_key:
                found = (self.cfg.get("level_profiles") or {}).get(self._preview_level_key)
                profile = found if isinstance(found, dict) else None
            levels = mute_levels(self.cfg, profile)
        with self.apply_lock:
            if self._previewing and not self.current_want_mute and not self._pre_active():
                if levels:
                    self.audio_ctrl.apply_levels(levels)
                else:
                    self.audio_ctrl.restore()
                with self.cfg_lock:
                    targets = self._pause_targets()
                self._sync_media_pause(targets)

    def preview_mixer(self, level_key: str = "") -> dict[str, Any]:
        """Play the mute levels for a few seconds, so you can hear them before a run.
        Discord isn't deafened. A real mute (you passed your %) takes over at once.
        With `level_key`, that level's levels are played."""
        if self.current_want_mute or self._pre_active():
            self._footer_message = "GD Quiet is muting right now: that's what it sounds like."
            return self.get_state()
        with self.cfg_lock:
            if not self.cfg.get("selected_apps"):
                self._footer_message = "Pick some apps on the Apps to mute tab first."
                return self.get_state()
        self._preview_id += 1
        preview_id = self._preview_id
        self._preview_level_key = str(level_key or "")
        self._previewing = True
        self._apply_preview_levels()

        def finish() -> None:
            end = time.monotonic() + self.PREVIEW_S
            while time.monotonic() < end:
                if not self._previewing or self._preview_id != preview_id or self._closing:
                    return   # stopped, restarted, or a real mute took over
                time.sleep(0.05)
            with self.apply_lock:
                if not self._previewing or self._preview_id != preview_id:
                    return
                self._previewing = False
                if not self.current_want_mute and not self._pre_active():
                    self.audio_ctrl.restore()
                    self._sync_media_pause(frozenset())

        threading.Thread(target=finish, daemon=True).start()
        return self.get_state()

    def stop_mixer_preview(self) -> dict[str, Any]:
        with self.apply_lock:
            if self._previewing:
                self._previewing = False
                if not self.current_want_mute and not self._pre_active():
                    self.audio_ctrl.restore()
                    self._sync_media_pause(frozenset())
        return self.get_state()

    def get_mixer_meters(self) -> dict[str, Any]:
        """How loud each selected app is playing right now (0-1), for the mixer's meters."""
        with self.cfg_lock:
            apps = [str(a).lower() for a in self.cfg.get("selected_apps") or []]
        try:
            peaks = app_peak_levels(apps)
        except Exception:
            peaks = {}
        return {
            "peaks": peaks,
            "engaged": bool(self.current_want_mute),
            "previewing": bool(self._previewing),
        }

    def _cached_outputs(self) -> list[tuple[str, str, bool]]:
        """Output devices, refreshed in the background every 10 s.

        Listing devices takes about half a second, far too slow for the UI's
        several-times-a-second state refresh.
        """
        now = time.monotonic()
        if now - self._outputs_at >= 10.0 and not self._outputs_refreshing:
            self._outputs_refreshing = True

            def refresh() -> None:
                try:
                    self._outputs = list_output_devices()
                except Exception:
                    pass
                finally:
                    self._outputs_at = time.monotonic()
                    self._outputs_refreshing = False

            threading.Thread(target=refresh, daemon=True).start()
        return list(self._outputs)

    def set_listening_output(self, device_id: str) -> dict[str, Any]:
        """Switch where you listen (the Windows default output). Geometry Dash and
        un-muted apps play there; muted apps still go to the recording output."""
        device_id = str(device_id or "")
        names = {i: n for i, n, _d in list_output_devices()}
        if device_id not in names:
            self._footer_message = "That output isn't connected."
            return self.get_state()
        with self.cfg_lock:
            recording = str(self.cfg.get("recording_output_id") or "")
        if device_id == recording:
            self._footer_message = "That's your recording output. Pick a different one to listen on."
            return self.get_state()
        # Put muted apps back first so nothing is left on the old device.
        was_muted = bool(self.current_want_mute)
        with self.apply_lock:
            if self.audio_ctrl.has_active_effect:
                self.audio_ctrl.restore()
        if not set_default_output(device_id):
            self._footer_message = "Windows didn't switch the output."
            return self.get_state()
        self._outputs_at = 0.0
        log().info("Listening output set to %s", names[device_id])
        self._footer_message = f"Now listening on {names[device_id]}."
        if was_muted:
            self._apply_mute_state(True, force_reapply=True)
        return self.get_state()

    def _remember_recording_output(self, device_id: str) -> None:
        """Keep every recording output ever used (cfg_lock held), so apps left on an
        old one can still be found and moved back."""
        history = [str(d) for d in (self.cfg.get("recording_output_history") or []) if d]
        if device_id and device_id not in history:
            self.cfg["recording_output_history"] = (history + [device_id])[-10:]

    def _remember_routed_apps(self, apps: Any) -> None:
        """Remember apps moved to a recording output (rarely changes, so saving is cheap)."""
        try:
            names = {str(a).lower() for a in apps if a}
        except TypeError:
            return
        with self.cfg_lock:
            history = [str(a).lower() for a in (self.cfg.get("routed_apps_history") or [])]
            new = sorted(names - set(history))
            if not new:
                return
            self.cfg["routed_apps_history"] = (history + new)[-50:]
        self._save_cfg()

    def _recording_targets(self) -> set[str]:
        with self.cfg_lock:
            targets = {str(d) for d in (self.cfg.get("recording_output_history") or []) if d}
            current = self.cfg.get("recording_output_id")
            renamed = self.cfg.get("recording_output_renamed")
        if current:
            targets.add(str(current))
        if isinstance(renamed, dict) and renamed.get("id"):
            targets.add(str(renamed["id"]))
        return targets

    def _release_stuck_apps(self, everything: bool) -> list[str]:
        """Move apps stuck on a recording output back to the normal output.

        Automatic checks only look at the apps on the mute list and apps GD Quiet
        has moved before; the button (`everything`) checks every running app.
        """
        targets = self._recording_targets()
        if not targets or self.current_want_mute or self._pre_active() or self._previewing:
            return []
        with self.cfg_lock:
            apps = {str(a).lower() for a in (self.cfg.get("selected_apps") or [])}
            apps |= {str(a).lower() for a in (self.cfg.get("routed_apps_history") or [])}
        if not everything and not apps:
            return []
        if not self.apply_lock.acquire(timeout=2.0):
            return []
        try:
            skip = GAME_EXES if self.audio_ctrl.game.active else ()   # moved there on purpose
            moved = self.audio_ctrl.route.release_stuck_apps(targets, None if everything else apps, skip=skip)
        except Exception as exc:
            log().warning("Couldn't check for apps stuck on the recording output: %s", exc)
            moved = []
        finally:
            self.apply_lock.release()
        if moved:
            log().info("Moved apps stuck on the recording output back: %s", ", ".join(moved))
            self._footer_message = (
                f"Moved {', '.join(moved)} back to your normal output (they were stuck on the recording output)."
            )
        return moved

    def release_stuck_apps(self) -> dict[str, Any]:
        """The "Move stuck apps back" button."""
        moved = self._release_stuck_apps(everything=True)
        if not moved:
            self._footer_message = (
                "Unmute first, then try again." if self.current_want_mute
                else "No apps were stuck on the recording output."
            )
        return self.get_state()

    def name_recording_output(self, device_id: str) -> dict[str, Any]:
        """Rename the chosen output to "GD Quiet" and use it as the recording output."""
        device_id = str(device_id or "")
        if not device_id:
            self._footer_message = "Choose an output first."
            return self.get_state()
        with self.cfg_lock:
            previous = self.cfg.get("recording_output_renamed")
        if isinstance(previous, dict) and previous.get("id") and previous.get("id") != device_id:
            # Another output is still called "GD Quiet": give it its name back first,
            # or its original name would be forgotten (only one rename is remembered).
            if rename_output_device(str(previous["id"]), str(previous.get("name") or "Speakers")):
                log().info("Restored output name to %r before renaming another", previous.get("name"))
                previous = None
            else:
                self._footer_message = (
                    "Rename back the output you renamed before first (it may be unplugged): use Restore name."
                )
                return self.get_state()
        original = get_output_label(device_id)
        if original is None or not rename_output_device(device_id, "GD Quiet"):
            self._footer_message = "Couldn't rename that output."
            return self.get_state()
        with self.cfg_lock:
            # Keep the very first original name if it's renamed again.
            if not (isinstance(previous, dict) and previous.get("id") == device_id):
                self.cfg["recording_output_renamed"] = {"id": device_id, "name": original}
            self.cfg["recording_output_id"] = device_id
            self._remember_recording_output(device_id)
            if not self.cfg.get("hide_game_audio", False):
                # Naming it is a step of Keep audio in recordings. Not for someone using
                # it only for "Hear Geometry Dash only in recordings": they chose to keep
                # muted apps out of OBS.
                self.cfg["keep_audio_in_recordings"] = True
                self.cfg["keep_audio_in_recordings_chosen"] = True
        self._save_cfg()
        self._apply_recording_mode()
        self._outputs_at = 0.0  # refresh the device list so the new name shows
        log().info("Renamed output %s (was %r) to 'GD Quiet' and made it the recording output", device_id, original)
        self._footer_message = "Your GD Quiet output is ready. In OBS, add an Audio Output Capture for it."
        return self.get_state()

    def restore_recording_output_name(self) -> dict[str, Any]:
        with self.cfg_lock:
            renamed = self.cfg.get("recording_output_renamed")
        if not isinstance(renamed, dict) or not renamed.get("id"):
            return self.get_state()
        if rename_output_device(str(renamed["id"]), str(renamed.get("name") or "Speakers")):
            with self.cfg_lock:
                self.cfg["recording_output_renamed"] = None
            self._save_cfg()
            self._outputs_at = 0.0
            log().info("Restored output name to %r", renamed.get("name"))
            self._footer_message = f"Renamed it back to {renamed.get('name')}."
        else:
            self._footer_message = "Couldn't rename it back (is it unplugged?)."
        return self.get_state()

    def _recording_state(self) -> dict[str, Any]:
        with self.cfg_lock:
            keep = bool(self.cfg.get("keep_audio_in_recordings", True))
            target = str(self.cfg.get("recording_output_id") or "")
        outputs = self._cached_outputs()
        names = {dev_id: name for dev_id, name, _default in outputs}
        if not keep:
            status = "Muted apps are silenced completely (they won't be in recordings)."
        elif not target:
            status = "Pick a recording output below. Until then, muted apps are silenced completely."
        elif target not in names:
            status = "Your recording output isn't connected, so muted apps are silenced completely."
        elif any(dev_id == target and default for dev_id, _n, default in outputs):
            status = (
                "You're listening on your recording output. Pick a different listening output in step 1. "
                "Until then, muted apps are silenced completely."
            )
        else:
            status = f"Ready: muted apps move to {names[target]}."
        with self.cfg_lock:
            renamed = self.cfg.get("recording_output_renamed")
        return {
            "outputs": [{"id": i, "name": n, "default": d} for i, n, d in outputs],
            "status": status,
            "active": bool(self.audio_ctrl.route_mode and target in names),
            "renamed": bool(isinstance(renamed, dict) and renamed.get("id")),
            "game_hidden": self.audio_ctrl.game.active,
            "game_status": self.audio_ctrl.game.status,
        }

    def run_recording_test(self) -> dict[str, Any]:
        """Check (in the background) that muting the output device keeps audio in recordings."""
        if self._recording_test and self._recording_test.get("result") == "running":
            return self.get_state()
        if self.current_want_mute or self.audio_ctrl.has_active_effect:
            self._recording_test = {"result": "unknown", "message": "Wait until audio isn't muted, then try again."}
            return self.get_state()
        self._recording_test = {"result": "running", "message": "Testing... you may hear a short tone."}

        def worker() -> None:
            with self.cfg_lock:
                selected = list(self.cfg.get("selected_apps") or [])
            try:
                with self.apply_lock:
                    game = self.audio_ctrl.game
                    if self.audio_ctrl.route_mode:
                        result, message = run_route_self_test(self.audio_ctrl.route, selected)
                        if result == "pass" and game.active and game.target_id == self.audio_ctrl.route.target_id:
                            # Its sound is on that output too, so it can pass the "OBS hears it" half alone.
                            message += " (Geometry Dash plays there too: pause it during the test for a sure result.)"
                    elif game.active:
                        # Only "Hear Geometry Dash only in recordings" is on: this test is for
                        # muted apps, which then aren't sent to the recording output at all.
                        result, message = (
                            "unknown",
                            "This test is for Keep audio in recordings. To check Hear Geometry Dash only in "
                            "recordings, make a short OBS recording while you play and listen to it.",
                        )
                    else:
                        result, message = (
                            "unknown",
                            "Turn on Keep audio in recordings and pick a recording output, then test.",
                        )
            except Exception as exc:
                # Without this the test would show "running" until GD Quiet restarts.
                result, message = "unknown", f"The test couldn't finish: {exc}"
            log().info("Recording self-test: %s (%s)", result, message)
            self._recording_test = {"result": result, "message": message}

        threading.Thread(target=worker, daemon=True).start()
        return self.get_state()

    def force_restore_all(self) -> dict[str, Any]:
        self._tray_audio_override = None
        self._rules_clear_attempt()   # a rule's mute too (or the next reading muted again)
        self._apply_mute_state(False)
        with self.cfg_lock:
            hk = self.cfg.get("deafen_hotkey")
            auto_deaf = bool(self.cfg.get("auto_deafen", False))
            apps = {str(a).lower() for a in (self.cfg.get("selected_apps") or [])}
            apps |= {str(a).lower() for a in (self.cfg.get("routed_apps_history") or [])}
        with self.apply_lock:
            self.audio_ctrl.restore()
            self.discord_ctrl.set_deafened(False, hk, auto_deaf)   # before the music (see _apply_worker)
            self._sync_media_pause(frozenset())
            # Also apps left muted by an earlier run (a crash, say): GD Quiet no
            # longer knows it muted them, but they're on its mute list.
            fixed: list[str] = []
            for controller in (self.audio_ctrl.apps, self.audio_ctrl.route.fallback):
                try:
                    fixed += controller.unmute_apps(apps)
                except Exception:
                    pass
        moved = self._release_stuck_apps(everything=True)
        if fixed or moved:
            self._footer_message = "Unmuted " + ", ".join(sorted(set(fixed) | set(moved))) + "."
            log().info("Unmute all: %s", self._footer_message)
        return self.get_state()

    # ---- Mute stages ----

    def set_mute_stages(self, stages: Any) -> dict[str, Any]:
        """Steps before the mute %: [{"at": %, "volume": 0-100}] (up to 4)."""
        cleaned = clean_stages(stages)
        with self.cfg_lock:
            self.cfg["mute_stages"] = cleaned
            threshold = float(self.cfg.get("mute_at_percent", 50.0))
        self._save_cfg()
        log().info("Mute stages: %s", ", ".join(f"{st['at']:g}% -> {st['volume']}%" for st in cleaned) or "none")
        late = [st for st in cleaned if st["at"] >= threshold]
        if late:
            self._footer_message = (
                f"A step at {late[0]['at']:g}% won't do anything: it has to come before your mute % ({threshold:g}%)."
            )
        self._reapply_if_active()
        return self.get_state()

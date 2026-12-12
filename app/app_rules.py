"""Rules: running the player's "when / if / do" rules (the Rules tab).

Methods of GDQuietWebApp (web_ui.py), kept in their own file by feature. The
rule format, the text form and conditions are in rules.py.

Events come from what GD Quiet already follows (runs, deaths, bests, levels,
muting, watching) and from a small loop for the rest (heart rate, FPS, the game
opening). A matching rule's actions run on their own thread, so a "wait" never
holds anything up. Actions only use what GD Quiet already does: nothing is ever
sent to Geometry Dash.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any

import psutil

import rules as R
from app_helpers import AppPart
from diagnostics import log
from memory_reader import DIFFICULTY_NAMES
from obs_clips import CLIP_DELAY_S
from screen_reader import split_level_id
from updater import APP_VERSION
from window_audio import play_chime

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class RulesMixin(AppPart):
    """The Rules tab and its engine. Part of GDQuietWebApp (web_ui.py)."""

    RULES_TICK_S = 0.5
    RULE_GAP_S = 1.0              # a rule a rule can cause (muted, watching...) fires at most once a second
    LOOP_TRIGGERS = ("muted", "unmuted", "watching_on", "watching_off")
    RULES_BURST = 20              # ...and all rules together at most this many times
    RULES_BURST_S = 10.0          # ...in this many seconds (two rules can't ping-pong forever)
    FPS_BELOW_FOR_S = 2.0         # FPS under the number this long counts (one slow frame doesn't)
    FPS_REARM_S = 10.0
    GAME_CHECK_S = 2.0
    GAME_IDLE_CHECK_S = 5.0

    def _rules_init(self) -> None:
        """Called once from GDQuietWebApp.__init__ (before the watcher starts)."""
        self._rules_lock = threading.Lock()
        self._rule_audio_override: bool | None = None       # mute / unmute (this attempt)
        self._rule_threshold_override: float | None = None  # mute at (this attempt)
        self._rule_attempt = 0        # goes up each attempt: a "this attempt" action after a wait checks it
        self._rule_paused_apps: set[str] = set()
        self._rule_last_fired: dict[str, float] = {}
        self._rule_reached: set[tuple[str, float]] = set()  # (rule, attempt) a % rule already fired for
        self._rule_burst: deque[float] = deque()
        self._rule_log: deque[dict[str, Any]] = deque(maxlen=40)
        self._rule_session = {"deaths": 0, "attempts": 0}
        self._rule_edges: dict[str, Any] = {"heart_above": {}, "fps_low_since": None, "fps_fired_at": {},
                                            "game": None, "game_checked": 0.0, "watching": None}
        self._rule_stop = threading.Event()
        self._rule_heart_cache: tuple[float, str, dict[str, Any]] = (0.0, "", {})

    # ---- saved rules ----

    def _rules(self) -> list[dict[str, Any]]:
        with self.cfg_lock:
            if not self.cfg.get("rules_enabled", True):
                return []
            return [r for r in (self.cfg.get("rules") or []) if isinstance(r, dict) and r.get("enabled", True)]

    def _rules_using(self, *events: str) -> list[dict[str, Any]]:
        return [r for r in self._rules() if (r.get("when") or {}).get("event") in events]

    # ---- what rules can read ----

    def _rule_values(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.cfg_lock:
            cfg = {k: self.cfg.get(k) for k in ("watch_enabled", "memory_reading_accepted", "memory_read_percent")}
            key = self._active_level_key
            profile = (self.cfg.get("level_profiles") or {}).get(key) if key else None
            profile = dict(profile) if isinstance(profile, dict) else None
        with self.reading_lock:
            reading = self._latest_reading
        pct = reading.percent if reading is not None else None
        # Reading memory now, not just switched on: it falls back to the screen when it can't.
        status = getattr(getattr(self, "watcher", None), "memory_status", None)
        memory_on = bool(cfg["memory_reading_accepted"] and cfg["memory_read_percent"]
                         and isinstance(status, tuple) and status[0] in ("ok", "menu"))
        name, level_id = split_level_id(self._active_level_name) if self._active_level_name else ("", None)
        difficulty = (profile or {}).get("difficulty") or self._active_level_difficulty or ""
        best = attempts = stars = None
        if profile is not None:
            bests = [v for v in (profile.get("gd_best"), profile.get("best_percent")) if isinstance(v, (int, float))]
            best = max(bests) if bests else None
            gd_att = profile.get("gd_attempts")
            attempts = int(gd_att) if isinstance(gd_att, (int, float)) and gd_att > 0 else int(profile.get("attempts") or 0)
            stars = profile.get("stars") if isinstance(profile.get("stars"), (int, float)) else None
        try:
            account = self.auth.to_state()
        except Exception:
            account = {}
        user_raw = account.get("user")
        user: dict[str, Any] = user_raw if isinstance(user_raw, dict) else {}
        try:
            bpm = self.heart.live_bpm
        except Exception:
            bpm = None
        try:
            fps = self.perf.stats.current_fps
        except Exception:
            fps = None
        runs = self.runs
        started = getattr(runs, "_started", False)
        now = time.localtime()
        values: dict[str, Any] = {
            "percent": pct,
            "percent_source": "memory" if memory_on and pct is not None else ("screen" if pct is not None else ""),
            "in_level": bool(getattr(self, "_clip_in_level", False)),
            "level.name": name or "",
            "level.id": str((profile or {}).get("level_id") or level_id or ""),
            "level.difficulty": str(difficulty or ""),
            "level.difficulty_name": DIFFICULTY_NAMES.get(str(difficulty), "") if difficulty else "",
            "level.stars": stars,
            "level.best": best,
            "level.attempts": attempts,
            "level.saved": profile is not None,
            "level.on": bool(profile is not None and profile.get("enabled")),
            "level.mute_at": (profile or {}).get("mute_at_percent") if profile is not None else None,
            "level.favorite": bool(profile is not None and profile.get("favorite")),
            "run.start": runs.start if started else None,
            "run.from_start": bool(started and runs.full_run),
            "run.peak": runs.peak if started else None,
            "event.percent": None,
            "heart.bpm": bpm,
            "fps": round(fps, 1) if isinstance(fps, (int, float)) else None,
            "account.signed_in": account.get("status") == "signed_in",
            "account.name": str(user.get("display_name") or "") if account.get("status") == "signed_in" else "",
            "watching": bool(cfg["watch_enabled"] if cfg["watch_enabled"] is not None else True),
            "muted": bool(self.current_want_mute),
            "deafened": bool(self.discord_ctrl.deafened_by_us),
            "memory.on": memory_on,
            "session.deaths": self._rule_session["deaths"],
            "session.attempts": self._rule_session["attempts"],
            "time.hour": now.tm_hour,
            "time.minute": now.tm_min,
            "time.weekday": WEEKDAYS[now.tm_wday],
            **self._rule_status_values(key),
        }
        values.update(extra or {})
        return values

    HEART_STATS_CACHE_S = 5.0

    def _rule_status_values(self, key: str) -> dict[str, Any]:
        """Ping, heart rate details and connection status. Never raises."""
        out: dict[str, Any] = {}

        def safe(name: str, get: Any) -> None:
            try:
                out[name] = get()
            except Exception:
                out[name] = None

        def ping() -> Any:
            # Only while ping measuring is on, and only a recent one (it's measured every 30 s).
            with self.cfg_lock:
                if not self.cfg.get("perf_ping_enabled", False):
                    return None
            pings = list(self.perf.pings)
            return pings[-1][1] if pings and time.time() - pings[-1][0] <= 90.0 else None

        with self.cfg_lock:
            heart_on = bool(self.cfg.get("heart_rate_accepted") and self.cfg.get("heart_rate_enabled"))
            source = str(self.cfg.get("heart_source") or "bluetooth")
            last_sync = self.cfg.get("tracker_last_sync")
        safe("ping", ping)
        safe("heart.status", lambda: str(self.heart.status or "off"))
        out["heart.source"] = source if heart_on else ""
        # The averages read the heart-rate database: at most every few seconds.
        now = time.monotonic()
        stamp, cached_key, stats = self._rule_heart_cache
        if now - stamp >= self.HEART_STATS_CACHE_S or cached_key != key:
            stats = {}
            try:
                session = self.heart_store.session(self.heart.started_at) if heart_on else {}
                stats["heart.avg"] = session.get("avg")
                stats["heart.max"] = session.get("max")
                level = next((lv for lv in self.heart_store.levels() if lv["key"] == key), None) if key else None
                stats["heart.level_avg"] = (level or {}).get("avg_bpm")
                stats["heart.level_max"] = (level or {}).get("max_bpm")
                stats["heart.level_death"] = (level or {}).get("death_bpm")
            except Exception:
                pass
            self._rule_heart_cache = (now, key, stats)
        for name in ("heart.avg", "heart.max", "heart.level_avg", "heart.level_max", "heart.level_death"):
            out[name] = stats.get(name)
        out["game.open"] = self._rule_edges.get("game")
        safe("sync.status", lambda: str(self.level_sync.to_state().get("status") or ""))
        safe("tracker.connected", lambda: bool(self._secret("google_refresh_enc")))
        out["tracker.minutes_since_sync"] = (
            round((time.time() - float(last_sync)) / 60.0, 1)
            if isinstance(last_sync, (int, float)) and not isinstance(last_sync, bool) and last_sync > 0 else None
        )
        safe("obs.connected", lambda: self.obs_clipper.checks.get("connected"))
        safe("obs.recording", lambda: bool(self.obs_clipper._own_recording))
        safe("pulsoid.connected", lambda: bool(self._pulsoid_token()))
        safe("update.available", lambda: bool(self._pending_update is not None and self._pending_update.update_available))
        out["app.version"] = APP_VERSION
        return out

    # ---- events ----

    def _rules_clear_attempt(self) -> None:
        """A new attempt (or out of the level): "this attempt" actions are over."""
        self._rule_audio_override = None
        self._rule_threshold_override = None
        self._rule_attempt += 1

    def _rules_event(self, event: str, **params: Any) -> None:
        """Something happened: run the rules it starts. Never raises (it's called from
        the reading thread)."""
        try:
            matching = self._rules_using(event)
            if not matching:
                return
            values = self._rule_values({"event.percent": params.get("percent")})
            for rule in matching:
                value = (rule.get("when") or {}).get("value")
                if event == "heart_above" and value is not None and params.get("crossed") is not None:
                    if params["crossed"] != value:
                        continue
                if event == "fps_below" and value is not None and params.get("below") is not None:
                    if params["below"] != value:
                        continue
                self._rule_fire(rule, values)
        except Exception as exc:
            log().warning("Rules: %s failed: %s", event, exc)

    def _rule_fire(self, rule: dict[str, Any], values: dict[str, Any], by_hand: bool = False) -> bool:
        now = time.monotonic()
        with self._rules_lock:
            last = self._rule_last_fired.get(rule["id"], -1e9)
            # Only for triggers an action can cause: a quick death and retry must still
            # run "I die" and "An attempt starts" rules every time.
            loops = (rule.get("when") or {}).get("event") in self.LOOP_TRIGGERS
            if not by_hand and loops and now - last < self.RULE_GAP_S:
                return False
            while self._rule_burst and now - self._rule_burst[0] > self.RULES_BURST_S:
                self._rule_burst.popleft()
            if len(self._rule_burst) >= self.RULES_BURST:
                self._rule_note(rule, "Skipped: too many rules ran at once (a rule may be starting another).")
                return False
            self._rule_burst.append(now)
            self._rule_last_fired[rule["id"]] = now
        branch = "do" if R.conditions_true(rule, values) else "else"
        actions = list(rule.get(branch) or [])
        if not actions:
            return False
        threading.Thread(target=self._rule_run, args=(rule, actions, values, branch, self._rule_attempt), daemon=True,
                         name="GDQuiet-Rule").start()
        return True

    def _rule_note(self, rule: dict[str, Any], text: str) -> None:
        self._rule_log.appendleft({"at": time.time(), "rule": str(rule.get("name") or ""), "text": text[:200]})

    def _rule_run(self, rule: dict[str, Any], actions: list[dict[str, Any]], values: dict[str, Any], branch: str,
                  attempt: int = 0) -> None:
        done: list[str] = []
        for action in actions:
            if self._closing or self._rule_stop.is_set():
                return
            if action.get("do") in ("mute", "unmute", "mute_at") and attempt != self._rule_attempt:
                # After a wait the attempt it was for is over: don't carry it into the next one.
                done.append(f"{action.get('do')} skipped (that attempt was over)")
                continue
            try:
                result = self._rule_action(action, values)
            except Exception as exc:
                result = f"{action.get('do')} failed: {exc}"
            if result:
                done.append(result)
        what = "; ".join(done) or "done"
        self._rule_note(rule, ("Otherwise: " if branch == "else" else "") + what)
        # Only the kinds of action in the log: an alert's filled-in text can hold the
        # Discord name ({account.name}), and the log goes into sent reports.
        log().info("Rule ran (%s): %s", branch, ", ".join(str(a.get("do")) for a in actions))

    # ---- actions ----

    def _rule_action(self, action: dict[str, Any], values: dict[str, Any]) -> str:
        kind = action.get("do")
        if kind == "mute":
            self._rule_audio_override = True
            return "muted"
        if kind == "unmute":
            self._rule_audio_override = False
            return "unmuted"
        if kind == "mute_at":
            self._rule_threshold_override = float(action.get("value") or 0.0)
            return f"muting at {R.show_value(self._rule_threshold_override)}%"
        if kind in ("deafen", "undeafen"):
            with self.cfg_lock:
                hk = self.cfg.get("deafen_hotkey")
            if not isinstance(hk, dict):
                return "no Discord hotkey set (Discord deafen tab)"
            self.discord_ctrl.set_deafened(kind == "deafen", hk, True)
            return "deafened" if kind == "deafen" else "undeafened"
        if kind == "pause_music":
            app = str(action.get("app") or "")
            if app:
                apps = [app]
            else:
                with self.cfg_lock:
                    # Your apps set to Pause (Audio mixer), or your apps to mute if none are.
                    apps = sorted({str(a).lower() for a in self.cfg.get("pause_apps") or []}
                                  or {str(a).lower() for a in self.cfg.get("selected_apps") or []})
            before = set(self.media.paused_apps)
            paused = self.media.pause(apps) if apps else []
            # Only what this paused: music GD Quiet's own muting paused stays its to resume.
            new = (set(paused) - before) & set(apps)
            self._rule_paused_apps |= new
            return f"paused {', '.join(sorted(new))}" if new else "nothing was playing"
        if kind == "play_music":
            apps, self._rule_paused_apps = sorted(self._rule_paused_apps), set()
            resumed = self.media.resume(apps) if apps else []
            return f"played {', '.join(resumed)}" if resumed else "nothing to play"
        if kind == "clip":
            with self.cfg_lock:
                on = bool(self.cfg.get("obs_clip_enabled", False))
            if not on:
                return "OBS clips are off (OBS tab)"
            name = R.fill_in(str(action.get("text") or ""), values).strip() or f"{values.get('level.name') or 'Geometry Dash'} rule clip"
            started = self.runs.started_at if getattr(self.runs, "_started", False) else None
            queued = self.obs_clipper.save_clip(name, delay_s=CLIP_DELAY_S, rename_to=name, run_started_at=started or None)
            return "clip saving" if queued else "clip skipped (OBS busy)"
        if kind == "alert":
            text = R.fill_in(str(action.get("text") or ""), values)
            self._raise_alert(text)
            self._footer_message = text
            return f"alert: {text}"
        if kind == "sound":
            play_chime(str(action.get("sound") or "best"))
            return "sound"
        if kind == "watching":
            self.set_setting("watch_enabled", bool(action.get("on")))
            return "watching on" if action.get("on") else "watching off"
        if kind == "app_volume":
            self.set_app_mute_volume(str(action.get("app") or ""), action.get("value"), "")
            return f"{action.get('app')} at {R.show_value(action.get('value'))}%"
        if kind == "sync_tracker":
            if not self._secret("google_refresh_enc"):
                return "Tracker isn't connected"
            self.tracker_sync_now()
            return "Tracker syncing"
        if kind == "sync_levels":
            self.sync_levels_now()
            return "levels syncing"
        if kind == "wait":
            self._rule_stop.wait(max(0.0, min(R.MAX_WAIT_S, float(action.get("value") or 0.0))))
            return ""
        return ""

    # ---- the loop for heart rate, FPS, the game and watching ----

    def _rules_loop(self) -> None:
        while not self._closing and not self._rule_stop.wait(self.RULES_TICK_S):
            try:
                self._rules_tick(time.monotonic())
            except Exception as exc:
                log().warning("Rules: %s", exc)

    def _rules_tick(self, now: float) -> None:
        edges = self._rule_edges
        with self.cfg_lock:
            watching = bool(self.cfg.get("watch_enabled", True))
        if edges["watching"] is not None and watching != edges["watching"]:
            self._rules_event("watching_on" if watching else "watching_off")
        edges["watching"] = watching

        heart_rules = self._rules_using("heart_above")
        if heart_rules:
            try:
                bpm = self.heart.live_bpm
            except Exception:
                bpm = None
            for value in {float((r.get("when") or {}).get("value") or 0) for r in heart_rules}:
                above = isinstance(bpm, (int, float)) and bpm > value
                if above and not edges["heart_above"].get(value):
                    self._rules_event("heart_above", crossed=value)
                edges["heart_above"][value] = above

        fps_rules = self._rules_using("fps_below")
        if fps_rules:
            try:
                fps = self.perf.stats.current_fps
            except Exception:
                fps = None
            in_level = bool(getattr(self, "_clip_in_level", False))
            for value in {float((r.get("when") or {}).get("value") or 0) for r in fps_rules}:
                low = in_level and isinstance(fps, (int, float)) and fps < value
                since = edges.setdefault("fps_since", {})
                if not low:
                    since.pop(value, None)
                    continue
                since.setdefault(value, now)
                fired = edges["fps_fired_at"].get(value, -1e9)
                if now - since[value] >= self.FPS_BELOW_FOR_S and now - fired >= self.FPS_REARM_S:
                    edges["fps_fired_at"][value] = now
                    self._rules_event("fps_below", below=value)

        # Checked always (the game.open variable), more often when a rule waits for it.
        game_rules = bool(self._rules_using("game_opens", "game_closes"))
        if now - edges["game_checked"] >= (self.GAME_CHECK_S if game_rules else self.GAME_IDLE_CHECK_S):
            edges["game_checked"] = now
            with self.cfg_lock:
                target = str(self.cfg.get("target_process") or "geometrydash.exe").lower()
            try:
                running = any(str(p.info.get("name") or "").lower() == target for p in psutil.process_iter(["name"]))
            except Exception:
                running = edges["game"]
            if game_rules and edges["game"] is not None and running is not None and running != edges["game"]:
                self._rules_event("game_opens" if running else "game_closes")
            edges["game"] = running

    # ---- hooks (called from the reading flow) ----

    def _rules_on_runs(self, events: list[dict[str, Any]], new_attempt: bool) -> None:
        """After the run tracker: deaths, bests, completions, new attempts and % reached."""
        # "This attempt" ends when the attempt does (a death, finishing, leaving): not when
        # one starts, which also happens on opening a level and cancelled a "When I open a
        # level: mute" rule before it could run.
        if any(e.get("type") in ("run_end", "complete") for e in events):
            self._rules_clear_attempt()
        if new_attempt:
            self._rule_session["attempts"] += 1
        for event in events:
            if event.get("type") == "run_end" and not event.get("completed"):
                self._rule_session["deaths"] += 1
                self._rules_event("died", percent=event.get("peak"))
            elif event.get("type") == "complete":
                self._rules_event("level_complete", percent=100.0)
        if new_attempt:
            self._rules_event("attempt_starts")
        self._rules_check_reached()

    def _rules_check_reached(self) -> None:
        runs = self.runs
        if not getattr(runs, "_started", False):
            return
        rules = self._rules_using("percent_reaches")
        if not rules:
            return
        attempt = float(runs.started_at)
        origin = float(getattr(runs, "origin", 0.0) or 0.0)
        for rule in rules:
            target = float((rule.get("when") or {}).get("value") or 0.0)
            key = (rule["id"], attempt)
            # Reached in this attempt, from below (a start position past it doesn't count).
            if runs.peak >= target and origin < target and key not in self._rule_reached:
                self._rule_reached.add(key)
                if len(self._rule_reached) > 2000:
                    self._rule_reached = {k for k in self._rule_reached if k[1] == attempt}
                self._rule_fire(rule, self._rule_values({"event.percent": runs.peak}))

    # ---- the Rules tab ----

    def get_rules(self) -> dict[str, Any]:
        with self.cfg_lock:
            saved = [dict(r) for r in self.cfg.get("rules") or [] if isinstance(r, dict)]
            enabled = bool(self.cfg.get("rules_enabled", True))
        values = self._rule_values()
        return {
            "enabled": enabled,
            "rules": [{**r, "summary": R.describe(r), "code": R.rule_code(r)} for r in saved],
            "triggers": [{"id": k, "label": v[0], "unit": v[1]} for k, v in R.TRIGGERS.items()],
            "variables": [{"name": k, "label": v[0], "kind": v[1], "value": R.show_value(values.get(k))}
                          for k, v in R.VARIABLES.items()],
            "ops": [{"id": k, "label": v} for k, v in R.OPS.items()],
            "actions": [{"id": k, "label": v[0], "params": [{"name": p, "kind": t, "label": lbl} for p, t, lbl in v[1]]}
                        for k, v in R.ACTIONS.items()],
            "sounds": list(R.SOUNDS),
            "log": list(self._rule_log)[:20],
            "max_rules": R.MAX_RULES,
        }

    def save_rule(self, rule: Any) -> dict[str, Any]:
        """Add or change a rule (its id says which). An error comes back as "error"."""
        try:
            clean = R.clean_rule(rule)
        except R.RuleError as exc:
            return {**self.get_rules(), "error": str(exc)}
        with self.cfg_lock:
            saved = [r for r in self.cfg.get("rules") or [] if isinstance(r, dict)]
            ids = [r.get("id") for r in saved]
            if clean["id"] in ids:
                saved[ids.index(clean["id"])] = clean
            elif len(saved) >= R.MAX_RULES:
                return {**self.get_rules(), "error": f"You can have up to {R.MAX_RULES} rules."}
            else:
                saved.append(clean)
            self.cfg["rules"] = saved
        self._save_cfg()
        log().info("Rule saved (%s)", clean["when"]["event"])
        return {**self.get_rules(), "saved_id": clean["id"]}

    def delete_rule(self, rule_id: str) -> dict[str, Any]:
        with self.cfg_lock:
            saved = [r for r in self.cfg.get("rules") or [] if isinstance(r, dict)]
            kept = [r for r in saved if r.get("id") != rule_id]
            changed = len(kept) != len(saved)
            self.cfg["rules"] = kept
        if changed:
            self._save_cfg()
        return self.get_rules()

    def set_rule_enabled(self, rule_id: str, enabled: bool) -> dict[str, Any]:
        with self.cfg_lock:
            saved = [dict(r) for r in self.cfg.get("rules") or [] if isinstance(r, dict)]
            for r in saved:
                if r.get("id") == rule_id:
                    r["enabled"] = bool(enabled)
            self.cfg["rules"] = saved
        self._save_cfg()
        return self.get_rules()

    def parse_rule_code(self, text: str) -> dict[str, Any]:
        """The Code view: its text as a rule (not saved), or the error and its line."""
        try:
            return {"rule": R.parse_rule(text)}
        except R.RuleError as exc:
            return {"error": str(exc), "line": exc.line}

    def rule_to_code(self, rule: Any) -> dict[str, Any]:
        """A rule being built (not saved yet) in its text form, or why it can't be shown."""
        try:
            return {"code": R.rule_code(R.clean_rule(rule))}
        except R.RuleError as exc:
            return {"error": str(exc)}

    def run_rule_now(self, rule_id: str) -> dict[str, Any]:
        """"Run now": the rule's conditions are checked now and its actions run (no trigger needed)."""
        with self.cfg_lock:
            rule = next((r for r in self.cfg.get("rules") or [] if isinstance(r, dict) and r.get("id") == rule_id), None)
        if rule is not None and not self._rule_fire(rule, self._rule_values(), by_hand=True):
            self._rule_note(rule, "Ran by hand: its conditions weren't true and it has no Otherwise actions.")
        return self.get_rules()

"""Rules tab: the rule format, its text form ("code"), conditions, and the engine."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401

import config  # noqa: E402
import rules as R  # noqa: E402
from _helpers import fake  # noqa: E402
from screen_reader import ScreenReading  # noqa: E402
from test_bug_hunt import make_app  # noqa: E402

CODE = '''rule "Demon focus"   # a note
when percent_reaches 50
if level.difficulty contains demon and heart.bpm > 120
do
  deafen
  alert "Locked in on {level.name} \\"go\\""
  wait 2
otherwise
  alert "Not a demon"
end
'''


def reading(pct: float | None, mute: bool = False) -> ScreenReading:
    return ScreenReading(percent=pct, raw_text="", should_mute=mute, is_playing=pct is not None,
                         status_text="", preview_image=None)


def settle(app: Any, until: Any, timeout: float = 2.0) -> None:
    """Rule actions run on their own threads: wait until `until()` is true."""
    end = time.monotonic() + timeout
    while time.monotonic() < end and not until():
        time.sleep(0.01)


class RuleTextTests(unittest.TestCase):
    def test_code_reads_and_writes_back_the_same_rule(self) -> None:
        rule = R.parse_rule(CODE)
        self.assertEqual(rule["when"], {"event": "percent_reaches", "value": 50.0})
        self.assertEqual(rule["if"][1], {"var": "heart.bpm", "op": ">", "value": 120.0})
        self.assertEqual(rule["do"][1]["text"], 'Locked in on {level.name} "go"')
        again = R.parse_rule(R.rule_code(rule))
        again["id"] = rule["id"]
        self.assertEqual(again, rule)

    def test_mistakes_say_which_line(self) -> None:
        for text, line in (("when died\ndo\n  fly", 3), ('when died\ndo\n  alert "open', 3), ("do\n sound", 1),
                           ("when died\nif level.name\ndo\nsound", 2), ("when died\ndo\n watching", 3),
                           ("when died\nif percent > 1 and percent < 9 or in_level == yes\ndo\nsound", 2)):
            with self.assertRaises(R.RuleError) as ctx:
                R.parse_rule(text)
            self.assertEqual(ctx.exception.line, line, text)

    def test_pasted_curly_quotes_and_capitals_work(self) -> None:
        rule = R.parse_rule("rule “My rule”\nWHEN Died\nif Level.Name == “Bloodbath”\nDO\n Alert “Yo”")
        self.assertEqual((rule["name"], rule["if"][0]["var"], rule["do"][0]["text"]), ("My rule", "level.name", "Yo"))
        self.assertEqual(R.fill_in("{Level.Name}!", {"level.name": "Bloodbath"}), "Bloodbath!")

    def test_invisible_direction_marks_are_removed(self) -> None:
        rule = R.clean_rule({"name": "‮evil", "when": {"event": "died"}, "do": [{"do": "sound"}]})
        self.assertEqual(rule["name"], "evil")

    def test_damaged_rules_are_left_out_on_load(self) -> None:
        data = dict(config.DEFAULT_CONFIG, rules=[{"x": 1}, "y", None,
                                                  {"when": {"event": "died"}, "do": [{"do": "sound"}]}])
        config.fix_setting_types(data)
        self.assertEqual([r["when"]["event"] for r in data["rules"]], ["died"])


class ConditionTests(unittest.TestCase):
    def test_numbers_text_and_yes_no(self) -> None:
        values = {"percent": 55.5, "level.name": "Bloodbath", "in_level": True, "level.id": "10565740", "fps": None}
        check = lambda var, op, value=None: R.condition_true({"var": var, "op": op, "value": value}, values)  # noqa: E731
        self.assertTrue(check("percent", ">", 50))
        self.assertFalse(check("fps", "<", 30))            # nothing to compare: false, not a crash
        self.assertTrue(check("level.name", "==", "bloodbath"))
        self.assertTrue(check("level.name", "startswith", "Blood"))
        self.assertTrue(check("in_level", "==", "yes"))
        self.assertTrue(check("level.id", "==", 10565740))
        self.assertTrue(check("fps", "isempty"))
        self.assertEqual(R.fill_in("{level.name} at {percent}% {nope}", values), "Bloodbath at 55.5% {nope}")


class EngineTests(unittest.TestCase):
    def setUp(self) -> None:
        cfg = dict(config.DEFAULT_CONFIG, level_profiles={
            "id:1": {"name": "Bloodbath", "level_id": "1", "enabled": True, "mute_at_percent": 90.0,
                     "difficulty": "extreme_demon", "best_percent": 40.0}})
        _web_ui, self.app, self.done = make_app(cfg)
        self.app._active_level_key, self.app._active_level_name = "id:1", "Bloodbath (1)"

    def tearDown(self) -> None:
        self.done()

    def add(self, **rule: Any) -> None:
        out = self.app.save_rule(rule)
        self.assertNotIn("error", out)

    def play(self, values: list[float]) -> None:
        for p in values:
            self.app._on_screen_reading(reading(p))

    def logged(self) -> list[str]:
        return [entry["rule"] for entry in self.app._rule_log]

    def test_quick_deaths_run_every_death_and_attempt_rule(self) -> None:
        self.add(name="death", when={"event": "died"}, do=[{"do": "sound"}])
        self.add(name="attempt", when={"event": "attempt_starts"}, do=[{"do": "sound"}])
        with patch("app_rules.play_chime"):
            self.play([i * 0.5 for i in range(20)])    # 0-9.5%
            self.play([0.0, 0.0, 0.5, 1.0, 1.5])        # died, retried
            self.play([0.0, 0.0, 0.5])                  # died again within a second
            settle(self.app, lambda: self.logged().count("death") == 2)
        self.assertEqual(self.logged().count("death"), 2)
        self.assertEqual(self.app._rule_session["deaths"], 2)

    def test_reaching_a_percent_mutes_for_that_attempt_only(self) -> None:
        self.add(name="reach", when={"event": "percent_reaches", "value": 30},
                 **{"if": [{"var": "level.difficulty", "op": "contains", "value": "demon"}]}, do=[{"do": "mute"}])
        self.play([i * 0.5 for i in range(80)])          # to 39.5%
        settle(self.app, lambda: self.app._rule_audio_override is True)
        self.play([39.5])
        self.assertTrue(self.app.current_want_mute)
        self.play([0.0, 0.0])                            # died: this attempt's mute ends
        self.assertIsNone(self.app._rule_audio_override)

    def test_a_mute_after_a_wait_isnt_carried_into_the_next_attempt(self) -> None:
        self.add(name="late", when={"event": "attempt_starts"}, do=[{"do": "wait", "value": 0.3}, {"do": "mute"}])
        self.play([0.0, 0.5, 1.0, 1.5, 2.0])
        self.play([0.0, 0.0])                            # died before the wait ended
        time.sleep(0.5)
        settle(self.app, lambda: any("skipped" in e["text"] for e in self.app._rule_log))
        self.assertTrue(any("skipped" in e["text"] for e in self.app._rule_log))

    def test_opening_a_level_can_mute(self) -> None:
        self.add(name="open", when={"event": "level_starts"}, do=[{"do": "mute"}])
        self.app._tell_clipper_level(True)
        settle(self.app, lambda: self.app._rule_audio_override is True)
        self.play([0.0, 0.5, 1.0])                       # the first attempt starts: still muted
        self.assertTrue(self.app._rule_audio_override)

    def test_unmute_all_and_the_off_switch_end_a_rule_mute(self) -> None:
        self.app._rule_audio_override = True
        self.app.force_restore_all()
        self.assertIsNone(self.app._rule_audio_override)
        self.app._rule_audio_override = True
        self.app.set_setting("rules_enabled", False)
        self.assertIsNone(self.app._rule_audio_override)

    def test_mute_at_reaches_the_watcher_for_this_attempt(self) -> None:
        self.app._rule_threshold_override = 20.0
        self.assertEqual(self.app._watcher_settings()["mute_at_percent"], 20.0)

    def test_two_rules_cant_start_each_other_forever(self) -> None:
        self.add(name="a", when={"event": "muted"}, do=[{"do": "unmute"}])
        self.add(name="b", when={"event": "unmuted"}, do=[{"do": "mute"}])
        rule = self.app.cfg["rules"][0]
        values = self.app._rule_values()
        self.assertTrue(self.app._rule_fire(rule, values))
        self.assertFalse(self.app._rule_fire(rule, values))    # again within a second: no

    def test_pause_music_only_takes_back_what_it_paused(self) -> None:
        # Spotify was already paused by GD Quiet's own muting: only Chrome is the rule's.
        self.app.cfg["selected_apps"] = ["spotify.exe", "chrome.exe"]
        media = self.app.media
        media.paused_apps = ["spotify.exe"]
        with patch.object(media, "pause", return_value=["spotify.exe", "chrome.exe"]):
            self.app._rule_action({"do": "pause_music", "app": ""}, {})
        self.assertEqual(self.app._rule_paused_apps, {"chrome.exe"})

    def test_rules_stay_out_of_the_polled_state_and_the_log(self) -> None:
        self.add(name="secret", when={"event": "died"}, do=[{"do": "alert", "text": "Hi {account.name}"}])
        self.assertNotIn("rules", self.app.get_state(slim=True)["cfg"])   # what the page polls
        rule = self.app.cfg["rules"][0]
        with self.assertLogs("gdquiet", level="INFO") as logs:
            self.app._rule_run(rule, rule["do"], {"account.name": "Someone"}, "do", self.app._rule_attempt)
        self.assertFalse(any("Someone" in line for line in logs.output))

    def test_memory_counts_only_while_memory_is_read(self) -> None:
        self.app.cfg.update(memory_reading_accepted=True, memory_read_percent=True)
        fake(self.app.watcher).memory_status = ("error", "not found")   # (the watcher is a stand-in)
        self.assertFalse(self.app._rule_values()["memory.on"])
        fake(self.app.watcher).memory_status = ("ok", "")
        self.assertTrue(self.app._rule_values()["memory.on"])

    def test_ping_heart_and_status_variables(self) -> None:
        self.app.perf.pings.append((time.time(), 42.0))
        self.assertIsNone(self.app._rule_values()["ping"])        # ping measuring is off: no stale number
        self.app.cfg["perf_ping_enabled"] = True
        values = self.app._rule_values()
        self.assertEqual(values["ping"], 42.0)
        for name in ("heart.status", "heart.level_avg", "game.open", "sync.status", "tracker.connected",
                     "obs.connected", "obs.recording", "pulsoid.connected", "update.available", "app.version"):
            self.assertIn(name, values)
            self.assertIn(name, R.VARIABLES)
        self.assertFalse(values["update.available"])
        rule = R.parse_rule("when died\nif ping > 100 and sync.status == error\ndo\n  alert \"Lag {ping}ms\"")
        self.assertEqual(R.fill_in(rule["do"][0]["text"], values), "Lag 42ms")

    def test_the_page_calls(self) -> None:
        out = self.app.save_rule({"name": "x", "when": {"event": "died"}, "do": []})
        self.assertIn("error", out)
        out = self.app.parse_rule_code("when died\ndo\n  fly")
        self.assertEqual(out["line"], 3)
        self.add(name="x", when={"event": "died"}, do=[{"do": "sound"}])
        rid = self.app.cfg["rules"][0]["id"]
        self.assertFalse(self.app.set_rule_enabled(rid, False)["rules"][0]["enabled"])
        self.assertEqual(self.app.delete_rule(rid)["rules"], [])
        json.dumps(self.app.get_rules(), allow_nan=False)


class TrackerTabTests(unittest.TestCase):
    def load(self, saved: dict[str, Any] | None) -> dict[str, Any]:
        path = Path(tempfile.mkdtemp()) / "config.json"
        if saved is not None:
            path.write_text(json.dumps(saved), encoding="utf-8")
        with patch.object(config, "config_path", return_value=path):
            return config.load_config()

    def test_hidden_until_turned_on_but_not_for_someone_using_it(self) -> None:
        self.assertIn("tracker", self.load(None)["hidden_tabs"])
        self.assertEqual(self.load({"hidden_tabs": ["heart"]})["hidden_tabs"], ["heart", "tracker"])
        self.assertEqual(self.load({"hidden_tabs": [], "tracker_sheet_id": "abc"})["hidden_tabs"], [])
        shown_again = self.load({"hidden_tabs": []})
        shown_again["hidden_tabs"] = []
        self.assertEqual(self.load(shown_again)["hidden_tabs"], [])   # only once


if __name__ == "__main__":
    unittest.main()

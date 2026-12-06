"""Tracker (Google Sheets): what gets written, without the network."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401

import config  # noqa: E402
import sheets_sync as ss  # noqa: E402
from test_bug_hunt import make_app  # noqa: E402

# The header row of the developer's own sheet (typos and line breaks included).
THEIR_HEADER = ["Level", "Best from 0  \n(link video if \npossible)", "StartPOS Best\n (link video if \npossible)",
                "Attempts ", "DIfficulity ", "Status", "Rated (top #)\nWebsite  "]
OPTS = {"add": "played", "best": True, "startpos": True, "attempts": True, "difficulty": True}


def level(key, name, **kw):
    base = {"key": key, "name": name, "level_id": None, "best": None, "sp_start": None, "attempts": 0,
            "gd_attempts": None, "difficulty": None, "beaten": False}
    base.update(kw)
    return base


def writes(plan):
    return {d["range"].split("!")[1]: d["values"][0][0] if len(d["values"][0]) == 1 else d["values"][0] for d in plan["data"]}


class ColumnTests(unittest.TestCase):
    def test_reads_the_developers_sheet(self) -> None:
        self.assertEqual(ss.find_columns(THEIR_HEADER), {"name": 0, "best": 1, "startpos": 2, "attempts": 3, "difficulty": 4})

    def test_reads_the_template(self) -> None:
        self.assertEqual(ss.find_columns(ss.HEADERS), {"name": 0, "best": 1, "startpos": 2, "attempts": 3, "difficulty": 4})

    def test_links(self) -> None:
        sid = "1yctPNsiqAxUNnNMZz3czLxL7GlgHnUabOMxBrHpAYqo"
        self.assertEqual(ss.parse_sheet_id(f"https://docs.google.com/spreadsheets/d/{sid}/edit?usp=sharing"), sid)
        self.assertEqual(ss.parse_sheet_id(sid), sid)
        self.assertIsNone(ss.parse_sheet_id("https://example.com/nope"))


class PlanTests(unittest.TestCase):
    def test_a_new_level_goes_under_the_last_one(self) -> None:
        rows = [["Stereo Madness", 100, "-", 79, "Easy", "Finished", "-"], ["", "", "", "", "", "Not ready", "-"]]
        lv = level("id:1", "Bloodbath", best=42.5, sp_start=30, attempts=12, difficulty="extreme_demon")
        plan = ss.plan_sync(THEIR_HEADER, rows, [lv], OPTS, {}, "Kody")
        self.assertEqual(writes(plan), {"A3": "Bloodbath", "B3": 42.5, "C3": "30-100", "D3": 12, "E3": "Extreme 😈"})
        self.assertEqual(plan["added"], 1)

    def test_numbers_only_go_up_and_text_is_left_alone(self) -> None:
        rows = [["Bloodbath", 60, "https://youtu.be/x", 5000, "Extreme 😈"]]
        lv = level("id:1", "bloodbath", best=42.0, sp_start=10, attempts=50, gd_attempts=4000, difficulty="insane_demon")
        plan = ss.plan_sync(THEIR_HEADER, rows, [lv], OPTS, {}, "Kody")
        self.assertEqual(plan["data"], [])            # lower best, link in StartPOS, lower count, own difficulty

    def test_raises_best_and_startpos(self) -> None:
        rows = [["Bloodbath", 30, "40-100", "", ""]]
        lv = level("id:1", "Bloodbath", best=55.0, sp_start=25.0, difficulty="extreme_demon")
        self.assertEqual(writes(ss.plan_sync(THEIR_HEADER, rows, [lv], OPTS, {}, "Kody")),
                         {"B2": 55, "C2": "25-100", "E2": "Extreme 😈"})

    def test_attempts_are_added_to_a_count_you_typed(self) -> None:
        rows = [["Clubstep", 100, "55-100", 2417, "Demon"]]
        first = ss.plan_sync(THEIR_HEADER, rows, [level("id:2", "Clubstep", attempts=10)], OPTS, {}, "Kody")
        self.assertEqual(first["data"], [])          # first time: GD Quiet starts counting from your number
        again = ss.plan_sync(THEIR_HEADER, rows, [level("id:2", "Clubstep", attempts=25)], OPTS, first["memory"], "Kody")
        self.assertEqual(writes(again), {"D2": 2432})   # 15 new attempts

    def test_gd_s_own_count_wins_when_higher(self) -> None:
        rows = [["Clubstep", 100, "", 2417, "Demon"]]
        plan = ss.plan_sync(THEIR_HEADER, rows, [level("id:2", "Clubstep", attempts=3, gd_attempts=2500)], OPTS, {}, "Kody")
        self.assertEqual(writes(plan), {"D2": 2500})

    def test_which_levels_get_a_row(self) -> None:
        levels = [level("a", "Played", best=5.0), level("b", "Never played"),
                  level("c", "A demon", attempts=3, difficulty="hard_demon"), level("d", "Beaten", best=100.0, beaten=True)]
        names = lambda mode: [c["level"] for c in ss.plan_sync(["Level"], [], levels, {**OPTS, "add": mode}, {}, "x")["changes"]]  # noqa: E731
        self.assertEqual(names("played"), ["Played", "A demon", "Beaten"])
        self.assertEqual(names("demons"), ["A demon"])
        self.assertEqual(names("beaten"), ["Beaten"])
        self.assertEqual(names("none"), [])

    def test_main_level_demons_are_plain_demon(self) -> None:
        self.assertEqual(ss.sheet_difficulty({"difficulty": "hard_demon", "level_id": "14"}), "Demon")
        self.assertEqual(ss.sheet_difficulty({"difficulty": "hard_demon", "level_id": "999"}), "Hard 😈")
        self.assertEqual(ss.sheet_difficulty({"difficulty": "auto"}), "")

    def test_template_rows_past_the_formulas_get_them(self) -> None:
        plan = ss.plan_sync(ss.HEADERS, [], [level("a", "New", best=5.0)], OPTS, {}, "Levels", formulas_in=[])
        self.assertIn("F2:H2", " ".join(d["range"] for d in plan["data"]))

    def test_a_sheet_without_a_level_column(self) -> None:
        with self.assertRaises(ss.SheetsError):
            ss.plan_sync(["Name of thing", "Score"], [], [], OPTS, {}, "x")


class TemplateTests(unittest.TestCase):
    def test_no_ones_levels_in_it(self) -> None:
        values = ss.template_values()
        self.assertEqual(values[0], ss.HEADERS)
        self.assertTrue(all(row[:5] == ["", "", "", "", ""] for row in values[1:]))

    def test_the_status_formula_matches_the_original(self) -> None:
        status, rated, sort = ss.row_formulas(7)
        self.assertEqual(status, '=IF(B7=100, "Finished", IF(OR(C7="", C7="-", NOT(ISNUMBER(B7))), "Not ready", '
                                 'IFERROR(IF(VALUE(REGEXEXTRACT(TO_TEXT(C7), "\\d+")) <= B7, "Ready", "Not ready"), '
                                 'IF(VALUE(C7) <= B7, "Ready", "Not ready"))))')
        self.assertEqual(rated, '=IF(LEFT(LOWER(TRIM(E7)),7)="extreme", "", "-")')
        self.assertIn('"extreme 😈"', sort)

    def test_dropdown_has_every_difficulty(self) -> None:
        rule = next(r for r in ss.template_requests(0) if "setDataValidation" in r)["setDataValidation"]["rule"]
        self.assertEqual([v["userEnteredValue"] for v in rule["condition"]["values"]], ss.SHEET_DIFFICULTIES)


class AppTests(unittest.TestCase):
    def test_off_until_turned_on(self) -> None:
        self.assertIs(config.DEFAULT_CONFIG["tracker_enabled"], False)

    def test_startpos_best_and_copies(self) -> None:
        web_ui, app, done = make_app()
        try:
            with app.cfg_lock:
                app.cfg["level_profiles"] = {
                    "id:1": {"name": "Bloodbath", "level_id": "1", "best_percent": 40.0, "attempts": 9},
                    "bloodbath startpos": {"name": "Bloodbath Startpos", "best_percent": 100.0},
                }
            app._note_startpos_complete("id:1", 50.0)
            app._note_startpos_complete("bloodbath startpos", 31.2)
            app._note_startpos_complete("id:1", 60.0)            # higher: not a better start
            levels = app._tracker_levels()
            self.assertEqual([lv["name"] for lv in levels], ["Bloodbath"])   # the copy feeds its level
            self.assertEqual(levels[0]["sp_start"], 31.2)
            self.assertEqual(levels[0]["best"], 40.0)
        finally:
            done()

    def test_page_never_sees_or_sets_the_sign_in(self) -> None:
        web_ui, app, done = make_app()
        try:
            api = web_ui.WebApi(app)
            app._set_secret("google_refresh_enc", "refresh-token")
            self.assertNotIn("google_refresh_enc", api.get_state(False, True)["cfg"])
            api.set_setting("google_refresh_enc", "evil")
            self.assertEqual(app._secret("google_refresh_enc"), "refresh-token")
            api.set_setting("tracker_sheet_id", "x" * 40)
            self.assertEqual(app.cfg["tracker_sheet_id"], "")
            t = api.get_tracker()
            self.assertTrue(t["connected"])
            self.assertNotIn("refresh-token", repr(t))
        finally:
            done()

    def test_disconnect_forgets_and_revokes(self) -> None:
        web_ui, app, done = make_app()
        try:
            app._set_secret("google_refresh_enc", "tok")
            with patch.object(ss, "revoke") as revoke:
                web_ui.WebApi(app).tracker_disconnect_google()
                import time as _t
                _t.sleep(0.2)
            revoke.assert_called_once_with("tok")
            self.assertEqual(app._secret("google_refresh_enc"), "")
            self.assertFalse(app.cfg["tracker_enabled"])
        finally:
            done()

    def test_not_set_up_says_so(self) -> None:
        with patch.object(ss, "client_settings", return_value=("", "")):
            import threading
            with self.assertRaises(ss.SheetsError):
                ss.sign_in(lambda url: None, threading.Event())


if __name__ == "__main__":
    unittest.main()


class FakeGoogle(ss.Google):
    """Google Sheets in memory: the developer's sheet's layout, a few rows."""

    def __init__(self) -> None:
        super().__init__("tok")
        self.rows = [THEIR_HEADER, ["Stereo Madness", "100", "-", "79", "Easy", "Finished", "-"],
                     ["Clubstep", "100", "55-100", "2417", "Demon", "Finished", "-"]]
        self.written: list = []

    def values(self, sheet_id, rng, render="FORMATTED_VALUE"):
        if render == "FORMULA":
            # Like the real sheet: the formulas go on past the last level.
            return [r[:5] + ["=IF(...)", "=IF(...)", "=LET(...)"] for r in self.rows[1:]] +                 [["", "", "", "", "", "=IF(...)", "=IF(...)", "=LET(...)"]] * 20
        return self.rows

    def write(self, sheet_id, data):
        self.written.extend(data)


class SyncEndToEndTests(unittest.TestCase):
    def test_sync_with_a_stand_in_google(self) -> None:
        web_ui, app, done = make_app()
        try:
            with app.cfg_lock:
                app.cfg["level_profiles"] = {
                    "id:14": {"name": "Clubstep", "level_id": "14", "best_percent": 100.0, "attempts": 5, "difficulty": "hard_demon"},
                    "id:99": {"name": "Bloodbath (99)", "level_id": "99", "best_percent": 12.0, "attempts": 30,
                              "difficulty": "extreme_demon"},
                }
                app.cfg.update(tracker_sheet_id="s" * 44, tracker_tab="Kody", tracker_enabled=True)
            g = FakeGoogle()
            msg = app._tracker_sync_now(g)
            got = {d["range"]: d["values"][0][0] for d in g.written}
            self.assertEqual(got, {"'Kody'!A4": "Bloodbath", "'Kody'!B4": 12, "'Kody'!C4": "-", "'Kody'!D4": 30,
                                   "'Kody'!E4": "Extreme 😈"})
            self.assertIn("added 1 level", msg)
            self.assertEqual(app.cfg["tracker_memory"]["id:14"], {"attempts": 5})
            g.written.clear()
            self.assertIn("would change 1 level", app._tracker_sync_now(g, dry_run=True))   # Bloodbath (sheet unchanged)
            self.assertEqual(g.written, [])
        finally:
            done()

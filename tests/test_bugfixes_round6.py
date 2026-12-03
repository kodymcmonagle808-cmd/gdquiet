"""Slow unmutes after a death (v6.5.8): one test (or more) each."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access)
from _helpers import fake  # noqa: E402

import screen_reader  # noqa: E402
from test_app import web_app  # noqa: E402
from test_obs_clips import wait_for  # noqa: E402


def frames(deb, values, t0=100.0, dt=0.016, **kw):
    """Feed readings ~60 times a second; returns every (should_mute, is_playing)."""
    kw.setdefault("unmute_on_death", True)
    out, t = [], t0
    for pct in values:
        out.append(deb.update(pct, threshold=30.0, unmute_at_100=True, now=t, **kw))
        t += dt
    return out


class DeathScreenAtStartTests(unittest.TestCase):
    """GD Quiet started (an update) while Geometry Dash sat on the death screen at
    37.68%: it muted at once and stayed muted 38 s, until the next attempt."""

    def test_opening_on_a_death_screen_doesnt_mute(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        out = frames(deb, [37.68] * 200)              # about 3 s of the same %
        self.assertNotIn(True, [m for m, _p in out])
        self.assertTrue(all(p for _m, p in out))      # still in a level
        self.assertTrue(deb.stalled)                   # counts as stopped (dead or paused)

    def test_it_mutes_the_moment_the_percent_moves(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        frames(deb, [37.68] * 50)
        out = frames(deb, [37.70, 37.72], t0=101.0)   # resumed past the mute %
        self.assertEqual(out[0], (True, True))

    def test_a_respawn_from_the_death_screen_plays_normally(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        frames(deb, [37.68] * 50)
        run = [round(i * 0.06, 2) for i in range(700)]   # 0% -> 42% at about 1% per 0.27 s
        out = frames(deb, run, t0=101.0)
        self.assertEqual(out[0], (False, True))
        self.assertEqual(out[-1], (True, True))           # past 30%: muted as usual
        self.assertFalse(deb.stalled)

    def test_a_misread_jump_on_the_death_screen_isnt_play(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        out = frames(deb, [37.0, 37.0, 87.0, 37.0, 37.0, 37.0])   # one frame read as 87%
        self.assertNotIn(True, [m for m, _p in out])

    def test_paused_at_start_also_waits_with_only_unmute_on_pause(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        out = frames(deb, [50.0] * 150, unmute_on_death=False, unmute_on_pause=True)
        self.assertNotIn(True, [m for m, _p in out])

    def test_with_both_settings_off_it_still_mutes_straight_away(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        out = frames(deb, [50.0] * 5, unmute_on_death=False, unmute_on_pause=False)
        self.assertEqual(out[0], (True, True))
        self.assertEqual(out[-1], (True, True))

    def test_after_the_watcher_resets_it_waits_for_movement_again(self) -> None:
        deb = screen_reader.PercentStateDebouncer()
        run = [round(25 + i * 0.02, 2) for i in range(400)]
        self.assertEqual(frames(deb, run)[-1], (True, True))
        deb.reset()                                    # e.g. the game window was lost for a moment
        out = frames(deb, [33.0] * 30, t0=200.0)
        self.assertNotIn(True, [m for m, _p in out])


class DiscordBeforeMusicTests(unittest.TestCase):
    def test_discord_is_undeafened_before_the_music_plays_again(self) -> None:
        """Pressing play goes through Windows' media controls and the app (up to a
        few seconds): Discord's undeafen used to wait for it."""
        with web_app() as (app, _api):
            order: list[str] = []
            app.discord_ctrl.set_deafened = fake(lambda want, *_a: order.append(f"discord {want}"))
            app._sync_media_pause = lambda wanted: order.append(f"music {bool(wanted)}")
            app._apply_mute_state(False)
            self.assertTrue(wait_for(lambda: len(order) >= 2))
            self.assertEqual(order[:2], ["discord False", "music False"])

    def test_unmute_and_undeafen_all_does_discord_first_too(self) -> None:
        with web_app() as (app, api):
            order: list[str] = []
            app.discord_ctrl.set_deafened = fake(lambda want, *_a: order.append("discord"))
            app._sync_media_pause = lambda wanted: order.append("music")
            api.force_restore_all()
            self.assertLess(order.index("discord"), order.index("music"))


if __name__ == "__main__":
    unittest.main()

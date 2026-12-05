"""Imported first by every test file: keeps the tests away from the real app and game.

- APPDATA points at a temporary folder, so config.json, session.bin (the Discord
  sign-in), performance.json and the log are never the player's real ones.
- No log file is written.
- GDQUIET_NO_GAME_ACCESS stops background readers (the Processing tab's FPS
  monitor, the difficulty faces) from opening a Geometry Dash that's running.
- GDQUIET_NO_ONLINE_API keeps update checks off GD Quiet's Cloudflare helper
  (tests that mock GitHub see only GitHub; online_api tests turn it back on).
"""

import os
import tempfile

if not os.environ.get("GDQUIET_TEST_APPDATA"):
    os.environ["GDQUIET_TEST_APPDATA"] = tempfile.mkdtemp(prefix="gdquiet-tests-")
os.environ["APPDATA"] = os.environ["GDQUIET_TEST_APPDATA"]
# The launcher keeps its files (the app, "helper-down.txt") in LOCALAPPDATA.
os.environ["LOCALAPPDATA"] = os.path.join(os.environ["GDQUIET_TEST_APPDATA"], "Local")
os.environ["GDQUIET_NO_LOG_FILE"] = "1"
os.environ["GDQUIET_NO_GAME_ACCESS"] = "1"
os.environ["GDQUIET_NO_ONLINE_API"] = "1"
os.environ["GDQUIET_ASSUME_OBS_RUNNING"] = "1"   # clip tests use a fake OBS (see obs_clips.obs_running)
os.environ["GDQUIET_NO_SOUNDS"] = "1"   # no chimes from the tests (window_audio.play_chime)

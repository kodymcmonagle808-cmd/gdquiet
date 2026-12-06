"""GD Quiet launcher: what the Start menu, desktop and startup shortcuts open.

Like Steam's: the installer only installs this launcher (plus the app as it was
when the installer was built), and the installer never changes. Every time GD
Quiet is opened, the launcher:

1. Copies the app that came with the installer into place, if it's newer than
   the one there (a fresh install, or reinstalling over an older copy).
2. Asks GitHub for the newest release. If it's newer, it downloads that
   release's GDQuiet-App.zip, checks it against GitHub's SHA-256 for the file,
   and swaps it in. A failed or tampered download is thrown away and the
   installed version is kept.
3. Opens the app. With no internet (or GitHub down) it opens the installed one.

With automatic update checks turned off in Settings, step 2 only happens when
"Install update" is clicked in the app. It runs even while Geometry Dash is
open: GD Quiet isn't running yet, so nothing is muted that an update could
bring back.

While an update downloads, a small window shows its progress. The bar keeps
going while GD Quiet starts up (timed from how long it took last time) and
reaches 100% the moment GD Quiet's own window appears, then closes.

GD Quiet (6.4.2+) updates this launcher itself: each app update carries the
newest launcher, and the app swaps it in once this has closed. So a fix here
reaches everyone, not only people who run a new installer.

The app lives in %LOCALAPPDATA%\\GDQuiet\\app, which is always writable even if
GD Quiet was installed somewhere that needs admin rights.

Changing this file changes the installer, which then has to be trusted by
Windows again (and resubmitted to Microsoft), so it stays small and stable. It
deliberately imports nothing from the app.

Arguments: anything not listed is passed on to the app (e.g. --autostart).
  --relaunch-after PID   wait for that GD Quiet to close first (in-app "Install update")
  --target-tag TAG       install exactly that release, even an older one (downgrade)
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable

# Raise this whenever this file changes: GD Quiet replaces an older launcher with the new one.
LAUNCHER_VERSION = 8

GITHUB_REPO = "kodymcmonagle808-cmd/gdquiet"
RELEASES_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=30"
DOWNLOAD_PREFIX = f"https://github.com/{GITHUB_REPO}/releases/download/"
# Where people are sent to download GD Quiet again (its website, with the Setup and help).
DOWNLOAD_PAGE = "https://plugtopower.com/gdquiet"
# GD Quiet's Cloudflare helper (cloudflare/ in the repo): the release list and the app
# zip without GitHub's 60-checks-an-hour limit. GitHub is always the backup, and the
# zip must still match GitHub's SHA-256. Same address as app/online_api.py.
API_BASE = "https://gdquiet-api.plugtopower.com"
# The newest 30, only the fields read here (24 KB; the full list with notes is ~700 KB).
API_RELEASES_URL = f"{API_BASE}/v1/releases?per_page=30&lite=1"
API_DOWNLOAD_PREFIX = f"{API_BASE}/dl/"
API_TIMEOUT_S = 2.5
# Some networks (schools, workplaces) block the helper: after it fails,
# skip it (straight to GitHub) for this long, so a blocked network costs one short wait.
API_SKIP_S = 12 * 3600
API_DOWN_FILE = "helper-down.txt"
APP_ASSET = "GDQuiet-App.zip"
APP_EXE = "GDQuietApp.exe"
VERSION_FILE = "version.txt"
MUTEX_NAME = "Local\\GDQuiet.SingleInstance"   # held by a running GD Quiet (single_instance.py)
CHECK_TIMEOUT_S = 5.0
DOWNLOAD_TIMEOUT_S = 30.0
SHOW_WINDOW_AFTER_S = 0.7   # only show "Checking for updates" if it takes a while
MAX_APP_BYTES = 300 * 1024 * 1024
APP_WINDOW_TITLE = "GD Quiet"   # the app's main window
APP_OPEN_WAIT_S = 20.0
FAILED_NOTICE_S = 2.5
# Moving the app folder can fail for a moment right after GD Quiet closes or the
# update is unpacked (Windows Defender scanning the new exe, a process finishing):
# it's tried again for this long before giving up.
SWAP_RETRY_S = 20.0
LOG_FILE = "launcher.log"
LOG_MAX_BYTES = 64 * 1024
# Share of the bar for each step: download up to DOWNLOADED, installing up to
# INSTALLED, then OPEN_START..100% while GD Quiet starts.
DOWNLOADED = 0.80
INSTALLED = 0.86
OPEN_START = 0.88
OPEN_TIME_FILE = "open_seconds.txt"
DEFAULT_OPEN_S = 4.0
DONE_HOLD_S = 0.25   # show 100% for a moment before the window closes

_VERSION_RE = re.compile(r"^[vV]?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?$")


class LaunchError(Exception):
    pass


# ---------------------------------------------------------------------------
# Versions
# ---------------------------------------------------------------------------


def parse_version(text: str) -> tuple[tuple[int, ...], tuple[str, ...] | None] | None:
    match = _VERSION_RE.fullmatch((text or "").strip())
    if not match:
        return None
    release = tuple(int(p) for p in match.group(1).split("."))
    release += (0,) * (3 - len(release)) if len(release) < 3 else ()
    pre = tuple(p.lower() for p in match.group(2).split(".")) if match.group(2) else None
    return release, pre


def compare_versions(left: str, right: str) -> int:
    """>0 if left is newer, <0 if older, 0 if equal. Unparsable counts as oldest."""
    a, b = parse_version(left), parse_version(right)
    if a is None or b is None:
        return (a is not None) - (b is not None)
    if a[0] != b[0]:
        return 1 if a[0] > b[0] else -1
    if a[1] is None or b[1] is None:
        return 0 if a[1] is b[1] else (1 if a[1] is None else -1)   # a release beats its betas
    for x, y in zip(a[1], b[1]):
        if x == y:
            continue
        if x.isdigit() and y.isdigit():
            return 1 if int(x) > int(y) else -1
        if x.isdigit() != y.isdigit():
            return -1 if x.isdigit() else 1
        return 1 if x > y else -1
    return (len(a[1]) > len(b[1])) - (len(a[1]) < len(b[1]))


# ---------------------------------------------------------------------------
# Where things are
# ---------------------------------------------------------------------------


def launcher_dir() -> Path:
    return Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent


def data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "GDQuiet"


def settings_path() -> Path:
    return Path(os.environ.get("APPDATA") or str(Path.home())) / "GDQuiet" / "config.json"


def read_version(folder: Path) -> str | None:
    try:
        text = (folder / VERSION_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text if parse_version(text) and (folder / APP_EXE).is_file() else None


def _setting(key: str, default: bool) -> bool:
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
        return bool(data.get(key, default)) if isinstance(data, dict) else default
    except Exception:
        return default


def wants_betas() -> bool:
    return _setting("beta_updates", False)


def wants_update_checks() -> bool:
    """Settings > "Check for updates automatically" (on by default)."""
    return _setting("auto_check_updates", True)


# ---------------------------------------------------------------------------
# Picking and checking the download
# ---------------------------------------------------------------------------


def pick_release(releases: Any, installed: str | None, betas: bool, target_tag: str = "") -> dict[str, Any] | None:
    """The release to install, or None to keep what's installed.

    Normally the newest release (betas only if they're switched on) that has
    the app file and is newer than `installed`. With `target_tag`, exactly that
    release, even if it's older (going back from a beta to the latest stable).
    """
    best: tuple[str, dict[str, Any], dict[str, Any]] | None = None
    for release in releases if isinstance(releases, list) else []:
        if not isinstance(release, dict) or release.get("draft"):
            continue
        tag = str(release.get("tag_name") or "").strip()
        if parse_version(tag) is None:
            continue   # not a version (e.g. the permanent "installer" release)
        if target_tag:
            if tag != target_tag:
                continue
        elif release.get("prerelease") and not betas:
            continue
        asset = next(
            (a for a in release.get("assets") or [] if isinstance(a, dict) and a.get("name") == APP_ASSET), None
        )
        if asset is None:
            continue
        if best is None or compare_versions(tag, best[0]) > 0:
            best = (tag, release, asset)
    if best is None:
        return None
    tag, release, asset = best
    if not target_tag and installed and compare_versions(tag, installed) <= 0:
        return None
    digest = str(asset.get("digest") or "")
    url = str(asset.get("browser_download_url") or "")
    if not digest.lower().startswith("sha256:") or not url.startswith(DOWNLOAD_PREFIX):
        return None   # nothing to check it against, or not from this project: don't install
    mirror = str(asset.get("mirror_url") or "")
    return {
        "version": tag.lstrip("vV"),
        "url": url,
        "mirror": mirror if mirror.startswith(API_DOWNLOAD_PREFIX) else "",
        "sha256": digest[7:].strip().lower(),
        "size": int(asset.get("size") or 0),
    }


def _api_down_path() -> Path:
    return data_dir() / API_DOWN_FILE


def _api_enabled() -> bool:
    if os.environ.get("GDQUIET_NO_ONLINE_API"):
        return False
    try:
        down_at = float(_api_down_path().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return True
    return not 0 <= time.time() - down_at < API_SKIP_S


def _note_api(ok: bool) -> None:
    try:
        if ok:
            _api_down_path().unlink(missing_ok=True)
        else:
            _api_down_path().parent.mkdir(parents=True, exist_ok=True)
            _api_down_path().write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def fetch_releases(timeout_s: float = CHECK_TIMEOUT_S) -> list[Any]:
    """The release list: from GD Quiet's Cloudflare helper, else from GitHub."""
    if _api_enabled():
        try:
            req = urllib.request.Request(API_RELEASES_URL, headers={"Accept": "application/json", "User-Agent": "GDQuiet-Launcher"})
            with urllib.request.urlopen(req, timeout=min(timeout_s, API_TIMEOUT_S)) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, list) and data:
                _note_api(True)
                return data
            _note_api(False)
        except Exception:
            _note_api(False)   # GitHub below
    req = urllib.request.Request(
        RELEASES_URL, headers={"Accept": "application/vnd.github+json", "User-Agent": "GDQuiet-Launcher"}
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data if isinstance(data, list) else []


def download(update: dict[str, Any], dest: Path, progress: Callable[[int, int], None] | None = None) -> Path:
    """Download the app zip (from the Cloudflare helper if it has it, else GitHub)
    and check its size and SHA-256. Raises LaunchError."""
    mirror = str(update.get("mirror") or "")
    if mirror.startswith(API_DOWNLOAD_PREFIX) and _api_enabled():
        try:
            return _download_from(mirror, update, dest, progress)
        except LaunchError:
            _note_api(False)   # GitHub below
    return _download_from(str(update["url"]), update, dest, progress)


def _download_from(
    url: str, update: dict[str, Any], dest: Path, progress: Callable[[int, int], None] | None
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(".part")
    hasher, done = hashlib.sha256(), 0
    total = int(update.get("size") or 0)
    req = urllib.request.Request(url, headers={"User-Agent": "GDQuiet-Launcher"})
    try:
        with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT_S) as resp, part.open("wb") as out:
            total = total or int(resp.headers.get("Content-Length") or 0)
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                done += len(chunk)
                if done > MAX_APP_BYTES:
                    raise LaunchError("The download is far bigger than GD Quiet should be.")
                out.write(chunk)
                hasher.update(chunk)
                if progress:
                    progress(done, total)
        if update.get("size") and done != int(update["size"]):
            raise LaunchError("The download didn't finish.")
        if hasher.hexdigest().lower() != str(update["sha256"]).lower():
            raise LaunchError("The download didn't match GitHub's checksum, so it wasn't used.")
        part.replace(dest)
        return dest
    except LaunchError:
        part.unlink(missing_ok=True)
        raise
    except Exception as exc:
        part.unlink(missing_ok=True)
        raise LaunchError(f"Download failed: {exc}") from exc


# ---------------------------------------------------------------------------
# Installing into %LOCALAPPDATA%\GDQuiet\app
# ---------------------------------------------------------------------------


def _check_app_folder(folder: Path, version: str | None = None) -> None:
    exe = folder / APP_EXE
    try:
        head = exe.read_bytes()[:2] if exe.is_file() else b""
    except OSError:
        head = b""
    if head != b"MZ":
        raise LaunchError("The update doesn't contain GD Quiet.")
    found = read_version(folder)
    if found is None or (version and compare_versions(found, version) != 0):
        raise LaunchError("The update's version doesn't match its release.")


def extract_zip(zip_path: Path, dest: Path, version: str) -> Path:
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            name = member.filename.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/") or ":" in name:
                raise LaunchError("The update contains an unsafe file path.")
        zf.extractall(dest)
    _check_app_folder(dest, version)
    return dest


def log_line(text: str) -> None:
    """One line in launcher.log (in %LOCALAPPDATA%, GDQuiet folder; kept small), so a
    failed update says why. Copy diagnostics in GD Quiet includes it."""
    try:
        path = data_dir() / LOG_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        old = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        if len(old) > LOG_MAX_BYTES:
            old = old[-LOG_MAX_BYTES // 2:]
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        path.write_text(old + f"{stamp} launcher {LAUNCHER_VERSION}: {text}\n", encoding="utf-8")
    except Exception:
        pass


def _rename_retrying(src: Path, dst: Path, timeout_s: float | None = None) -> None:
    """Rename, trying again for a while if Windows says something's using it."""
    deadline = time.monotonic() + (SWAP_RETRY_S if timeout_s is None else timeout_s)
    delay = 0.25
    while True:
        try:
            src.rename(dst)
            return
        except OSError as exc:
            if time.monotonic() + delay > deadline:
                raise
            log_line(f"{src.name} is busy ({exc.__class__.__name__}), trying again")
            time.sleep(delay)
            delay = min(2.0, delay * 2)


def swap_in(new_folder: Path, live: Path) -> None:
    """Replace the live app folder with `new_folder`; the old one is restored on failure."""
    old = live.with_name(live.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    had_live = live.exists()
    if had_live:
        try:
            _rename_retrying(live, old)
        except OSError as exc:
            raise LaunchError(f"GD Quiet's folder was still in use, so it couldn't be updated ({exc}).") from exc
    try:
        _rename_retrying(new_folder, live)
    except OSError as exc:
        if had_live:
            _rename_retrying(old, live, timeout_s=60.0)
        raise LaunchError(f"Couldn't put the update in place: {exc}") from exc
    shutil.rmtree(old, ignore_errors=True)


def seed_from_bundle(bundle: Path, live: Path) -> bool:
    """Install the app that came with the installer if it's newer than the live one."""
    bundled, current = read_version(bundle), read_version(live)
    if bundled is None or (current is not None and compare_versions(bundled, current) <= 0):
        return False
    staging = live.with_name(live.name + ".new")
    shutil.rmtree(staging, ignore_errors=True)
    shutil.copytree(bundle, staging)
    _check_app_folder(staging, bundled)
    swap_in(staging, live)
    return True


def install_update(
    update: dict[str, Any],
    base: Path,
    progress: Callable[[int, int], None] | None = None,
    unpacking: Callable[[], None] | None = None,
) -> None:
    zip_path = download(update, base / "download" / APP_ASSET, progress)
    if unpacking:
        unpacking()
    try:
        staging = extract_zip(zip_path, base / "app.new", update["version"])
        swap_in(staging, base / "app")
    finally:
        zip_path.unlink(missing_ok=True)
        shutil.rmtree(base / "app.new", ignore_errors=True)


# ---------------------------------------------------------------------------
# Running the app
# ---------------------------------------------------------------------------


def app_is_running() -> bool:
    try:
        import ctypes

        handle = ctypes.windll.kernel32.OpenMutexW(0x00100000, False, MUTEX_NAME)   # SYNCHRONIZE
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
    except Exception:
        pass
    return False


def wait_for_exit(pid: int, timeout_s: float = 60.0) -> None:
    try:
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x00100000, False, int(pid))   # SYNCHRONIZE
        if handle:
            ctypes.windll.kernel32.WaitForSingleObject(handle, int(timeout_s * 1000))
            ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:
        pass


def start_app(live: Path, args: list[str]) -> Any:
    # A PyInstaller exe started from another one must not inherit its unpack folder.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI", "_MEI"))}
    env["GDQUIET_LAUNCHER"] = str(Path(sys.executable).resolve()) if getattr(sys, "frozen", False) else ""
    return subprocess.Popen([str(live / APP_EXE), *args], cwd=str(live), env=env, close_fds=True)


def _child_pids(parent: int) -> set[int]:
    """Processes started by `parent` (the packaged app runs as a parent and a child)."""
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    k32 = ctypes.windll.kernel32
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)   # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return set()
    found: set[int] = set()
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.th32ParentProcessID == parent:
                found.add(int(entry.th32ProcessID))
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return found


def app_window_open(pid: int | None = None) -> bool:
    """Has the GD Quiet we started (process `pid`, or its child) shown its window yet?

    Only a visible window titled "GD Quiet" (the app takes that title once its page
    has loaded) from that process counts. Any window with that title used to count,
    from any program, hidden or not: something else with the title made the bar
    finish and close seconds before GD Quiet was on screen."""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        ours = {int(pid)} | _child_pids(int(pid)) if pid else set()
        found = [False]

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def check(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length != len(APP_WINDOW_TITLE):
                return True
            title = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, title, length + 1)
            if title.value != APP_WINDOW_TITLE:
                return True
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if not ours or int(owner.value) in ours:
                found[0] = True
                return False
            return True

        user32.EnumWindows(check, 0)
        return found[0]
    except Exception:
        return True


def wait_for_app_window(proc: Any, timeout_s: float = APP_OPEN_WAIT_S) -> bool:
    """Keep the launcher window up until GD Quiet's window exists, so there's
    no gap with nothing on screen while it starts. True if the window appeared."""
    end = time.monotonic() + timeout_s
    pid = getattr(proc, "pid", None)
    while time.monotonic() < end:
        if app_window_open(pid):
            return True
        try:
            if proc is not None and proc.poll() is not None:
                return False   # it closed (or handed over to a copy already running)
        except Exception:
            return False
        time.sleep(0.05)
    return False


def read_open_time(base: Path) -> float:
    """How long GD Quiet usually takes to open on this PC (seconds), for the progress bar."""
    try:
        value = float((base / OPEN_TIME_FILE).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return DEFAULT_OPEN_S
    return max(0.5, min(30.0, value)) if value == value else DEFAULT_OPEN_S


def save_open_time(base: Path, seconds: float) -> None:
    """Remember how long opening took (averaged with before, so one slow start doesn't skew it)."""
    if not 0.2 <= seconds <= 60.0:
        return
    blended = 0.6 * read_open_time(base) + 0.4 * seconds if (base / OPEN_TIME_FILE).is_file() else seconds
    try:
        base.mkdir(parents=True, exist_ok=True)
        (base / OPEN_TIME_FILE).write_text(f"{blended:.2f}", encoding="utf-8")
    except OSError:
        pass


def remember_launcher(base: Path) -> None:
    """So the app can find the launcher when it wasn't started through it."""
    if not getattr(sys, "frozen", False):
        return
    try:
        base.mkdir(parents=True, exist_ok=True)
        (base / "launcher.txt").write_text(str(Path(sys.executable).resolve()), encoding="utf-8")
    except OSError:
        pass


def parse_args(argv: list[str]) -> tuple[int, str, list[str]]:
    relaunch_after, target_tag, passthrough = 0, "", []
    it = iter(argv)
    for arg in it:
        if arg == "--relaunch-after":
            try:
                relaunch_after = int(next(it, "0"))
            except ValueError:
                relaunch_after = 0
        elif arg == "--target-tag":
            target_tag = str(next(it, "")).strip()
        else:
            passthrough.append(arg)
    return relaunch_after, target_tag, passthrough


class Updater:
    """The work, on a background thread; the window just shows its state.

    `fraction` runs 0..1 across downloading and unpacking, and reaches 1 right
    before GD Quiet is opened (by `launch`, if given).
    """

    def __init__(
        self,
        base: Path,
        bundle: Path,
        target_tag: str = "",
        check: bool = True,
        launch: Callable[[], Any] | None = None,
    ) -> None:
        self.base, self.bundle, self.target_tag, self.check = base, bundle, target_tag, check
        self.launch = launch
        self.status = "Checking for updates"
        self.detail = ""
        self.fraction = 0.0
        self.done = 0
        self.total = 0
        self.downloading = False
        self.failed = False
        self.shown = False          # set by the window once it's on screen
        self.launched = False
        self.finished = threading.Event()
        self.problem = ""
        self.opening_since: float | None = None   # when GD Quiet was started
        self.expected_open_s = read_open_time(base)

    def _progress(self, done: int, total: int) -> None:
        self.done, self.total = done, total
        if total > 0:
            self.fraction = DOWNLOADED * min(1.0, done / total)
            self.detail = f"{_mb(done)} of {_mb(total)}"
        else:
            self.detail = f"{_mb(done)} downloaded"

    def _unpacking(self) -> None:
        self.fraction = INSTALLED
        self.detail = "Installing"

    def display_fraction(self, now: float | None = None) -> float:
        """Where the bar should be. While GD Quiet starts it moves from OPEN_START
        toward 99% over the usual opening time, and 100% only once it's open."""
        if self.opening_since is None:
            return self.fraction
        elapsed = (time.monotonic() if now is None else now) - self.opening_since
        share = min(1.0, max(0.0, elapsed) / max(0.5, self.expected_open_s))
        return min(0.99, OPEN_START + (0.99 - OPEN_START) * share)

    def run(self) -> None:
        try:
            live = self.base / "app"
            try:
                seed_from_bundle(self.bundle, live)
            except Exception as exc:
                self.problem = str(exc)
            installed = read_version(live)
            update = None
            if self.check or installed is None:
                try:
                    update = pick_release(fetch_releases(), installed, wants_betas(), self.target_tag)
                except Exception:
                    update = None   # offline, rate-limited or GitHub down: open what's installed
            if update is not None:
                self.status = f"Updating to {update['version']}"
                self.detail = ""
                self.downloading = True
                log_line(f"updating {installed or 'nothing'} -> {update['version']}")
                try:
                    install_update(update, self.base, self._progress, self._unpacking)
                    log_line(f"updated to {update['version']}")
                except Exception as exc:
                    self.problem = str(exc)
                    self.failed = True
                    log_line(f"update to {update['version']} failed: {exc}")
            version = read_version(live)
            if self.launch is not None and version is not None:
                if self.failed and self.shown:
                    self.status = f"Couldn't update. Opening {version} instead"
                    self.detail = ""
                    time.sleep(FAILED_NOTICE_S)
                self.status = "Opening GD Quiet"
                self.detail = ""
                self.fraction = OPEN_START
                started = time.monotonic()
                self.opening_since = started
                proc = self.launch()
                self.launched = True
                if self.shown:
                    opened = wait_for_app_window(proc)
                    if opened:
                        save_open_time(self.base, time.monotonic() - started)
                    # 100% first, then stop the opening timer: the other order let the
                    # window see the old 88% for a moment and dip back before filling.
                    self.fraction = 1.0
                    self.opening_since = None
                    time.sleep(DONE_HOLD_S)   # let the full bar show before the window closes
        finally:
            self.finished.set()


def _mb(n: int) -> str:
    return f"{n / (1024 * 1024):.1f} MB"


def _asset(name: str) -> Path:
    return Path(getattr(sys, "_MEIPASS", launcher_dir())) / "assets" / name


def _show_window(updater: Updater) -> None:
    """A small window in GD Quiet's own colors: logo, what's happening, and a
    progress bar with the size and %. Only shown when the check takes a moment
    or an update is downloading."""
    import tkinter as tk

    try:   # sharp text and bar on scaled (125%, 150%...) screens
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    bg, ink, muted, faint = "#1a1b1e", "#eceff4", "#a5abb8", "#767c8a"
    track, accent, warn = "#2a2d33", "#2d7e8f", "#d9a441"

    root = tk.Tk()
    root.withdraw()
    root.title("GD Quiet Updater")   # not "GD Quiet": that title is how the app's own window is found
    root.configure(bg=bg)
    root.resizable(False, False)
    scale = max(1.0, root.winfo_fpixels("1i") / 96.0)

    def px(v: float) -> int:
        return int(round(v * scale))

    try:
        icon = _asset("gdquiet.ico")
        if icon.is_file():
            root.iconbitmap(str(icon))
    except Exception:
        pass
    w, h = px(400), px(128)
    root.geometry(f"{w}x{h}+{(root.winfo_screenwidth() - w) // 2}+{(root.winfo_screenheight() - h) // 2}")
    try:   # dark title bar, like GD Quiet
        import ctypes

        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(ctypes.c_int(1)), 4)
    except Exception:
        pass

    logo_img = None
    try:
        logo_img = tk.PhotoImage(file=str(_asset("launcher_logo.png")))   # 80 px
        if scale < 1.5:
            logo_img = logo_img.subsample(2)                                 # 40 px
    except Exception:
        logo_img = None
    text_x = px(20)
    if logo_img is not None:
        tk.Label(root, image=logo_img, bg=bg, bd=0).place(x=px(20), y=px(18))
        text_x = px(20) + logo_img.width() + px(14)

    tk.Label(root, text="GD Quiet", bg=bg, fg=ink, font=("Segoe UI Semibold", 12), bd=0).place(x=text_x, y=px(18))
    status = tk.Label(root, text=updater.status, bg=bg, fg=muted, font=("Segoe UI", 9), bd=0)
    status.place(x=text_x, y=px(42))

    bar_w, bar_h = w - px(40), max(2, px(4))
    bar = tk.Canvas(root, width=bar_w, height=bar_h, bg=track, highlightthickness=0, bd=0)
    bar.place(x=px(20), y=px(82))
    fill = bar.create_rectangle(0, 0, 0, bar_h, fill=accent, width=0)
    detail = tk.Label(root, text="", bg=bg, fg=faint, font=("Segoe UI", 8), bd=0)
    detail.place(x=px(20), y=px(94))
    percent = tk.Label(root, text="", bg=bg, fg=muted, font=("Segoe UI", 8), bd=0)
    percent.place(x=w - px(20), y=px(94), anchor="ne")

    started = time.monotonic()
    shown_fraction = [0.0]

    def tick() -> None:
        if updater.finished.is_set():
            root.destroy()
            return
        if root.state() == "withdrawn" and (updater.downloading or time.monotonic() - started >= SHOW_WINDOW_AFTER_S):
            root.deiconify()
            updater.shown = True
        status.config(text=updater.status, fg=warn if updater.failed else muted)
        detail.config(text=updater.detail)
        # Ease toward the real progress so the bar fills smoothly (fast enough
        # that it's at 100% when GD Quiet opens, not catching up afterwards).
        target = updater.display_fraction()
        shown_fraction[0] += (target - shown_fraction[0]) * 0.5
        if abs(target - shown_fraction[0]) < 0.004:
            shown_fraction[0] = target
        bar.coords(fill, 0, 0, bar_w * shown_fraction[0], bar_h)
        showing = (updater.downloading or updater.opening_since is not None or shown_fraction[0] >= 1.0)
        percent.config(text=f"{int(shown_fraction[0] * 100)}%" if showing and not updater.failed else "")
        root.after(30, tick)

    root.after(30, tick)
    root.protocol("WM_DELETE_WINDOW", lambda: None)   # closing it mid-update would leave a half install
    root.mainloop()


def _tell(text: str) -> None:
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, "GD Quiet", 0x30)
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    relaunch_after, target_tag, passthrough = parse_args(list(sys.argv[1:] if argv is None else argv))
    base = data_dir()
    live = base / "app"
    remember_launcher(base)
    if relaunch_after:
        wait_for_exit(relaunch_after)
    if app_is_running() and read_version(live):
        # It can't be replaced while it runs: just open it (it brings its window forward).
        start_app(live, passthrough)
        return 0

    # "Install update" in the app always updates; otherwise only with automatic checks on.
    check = bool(relaunch_after or target_tag) or wants_update_checks()
    updater = Updater(
        base, launcher_dir() / "bundled", target_tag, check=check, launch=lambda: start_app(live, passthrough)
    )
    worker = threading.Thread(target=updater.run, daemon=True)
    worker.start()
    try:
        _show_window(updater)
    except Exception:
        pass   # no window (tkinter missing): just wait
    worker.join()

    if updater.launched:
        return 0
    if read_version(live) is None:
        _tell(
            "GD Quiet couldn't be set up. Check your internet connection and open it again, "
            f"or download it again from {DOWNLOAD_PAGE}" + (f"\n\n({updater.problem})" if updater.problem else "")
        )
        return 1
    start_app(live, passthrough)
    return 0


if __name__ == "__main__":
    sys.exit(main())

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
"Install update" is clicked in the app. It's also skipped while Geometry Dash
is running, so opening GD Quiet mid-session never holds it up with a download;
the app then offers the update, and installs it once you're out of the level.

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

GITHUB_REPO = "kodymcmonagle808-cmd/gdquiet"
RELEASES_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=30"
DOWNLOAD_PREFIX = f"https://github.com/{GITHUB_REPO}/releases/download/"
DOWNLOAD_PAGE = f"https://github.com/{GITHUB_REPO}/releases/download/installer/GDQuiet-Setup.exe"
APP_ASSET = "GDQuiet-App.zip"
APP_EXE = "GDQuietApp.exe"
VERSION_FILE = "version.txt"
MUTEX_NAME = "Local\\GDQuiet.SingleInstance"   # held by a running GD Quiet (single_instance.py)
CHECK_TIMEOUT_S = 5.0
DOWNLOAD_TIMEOUT_S = 30.0
SHOW_WINDOW_AFTER_S = 0.7   # only show "Checking for updates..." if it takes a while
MAX_APP_BYTES = 300 * 1024 * 1024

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


def game_process_name() -> str:
    try:
        name = json.loads(settings_path().read_text(encoding="utf-8")).get("target_process")
    except Exception:
        name = None
    return str(name).strip().lower() if isinstance(name, str) and name.strip() else "geometrydash.exe"


def process_running(name: str) -> bool:
    """Is a process with this exe name running? (No psutil: the launcher stays small.)"""
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_wchar * 260),
            ]

        k32 = ctypes.windll.kernel32
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)   # TH32CS_SNAPPROCESS
        if not snap or snap == wintypes.HANDLE(-1).value:
            return False
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if entry.szExeFile.lower() == name.lower():
                    return True
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
    except Exception:
        pass
    return False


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
    return {
        "version": tag.lstrip("vV"),
        "url": url,
        "sha256": digest[7:].strip().lower(),
        "size": int(asset.get("size") or 0),
    }


def fetch_releases(timeout_s: float = CHECK_TIMEOUT_S) -> list[Any]:
    req = urllib.request.Request(
        RELEASES_URL, headers={"Accept": "application/vnd.github+json", "User-Agent": "GDQuiet-Launcher"}
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data if isinstance(data, list) else []


def download(update: dict[str, Any], dest: Path, progress: Callable[[int, int], None] | None = None) -> Path:
    """Download the app zip and check its size and SHA-256. Raises LaunchError."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(".part")
    hasher, done = hashlib.sha256(), 0
    total = int(update.get("size") or 0)
    req = urllib.request.Request(update["url"], headers={"User-Agent": "GDQuiet-Launcher"})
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


def swap_in(new_folder: Path, live: Path) -> None:
    """Replace the live app folder with `new_folder`; the old one is restored on failure."""
    old = live.with_name(live.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    had_live = live.exists()
    if had_live:
        try:
            live.rename(old)
        except OSError as exc:
            raise LaunchError("GD Quiet is still running, so it couldn't be updated.") from exc
    try:
        new_folder.rename(live)
    except OSError as exc:
        if had_live:
            old.rename(live)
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


def install_update(update: dict[str, Any], base: Path, progress: Callable[[int, int], None] | None = None) -> None:
    zip_path = download(update, base / "download" / APP_ASSET, progress)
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


def start_app(live: Path, args: list[str]) -> None:
    # A PyInstaller exe started from another one must not inherit its unpack folder.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI", "_MEI"))}
    env["GDQUIET_LAUNCHER"] = str(Path(sys.executable).resolve()) if getattr(sys, "frozen", False) else ""
    subprocess.Popen([str(live / APP_EXE), *args], cwd=str(live), env=env, close_fds=True)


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
    """The work, on a background thread; the window just shows `status` and progress."""

    def __init__(self, base: Path, bundle: Path, target_tag: str = "", check: bool = True) -> None:
        self.base, self.bundle, self.target_tag, self.check = base, bundle, target_tag, check
        self.status = "Checking for updates..."
        self.done = 0
        self.total = 0
        self.downloading = False
        self.finished = threading.Event()
        self.problem = ""

    def _progress(self, done: int, total: int) -> None:
        self.done, self.total = done, total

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
                self.downloading = True
                self.status = f"Updating GD Quiet to v{update['version']}..."
                try:
                    install_update(update, self.base, self._progress)
                except Exception as exc:
                    self.problem = str(exc)
        finally:
            self.finished.set()


def _show_window(updater: Updater) -> None:
    """A small dark window with the status and a progress bar, shown only when
    the check takes a moment or an update is downloading."""
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()
    root.title("GD Quiet - Updating")
    root.configure(bg="#1a1b1e")
    root.resizable(False, False)
    try:
        icon = Path(getattr(sys, "_MEIPASS", launcher_dir())) / "assets" / "gdquiet.ico"
        if icon.is_file():
            root.iconbitmap(str(icon))
    except Exception:
        pass
    w, h = 380, 116
    root.geometry(f"{w}x{h}+{(root.winfo_screenwidth() - w) // 2}+{(root.winfo_screenheight() - h) // 2}")
    try:   # dark title bar, like GD Quiet
        import ctypes

        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(ctypes.c_int(1)), 4)
    except Exception:
        pass
    tk.Label(root, text="GD Quiet", bg="#1a1b1e", fg="#eceff4", font=("Segoe UI Semibold", 12)).place(x=20, y=16)
    status = tk.Label(root, text=updater.status, bg="#1a1b1e", fg="#a5abb8", font=("Segoe UI", 9))
    status.place(x=20, y=44)
    bar = tk.Canvas(root, width=w - 40, height=6, bg="#2a2d33", highlightthickness=0)
    bar.place(x=20, y=74)
    fill = bar.create_rectangle(0, 0, 0, 6, fill="#3591a4", width=0)
    started = time.monotonic()
    sweep = [0]

    def tick() -> None:
        if updater.finished.is_set():
            root.destroy()
            return
        if root.state() == "withdrawn" and (updater.downloading or time.monotonic() - started >= SHOW_WINDOW_AFTER_S):
            root.deiconify()
        status.config(text=updater.status)
        width = w - 40
        if updater.downloading and updater.total > 0:
            bar.coords(fill, 0, 0, width * min(1.0, updater.done / updater.total), 6)
        else:   # unknown length: a sliding bar
            sweep[0] = (sweep[0] + 8) % (width + 90)
            bar.coords(fill, sweep[0] - 90, 0, sweep[0], 6)
        root.after(50, tick)

    root.after(50, tick)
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

    # "Install update" in the app always updates (the app already waited until you
    # left the level). Otherwise only with automatic checks on, and never while
    # Geometry Dash is running: GD Quiet starts straight away instead.
    asked = bool(relaunch_after or target_tag)
    check = asked or (wants_update_checks() and not process_running(game_process_name()))
    updater = Updater(base, launcher_dir() / "bundled", target_tag, check=check)
    worker = threading.Thread(target=updater.run, daemon=True)
    worker.start()
    try:
        _show_window(updater)
    except Exception:
        pass   # no window (tkinter missing): just wait
    worker.join()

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

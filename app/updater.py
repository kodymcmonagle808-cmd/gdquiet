from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from functools import cmp_to_key
from pathlib import Path
from typing import Any, Callable

import online_api

APP_VERSION = "7.1.0"
PATCH_NOTES = """
- New: the Rules tab. Make your own "when this happens, if this is true, do that" rules, like Shortcuts on an iPhone: build them from blocks or write them as code. They can use your %, level, difficulty, best, attempts, heart rate, FPS, Discord name and more, and mute, deafen, pause music, save clips, show alerts and more. They never send anything to Geometry Dash
- The Tracker tab is now hidden until you turn it on in Settings > Sidebar (it stays if you already have a sheet connected)
- Fixed: if you changed your capture area after saving levels, playing one of them could switch back to the old area, so the % wasn't read and audio didn't mute
- Fixed: with "Unmute at 100%" off, audio came back right after finishing a level
- Fixed: one misread % could trigger a false "new best" alert and clip, "Level complete!", an extra attempt or a death in the wrong place
- Fixed: a level's % could leak into your overall %, and changing apps while playing a level was undone
- Fixed: a level's "Unmute again at" can now be 100 (muted to the end), even when your overall setting unmutes earlier
- Fixed: bests of 99.95-99.99% showed as 100%, and the overlay rounded your best and live % up
- Fixed: Tracker sync with tab names that have an apostrophe, numbers like 1,234, "50%-100%", video links in your Best columns, columns past L, a "Level ID" column, and retrying after a failed sync
- Fixed: sent reports now leave out your Windows user name in every kind of path, device names and emails
- Fixed: Reset to defaults kept your connected accounts and rules, "Start with Windows" no longer stays on when Windows refuses, and the maximize button and tray "Show" keep a maximized window maximized
- Fixed: many smaller problems with hotkeys, Discord deafen Test, heart rate, OBS, level names and IDs, update checks and the online helper
""".strip()
GITHUB_REPO = "kodymcmonagle808-cmd/gdquiet"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_LIST_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=100"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"
RELEASES_LATEST_WEB_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"
_VERSION_RE = re.compile(
    r"^[vV]?(?P<release>\d+(?:\.\d+)*)(?:-(?P<prerelease>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


class UpdateError(RuntimeError):
    """Raised when checking, downloading, or verifying a GD Quiet update fails."""


@dataclass
class UpdateInfo:
    current_version: str
    latest_version: str
    tag_name: str
    update_available: bool
    download_url: str
    release_url: str
    asset_name: str
    size_bytes: int
    sha256: str
    release_notes: str
    is_installer: bool = False
    is_downgrade: bool = False
    # The same file from GD Quiet's Cloudflare helper (tried first; GitHub is the backup).
    mirror_url: str = ""


def parse_version(version_str: str) -> tuple[int, ...]:
    cleaned = (version_str or "").strip().lstrip("vV")
    match = _VERSION_RE.fullmatch(cleaned)
    if match:
        return tuple(int(part) for part in match.group("release").split("."))
    nums = [int(part) for part in re.findall(r"\d+", cleaned)]
    return tuple(nums) if nums else (0,)


def _version_parts(version_str: str) -> tuple[tuple[int, ...], tuple[str, ...] | None]:
    match = _VERSION_RE.fullmatch((version_str or "").strip())
    if not match:
        return parse_version(version_str), None
    release = tuple(int(part) for part in match.group("release").split("."))
    prerelease = match.group("prerelease")
    identifiers = tuple(part.lower() for part in prerelease.split(".")) if prerelease else None
    return release, identifiers


def _compare_versions(left: str, right: str) -> int:
    left_release, left_pre = _version_parts(left)
    right_release, right_pre = _version_parts(right)
    width = max(3, len(left_release), len(right_release))
    left_release += (0,) * (width - len(left_release))
    right_release += (0,) * (width - len(right_release))
    if left_release != right_release:
        return 1 if left_release > right_release else -1
    if left_pre is None or right_pre is None:
        if left_pre is right_pre:
            return 0
        return 1 if left_pre is None else -1

    for left_id, right_id in zip(left_pre, right_pre):
        if left_id == right_id:
            continue
        left_numeric = left_id.isdigit()
        right_numeric = right_id.isdigit()
        if left_numeric and right_numeric:
            return 1 if int(left_id) > int(right_id) else -1
        if left_numeric != right_numeric:
            return -1 if left_numeric else 1
        return 1 if left_id > right_id else -1
    if len(left_pre) == len(right_pre):
        return 0
    return 1 if len(left_pre) > len(right_pre) else -1


def is_newer_version(latest: str, current: str) -> bool:
    return _compare_versions(latest, current) > 0


def is_prerelease_version(version_str: str) -> bool:
    _, pre = _version_parts(version_str)
    return pre is not None


def _as_int(value: object) -> int:
    """A whole number from GitHub's reply, or 0 if it isn't one."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float, str)):
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return 0
    return 0


def _is_installer_asset_name(name: str) -> bool:
    low = (name or "").lower()
    return "setup" in low or "installer" in low


def _select_exe_asset(assets: list[dict[str, object]]) -> dict[str, object] | None:
    for asset in assets:
        name = str(asset.get("name") or "").lower()
        if name == "gdquiet-setup.exe":
            return asset
    for asset in assets:
        name = str(asset.get("name") or "").lower()
        if name.endswith(".exe") and _is_installer_asset_name(name):
            return asset
    for asset in assets:
        name = str(asset.get("name") or "").lower()
        if name == "gdquiet.exe":
            return asset
    for asset in assets:
        name = str(asset.get("name") or "").lower()
        if name.endswith(".exe"):
            return asset
    return None


def _fallback_latest_from_web(current_version: str, timeout_s: float) -> UpdateInfo | None:
    req = urllib.request.Request(
        RELEASES_LATEST_WEB_URL,
        headers={
            "Accept": "application/json",
            "User-Agent": f"GDQuiet/{current_version}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    tag_name = str(payload.get("tag_name") or "").strip()
    if not tag_name:
        return None
    latest_version = tag_name.lstrip("vV") or current_version
    download_url = f"https://github.com/{GITHUB_REPO}/releases/download/{tag_name}/GDQuiet-Setup.exe"
    release_url = f"https://github.com/{GITHUB_REPO}/releases/tag/{tag_name}"
    return UpdateInfo(
        current_version=current_version,
        latest_version=latest_version,
        tag_name=tag_name,
        update_available=is_newer_version(latest_version, current_version),
        download_url=download_url,
        release_url=release_url,
        asset_name="GDQuiet-Setup.exe",
        size_bytes=0,
        sha256="",
        release_notes="",
        is_installer=True,
    )


# Headings the release workflow writes around each release's own notes.
_WHATS_NEW = "### What's New"
_NOTES_END_MARKERS = ("\n---", "### Earlier updates", "### Install GD Quiet")
_combined_notes_cache: dict[tuple[str, str, bool], str] = {}


def release_whats_new(body: str) -> str:
    """Just this release's own patch notes from its GitHub release body."""
    text = (body or "").replace("\r\n", "\n")
    start = text.find(_WHATS_NEW)
    if start >= 0:
        text = text[start + len(_WHATS_NEW):]
    for marker in _NOTES_END_MARKERS:
        end = text.find(marker)
        if end >= 0:
            text = text[:end]
    return text.strip()


def combined_release_notes(
    releases: list, current_version: str, latest_version: str, include_prereleases: bool
) -> str:
    """Patch notes of every release after `current_version` up to `latest_version`,
    newest first, each under its own version heading. "" when there's only one
    (then the latest release's own notes are shown as before)."""
    newer = []
    for release in releases:
        if not isinstance(release, dict) or release.get("draft"):
            continue
        if release.get("prerelease") and not include_prereleases:
            continue
        tag = str(release.get("tag_name") or "").strip()
        if not _VERSION_RE.fullmatch(tag):
            continue
        version = tag.lstrip("vV")
        if is_newer_version(version, current_version) and _compare_versions(version, latest_version) <= 0:
            newer.append((version, release))
    if len(newer) <= 1:
        return ""
    newer.sort(key=cmp_to_key(lambda a, b: _compare_versions(b[0], a[0])))
    parts = []
    for version, release in newer:
        notes = release_whats_new(str(release.get("body") or "")) or "- No notes for this version."
        parts.append(f"### v{version}\n{notes}")
    return "\n\n".join(parts)


def _from_helper(url: str, current_version: str) -> Any:
    """Release info from GD Quiet's Cloudflare helper, or None to ask GitHub."""
    if not online_api.enabled():
        return None
    try:
        return online_api.get_json(url, f"GDQuiet/{current_version}")
    except Exception:
        return None


def _fetch_release_list(current_version: str, timeout_s: float) -> list | None:
    helped = _from_helper(online_api.RELEASES_URL, current_version)
    if isinstance(helped, list):
        return helped
    req = urllib.request.Request(
        RELEASES_LIST_API_URL,
        headers={"Accept": "application/vnd.github+json", "User-Agent": f"GDQuiet/{current_version}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return data if isinstance(data, list) else None


def _notes_since(
    current_version: str, latest_version: str, include_prereleases: bool, timeout_s: float,
    releases: list | None = None,
) -> str:
    """Combined notes for someone more than one version behind (cached per version pair)."""
    key = (current_version, latest_version, include_prereleases)
    if key in _combined_notes_cache:
        return _combined_notes_cache[key]
    if releases is None:
        releases = _fetch_release_list(current_version, timeout_s)
        if releases is None:
            return ""  # try again next check; the latest release's notes are shown meanwhile
    notes = combined_release_notes(releases, current_version, latest_version, include_prereleases)
    _combined_notes_cache[key] = notes
    return notes


def check_for_update(
    current_version: str = APP_VERSION,
    timeout_s: float = 10.0,
    include_prereleases: bool = False,
) -> UpdateInfo:
    request_url = RELEASES_LIST_API_URL if include_prereleases else RELEASES_API_URL
    req = urllib.request.Request(
        request_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"GDQuiet/{current_version}",
        },
    )
    # GD Quiet's Cloudflare helper first (GitHub allows 60 checks an hour per address).
    helped = _from_helper(online_api.RELEASES_URL if include_prereleases else online_api.LATEST_URL, current_version)
    try:
        if (isinstance(helped, list) and include_prereleases) or (
            isinstance(helped, dict) and helped.get("tag_name") and not include_prereleases
        ):
            data = helped
        else:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if not include_prereleases and exc.code in (403, 429):
            fallback = _fallback_latest_from_web(current_version, timeout_s)
            if fallback is not None:
                return fallback
        raise UpdateError(f"GitHub API HTTP {exc.code}") from exc
    except Exception as exc:
        if not include_prereleases:
            fallback = _fallback_latest_from_web(current_version, timeout_s)
            if fallback is not None:
                return fallback
        raise UpdateError(f"Update check failed: {exc}") from exc

    release_list = data if isinstance(data, list) else None
    if include_prereleases and isinstance(data, list):
        releases = [
            release
            for release in data
            if isinstance(release, dict)
            and not release.get("draft")
            and _VERSION_RE.fullmatch(str(release.get("tag_name") or "").strip())
        ]
        if releases:
            data = max(
                releases,
                key=cmp_to_key(
                    lambda left, right: _compare_versions(
                        str(left.get("tag_name") or ""),
                        str(right.get("tag_name") or ""),
                    )
                ),
            )
        else:
            data = {}
    if not isinstance(data, dict):
        raise UpdateError("Unexpected response from GitHub Releases.")

    tag_name = str(data.get("tag_name") or "").strip()
    latest_version = tag_name.lstrip("vV") or current_version
    release_url = str(data.get("html_url") or RELEASES_PAGE_URL)
    release_notes = str(data.get("body") or "").strip()

    raw_assets = data.get("assets")
    assets = raw_assets if isinstance(raw_assets, list) else []
    asset = _select_exe_asset([a for a in assets if isinstance(a, dict)])
    if asset is None:
        return UpdateInfo(
            current_version=current_version,
            latest_version=latest_version,
            tag_name=tag_name or f"v{latest_version}",
            update_available=False,
            download_url="",
            release_url=release_url,
            asset_name="",
            size_bytes=0,
            sha256="",
            release_notes=release_notes,
        )

    download_url = str(asset.get("browser_download_url") or "")
    mirror_url = str(asset.get("mirror_url") or "")
    if not online_api.is_mirror_url(mirror_url):
        mirror_url = ""
    asset_name = str(asset.get("name") or "GDQuiet-Setup.exe")
    size_bytes = _as_int(asset.get("size"))
    digest = str(asset.get("digest") or "").strip()
    sha256 = digest[7:].strip().lower() if digest.lower().startswith("sha256:") else ""

    available = bool(download_url) and is_newer_version(latest_version, current_version)
    if available:
        # Several versions behind: show every version's notes, not just the newest.
        combined = _notes_since(current_version, latest_version, include_prereleases, timeout_s, release_list)
        # One version behind: just that release's own notes (not its "Earlier
        # updates" list, which is only for people who skipped versions).
        release_notes = combined or release_whats_new(release_notes) or release_notes
    return UpdateInfo(
        current_version=current_version,
        latest_version=latest_version,
        tag_name=tag_name or f"v{latest_version}",
        update_available=available,
        download_url=download_url,
        release_url=release_url,
        asset_name=asset_name,
        size_bytes=size_bytes,
        sha256=sha256,
        release_notes=release_notes,
        is_installer=_is_installer_asset_name(asset_name),
        mirror_url=mirror_url,
    )


def check_latest_stable_release(
    current_version: str = APP_VERSION,
    timeout_s: float = 10.0,
) -> UpdateInfo:
    info = check_for_update(
        current_version=current_version,
        timeout_s=timeout_s,
        include_prereleases=False,
    )
    can_downgrade = (
        bool(info.download_url)
        and is_prerelease_version(current_version)
        and not is_prerelease_version(info.latest_version)
        and _compare_versions(info.latest_version, current_version) < 0
    )
    return UpdateInfo(
        current_version=info.current_version,
        latest_version=info.latest_version,
        tag_name=info.tag_name,
        update_available=info.update_available,
        download_url=info.download_url,
        release_url=info.release_url,
        asset_name=info.asset_name,
        size_bytes=info.size_bytes,
        sha256=info.sha256,
        release_notes=info.release_notes,
        is_installer=info.is_installer,
        is_downgrade=can_downgrade,
        mirror_url=info.mirror_url,
    )


def _choose_staging_path(target_exe: Path, version_tag: str, is_installer: bool = False) -> Path:
    safe_ver = re.sub(r"[^0-9A-Za-z._-]", "_", version_tag or "latest")
    if is_installer:
        return Path(tempfile.gettempdir()) / f"GDQuiet-Setup-{safe_ver}.exe"
    candidate = target_exe.with_name(f".{target_exe.name}.{safe_ver}.update")
    try:
        candidate.parent.mkdir(parents=True, exist_ok=True)
        with candidate.open("wb"):
            pass
        return candidate
    except OSError:
        return Path(tempfile.gettempdir()) / f"gdquiet_update_{safe_ver}.exe"


def cleanup_stale_update_files(target_exe: Path, temp_dir: Path | None = None, min_age_s: float = 300.0) -> None:
    """Delete leftover update downloads.

    Removes old-style staging files next to the exe and the ~25 MB
    GDQuiet-Setup-*.exe installers the updater saves to %TEMP% (one per update,
    which otherwise pile up forever). Files newer than `min_age_s` are kept so
    an installer that is still running is never touched.
    """
    patterns = [f".{target_exe.name}.update", f".{target_exe.name}.*.update"]
    for pat in patterns:
        for stale in target_exe.parent.glob(pat):
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                pass
    temp = temp_dir or Path(tempfile.gettempdir())
    cutoff = time.time() - min_age_s
    for pat in ("GDQuiet-Setup-*.exe", "gdquiet_update_*.exe"):
        for stale in temp.glob(pat):
            try:
                if stale.is_file() and stale.stat().st_mtime < cutoff:
                    stale.unlink()
            except OSError:
                pass  # in use or already gone


def download_update(
    update: UpdateInfo,
    target_exe: Path,
    progress_cb: Callable[[int, int], None] | None = None,
    timeout_s: float = 30.0,
) -> Path:
    """Download the update: from GD Quiet's Cloudflare helper when it has it, else
    GitHub. Either way the file must match GitHub's SHA-256."""
    if not update.download_url.startswith("https://"):
        raise UpdateError("Invalid release download URL.")
    if update.mirror_url and update.sha256 and online_api.enabled() and online_api.is_mirror_url(update.mirror_url):
        try:
            return _download_from(update.mirror_url, update, target_exe, progress_cb, timeout_s)
        except UpdateError:
            online_api.note_failure()
            pass   # GitHub below
    return _download_from(update.download_url, update, target_exe, progress_cb, timeout_s)


def _download_from(
    url: str,
    update: UpdateInfo,
    target_exe: Path,
    progress_cb: Callable[[int, int], None] | None,
    timeout_s: float,
) -> Path:
    is_inst = bool(update.is_installer) or _is_installer_asset_name(update.asset_name)
    staged = _choose_staging_path(target_exe, update.latest_version, is_installer=is_inst)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": f"GDQuiet/{update.current_version}"},
    )

    hasher = hashlib.sha256()
    downloaded = 0
    first_chunk = True

    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp, staged.open("wb") as out:
            header_total = int(resp.headers.get("Content-Length") or update.size_bytes or 0)
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                if first_chunk:
                    first_chunk = False
                    if len(chunk) < 2 or chunk[:2] != b"MZ":
                        raise UpdateError("Downloaded file is not a valid Windows executable.")
                out.write(chunk)
                hasher.update(chunk)
                downloaded += len(chunk)
                if progress_cb is not None:
                    progress_cb(downloaded, header_total)

        if downloaded <= 0:
            raise UpdateError("Downloaded update file is empty.")
        if update.size_bytes > 0 and downloaded != update.size_bytes:
            raise UpdateError(
                f"Download incomplete ({downloaded} of {update.size_bytes} bytes received)."
            )
        if update.sha256 and hasher.hexdigest().lower() != update.sha256.lower():
            raise UpdateError("Update SHA-256 verification failed.")
        return staged
    except Exception as exc:
        try:
            staged.unlink(missing_ok=True)
        except OSError:
            pass
        if isinstance(exc, UpdateError):
            raise
        raise UpdateError(f"Download failed: {exc}") from exc


def write_self_update_script(current_pid: int, is_installer: bool = False) -> Path:
    script_path = Path(tempfile.gettempdir()) / f"gdquiet_self_update_{current_pid}.ps1"
    wait_loop = [
        "param(",
        "    [int]$TargetPid,",
        "    [int]$ParentPid,",
        "    [string]$Src,",
        "    [string]$Dst,",
        "    [string]$SelfScript",
        ")",
        "for ($i = 0; $i -lt 40; $i++) {",
        "    $p1 = if ($TargetPid -gt 0) { Get-Process -Id $TargetPid -ErrorAction SilentlyContinue } else { $null }",
        "    $p2 = if ($ParentPid -gt 0) { Get-Process -Id $ParentPid -ErrorAction SilentlyContinue } else { $null }",
        "    if (-not $p1 -and -not $p2) { break }",
        "    Start-Sleep -Milliseconds 250",
        "}",
    ]
    if is_installer:
        body = [
            "Unblock-File -LiteralPath $Src -ErrorAction SilentlyContinue",
            "$workDir = [System.IO.Path]::GetDirectoryName($Src)",
            "if ($workDir) {",
            "    Start-Process -FilePath $Src -WorkingDirectory $workDir -WindowStyle Normal -Wait",
            "} else {",
            "    Start-Process -FilePath $Src -WindowStyle Normal -Wait",
            "}",
            "Remove-Item -LiteralPath $Src -Force -ErrorAction SilentlyContinue",
            "Remove-Item -LiteralPath $SelfScript -Force -ErrorAction SilentlyContinue",
            "",
        ]
    else:
        body = [
            "$swapped = $false",
            "for ($j = 0; $j -lt 40; $j++) {",
            "    try {",
            "        Copy-Item -LiteralPath $Src -Destination $Dst -Force -ErrorAction Stop",
            "        $swapped = $true",
            "        break",
            "    } catch {",
            "        Start-Sleep -Milliseconds 250",
            "    }",
            "}",
            "if ($swapped) {",
            "    Remove-Item -LiteralPath $Src -Force -ErrorAction SilentlyContinue",
            "    Unblock-File -LiteralPath $Dst -ErrorAction SilentlyContinue",
            "    $workDir = [System.IO.Path]::GetDirectoryName($Dst)",
            "    if ($workDir) {",
            "        Start-Process -FilePath $Dst -WorkingDirectory $workDir",
            "    } else {",
            "        Start-Process -FilePath $Dst",
            "    }",
            "}",
            "Remove-Item -LiteralPath $SelfScript -Force -ErrorAction SilentlyContinue",
            "",
        ]
    content = "\n".join(wait_loop + body)
    with script_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    return script_path


def _resolve_bootloader_parent_pid(target_exe: Path) -> int:
    if not is_packaged_executable():
        return 0
    try:
        import psutil

        ppid = os.getppid()
        if ppid > 0 and psutil.Process(ppid).name().lower() == target_exe.name.lower():
            return int(ppid)
    except Exception:
        pass
    return 0


def launch_update_swap_and_restart(
    staged_exe: Path,
    target_exe: Path,
    current_pid: int | None = None,
    is_installer: bool | None = None,
) -> Path:
    pid = os.getpid() if current_pid is None else int(current_pid)
    parent_pid = _resolve_bootloader_parent_pid(target_exe)
    use_installer = (
        bool(is_installer)
        if is_installer is not None
        else _is_installer_asset_name(staged_exe.name)
    )
    script_path = write_self_update_script(pid, is_installer=use_installer)
    # Never combine CREATE_NO_WINDOW with DETACHED_PROCESS (causes immediate child exit on Windows).
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("_PYI") and k != "_MEIPASS2"
    }
    subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
            "-TargetPid",
            str(pid),
            "-ParentPid",
            str(parent_pid),
            "-Src",
            str(staged_exe),
            "-Dst",
            str(target_exe),
            "-SelfScript",
            str(script_path),
        ],
        env=clean_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
        close_fds=True,
    )
    return script_path


def is_packaged_executable() -> bool:
    return bool(getattr(sys, "frozen", False))


def current_executable_path() -> Path:
    return Path(sys.executable).resolve()


def launcher_path() -> Path | None:
    """The GD Quiet launcher (6.0.0+ installs), or None for an older install or
    when running from source. The launcher sets GDQUIET_LAUNCHER when it starts
    the app, and also writes its path to %LOCALAPPDATA%\\GDQuiet\\launcher.txt."""
    if not is_packaged_executable():
        return None
    candidates = [os.environ.get("GDQUIET_LAUNCHER") or ""]
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    try:
        candidates.append((Path(local) / "GDQuiet" / "launcher.txt").read_text(encoding="utf-8").strip())
    except OSError:
        pass
    for text in candidates:
        if text:
            path = Path(text)
            if path.is_file() and path.resolve() != current_executable_path():
                return path
    return None


def startup_executable_path() -> Path:
    """What shortcuts and "Start with Windows" should open: the launcher when
    there is one (so updates happen), else this exe."""
    return launcher_path() or current_executable_path()


def restart_through_launcher(launcher: Path, current_pid: int, target_tag: str = "") -> None:
    """Start the launcher; it waits for this GD Quiet to close, updates (to
    `target_tag` if given, else the newest), then opens GD Quiet again.

    The packaged app is two GDQuietApp.exe processes: PyInstaller's parent starts
    this one and lives on a moment after it, still holding the exe in the app
    folder. Waiting only for this process, the launcher (with a fast download)
    tried to swap the folder while the parent held it, failed, and opened the old
    version again. So it waits for the parent, which ends last."""
    parent = _resolve_bootloader_parent_pid(current_executable_path())
    args = [str(launcher), "--relaunch-after", str(int(parent or current_pid))]
    if target_tag:
        args += ["--target-tag", target_tag]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI", "_MEI"))}
    subprocess.Popen(
        args,
        cwd=str(launcher.parent),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        close_fds=True,
    )


# ---- Keeping the launcher up to date ----
#
# The launcher (GDQuiet.exe, what every shortcut opens) comes from the
# installer, which never changes. Each app update also carries the newest
# launcher in its "launcher" folder; GD Quiet copies it over the installed one
# once that has closed, and notes its version next to it.

LAUNCHER_FOLDER = "launcher"
LAUNCHER_EXE = "GDQuiet.exe"
LAUNCHER_MARKER = "launcher_version.txt"


def _read_int(path: Path, default: int) -> int:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return default


def update_installed_launcher(launcher: Path, app_dir: Path) -> str:
    """Replace `launcher` with the newer one shipped in `app_dir`/launcher.

    Returns "updated", "current" (nothing newer), "busy" (it's running: try
    again later) or "missing" (no launcher in this app build). Launchers from
    before this existed have no version file next to them and count as version 1.
    """
    src_dir = app_dir / LAUNCHER_FOLDER
    src = src_dir / LAUNCHER_EXE
    if not src.is_file() or launcher.name.lower() != LAUNCHER_EXE.lower() or not launcher.is_file():
        return "missing"
    shipped = _read_int(src_dir / "version.txt", 0)
    installed = _read_int(launcher.parent / LAUNCHER_MARKER, 1)
    if shipped <= installed:
        return "current"
    with src.open("rb") as fh:
        if fh.read(2) != b"MZ":
            return "missing"
    staged = launcher.with_name(launcher.name + ".new")
    try:
        staged.write_bytes(src.read_bytes())
        os.replace(staged, launcher)
    except PermissionError:
        try:
            staged.unlink(missing_ok=True)
        except OSError:
            pass
        return "busy"
    (launcher.parent / LAUNCHER_MARKER).write_text(str(shipped), encoding="utf-8")
    return "updated"

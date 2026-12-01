"""Helpers for the release workflow.

  python scripts/release_tools.py fingerprint
      Prints a fingerprint of everything that goes into the permanent installer
      except the bundled app (launcher, installer script, terms, icons). When it
      changes, the workflow builds a new permanent GDQuiet-Setup.exe.

  python scripts/release_tools.py package VERSION
      From dist/GDQuietApp.exe, makes dist/GDQuiet-App.zip (what the launcher
      downloads) and dist/bundled/ (the app copy inside the installer), each
      with a version.txt.
"""

from __future__ import annotations

import hashlib
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALLER_INPUTS = (
    "app/launcher.py",
    "installer/gdquiet.iss",
    "installer/TERMS.txt",
    "app/assets/gdquiet.ico",
    "app/assets/launcher_logo.png",
    "app/assets/wizard_side.bmp",
    "app/assets/wizard_small.bmp",
)
TEXT_SUFFIXES = {".py", ".iss", ".txt"}


def fingerprint() -> str:
    h = hashlib.sha256()
    for rel in INSTALLER_INPUTS:
        data = (ROOT / rel).read_bytes()
        if Path(rel).suffix in TEXT_SUFFIXES:
            data = data.replace(b"\r\n", b"\n")   # same result whatever git did to line endings
        h.update(rel.encode() + b"\0" + hashlib.sha256(data).digest())
    return h.hexdigest()[:20]


def launcher_version() -> int:
    """LAUNCHER_VERSION from app/launcher.py."""
    import re

    match = re.search(r"^LAUNCHER_VERSION = (\d+)", (ROOT / "app" / "launcher.py").read_text(encoding="utf-8"), re.M)
    if not match:
        raise SystemExit("app/launcher.py has no LAUNCHER_VERSION")
    return int(match.group(1))


def package(version: str) -> None:
    """dist/GDQuiet-App.zip and dist/bundled/: the app, its version, and (so GD
    Quiet can update the launcher itself) launcher/GDQuiet.exe with its version."""
    dist = ROOT / "dist"
    exe = dist / "GDQuietApp.exe"
    launcher = dist / "launcher" / "GDQuiet.exe"
    if not exe.is_file():
        raise SystemExit("dist/GDQuietApp.exe is missing")
    if not launcher.is_file():
        raise SystemExit("dist/launcher/GDQuiet.exe is missing (build the launcher first)")
    lver = str(launcher_version())
    with zipfile.ZipFile(dist / "GDQuiet-App.zip", "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(exe, "GDQuietApp.exe")
        zf.writestr("version.txt", version)
        zf.write(launcher, "launcher/GDQuiet.exe")
        zf.writestr("launcher/version.txt", lver)
    bundled = dist / "bundled"
    shutil.rmtree(bundled, ignore_errors=True)
    (bundled / "launcher").mkdir(parents=True)
    shutil.copy2(exe, bundled / "GDQuietApp.exe")
    (bundled / "version.txt").write_text(version, encoding="utf-8")
    shutil.copy2(launcher, bundled / "launcher" / "GDQuiet.exe")
    (bundled / "launcher" / "version.txt").write_text(lver, encoding="utf-8")
    print(f"Packaged GD Quiet {version} (launcher {lver})")


if __name__ == "__main__":
    if sys.argv[1:2] == ["fingerprint"]:
        print(fingerprint())
    elif sys.argv[1:2] == ["package"] and len(sys.argv) == 3:
        package(sys.argv[2].lstrip("vV"))
    else:
        raise SystemExit(__doc__)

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


def package(version: str) -> None:
    dist = ROOT / "dist"
    exe = dist / "GDQuietApp.exe"
    if not exe.is_file():
        raise SystemExit("dist/GDQuietApp.exe is missing")
    with zipfile.ZipFile(dist / "GDQuiet-App.zip", "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(exe, "GDQuietApp.exe")
        zf.writestr("version.txt", version)
    bundled = dist / "bundled"
    shutil.rmtree(bundled, ignore_errors=True)
    bundled.mkdir(parents=True)
    shutil.copy2(exe, bundled / "GDQuietApp.exe")
    (bundled / "version.txt").write_text(version, encoding="utf-8")
    print(f"Packaged GD Quiet {version}")


if __name__ == "__main__":
    if sys.argv[1:2] == ["fingerprint"]:
        print(fingerprint())
    elif sys.argv[1:2] == ["package"] and len(sys.argv) == 3:
        package(sys.argv[2].lstrip("vV"))
    else:
        raise SystemExit(__doc__)

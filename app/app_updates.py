"""Checking for, downloading and installing updates.

Methods of GDQuietWebApp (web_ui.py), kept in their own file by feature."""

from __future__ import annotations

import os
import threading
import time
import webbrowser
from typing import Any

from app_helpers import AppPart
from diagnostics import log
from updater import (
    APP_VERSION,
    UpdateError,
    UpdateInfo,
    check_for_update,
    check_latest_stable_release,
    current_executable_path,
    download_update,
    is_packaged_executable,
    is_prerelease_version,
    launch_update_swap_and_restart,
    launcher_path,
    restart_through_launcher,
    update_installed_launcher,
)


class UpdatesMixin(AppPart):
    """Checking for, downloading and installing updates. Part of GDQuietWebApp (web_ui.py)."""

    # ---- Updater ----

    def _update_scheduler_loop(self) -> None:
        time.sleep(1.5)
        if not self._closing and self.cfg.get("auto_check_updates", True):
            self._check_updates_sync(silent=True)
        while not self._closing:
            for _ in range(300):
                if self._closing:
                    return
                time.sleep(1.0)
            if not self._updating and self.cfg.get("auto_check_updates", True):
                self._check_updates_sync(silent=True)

    def _refresh_latest_stable_locked(self) -> None:
        if not self._is_beta_build:
            self._latest_stable = None
            return
        try:
            stable = check_latest_stable_release(current_version=APP_VERSION)
            if stable.download_url and (stable.is_downgrade or stable.update_available):
                self._latest_stable = stable
        except Exception:
            pass

    def _check_updates_sync(self, silent: bool = True) -> None:
        if self._updating or self._closing:
            if not silent:
                self._checking_updates = False
            return
        # A check you asked for waits for an automatic one that's running, then runs:
        # giving up left "Checking for updates..." on screen with no answer.
        got = self._update_check_lock.acquire(timeout=30.0) if not silent else self._update_check_lock.acquire(blocking=False)
        if not got:
            if not silent:
                self._checking_updates = False
                self._update_btn_text = "Check for updates"
                self._footer_message = "Couldn't check for updates right now. Try again in a moment."
            return
        try:
            # Only a check you asked for counts as "checking": a background one set it
            # too, and the button then ignored your click until it finished.
            if not silent:
                self._checking_updates = True
                self._update_btn_text = "Checking..."
                self._footer_message = "Checking for updates..."
            with self.cfg_lock:
                include_pre = bool(self.cfg.get("beta_updates", False))
            info = check_for_update(current_version=APP_VERSION, include_prereleases=include_pre)
            result = f"v{info.latest_version} available" if info.update_available else "up to date"
            # Background checks run every few minutes: only log when the result changes.
            if not silent or result != getattr(self, "_last_update_log", None):
                log().info("Update check: %s", result)
            self._last_update_log = result
            self._refresh_latest_stable_locked()
            if info.update_available:
                self._pending_update = info
                self._update_btn_text = f"Install v{info.latest_version} update"
                self._footer_message = f"Update available: v{info.latest_version}"
            else:
                self._pending_update = None
                self._update_btn_text = "Check for updates"
                if not silent:
                    if self._is_beta_build and not include_pre and self._latest_stable and self._latest_stable.is_downgrade:
                        self._footer_message = (
                            f"On beta v{APP_VERSION}. Latest stable v{self._latest_stable.latest_version} is available to downgrade."
                        )
                    else:
                        self._footer_message = f"You are up to date (v{APP_VERSION})."
        except UpdateError as exc:
            log().warning("Update check failed: %s", exc)
            self._update_btn_text = self._idle_update_btn_text()
            if not silent:
                self._footer_message = f"Update check failed: {exc}"
        except Exception as exc:
            self._update_btn_text = self._idle_update_btn_text()
            if not silent:
                self._footer_message = f"Update check failed: {exc}"
        finally:
            if not silent:
                self._checking_updates = False
            self._update_check_lock.release()

    def _idle_update_btn_text(self) -> str:
        """The button's text when nothing is running: an update found earlier stays
        offered (a failed background check said "Check for updates", but a click
        then installed it)."""
        info = self._pending_update
        if info is not None and info.update_available:
            return f"Install v{info.latest_version} update"
        return "Check for updates"

    def check_or_install_update(self) -> dict[str, Any]:
        if self._updating or self._checking_updates:
            return self.get_state()
        if self._pending_update is not None and self._pending_update.update_available:
            return self.install_pending_update()
        self._dismissed_update_version = ""
        self._checking_updates = True
        self._update_btn_text = "Checking..."
        self._footer_message = "Checking for updates..."
        threading.Thread(target=lambda: self._check_updates_sync(silent=False), daemon=True).start()
        return self.get_state()

    def dismiss_update_banner(self) -> dict[str, Any]:
        if self._pending_update is not None:
            self._dismissed_update_version = self._pending_update.latest_version
        return self.get_state()

    def dismiss_downgrade_banner(self) -> dict[str, Any]:
        self._dismissed_downgrade = True
        return self.get_state()

    def _verified_update_info(self, info: UpdateInfo) -> UpdateInfo | None:
        """`info` with a SHA-256 to check the download against, or None.

        The backup update check (used when GitHub's API is rate-limited) has no
        hash, so ask the API once more; without one, don't run the download.
        """
        if info.sha256:
            return info
        try:
            fresh = check_for_update(
                current_version=APP_VERSION,
                include_prereleases=is_prerelease_version(info.latest_version),
            )
        except Exception:
            return None
        if fresh.latest_version == info.latest_version and fresh.sha256 and fresh.download_url:
            return fresh
        return None

    def _download_and_install(self, info: UpdateInfo, restore_btn_text: str, verb: str) -> None:
        """Download, verify and launch an installer (runs on a worker thread).

        The installer is launched before anything is shut down: its script waits
        for GD Quiet to exit. If it can't be launched, GD Quiet keeps running
        normally instead of being left with watching and hotkeys stopped.

        Installed with the launcher (6.0.0+), the launcher does the update
        instead: GD Quiet closes, the launcher downloads and checks the new
        version, then opens it again. No setup wizard.

        Clicking Install update always updates straight away, even in a level.
        """
        launcher = launcher_path()
        if launcher is not None:
            try:
                self._update_btn_text = "Restarting to update..."
                self._footer_message = f"Restarting to install v{info.latest_version}..."
                self._save_cfg()
                restart_through_launcher(
                    launcher, os.getpid(), target_tag=info.tag_name if info.is_downgrade else ""
                )
                log().info("Restarting through the launcher to install v%s", info.latest_version)
            except Exception as exc:
                log().warning("Couldn't start the launcher to update: %s", exc)
                self._updating = False
                self._update_btn_text = restore_btn_text
                self._footer_message = f"Update failed: {exc}"
                return
            self._exit_for_update()
            return
        try:
            verified = self._verified_update_info(info)
            if verified is None:
                webbrowser.open(info.release_url)
                self._updating = False
                self._update_btn_text = restore_btn_text
                self._footer_message = (
                    f"Couldn't verify the v{info.latest_version} download, so its release page was opened instead."
                )
                return
            target_exe = current_executable_path()

            def on_prog(done: int, total: int) -> None:
                pct = f"{int(done * 100 / total)}%" if total > 0 else f"{done // 1024} KB"
                self._update_btn_text = f"Downloading {pct}..."
                self._footer_message = f"{verb} v{info.latest_version} ({pct})..."

            staged_file = download_update(verified, target_exe, progress_cb=on_prog)
            self._update_btn_text = "Launching setup..." if verified.is_installer else "Restarting..."
            self._footer_message = "Starting installer..."
            self._save_cfg()
            launch_update_swap_and_restart(
                staged_file,
                target_exe,
                current_pid=os.getpid(),
                is_installer=verified.is_installer,
            )
        except Exception as exc:
            log().warning("Update to v%s failed: %s", info.latest_version, exc)
            self._updating = False
            self._update_btn_text = restore_btn_text
            self._footer_message = f"Update failed: {exc}"
            return
        self._exit_for_update()

    def _keep_launcher_current(self) -> None:
        """Swap in the launcher this update brought, once the old one has closed."""
        launcher = launcher_path()
        if launcher is None:
            return
        app_dir = current_executable_path().parent
        for wait in (20, 60, 60, 120, 300, 600):
            for _ in range(wait):
                if self._closing:
                    return
                time.sleep(1.0)
            try:
                result = update_installed_launcher(launcher, app_dir)
            except Exception as exc:
                log().warning("Couldn't update the launcher: %s", exc)
                return
            if result == "updated":
                log().info("Updated the launcher (%s)", launcher)
            if result != "busy":
                return

    def _exit_for_update(self) -> None:
        """Close GD Quiet (audio restored, settings saved) so the update can run."""
        self._cleanup_sync()
        self._save_cfg()
        self._force_exit = True
        if self.window is not None:
            try:
                self.window.destroy()
            except Exception:
                pass
        threading.Timer(1.2, lambda: os._exit(0)).start()

    def _start_installer_download(self, info: UpdateInfo, restore_btn_text: str, action_word: str) -> dict[str, Any]:
        if not is_packaged_executable():
            webbrowser.open(info.release_url)
            self._footer_message = f"Opened release page for v{info.latest_version}."
            return self.get_state()

        self._updating = True
        self._update_btn_text = "Downloading 0%..."
        self._footer_message = f"{action_word} v{info.latest_version}..."
        threading.Thread(
            target=self._download_and_install, args=(info, restore_btn_text, action_word), daemon=True
        ).start()
        return self.get_state()

    def install_pending_update(self) -> dict[str, Any]:
        info = self._pending_update
        if info is None or not info.update_available or self._updating:
            return self.get_state()
        return self._start_installer_download(
            info,
            restore_btn_text=f"Install v{info.latest_version} update",
            action_word="Downloading",
        )

    def downgrade_to_stable(self) -> dict[str, Any]:
        if self._updating or not self._is_beta_build:
            return self.get_state()

        def resolve_and_install() -> None:
            try:
                info = self._latest_stable or check_latest_stable_release(current_version=APP_VERSION)
            except Exception as exc:
                self._updating = False
                self._update_btn_text = "Check for updates"
                self._footer_message = f"Downgrade failed: {exc}"
                return
            if not info.download_url:
                self._updating = False
                self._update_btn_text = "Check for updates"
                self._footer_message = "No stable release installer found."
                return
            self._latest_stable = info
            if not is_packaged_executable():
                webbrowser.open(info.release_url)
                self._updating = False
                self._update_btn_text = "Check for updates"
                self._footer_message = f"Opened stable release page for v{info.latest_version}."
                return
            self._download_and_install(info, "Check for updates", "Downgrading to")

        if self._latest_stable is not None and not is_packaged_executable():
            webbrowser.open(self._latest_stable.release_url)
            self._footer_message = f"Opened stable release page for v{self._latest_stable.latest_version}."
            return self.get_state()

        self._updating = True
        self._update_btn_text = "Preparing downgrade..."
        self._footer_message = "Checking latest stable release..."
        threading.Thread(target=resolve_and_install, daemon=True).start()
        return self.get_state()

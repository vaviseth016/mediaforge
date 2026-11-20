"""Windows startup configuration utility for MediaForge Downloader."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

logger = logging.getLogger("mediaforge.autostart")

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_APP_NAME = "MediaForgeDownloader"


def is_autostart_supported() -> bool:
    """Return True if auto-start on login is supported on this platform."""
    return sys.platform == "win32"


def is_autostart_enabled() -> bool:
    """Check if MediaForge is configured to launch on Windows startup."""
    if not is_autostart_supported():
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as key:
            try:
                value, _ = winreg.QueryValueEx(key, _APP_NAME)
                return bool(value)
            except FileNotFoundError:
                return False
    except Exception as exc:
        logger.debug("Failed to check autostart registry key: %s", exc)
        return False


def set_autostart_enabled(enabled: bool, minimized: bool = True) -> bool:
    """Add or remove MediaForge from the Windows CurrentVersion\\Run registry."""
    if not is_autostart_supported():
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                cmd = _build_startup_command(minimized)
                winreg.SetValueEx(key, _APP_NAME, 0, winreg.REG_SZ, cmd)
                logger.info("Enabled autostart on Windows startup: %s", cmd)
            else:
                try:
                    winreg.DeleteValue(key, _APP_NAME)
                    logger.info("Disabled autostart on Windows startup")
                except FileNotFoundError:
                    pass
        return True
    except Exception as exc:
        logger.error("Failed to update autostart setting: %s", exc)
        return False


def _build_startup_command(minimized: bool) -> str:
    flag = " --tray" if minimized else ""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"{flag}'
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exec_path = pythonw if pythonw.is_file() else sys.executable
    return f'"{exec_path}" -m mediaforge{flag}'

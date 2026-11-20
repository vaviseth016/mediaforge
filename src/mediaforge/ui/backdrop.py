"""Native Windows 11 Mica/Acrylic backdrop & titlebar theme helpers via Desktop Window Manager."""

from __future__ import annotations

import ctypes
from ctypes import byref, c_int, sizeof

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QWidget

_DWMWA_USE_IMMERSIVE_DARK_MODE_LEGACY = 19
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_SYSTEMBACKDROP_TYPE = 38


def _resolve_is_dark(window: QWidget, dark: bool | None) -> bool:
    if dark is not None:
        return bool(dark)
    app = QApplication.instance()
    if app and app.property("resolvedTheme"):
        resolved = str(app.property("resolvedTheme") or "").lower()
        return resolved in ("dark", "windows_dark", "night")
    return window.palette().window().color().lightness() < 128


def apply_window_titlebar_theme(window: QWidget, dark: bool | None = None) -> bool:
    """Sync a native Windows 10/11 window or dialog titlebar to dark/light mode via DWM.

    Safe on modal QDialog, QMessageBox, QWizard, and QMainWindow without touching
    Acrylic/Mica backdrop attributes. Skips frameless windows that have no OS titlebar.
    """
    try:
        if not hasattr(ctypes, "windll") or not hasattr(ctypes.windll, "dwmapi"):
            return False
        if not window.isWindow():
            return False
        if bool(window.windowFlags() & Qt.WindowType.FramelessWindowHint):
            return False

        is_dark = _resolve_is_dark(window, dark)
        hwnd = int(window.winId())
        if not hwnd:
            return False

        dwmapi = ctypes.windll.dwmapi
        dark_mode = c_int(1 if is_dark else 0)
        hr = dwmapi.DwmSetWindowAttribute(
            hwnd, _DWMWA_USE_IMMERSIVE_DARK_MODE, byref(dark_mode), sizeof(dark_mode)
        )
        if hr != 0:
            hr = dwmapi.DwmSetWindowAttribute(
                hwnd,
                _DWMWA_USE_IMMERSIVE_DARK_MODE_LEGACY,
                byref(dark_mode),
                sizeof(dark_mode),
            )
        return bool(hr == 0)
    except Exception:
        return False


def enable_mica_backdrop(window: QWidget, dark: bool | None = None) -> bool:
    """Enable native Windows 11 Mica or Acrylic backdrop material via DWM."""
    try:
        if not hasattr(ctypes, "windll") or not hasattr(ctypes.windll, "dwmapi"):
            return False

        # Mica/Acrylic must only be applied to top-level non-modal windows
        if not window.isWindow():
            return False

        if isinstance(window, QDialog):
            apply_window_titlebar_theme(window, dark=dark)
            return False

        is_dark = _resolve_is_dark(window, dark)
        hwnd = int(window.winId())
        if not hwnd:
            return False
        dwmapi = ctypes.windll.dwmapi

        # 1. DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        apply_window_titlebar_theme(window, dark=is_dark)

        # 2. DWMWA_SYSTEMBACKDROP_TYPE = 38 (Windows 11 build 22000+)
        # 3 = Mica, 4 = Acrylic (frosted translucent blur), 5 = Tabbed/Mica Alt
        backdrop = c_int(4)  # Native Acrylic blur
        hr = dwmapi.DwmSetWindowAttribute(
            hwnd, _DWMWA_SYSTEMBACKDROP_TYPE, byref(backdrop), sizeof(backdrop)
        )
        if hr == 0:
            window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            return True

        # Fallback to Mica (type 3)
        backdrop_mica = c_int(3)
        hr_mica = dwmapi.DwmSetWindowAttribute(
            hwnd, _DWMWA_SYSTEMBACKDROP_TYPE, byref(backdrop_mica), sizeof(backdrop_mica)
        )
        if hr_mica == 0:
            window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            return True

        return False
    except Exception:
        return False


__all__ = ["apply_window_titlebar_theme", "enable_mica_backdrop"]

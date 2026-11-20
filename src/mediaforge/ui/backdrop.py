"""Native Windows 11 Mica/Acrylic backdrop effects via Desktop Window Manager.."""

from __future__ import annotations

import ctypes
from ctypes import byref, c_int, sizeof

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget


def enable_mica_backdrop(window: QWidget, dark: bool | None = None) -> bool:
    """Enable native Windows 11 Mica or Acrylic backdrop material via DWM."""
    try:
        if not hasattr(ctypes, "windll") or not hasattr(ctypes.windll, "dwmapi"):
            return False

        # Mica/Acrylic must only be applied to top-level non-modal windows
        if not window.isWindow():
            return False

        from PySide6.QtWidgets import QDialog
        if isinstance(window, QDialog):
            return False

        if dark is None:
            from PySide6.QtWidgets import QApplication
            app = QApplication.instance()
            if app and app.property("resolvedTheme"):
                resolved = str(app.property("resolvedTheme") or "").lower()
                dark = resolved in ("dark", "windows_dark", "night")
            else:
                dark = window.palette().window().color().lightness() < 128

        hwnd = int(window.winId())
        dwmapi = ctypes.windll.dwmapi

        # 1. DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        dark_mode = c_int(1 if dark else 0)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, byref(dark_mode), sizeof(dark_mode))

        # 2. DWMWA_SYSTEMBACKDROP_TYPE = 38 (Windows 11 build 22000+)
        # 3 = Mica, 4 = Acrylic (frosted translucent blur), 5 = Tabbed/Mica Alt
        backdrop = c_int(4)  # Native Acrylic blur
        hr = dwmapi.DwmSetWindowAttribute(hwnd, 38, byref(backdrop), sizeof(backdrop))
        if hr == 0:
            window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            return True

        # Fallback to Mica (type 3)
        backdrop_mica = c_int(3)
        hr_mica = dwmapi.DwmSetWindowAttribute(hwnd, 38, byref(backdrop_mica), sizeof(backdrop_mica))
        if hr_mica == 0:
            window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            return True

        return False
    except Exception:
        return False


__all__ = ["enable_mica_backdrop"]

"""System tray management for MediaForge Downloader."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from mediaforge import APP_DISPLAY_NAME
from mediaforge.ui.i18n import tr

if TYPE_CHECKING:
    from mediaforge.ui.main_window import MainWindow

logger = logging.getLogger("mediaforge.ui.tray")


class SystemTrayManager(QObject):
    """Manages the Windows taskbar notification area (system tray) icon and menu."""

    open_requested = Signal()
    mini_widget_toggle_requested = Signal()
    pause_all_requested = Signal()
    resume_all_requested = Signal()
    settings_requested = Signal()
    quit_requested = Signal()
    _notify_signal = Signal(str, str, bool, int)

    def __init__(
        self,
        icon_or_window: QIcon | MainWindow,
        window: MainWindow | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._notify_signal.connect(
            self._do_show_notification, Qt.ConnectionType.QueuedConnection
        )
        if isinstance(icon_or_window, QIcon):
            self.icon = icon_or_window
            self.window = window
        else:
            self.window = icon_or_window
            self.icon = icon_or_window.windowIcon()
        self._notified_close_once = False
        self._tray_icon: QSystemTrayIcon | None = None

        if QSystemTrayIcon.isSystemTrayAvailable():
            self._setup_tray()
        else:
            logger.warning("System tray is not available on this platform/session.")

    @property
    def is_available(self) -> bool:
        return self._tray_icon is not None and QSystemTrayIcon.isSystemTrayAvailable()

    def _setup_tray(self) -> None:
        self._tray_icon = QSystemTrayIcon(self.icon, self)
        self._tray_icon.setToolTip(f"{APP_DISPLAY_NAME} — Background Service Active")

        menu = QMenu()
        menu.setObjectName("TrayContextMenu")

        # Open action (default, bold)
        self.open_action = QAction(tr("Open MediaForge"), menu)
        font = self.open_action.font()
        font.setBold(True)
        self.open_action.setFont(font)
        self.open_action.triggered.connect(self._on_open_clicked)
        menu.addAction(self.open_action)

        self.mini_widget_action = QAction(tr("Toggle Mini Progress Widget"), menu)
        self.mini_widget_action.triggered.connect(self.mini_widget_toggle_requested.emit)
        menu.addAction(self.mini_widget_action)

        menu.addSeparator()

        # Pause / Resume All
        self.pause_all_action = QAction(tr("Pause All Downloads"), menu)
        self.pause_all_action.triggered.connect(self.pause_all_requested.emit)
        menu.addAction(self.pause_all_action)

        self.resume_all_action = QAction(tr("Resume All Downloads"), menu)
        self.resume_all_action.triggered.connect(self.resume_all_requested.emit)
        menu.addAction(self.resume_all_action)

        menu.addSeparator()

        # Settings
        self.settings_action = QAction(tr("Settings…"), menu)
        self.settings_action.triggered.connect(self._on_settings_clicked)
        menu.addAction(self.settings_action)

        menu.addSeparator()

        # Quit
        self.quit_action = QAction(tr("Exit MediaForge"), menu)
        self.quit_action.triggered.connect(self.quit_requested.emit)
        menu.addAction(self.quit_action)

        self._tray_icon.setContextMenu(menu)
        self._tray_icon.activated.connect(self._on_activated)
        self._tray_icon.show()

    @Slot(QSystemTrayIcon.ActivationReason)
    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.toggle_window()

    def toggle_window(self) -> None:
        """Toggle window visibility like IDM."""
        if not self.window.isVisible() or self.window.isMinimized():
            self.show_window()
        else:
            self.window.hide()

    def show_window(self) -> None:
        """Restore and bring MediaForge window to the foreground."""
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    @Slot()
    def _on_open_clicked(self) -> None:
        self.show_window()
        self.open_requested.emit()

    @Slot()
    def _on_settings_clicked(self) -> None:
        self.show_window()
        if hasattr(self.window, "show_settings"):
            self.window.show_settings()
        self.settings_requested.emit()

    def show_notification(
        self,
        title: str,
        message: str,
        is_error: bool = False,
        timeout_ms: int = 4000,
    ) -> None:
        """Show a native Windows system tray notification balloon (thread-safe)."""
        if QThread.currentThread() != self.thread():
            self._notify_signal.emit(title, message, is_error, timeout_ms)
            return
        self._do_show_notification(title, message, is_error, timeout_ms)

    @Slot(str, str, bool, int)
    def _do_show_notification(
        self,
        title: str,
        message: str,
        is_error: bool,
        timeout_ms: int,
    ) -> None:
        if not self._tray_icon or not self._tray_icon.isVisible():
            return
        icon_type = (
            QSystemTrayIcon.MessageIcon.Warning
            if is_error
            else QSystemTrayIcon.MessageIcon.Information
        )
        self._tray_icon.showMessage(title, message, icon_type, timeout_ms)

    def notify_close_to_tray_once(self) -> None:
        """Notify the user once that MediaForge is still active in the background."""
        if not self._notified_close_once and self._tray_icon and self._tray_icon.isVisible():
            self._notified_close_once = True
            self._tray_icon.showMessage(
                APP_DISPLAY_NAME,
                tr("MediaForge is running in the background. Downloads from Chrome extension will continue."),
                QSystemTrayIcon.MessageIcon.Information,
                3500,
            )

    def update_tooltip(self, text: str) -> None:
        if self._tray_icon:
            self._tray_icon.setToolTip(text)

    def hide(self) -> None:
        """Hide and delete the tray icon to ensure no ghost icon lingers in Windows taskbar."""
        if self._tray_icon is not None:
            self._tray_icon.hide()
            self._tray_icon.setParent(None)
            self._tray_icon = None

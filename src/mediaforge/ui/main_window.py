"""Main application window and page navigation (Windows 11 Fluent Design & WinUI 3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QEasingCurve, QEvent, QPropertyAnimation, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QCloseEvent, QIcon, QPainter, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from mediaforge import APP_DISPLAY_NAME
from mediaforge.ui.i18n import tr
from mediaforge.ui.pages.collection import CollectionPage
from mediaforge.ui.pages.explore import AboutPage, SavedSourcesPage, SupportedSitesPage
from mediaforge.ui.pages.history import HistoryPage
from mediaforge.ui.pages.home import HomePage
from mediaforge.ui.pages.queue import QueuePage
from mediaforge.ui.pages.settings import SettingsPage

from mediaforge.ui.backdrop import enable_mica_backdrop
from mediaforge.ui.icons import get_nav_icon, get_sf_pixmap


class NavButton(QPushButton):
    """Windows 11 WinUI 3 Navigation Button with vertical accent indicator bar and InfoBadge."""

    def __init__(self, text: str, page: str, sf_name: str = "", parent: QWidget | None = None) -> None:
        super().__init__(f"  {text}", parent)
        self.page = page
        self.sf_name = sf_name
        self.setCheckable(True)
        self.setObjectName("NavButton")
        self.setProperty("nav", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._badge_count: int = 0
        if sf_name:
            self.setProperty("sf_name", sf_name)
            self.setIcon(get_nav_icon(sf_name, size=18))
            self.setIconSize(QSize(18, 18))

    def set_badge_count(self, count: int) -> None:
        if self._badge_count != count:
            self._badge_count = count
            self.update()

    def paintEvent(self, event: object) -> None:
        super().paintEvent(event)
        if self._badge_count <= 0:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        accent_color = self.palette().color(QPalette.ColorRole.Highlight)

        badge_str = str(self._badge_count) if self._badge_count <= 99 else "99+"
        font = self.font()
        font.setPointSize(9)
        font.setBold(True)
        painter.setFont(font)
        fm = painter.fontMetrics()
        text_w = fm.horizontalAdvance(badge_str)
        badge_w = max(18.0, float(text_w + 10.0))
        badge_h = 17.0
        badge_x = float(self.width() - badge_w - 12.0)
        badge_y = float((self.height() - badge_h) / 2.0)

        if self.isChecked():
            painter.setBrush(self.palette().color(QPalette.ColorRole.WindowText))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(badge_x, badge_y, badge_w, badge_h, 8.5, 8.5)
            painter.setPen(self.palette().color(QPalette.ColorRole.Window))
        else:
            painter.setBrush(accent_color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(badge_x, badge_y, badge_w, badge_h, 8.5, 8.5)
            painter.setPen(self.palette().color(QPalette.ColorRole.HighlightedText))

        painter.drawText(
            QRectF(badge_x, badge_y, badge_w, badge_h),
            Qt.AlignmentFlag.AlignCenter,
            badge_str,
        )


class MainWindow(QMainWindow):
    """Windows 11 Fluent Design shell with top CommandBar and NavigationView."""

    closing = Signal()
    quick_paste_requested = Signal()
    visibility_changed = Signal(bool)

    def __init__(self, icon_path: Path | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.icon_path = icon_path or Path("resources/mediaforge.ico")
        self.close_to_tray: bool = True
        self.minimize_to_tray: bool = True
        self._tray_active: bool = False
        self._force_quit: bool = False
        self._tray_manager: Any = None
        self.setWindowTitle(APP_DISPLAY_NAME)
        self.setMinimumSize(960, 640)
        icon = QIcon()
        if self.icon_path.is_file():
            icon.addFile(str(self.icon_path))
        png_path = self.icon_path.with_name("mediaforge-icon.png")
        if png_path.is_file():
            icon.addFile(str(png_path))
        if not icon.isNull():
            self.setWindowIcon(icon)
        elif not QApplication.windowIcon().isNull():
            self.setWindowIcon(QApplication.windowIcon())

        self.home_page = HomePage()
        self.collection_page = CollectionPage()
        self.queue_page = QueuePage()
        self.history_page = HistoryPage()
        self.sites_page = SupportedSitesPage()
        self.sources_page = SavedSourcesPage()
        self.settings_page = SettingsPage()
        self.about_page = AboutPage(icon_path)

        self._pages: dict[str, QWidget] = {
            "home": self.home_page,
            "collection": self.collection_page,
            "queue": self.queue_page,
            "history": self.history_page,
            "sites": self.sites_page,
            "sources": self.sources_page,
            "settings": self.settings_page,
            "about": self.about_page,
        }
        self._nav_buttons: dict[str, QPushButton] = {}
        self._build_ui()
        self.show_page("home")

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        app = QApplication.instance()
        resolved = str((app.property("resolvedTheme") if app else "") or "dark").lower()
        is_dark = resolved in ("dark", "windows_dark", "night")
        enable_mica_backdrop(self, dark=is_dark)
        if not self.isMinimized():
            self.visibility_changed.emit(True)

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("AppRoot")
        main_layout = QVBoxLayout(root)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 1. Top Windows 11 Fluent CommandBar Header
        header = self._build_command_bar()
        main_layout.addWidget(header)

        # 2. Main Body: Windows 11 NavigationView Sidebar + Page Content
        body = QWidget()
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        sidebar = self._build_navigation_sidebar()
        body_layout.addWidget(sidebar)

        self.stack = QStackedWidget()
        for page in self._pages.values():
            self.stack.addWidget(page)

        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        body_layout.addWidget(self.stack, 1)

        main_layout.addWidget(body, 1)
        self.setCentralWidget(root)
        self.statusBar().setVisible(False)
        self.statusBar().showMessage(tr("Ready"))

    def _build_command_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("CommandBar")
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(16, 6, 16, 6)
        bar_layout.setSpacing(0)

        # Micro Status / Activity Display (Centered Windows 11 Fluent Dynamic Island)
        self.lcd_frame = QFrame()
        self.lcd_frame.setObjectName("StatusWidget")
        self.lcd_frame.setProperty("status_widget", True)
        self.lcd_frame.setMinimumWidth(440)
        self.lcd_frame.setMaximumWidth(620)
        self.lcd_frame.setFixedHeight(40)

        lcd_main = QHBoxLayout(self.lcd_frame)
        lcd_main.setContentsMargins(16, 4, 16, 4)
        lcd_main.setSpacing(10)
        lcd_main.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.lcd_artwork = QLabel()
        self.lcd_artwork.setObjectName("LcdArtwork")
        self.lcd_artwork.setFixedSize(22, 22)
        self.lcd_artwork.setPixmap(get_sf_pixmap("intake", size=16))
        self.lcd_artwork.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lcd_main.addWidget(self.lcd_artwork, 0, Qt.AlignmentFlag.AlignVCenter)

        info_col = QVBoxLayout()
        info_col.setContentsMargins(0, 0, 0, 0)
        info_col.setSpacing(1)
        info_col.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.lcd_title = QLabel(APP_DISPLAY_NAME)
        self.lcd_title.setObjectName("LcdTitle")
        self.lcd_title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.lcd_subtext = QLabel(tr("Ready • Paste a media link to begin"))
        self.lcd_subtext.setObjectName("LcdSubtext")
        self.lcd_subtext.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.lcd_progress = QProgressBar()
        self.lcd_progress.setObjectName("LcdProgress")
        self.lcd_progress.setRange(0, 100)
        self.lcd_progress.setValue(0)
        self.lcd_progress.setVisible(False)

        info_col.addWidget(self.lcd_title)
        info_col.addWidget(self.lcd_subtext)
        info_col.addWidget(self.lcd_progress)
        lcd_main.addLayout(info_col, 1)

        bar_layout.addStretch(1)
        bar_layout.addWidget(self.lcd_frame)
        bar_layout.addStretch(1)
        return bar


    def _build_navigation_sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(240)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(12, 14, 12, 14)
        side.setSpacing(4)

        # Header branding
        brand_box = QWidget()
        brand_layout = QHBoxLayout(brand_box)
        brand_layout.setContentsMargins(6, 4, 6, 12)
        brand_layout.setSpacing(10)

        brand_icon = QLabel()
        app_icon = self.windowIcon()
        if not app_icon.isNull():
            brand_icon.setPixmap(app_icon.pixmap(24, 24))
        brand_icon.setFixedSize(24, 24)

        brand_text_col = QVBoxLayout()
        brand_text_col.setSpacing(0)
        brand_title = QLabel(APP_DISPLAY_NAME)
        brand_title.setObjectName("BrandName")
        brand_sub = QLabel("Universal Downloader")
        brand_sub.setObjectName("Muted")
        brand_text_col.addWidget(brand_title)
        brand_text_col.addWidget(brand_sub)

        brand_layout.addWidget(brand_icon)
        brand_layout.addLayout(brand_text_col, 1)
        side.addWidget(brand_box)

        group = QButtonGroup(self)
        group.setExclusive(True)

        # Main Navigation Group
        for key, text, sf_name in (
            ("home", "Download Hub", "intake"),
            ("queue", "Download Queue", "queue"),
            ("history", "Download History", "history"),
        ):
            button = self._nav_button(text, key, sf_name)
            group.addButton(button)
            side.addWidget(button)

        side.addSpacing(10)

        # EXPLORE Group
        disc_header = QLabel("EXPLORE")
        disc_header.setObjectName("SidebarSectionHeader")
        side.addWidget(disc_header)

        for key, text, sf_name in (
            ("sites", "Supported Sites", "sites"),
            ("sources", "Saved Channels", "sources"),
        ):
            button = self._nav_button(text, key, sf_name)
            group.addButton(button)
            side.addWidget(button)

        side.addStretch()

        # Fluent Divider
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setFrameShadow(QFrame.Shadow.Plain)
        divider.setFixedHeight(1)
        divider.setObjectName("SidebarDivider")
        side.addWidget(divider)

        # Pinned Footer (Settings & About)
        for key, text, sf_name in (
            ("settings", "Settings", "settings"),
            ("about", "About MediaForge", "about"),
        ):
            button = self._nav_button(text, key, sf_name)
            group.addButton(button)
            side.addWidget(button)

        return sidebar


    def _nav_button(self, text: str, page: str, sf_name: str = "") -> NavButton:
        button = NavButton(text, page, sf_name)
        button.clicked.connect(lambda _checked=False, name=page: self.show_page(name))
        self._nav_buttons[page] = button
        return button

    def refresh_icons(self) -> None:
        """Update navigation and action icons to match current theme."""
        for button in self._nav_buttons.values():
            sf_name = button.property("sf_name")
            if sf_name:
                button.setIcon(get_nav_icon(sf_name, size=18))
                button.setIconSize(QSize(18, 18))
        if hasattr(self, "lcd_artwork") and self.lcd_artwork:
            self.lcd_artwork.setPixmap(get_sf_pixmap("music", size=16))
        if hasattr(self, "settings_page") and hasattr(self.settings_page, "refresh_icons"):
            self.settings_page.refresh_icons()

    def _handle_quick_paste(self) -> None:
        clipboard = QApplication.clipboard()
        text = clipboard.text().strip()
        if text:
            self.show_page("home")
            if hasattr(self.home_page, "set_url"):
                self.home_page.set_url(text)
            self.quick_paste_requested.emit()

    def update_player_status(self, title: str, subtext: str, progress: int = -1) -> None:
        """Update the top CommandBar status display."""
        self.lcd_title.setText(title or APP_DISPLAY_NAME)
        self.lcd_subtext.setText(subtext)
        if hasattr(self, "lcd_artwork") and self.lcd_artwork:
            icon_name = "intake"
            self.lcd_artwork.setPixmap(get_sf_pixmap(icon_name, size=16))
        if progress >= 0:
            self.lcd_progress.setVisible(True)
            self.lcd_progress.setValue(min(100, max(0, progress)))
        else:
            self.lcd_progress.setVisible(False)

    def show_page(self, name: str) -> None:
        page = self._pages.get(name)
        if page is None:
            raise KeyError(f"Unknown page: {name}")

        current = self.stack.currentWidget()
        if current is not None and current != page:
            # WinUI 3 Entrance Navigation: Smooth opacity crossfade (160ms OutCubic)
            effect = QGraphicsOpacityEffect(page)
            page.setGraphicsEffect(effect)
            anim = QPropertyAnimation(effect, b"opacity", self)
            anim.setDuration(160)
            anim.setStartValue(0.15)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.finished.connect(lambda: page.setGraphicsEffect(None))
            self.stack.setCurrentWidget(page)
            anim.start()
            self._page_anim = anim
        else:
            self.stack.setCurrentWidget(page)

        if name != "collection":
            button = self._nav_buttons.get(name)
            if button is not None:
                button.setChecked(True)

    def set_queue_badge(self, count: int) -> None:
        """Update the active item count pill on the Queue nav button."""
        btn = self._nav_buttons.get("queue")
        if btn is not None:
            btn.set_badge_count(count)

    def configure_window(self, settings: object) -> None:
        def setting(name: str, default: object) -> Any:
            if isinstance(settings, dict):
                return settings.get(name, default)
            return getattr(settings, name, default)

        self.close_to_tray = bool(setting("close_to_tray", True))
        self.minimize_to_tray = bool(setting("minimize_to_tray", True))
        width = int(setting("window_width", 1180))
        height = int(setting("window_height", 760))
        self.resize(QSize(width, height))
        x = setting("window_x", None)
        y = setting("window_y", None)
        if bool(setting("remember_window_position", True)) and x is not None and y is not None:
            self.move(int(x), int(y))
        if bool(setting("window_maximized", False)):
            self.showMaximized()

    def window_state_values(self) -> dict[str, object]:
        normal = self.normalGeometry()
        return {
            "window_width": max(640, normal.width()),
            "window_height": max(480, normal.height()),
            "window_x": normal.x(),
            "window_y": normal.y(),
            "window_maximized": self.isMaximized(),
        }

    def set_status(self, message: str, timeout_ms: int = 0) -> None:
        self.statusBar().showMessage(tr(message), timeout_ms)
        if hasattr(self, "lcd_subtext") and self.lcd_subtext:
            self.lcd_subtext.setText(tr(message))

    def show_settings(self) -> None:
        self.show_page("settings")

    def force_quit(self) -> None:
        self._force_quit = True
        if hasattr(self, "_tray_manager") and self._tray_manager:
            self._tray_manager.hide()
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def hideEvent(self, event: object) -> None:
        super().hideEvent(event)  # type: ignore[arg-type]
        self.visibility_changed.emit(False)

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.WindowStateChange:
            if (
                self.isMinimized()
                and getattr(self, "minimize_to_tray", True)
                and getattr(self, "_tray_active", False)
            ):
                self.hide()
            self.visibility_changed.emit(self.isVisible() and not self.isMinimized())
        super().changeEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        if (
            getattr(self, "close_to_tray", True)
            and getattr(self, "_tray_active", False)
            and not getattr(self, "_force_quit", False)
        ):
            event.ignore()
            self.hide()
            if hasattr(self, "_tray_manager") and self._tray_manager:
                self._tray_manager.notify_close_to_tray_once()
            return
        if hasattr(self, "_tray_manager") and self._tray_manager:
            self._tray_manager.hide()
        self.closing.emit()
        super().closeEvent(event)
        app = QApplication.instance()
        if app is not None:
            app.quit()


__all__ = ["MainWindow"]

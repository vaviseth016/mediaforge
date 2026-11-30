"""Executable bootstrap for MediaForge Downloader."""

from __future__ import annotations

import argparse
import importlib.metadata
import logging
import os
import platform
import sys
from pathlib import Path
from typing import Any, cast

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from mediaforge import APP_AUTHOR, APP_DISPLAY_NAME, APP_SLUG, __version__
from mediaforge.core.config import Settings, SettingsStore
from mediaforge.core.logging import configure_logging, install_exception_hooks
from mediaforge.core.paths import AppPaths
from mediaforge.database.database import Database
from mediaforge.services.engine_updater import activate_hot_swapped_engines

# Ensure hot-swapped yt-dlp / gallery-dl wheels in EnginePackages take precedence
# over bundled/frozen versions BEFORE ApplicationController or extractors import them.
activate_hot_swapped_engines()

from mediaforge.ui.controller import ApplicationController
from mediaforge.ui.dialogs import FirstRunWizard
from mediaforge.ui.i18n import set_language, tr
from mediaforge.ui.main_window import MainWindow
from mediaforge.ui.theme import apply_theme


def _pkg_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except Exception:
        return "missing"


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=APP_DISPLAY_NAME)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--tray",
        "--minimized",
        action="store_true",
        dest="tray",
        help="Start MediaForge silently in the system tray (background mode like IDM).",
    )
    parser.add_argument(
        "--no-first-run",
        action="store_true",
        help="Skip the welcome wizard (useful for managed and automated launches).",
    )
    parser.add_argument("--smoke-test", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def _icon_path() -> Path:
    candidates: list[Path | None] = [
        # PyInstaller _MEIPASS directory
        (Path(sys._MEIPASS) / "mediaforge" / "resources" / "mediaforge.ico")
        if hasattr(sys, "_MEIPASS")
        else None,
        (Path(sys._MEIPASS) / "resources" / "mediaforge.ico")
        if hasattr(sys, "_MEIPASS")
        else None,
        (Path(sys._MEIPASS) / "mediaforge.ico")
        if hasattr(sys, "_MEIPASS")
        else None,
        # Beside the executable or in _internal beside executable
        Path(sys.executable).resolve().parent / "mediaforge.ico",
        Path(sys.executable).resolve().parent / "_internal" / "mediaforge" / "resources" / "mediaforge.ico",
        Path(sys.executable).resolve().parent / "_internal" / "mediaforge.ico",
        Path(sys.executable).resolve().parent / "resources" / "mediaforge.ico",
        # Source tree
        Path(__file__).resolve().parent / "resources" / "mediaforge.ico",
        Path(__file__).resolve().parent.parent / "resources" / "mediaforge.ico",
    ]
    for candidate in candidates:
        if candidate is not None and candidate.is_file():
            return candidate
    return Path(__file__).resolve().parent / "resources" / "mediaforge.ico"


def _build_app_icon(icon_path: Path) -> QIcon:
    icon = QIcon()
    if icon_path.is_file():
        icon.addFile(str(icon_path))
    png_candidate = icon_path.with_name("mediaforge-icon.png")
    if png_candidate.is_file():
        icon.addFile(str(png_candidate))
    return icon


def _load_settings(store: SettingsStore, paths: AppPaths) -> Settings:
    defaults = Settings(download_directory=str(paths.downloads_dir))
    return store.load(defaults)


def _run_first_time_wizard(settings: Settings, icon_path: Path) -> Settings | None:
    wizard = FirstRunWizard(icon_path, Path(settings.download_directory))
    if not wizard.exec():
        return None
    return settings.with_updates(
        download_directory=wizard.selected_directory,
        default_quality=wizard.selected_quality,
        first_run_complete=True,
    )


def _install_windows_no_console_subprocess_guard() -> None:
    """Prevent child console processes (ffmpeg, node, deno, aria2c, winget) from flashing a terminal window on Windows."""
    if sys.platform != "win32":
        return
    import subprocess

    if getattr(subprocess.Popen, "_mediaforge_no_window_patched", False):
        return

    orig_init = subprocess.Popen.__init__
    create_no_window = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    create_new_console = int(getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010))
    detached_process = int(getattr(subprocess, "DETACHED_PROCESS", 0x00000008))

    def _patched_popen_init(self: Any, *args: Any, **kwargs: Any) -> None:
        flags = int(kwargs.get("creationflags", 0) or 0)
        if not (flags & (create_new_console | detached_process)):
            kwargs["creationflags"] = flags | create_no_window
        if kwargs.get("startupinfo") is None and hasattr(subprocess, "STARTUPINFO"):
            si = subprocess.STARTUPINFO()
            si.dwFlags |= int(getattr(subprocess, "STARTF_USESHOWWINDOW", 1))
            si.wShowWindow = int(getattr(subprocess, "SW_HIDE", 0))
            kwargs["startupinfo"] = si
        orig_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = _patched_popen_init  # type: ignore[method-assign]
    setattr(subprocess.Popen, "_mediaforge_no_window_patched", True)


def main(argv: list[str] | None = None) -> int:
    # In Windows windowed GUI builds (PyInstaller console=False / pythonw.exe),
    # sys.stdout and sys.stderr are None, which crashes third-party libraries
    # like gallery-dl that write directly to sys.stdout.write().
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="replace")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="replace")

    if sys.platform == "win32":
        _install_windows_no_console_subprocess_guard()
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                f"{APP_AUTHOR}.{APP_SLUG}.gui"
            )
        except Exception:
            pass

    # Suppress verbose Qt font fallback diagnostic logs for complex international scripts
    os.environ["QT_LOGGING_RULES"] = "qt.text.font.db*=false;qt.text.font*=false"
    try:
        from PySide6.QtCore import QLoggingCategory, QtMsgType, qInstallMessageHandler

        QLoggingCategory.setFilterRules("qt.text.font.db*=false\nqt.text.font*=false")

        def _qt_font_filter(mode: QtMsgType, context: object, message: str) -> None:
            if any(
                pattern in message
                for pattern in (
                    "OpenType support missing",
                    "qt.text.font.db",
                    "QFont::setPointSize",
                    "Point size <= 0",
                )
            ):
                return
            if mode in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
                if sys.stderr is not None:
                    try:
                        sys.stderr.write(f"{message}\n")
                    except Exception:
                        pass

        qInstallMessageHandler(_qt_font_filter)
    except Exception:
        pass

    arguments = _arguments(list(sys.argv[1:] if argv is None else argv))
    QApplication.setApplicationName(APP_DISPLAY_NAME)
    QApplication.setApplicationDisplayName(APP_DISPLAY_NAME)
    QApplication.setApplicationVersion(__version__)
    QApplication.setOrganizationName(APP_AUTHOR)
    QApplication.setDesktopFileName(APP_SLUG)
    existing_app = QApplication.instance()
    app = cast(QApplication, existing_app) if existing_app else QApplication([APP_SLUG])
    app.setQuitOnLastWindowClosed(False)

    from mediaforge.services.single_instance import SingleInstanceManager

    single_instance = SingleInstanceManager(parent=app)
    if single_instance.is_another_instance_running("SHOW_WINDOW"):
        return 0

    single_instance.start_server()
    app.aboutToQuit.connect(single_instance.close)

    icon_path = _icon_path()
    app_icon = _build_app_icon(icon_path)
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)

    try:
        paths = AppPaths.discover()
        paths.ensure_directories()
        log_file = configure_logging(paths, console=not bool(getattr(sys, "frozen", False)))
        install_exception_hooks()
        logger = logging.getLogger("mediaforge.bootstrap")
        logger.info(
            "Starting %s %s (pid=%d, python=%s, frozen=%s, yt-dlp=%s, gallery-dl=%s, urllib3=%s)",
            APP_DISPLAY_NAME,
            __version__,
            os.getpid(),
            platform.python_version(),
            bool(getattr(sys, "frozen", False)),
            _pkg_version("yt-dlp"),
            _pkg_version("gallery-dl"),
            _pkg_version("urllib3"),
        )
        store = SettingsStore(paths.settings_file)
        settings = _load_settings(store, paths)
        if settings.debug_logging:
            root_mf_logger = logging.getLogger("mediaforge")
            root_mf_logger.setLevel(logging.DEBUG)
            for handler in root_mf_logger.handlers:
                if not getattr(handler, "_mediaforge_errors_only", False):
                    handler.setLevel(logging.DEBUG)
        set_language(settings.language)
        apply_theme(app, settings.theme)
        if not settings.first_run_complete and not arguments.no_first_run:
            configured = _run_first_time_wizard(settings, _icon_path())
            if configured is None:
                return 0
            settings = configured
            store.save(settings)
        database = Database(paths.database_file)
        database.initialize()
        window = MainWindow(_icon_path())
        window.configure_window(settings)
        controller = ApplicationController(
            app,
            window,
            paths,
            store,
            settings,
            database,
            log_file,
            parent=window,
        )
        window._mediaforge_controller = controller  # type: ignore[attr-defined]

        def _on_ipc_message(msg: str) -> None:
            if msg == "SHOW_WINDOW":
                window.showNormal()
                window.raise_()
                window.activateWindow()

        single_instance.message_received.connect(_on_ipc_message)

        start_in_tray = bool(arguments.tray or settings.launch_behavior == "tray")
        if not start_in_tray:
            window.show()
        if arguments.smoke_test or os.environ.get("MEDIAFORGE_SMOKE_TEST") == "1":
            QTimer.singleShot(350, window.force_quit)
        return app.exec()
    except Exception as exc:
        logging.getLogger("mediaforge.bootstrap").exception("Application startup failed")
        QMessageBox.critical(
            None,
            tr("{app} could not start", app=APP_DISPLAY_NAME),
            tr("The application could not initialize its local data.\n\n{error}", error=exc),
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

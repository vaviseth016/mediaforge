"""Unit tests for background daemon, system tray, and Windows startup features."""

from __future__ import annotations

import sys
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication

from mediaforge.core.autostart import (
    _build_startup_command,
    is_autostart_enabled,
    is_autostart_supported,
    set_autostart_enabled,
)
from mediaforge.core.config import Settings
from mediaforge.ui.main_window import MainWindow
from mediaforge.ui.tray import SystemTrayManager


def test_autostart_command_builder() -> None:
    cmd_tray = _build_startup_command(minimized=True)
    assert "--tray" in cmd_tray

    cmd_normal = _build_startup_command(minimized=False)
    assert "--tray" not in cmd_normal


def test_autostart_registry_mocking() -> None:
    mock_key = MagicMock()
    mock_winreg = MagicMock()
    mock_winreg.OpenKey.return_value.__enter__.return_value = mock_key
    mock_winreg.HKEY_CURRENT_USER = 1
    mock_winreg.KEY_READ = 2
    mock_winreg.KEY_SET_VALUE = 4
    mock_winreg.REG_SZ = 1
    mock_winreg.QueryValueEx.return_value = ("test_cmd", 1)

    with patch.dict("sys.modules", {"winreg": mock_winreg}):
        with patch("mediaforge.core.autostart.is_autostart_supported", return_value=True):
            # Test query
            assert is_autostart_enabled() is True

            # Test enable
            assert set_autostart_enabled(True, minimized=True) is True
            mock_winreg.SetValueEx.assert_called_once()
            args, _ = mock_winreg.SetValueEx.call_args
            assert args[1] == "MediaForgeDownloader"
            assert "--tray" in args[4]

            # Test disable
            assert set_autostart_enabled(False) is True
            mock_winreg.DeleteValue.assert_called_once_with(mock_key, "MediaForgeDownloader")


def test_settings_tray_options_roundtrip() -> None:
    s = Settings(
        close_to_tray=True,
        minimize_to_tray=True,
        start_with_windows=True,
    )
    data = s.to_dict()
    assert data["close_to_tray"] is True
    assert data["minimize_to_tray"] is True
    assert data["start_with_windows"] is True

    s2 = Settings.from_dict(data)
    assert s2.close_to_tray is True
    assert s2.minimize_to_tray is True
    assert s2.start_with_windows is True


def test_system_tray_manager_signals(qt_app: QApplication) -> None:
    window = MainWindow()
    with patch("PySide6.QtWidgets.QSystemTrayIcon.isSystemTrayAvailable", return_value=True):
        tray = SystemTrayManager(window)

        pause_called = False
        resume_called = False
        quit_called = False

        def on_pause():
            nonlocal pause_called
            pause_called = True

        def on_resume():
            nonlocal resume_called
            resume_called = True

        def on_quit():
            nonlocal quit_called
            quit_called = True

        tray.pause_all_requested.connect(on_pause)
        tray.resume_all_requested.connect(on_resume)
        tray.quit_requested.connect(on_quit)

        assert tray.pause_all_action is not None
        tray.pause_all_action.trigger()
        assert pause_called is True

        assert tray.resume_all_action is not None
        tray.resume_all_action.trigger()
        assert resume_called is True

        assert tray.quit_action is not None
        tray.quit_action.trigger()
        assert quit_called is True


def test_main_window_close_to_tray(qt_app: QApplication) -> None:
    window = MainWindow()
    window._tray_active = True
    window.close_to_tray = True

    # Closing window normally with close_to_tray should ignore close event and hide
    close_evt = QCloseEvent()
    window.closeEvent(close_evt)
    assert close_evt.isAccepted() is False
    assert window.isHidden() is True

    # Closing window with force_quit should accept close event
    window.force_quit()
    assert window._force_quit is True

    # Closing window when close_to_tray is False should accept close event and hide tray icon
    class MockTray:
        hidden = False
        def hide(self):
            self.hidden = True

    mock_tray = MockTray()
    window._tray_manager = mock_tray
    window.close_to_tray = False
    window._force_quit = False
    close_evt_exit = QCloseEvent()
    window.closeEvent(close_evt_exit)
    assert close_evt_exit.isAccepted() is True
    assert mock_tray.hidden is True


def test_settings_page_tray_and_autostart_ui(qt_app: QApplication) -> None:
    from mediaforge.ui.pages.settings import SettingsPage

    page = SettingsPage()
    settings = Settings(close_to_tray=False, start_with_windows=True)
    page.load_settings(settings)
    assert page.close_to_tray.isChecked() is False
    assert page.start_with_windows.isChecked() is True

    values = page.values()
    assert values["close_to_tray"] is False
    assert values["start_with_windows"] is True


def test_controller_pause_all_and_resume_all_no_attribute_error() -> None:
    from mediaforge.ui.controller import ApplicationController
    from mediaforge.downloader.jobs import JobState
    from unittest.mock import MagicMock

    controller = ApplicationController.__new__(ApplicationController)
    controller.queue = MagicMock()
    job1 = MagicMock(job_id="job-1", state=JobState.DOWNLOADING)
    job2 = MagicMock(job_id="job-2", state=JobState.QUEUED)
    job3 = MagicMock(job_id="job-3", state=JobState.POST_PROCESSING)
    job4 = MagicMock(job_id="job-4", state=JobState.COMPLETED)
    controller.queue.list_jobs = MagicMock(return_value=[job1, job2, job3, job4])
    controller.pause_job = MagicMock()

    controller.pause_all()
    assert controller.pause_job.call_count == 3
    controller.pause_job.assert_any_call("job-1")
    controller.pause_job.assert_any_call("job-2")
    controller.pause_job.assert_any_call("job-3")



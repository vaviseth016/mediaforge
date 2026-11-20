"""Comprehensive tests for the 2026 Fluent Mini Floating Progress Widget & Batch Auto-Accept."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, QRect, QSize, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QEnterEvent
from PySide6.QtWidgets import QApplication

from mediaforge.core.config import Settings
from mediaforge.core.errors import SettingsError
from mediaforge.ui.dialogs import DownloadConfirmDialog
from mediaforge.ui.mini_widget import (
    MiniProgressWidget,
    clamp_point_to_screens,
    extract_dropped_urls,
)
from mediaforge.ui.pages.settings import SettingsPage
from mediaforge.ui.theme import apply_theme


def _make_job(
    job_id: str,
    title: str,
    state: str,
    progress: float = 0.0,
    speed: float | None = None,
    eta: int | None = None,
    output_path: str | None = None,
    error: str | None = None,
) -> dict[str, object]:
    return {
        "id": job_id,
        "title": title,
        "url": f"https://example.com/{job_id}.mp4",
        "state": state,
        "progress": progress,
        "speed": speed,
        "eta": eta,
        "downloaded_bytes": int(progress * 100_000),
        "total_bytes": 10_000_000,
        "destination": str(Path.home() / "Downloads"),
        "output_path": output_path,
        "error": error,
    }


def test_settings_mini_widget_validation_and_roundtrip(tmp_path: Path) -> None:
    s = Settings(
        download_directory=str(tmp_path),
        mini_widget_mode="always",
        mini_widget_x=1200,
        mini_widget_y=840,
    )
    restored = Settings.from_dict(s.to_dict())
    assert restored.mini_widget_mode == "always"
    assert restored.mini_widget_x == 1200
    assert restored.mini_widget_y == 840

    with pytest.raises(SettingsError):
        Settings(download_directory=str(tmp_path), mini_widget_mode="invalid_mode")


def test_clamp_point_to_screens_handles_disconnected_monitor() -> None:
    primary = QRect(0, 0, 1920, 1040)
    size = QSize(316, 50)

    # Disconnected second monitor on the right (x=3200) clamps back into primary
    clamped = clamp_point_to_screens(QPoint(3200, 900), size, [primary], margin=14)
    assert clamped.x() == 1920 - 1 - 316 - 14 or clamped.x() <= primary.right() - size.width()
    assert primary.left() + 14 <= clamped.x() <= primary.right() - size.width() - 14
    assert primary.top() + 14 <= clamped.y() <= primary.bottom() - size.height() - 14

    # Negative off-screen coordinates clamp inside top-left margin
    clamped_neg = clamp_point_to_screens(QPoint(-500, -200), size, [primary], margin=14)
    assert clamped_neg.x() == 14
    assert clamped_neg.y() == 14


def test_extract_dropped_urls_deduplicates_http_and_magnet() -> None:
    mime = QMimeData()
    mime.setUrls(
        [
            QUrl("https://www.youtube.com/watch?v=abc123"),
            QUrl("file:///C:/local/file.txt"),
        ]
    )
    mime.setText(
        "Check https://www.youtube.com/watch?v=abc123 and "
        "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
    )
    urls = extract_dropped_urls(mime)
    assert urls == [
        "https://www.youtube.com/watch?v=abc123",
        "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567",
    ]


@pytest.mark.ui
def test_mini_widget_10_files_pill_drawer_sorting_and_controls(qt_app: QApplication) -> None:
    widget = MiniProgressWidget(mode="auto", fullscreen_checker=lambda: False)
    widget.set_main_window_visible(False)

    # Simulate 52 historical completed items from previous sessions + 9 active/queued/paused/failed items
    old_completed = [
        _make_job(f"old-done-{i}", f"Old Clip {i}.mp4", "completed", 100.0, output_path=f"C:/tmp/old{i}.mp4")
        for i in range(52)
    ]
    live_jobs = [
        _make_job("fail-1", "Broken Stream.mp4", "failed", 15.0, error="HTTP 403 Forbidden"),
        _make_job("pause-1", "Paused Archive.zip", "paused", 40.0),
        _make_job("dl-1", "Movie Part 1.mp4", "downloading", 60.0, speed=5 * 1024 * 1024, eta=30),
        _make_job("dl-2", "Movie Part 2.mp4", "downloading", 30.0, speed=3 * 1024 * 1024, eta=90),
        _make_job("dl-3", "Movie Part 3.mp4", "downloading", 90.0, speed=2 * 1024 * 1024, eta=10),
        _make_job("q-1", "Queued 1.mp4", "queued", 0.0),
        _make_job("q-2", "Queued 2.mp4", "queued", 0.0),
        _make_job("q-3", "Queued 3.mp4", "queued", 0.0),
        _make_job("q-4", "Queued 4.mp4", "queued", 0.0),
    ]
    widget.update_jobs(old_completed + live_jobs)

    assert widget.isVisible() is True
    assert not widget.is_expanded
    # Pill counts ONLY the 9 live batch items (never the 52 old completed items!)
    assert "3/9" in widget._pill_label.text()
    assert "52" not in widget._pill_label.text()
    assert "10.0 MB/s" in widget._pill_label.text()

    # Expand drawer and verify ONLY the 9 actionable rows are rendered (zero completed history rows)
    widget.set_expanded(True)
    assert widget.is_expanded is True
    assert widget.height() >= 176
    assert len(widget._rows) == 9
    assert "old-done-0" not in widget._rows
    first_widget = widget._rows_layout.itemAt(0).widget()
    last_row_widget = widget._rows_layout.itemAt(8).widget()
    assert getattr(first_widget, "job_id", "").startswith("dl-")
    assert getattr(last_row_widget, "job_id", "") == "fail-1"

    # Collapse back to compact pill and verify exact compact pill height (no leftover drawer height)
    widget.set_expanded(False)
    assert widget.is_expanded is False
    assert widget.height() <= 56
    assert widget.width() == 316

    # Re-expand to verify per-row buttons
    widget.set_expanded(True)

    # Per-row signals work cleanly
    paused_ids: list[str] = []
    retried_ids: list[str] = []
    widget.pause_job_requested.connect(paused_ids.append)
    widget.retry_job_requested.connect(retried_ids.append)
    widget._rows["dl-1"].primary_btn.click()
    widget._rows["fail-1"].primary_btn.click()
    assert paused_ids == ["dl-1"]
    assert retried_ids == ["fail-1"]

    # Main window restored -> auto mode hides mini widget cleanly
    widget.set_main_window_visible(True)
    assert widget.isVisible() is False


@pytest.mark.ui
def test_mini_widget_fullscreen_dnd_auto_hides_and_restores(qt_app: QApplication) -> None:
    dnd_state = {"fullscreen": True}
    widget = MiniProgressWidget(
        mode="auto",
        fullscreen_checker=lambda: dnd_state["fullscreen"],
    )
    widget.set_main_window_visible(False)
    widget.update_jobs([_make_job("dl-1", "Video.mp4", "downloading", 45.0, speed=2_000_000)])

    # Suppressed while fullscreen / presentation mode is active
    assert widget.isVisible() is False

    # Leaving fullscreen restores widget automatically on DND poll
    dnd_state["fullscreen"] = False
    widget._check_fullscreen_dnd()
    assert widget.isVisible() is True

    # Re-entering fullscreen hides widget again
    dnd_state["fullscreen"] = True
    widget._check_fullscreen_dnd()
    assert widget.isVisible() is False


@pytest.mark.ui
def test_mini_widget_auto_hide_pauses_on_hover_and_stays_open_on_failure(
    qt_app: QApplication,
) -> None:
    widget = MiniProgressWidget(mode="auto", fullscreen_checker=lambda: False)
    widget.set_main_window_visible(False)

    # 1. Active -> All Completed triggers auto-hide timer
    widget.update_jobs([_make_job("j1", "Clip.mp4", "downloading", 50.0)])
    assert widget.auto_hide_timer_active is False

    widget.update_jobs([_make_job("j1", "Clip.mp4", "completed", 100.0, output_path="C:/tmp/c.mp4")])
    assert widget.isVisible() is True
    assert widget.auto_hide_timer_active is True
    assert widget._pill_label.text() == "1 completed"
    assert len(widget._rows) == 0

    # Hover pauses auto-hide; leaving resumes it
    widget.enterEvent(QEnterEvent(QPointF(5, 5), QPointF(5, 5), QPointF(5, 5)))
    assert widget.auto_hide_timer_active is False
    widget.leaveEvent(QEvent(QEvent.Type.Leave))
    assert widget.auto_hide_timer_active is True

    # Timeout hides widget when not hovered
    widget._on_auto_hide_timeout()
    assert widget.isVisible() is False

    # 2. Active -> Failure NEVER auto-hides and exposes one-click Retry Failed
    widget.update_jobs([_make_job("j2", "Fail.mp4", "downloading", 20.0)])
    widget.update_jobs(
        [
            _make_job("j1", "Clip.mp4", "completed", 100.0),
            _make_job("j2", "Fail.mp4", "failed", 20.0, error="Timeout"),
        ]
    )
    assert widget.isVisible() is True
    assert widget.auto_hide_timer_active is False
    assert widget._retry_failed_btn.isHidden() is False
    assert widget._pill_label.text() == "1 failed"
    assert list(widget._rows.keys()) == ["j2"]

    retried_all = []
    widget.retry_failed_requested.connect(lambda: retried_all.append(True))
    widget._retry_failed_btn.click()
    assert retried_all == [True]


@pytest.mark.ui
def test_mini_widget_drag_and_drop_emits_urls(qt_app: QApplication) -> None:
    widget = MiniProgressWidget(mode="always", fullscreen_checker=lambda: False)
    dropped: list[list[str]] = []
    widget.urls_dropped.connect(dropped.append)

    mime = QMimeData()
    mime.setText("https://example.com/file1.zip\nhttps://example.com/file2.mp4")

    enter_ev = QDragEnterEvent(
        QPoint(20, 20),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    widget.dragEnterEvent(enter_ev)
    assert enter_ev.isAccepted()
    assert widget._drag_highlight is True

    drop_ev = QDropEvent(
        QPointF(20, 20),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    widget.dropEvent(drop_ev)
    assert widget._drag_highlight is False
    assert dropped == [["https://example.com/file1.zip", "https://example.com/file2.mp4"]]


@pytest.mark.ui
def test_confirm_dialog_batch_auto_accept_and_settings_page_mode(
    qt_app: QApplication, tmp_path: Path
) -> None:
    with patch.object(DownloadConfirmDialog, "_probe_size_async"):
        dlg = DownloadConfirmDialog(
            url="https://example.com/archive.zip",
            filename="archive.zip",
            default_directory=tmp_path,
            filesize=1024,
        )
        assert dlg.auto_accept_batch_minutes == 0
        dlg.auto_accept_checkbox.setChecked(True)
        assert dlg.auto_accept_batch_minutes == 5
        dlg.close()

    # SettingsPage round-trip for mini_widget_mode
    page = SettingsPage()
    settings = Settings(download_directory=str(tmp_path), mini_widget_mode="always")
    page.load_settings(settings.to_dict())
    assert page.values()["mini_widget_mode"] == "always"
    page.close()


@pytest.mark.ui
def test_controller_rapid_batch_confirm_bypass_skips_dialog(
    qt_app: QApplication, tmp_path: Path
) -> None:
    from mediaforge.downloader.models import DownloadOptions
    from mediaforge.ui.controller import ApplicationController

    queued_jobs = []
    dummy = SimpleNamespace(
        settings=Settings(
            download_directory=str(tmp_path),
            confirm_downloads=True,
            category_routing_enabled=True,
        ),
        paths=SimpleNamespace(authentication_dir=tmp_path),
        window=MagicMock(isHidden=MagicMock(return_value=True)),
        queue=SimpleNamespace(add=lambda job, enqueue=True: queued_jobs.append(job)),
        notify=MagicMock(),
        logger=MagicMock(),
        _confirm_bypass_until=time.monotonic() + 300.0,
        _download_options=lambda payload: DownloadOptions(
            output_directory=Path(payload.get("output_directory") or tmp_path)
        ),
    )

    with patch("mediaforge.ui.dialogs.DownloadConfirmDialog") as mock_dialog:
        ApplicationController._handle_browser_download(
            dummy,  # type: ignore[arg-type]
            {
                "action": "download",
                "url": "https://example.com/setup.zip",
                "title": "setup.zip",
                "auto_start": True,
            },
        )
        mock_dialog.assert_not_called()

    assert len(queued_jobs) == 1
    assert queued_jobs[0].request.options.output_directory.name == "Compressed"


@pytest.mark.ui
def test_mini_widget_applies_all_four_themes_cleanly(qt_app: QApplication) -> None:
    widget = MiniProgressWidget(mode="always", fullscreen_checker=lambda: False)
    try:
        for theme_name in ("light", "dark", "windows_light", "windows_dark"):
            apply_theme(qt_app, theme_name)
            assert "MiniCard" in widget.styleSheet()
    finally:
        apply_theme(qt_app, "light")


@pytest.mark.ui
def test_all_desktop_popups_sync_titlebar_and_theme_rules(
    qt_app: QApplication, tmp_path: Path
) -> None:
    from PySide6.QtWidgets import QDialog

    from mediaforge.ui.theme import DARK, LIGHT, WINDOWS_DARK, WINDOWS_LIGHT, _style_sheet

    # 1. All 4 theme stylesheets define consistent dialog, muted subtitle, wizard, listbox, and messagebox rules
    for mode, palette in (
        ("light", LIGHT),
        ("dark", DARK),
        ("windows_light", WINDOWS_LIGHT),
        ("windows_dark", WINDOWS_DARK),
    ):
        css = _style_sheet(palette, "Segoe UI Variable Text", mode)
        assert "QWizardPage, QMessageBox" in css
        assert "QDialog QLabel#Muted" in css
        assert f"color: {palette.muted};" in css
        assert "QListWidget {" in css
        assert "QMenu QListWidget, QListWidget#FilterPopupList" in css

    # 2. Showing any QDialog / DownloadConfirmDialog automatically syncs native Windows titlebar theme
    calls: list[tuple[object, bool | None]] = []
    try:
        with patch(
            "mediaforge.ui.backdrop.apply_window_titlebar_theme",
            side_effect=lambda win, dark=None: calls.append((win, dark)) or True,
        ):
            apply_theme(qt_app, "windows_dark")
            calls.clear()

            plain_dlg = QDialog()
            plain_dlg.show()
            qt_app.processEvents()
            assert any(win is plain_dlg and dark is True for win, dark in calls)
            plain_dlg.close()

            with patch.object(DownloadConfirmDialog, "_probe_size_async"):
                confirm = DownloadConfirmDialog(
                    url="https://example.com/movie.mp4",
                    filename="movie.mp4",
                    default_directory=tmp_path,
                    filesize=2048,
                )
                confirm.show()
                qt_app.processEvents()
                assert any(win is confirm and dark is True for win, dark in calls)

                # Live theme switch while dialog is open refreshes icons & titlebar
                calls.clear()
                apply_theme(qt_app, "light")
                assert any(win is confirm and dark is False for win, dark in calls)
                assert not confirm.start_btn.icon().isNull()
                confirm.close()
    finally:
        apply_theme(qt_app, "light")

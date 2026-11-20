from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from mediaforge.core.config import Settings
from mediaforge.downloader.jobs import DownloadJob
from mediaforge.downloader.models import (
    DownloadOptions,
    DownloadRequest,
    DownloadResult,
    DownloadStage,
    MediaEntry,
    MediaMetadata,
    MediaType,
    ResultStatus,
    utc_now,
)
from mediaforge.downloader.progress import ProgressEvent
from mediaforge.downloader.queue import DownloadQueue
from mediaforge.ui.controller import (
    _collection_output_directory,
    _combine_profile_tabs,
    _find_aria2c,
    _group_profile_entries,
    _is_bare_youtube_profile_url,
    _ProgressPublicationThrottle,
    _queue_snapshot,
    _youtube_profile_tabs,
)
from mediaforge.ui.i18n import set_language, tr
from mediaforge.ui.icons import clear_icon_cache, get_sf_icon
from mediaforge.ui.main_window import MainWindow
from mediaforge.ui.pages.collection import CollectionTableModel
from mediaforge.ui.pages.queue import QueuePage, QueueTableModel
from mediaforge.ui.pages.settings import SettingsPage
from mediaforge.ui.theme import DARK, LIGHT, apply_theme, configure_application_font, resolve_theme


@pytest.mark.ui
def test_main_window_constructs_and_navigates(qt_app: QApplication, tmp_path: Path) -> None:
    apply_theme(qt_app, "dark")
    window = MainWindow(tmp_path / "missing.ico")
    window.configure_window(Settings(download_directory=str(tmp_path)))
    assert window.stack.count() == 8
    window.show_page("history")
    assert window.stack.currentWidget() is window.history_page
    window.close()


@pytest.mark.ui
def test_bundled_application_fonts_load(qt_app: QApplication) -> None:
    try:
        set_language("en")
        families = configure_application_font(qt_app)
        assert "Inter Variable" in families
        assert qt_app.font().family() == "Inter Variable"
    finally:
        apply_theme(qt_app, "light")


@pytest.mark.ui
def test_english_language_is_default_and_shell_is_english(
    qt_app: QApplication, tmp_path: Path
) -> None:
    try:
        set_language("en")
        apply_theme(qt_app, "light")
        window = MainWindow(tmp_path / "missing.ico")
        assert window._nav_buttons["home"].text().strip() == "Download Hub"
        assert window._nav_buttons["queue"].text().strip() == "Download Queue"
        assert window.settings_page.language.findData("en") >= 0
        assert window.settings_page.tabs.tabText(0) == "General"
        window.close()
    finally:
        apply_theme(qt_app, "light")


@pytest.mark.ui
def test_theme_options_and_fluent_dark_applied(qt_app: QApplication, tmp_path: Path) -> None:
    page = SettingsPage()
    try:
        # Exactly 4 items: light, dark, windows_light, windows_dark
        assert page.theme.count() == 4
        assert page.theme.findData("system") == -1  # System must NOT be selectable
        assert page.theme.findData("light") >= 0
        assert page.theme.findData("dark") >= 0
        assert page.theme.findData("windows_light") >= 0
        assert page.theme.findData("windows_dark") >= 0
        resolved, colors = resolve_theme("dark", qt_app)
        assert resolved == "dark"
        assert colors is DARK
        assert apply_theme(qt_app, "dark") == "dark"
        assert qt_app.property("resolvedTheme") == "dark"
        assert qt_app.palette().highlight().color().name() == DARK.accent
        assert DARK.accent in qt_app.styleSheet()
        # Windows themes
        assert apply_theme(qt_app, "windows_light") == "windows_light"
        assert apply_theme(qt_app, "windows_dark") == "windows_dark"
        assert Settings(theme="dark", download_directory=str(tmp_path)).theme == "dark"
        assert Settings(theme="windows_light", download_directory=str(tmp_path)).theme == "windows_light"
        assert Settings(theme="windows_dark", download_directory=str(tmp_path)).theme == "windows_dark"
    finally:
        page.close()
        apply_theme(qt_app, "light")


def test_progress_publication_is_throttled_but_phase_changes_are_immediate() -> None:
    request = DownloadRequest(
        "https://example.com/collection",
        DownloadOptions(output_directory=Path("downloads")),
    )
    throttle = _ProgressPublicationThrottle(ui_interval=0.1, persist_interval=0.75)
    first = ProgressEvent(
        request.request_id,
        DownloadStage.DOWNLOADING_VIDEO,
        item_id="one",
    )
    same_phase = ProgressEvent(
        request.request_id,
        DownloadStage.DOWNLOADING_VIDEO,
        item_id="one",
    )
    next_item = ProgressEvent(
        request.request_id,
        DownloadStage.DOWNLOADING_VIDEO,
        item_id="two",
    )

    assert throttle.decisions(request.request_id, first, now=10.0) == (True, True)
    assert throttle.decisions(request.request_id, same_phase, now=10.05) == (False, False)
    assert throttle.decisions(request.request_id, same_phase, now=10.11) == (True, False)
    assert throttle.decisions(request.request_id, same_phase, now=10.76) == (True, True)
    assert throttle.decisions(request.request_id, next_item, now=10.77) == (True, True)


def test_aria2_finder_supports_winget_package_without_refreshed_path(tmp_path: Path) -> None:
    executable = (
        tmp_path
        / "Microsoft"
        / "WinGet"
        / "Packages"
        / "aria2.aria2_Microsoft.Winget.Source_test"
        / "aria2-1.37.0"
        / "aria2c.exe"
    )
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"test executable")

    resolved = _find_aria2c({"LOCALAPPDATA": str(tmp_path), "PATH": ""})

    assert resolved == str(executable.resolve())


@pytest.mark.ui
def test_settings_page_values_form_a_valid_settings_update(
    qt_app: QApplication, tmp_path: Path
) -> None:
    page = SettingsPage()
    settings = Settings(download_directory=str(tmp_path))
    page.load_settings(settings.to_dict())
    updated = settings.with_updates(**page.values())
    assert updated.default_container == "source"
    assert updated.overwrite_behavior == "rename"
    assert updated.audio_bitrate == 192
    page.close()


@pytest.mark.ui
def test_home_page_displays_domain_duration(qt_app: QApplication, tmp_path: Path) -> None:
    window = MainWindow(tmp_path / "missing.ico")
    metadata = MediaMetadata(
        media_id="one",
        source_url="https://example.com/one",
        title="Example video",
        extractor="example",
        media_type=MediaType.VIDEO,
        duration_seconds=125,
    )
    window.home_page.show_metadata(metadata)
    assert "2:05" in window.home_page.media_facts.text()
    window.close()


@pytest.mark.ui
def test_collection_model_selection(qt_app: QApplication) -> None:
    model = CollectionTableModel()
    model.set_entries([{"title": "One"}, {"title": "Two"}])
    assert model.selected == {0, 1}
    assert model.setData(model.index(0, 0), Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
    assert model.selected == {1}


def test_bare_youtube_profile_tabs_are_detected_without_matching_direct_tabs() -> None:
    profile = MediaMetadata(
        media_id="@tfdevs",
        source_url="https://www.youtube.com/@tfdevs",
        title="TFDevs",
        extractor="YoutubeTab",
        media_type=MediaType.PROFILE,
        entries=(
            MediaEntry(
                "channel-id",
                "TFDevs - Videos",
                "https://www.youtube.com/@tfdevs/videos",
                index=1,
                media_type=MediaType.PROFILE,
            ),
            MediaEntry(
                "channel-id",
                "TFDevs - Live",
                "https://www.youtube.com/@tfdevs/streams",
                index=2,
                media_type=MediaType.PROFILE,
            ),
            MediaEntry(
                "channel-id",
                "TFDevs - Shorts",
                "https://www.youtube.com/@tfdevs/shorts",
                index=3,
                media_type=MediaType.PROFILE,
            ),
        ),
    )
    direct_tab = MediaMetadata(
        media_id="channel-id",
        source_url="https://www.youtube.com/@tfdevs/videos",
        title="TFDevs - Videos",
        extractor="YoutubeTab",
        media_type=MediaType.PROFILE,
        entries=(
            MediaEntry(
                "video-id",
                "A video",
                "https://www.youtube.com/watch?v=video-id",
                index=1,
                media_type=MediaType.VIDEO,
            ),
        ),
    )

    assert [entry.title for entry in _youtube_profile_tabs(profile)] == [
        "TFDevs - Videos",
        "TFDevs - Live",
        "TFDevs - Shorts",
    ]
    assert _youtube_profile_tabs(direct_tab) == ()
    assert _is_bare_youtube_profile_url("https://www.youtube.com/@tfdevs")
    assert _is_bare_youtube_profile_url("https://youtube.com/channel/UCJHZ__wUxS9lgTZHMxpMJcQ")
    assert not _is_bare_youtube_profile_url("https://www.youtube.com/@tfdevs/videos")
    assert not _is_bare_youtube_profile_url("https://example.com/@tfdevs")


def test_profile_tabs_combine_for_review_and_regroup_for_download() -> None:
    first = MediaEntry(
        "video-1",
        "First video",
        "https://www.youtube.com/watch?v=video-1",
        index=1,
        media_type=MediaType.VIDEO,
    )
    short = MediaEntry(
        "short-1",
        "First short",
        "https://www.youtube.com/shorts/short-1",
        index=1,
        media_type=MediaType.VIDEO,
    )
    root = MediaMetadata(
        "@creator",
        "https://www.youtube.com/@creator",
        "Creator",
        "YoutubeTab",
        MediaType.PROFILE,
    )
    videos = MediaMetadata(
        "channel-id",
        "https://www.youtube.com/@creator/videos",
        "Creator - Videos",
        "YoutubeTab",
        MediaType.PROFILE,
        entries=(first,),
    )
    shorts = MediaMetadata(
        "channel-id",
        "https://www.youtube.com/@creator/shorts",
        "Creator - Shorts",
        "YoutubeTab",
        MediaType.PROFILE,
        entries=(short,),
    )

    combined, sources = _combine_profile_tabs(root, (videos, shorts))
    grouped = _group_profile_entries((short, first), sources)

    assert combined.title == "Creator — Profile media"
    assert combined.playlist_count == 2
    assert combined.entries == (first, short)
    assert grouped == {
        shorts.source_url: [short],
        videos.source_url: [first],
    }


@pytest.mark.ui
def test_skipped_queue_job_is_not_presented_as_completed(
    qt_app: QApplication, tmp_path: Path
) -> None:
    del qt_app
    request = DownloadRequest(
        "https://example.com/video",
        DownloadOptions(output_directory=tmp_path),
    )
    queue = DownloadQueue()
    job = queue.add(DownloadJob(request))
    assert queue.claim_next(timeout=0) is job
    finished = utc_now()
    queue.finish(
        job.job_id,
        DownloadResult(
            request_id=request.request_id,
            source_url=request.url,
            status=ResultStatus.SKIPPED,
            started_at=job.started_at or finished,
            finished_at=finished,
            skipped_count=1,
        ),
    )
    model = QueueTableModel()
    model.set_jobs([_queue_snapshot(job)])

    assert model.data(model.index(0, 1), Qt.ItemDataRole.DisplayRole) == "Already downloaded"
    assert model.data(model.index(0, 3), Qt.ItemDataRole.DisplayRole) == "—"


def test_collection_folder_name_is_safe_stable_and_distinct(tmp_path: Path) -> None:
    metadata = MediaMetadata(
        media_id="playlist:12864",
        source_url="https://example.com/list",
        title="Teach / You: a Lesson? ",
        extractor="example",
        media_type=MediaType.PLAYLIST,
    )

    destination = _collection_output_directory(tmp_path, metadata)

    assert destination.parent == tmp_path
    assert destination.name == "Teach You a Lesson [playlist_12864]"
    assert not destination.exists()


@pytest.mark.ui
def test_queue_model_exposes_expandable_collection_children(qt_app: QApplication) -> None:
    del qt_app
    model = QueueTableModel()
    model.set_jobs(
        [
            {
                "id": "collection-1",
                "title": "Collection",
                "state": "downloading",
                "progress": 25,
                "children": [
                    {
                        "id": "collection-1",
                        "parent_id": "collection-1",
                        "item_id": "one",
                        "title": "1. First",
                        "state": "completed",
                        "status_text": "Completed",
                        "progress": 100,
                    },
                    {
                        "id": "collection-1",
                        "parent_id": "collection-1",
                        "item_id": "two",
                        "title": "2. Second",
                        "state": "downloading",
                        "status_text": "Downloading Video",
                        "progress": 50,
                    },
                ],
            }
        ]
    )

    root = model.index(0, 0)
    second = model.index(1, 0, root)
    assert model.rowCount() == 1
    assert model.rowCount(root) == 2
    assert model.parent(second) == root
    assert model.data(second, Qt.ItemDataRole.DisplayRole) == "2. Second"
    assert model.data(second.siblingAtColumn(1), Qt.ItemDataRole.DisplayRole) == "Downloading Video"


@pytest.mark.ui
def test_collection_expansion_survives_live_queue_refresh(qt_app: QApplication) -> None:
    del qt_app
    page = QueuePage()
    children = [
        {
            "id": "collection-1",
            "parent_id": "collection-1",
            "item_id": f"item-{index}",
            "title": f"{index}. Episode {index}",
            "state": "queued",
            "status_text": "Waiting",
            "progress": 0,
        }
        for index in range(1, 101)
    ]
    snapshot = {
        "id": "collection-1",
        "title": "One hundred episodes",
        "state": "downloading",
        "progress": 0,
        "children": children,
    }

    page.set_jobs([snapshot])
    root = page.model.index(0, 0)
    page.table.expand(root)
    page.set_jobs([snapshot])
    refreshed_root = page.model.index(0, 0)

    assert page.model.rowCount(refreshed_root) == 100
    assert page.table.isExpanded(refreshed_root)
    page.close()


@pytest.mark.ui
def test_professional_monochrome_icons_render_and_stateful(qt_app: QApplication) -> None:
    apply_theme(qt_app, "light")
    clear_icon_cache()
    keys = (
        "intake",
        "queue",
        "history",
        "sites",
        "sources",
        "settings",
        "about",
        "paste",
        "search",
        "refresh",
        "clear",
    )
    for key in keys:
        icon = get_sf_icon(key, size=18)
        assert not icon.isNull(), f"Icon '{key}' should not be null"
        pix_off = icon.pixmap(18, 18, icon.Mode.Normal, icon.State.Off)
        assert not pix_off.isNull(), f"Icon '{key}' State.Off pixmap should be valid"
        pix_on = icon.pixmap(18, 18, icon.Mode.Normal, icon.State.On)
        assert not pix_on.isNull(), f"Icon '{key}' State.On pixmap should be valid"


@pytest.mark.ui
def test_windows_11_fluent_theme_states_and_separators(qt_app: QApplication) -> None:
    from mediaforge.ui.theme import _style_sheet, DARK, LIGHT

    for mode, palette in (("light", LIGHT), ("dark", DARK)):
        css = _style_sheet(palette, "Segoe UI Variable Text", mode)
        # Verify theme-aware NavButton states (no hardcoded white rgba)
        assert "QPushButton#NavButton:hover" in css
        assert "QPushButton#NavButton:checked" in css
        assert "QPushButton#NavButton:pressed" in css
        assert "rgba(255, 255, 255" not in css or mode == "dark"

        # Verify theme-aware dividers and separators
        assert "QFrame#CommandBarSep" in css
        assert "QFrame#SidebarDivider" in css
        assert f"color: {palette.border}" in css
        assert f"background: {palette.border}" in css

        # Verify accessible focus state
        assert "QPushButton:focus" in css
        assert f"border: 1px solid {palette.accent}" in css
        assert f"border-bottom: 2px solid {palette.accent}" in css


@pytest.mark.ui
def test_fluent_content_dialog_adaptive_backdrop(qt_app: QApplication, tmp_path: Path) -> None:
    from mediaforge.ui.dialogs import FluentContentDialog, FirstRunWizard

    for theme_name in ("light", "dark"):
        apply_theme(qt_app, theme_name)
        dialog = FluentContentDialog(title="Test Dialog", subtitle="Testing adaptive backdrop")
        assert dialog.objectName() == "ContentDialog"
        assert dialog.title_label.text() == "Test Dialog"
        dialog.close()

        wizard = FirstRunWizard(tmp_path / "icon.png", default_directory=tmp_path)
        assert len(wizard.pageIds()) == 5
        wizard.close()


@pytest.mark.ui
def test_winui3_toggle_switch_and_settings_cards(qt_app: QApplication) -> None:
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent
    from mediaforge.ui.widgets.common import SettingsCard, ToggleSwitch

    switch = ToggleSwitch(checked=False)
    assert not switch.isChecked()
    switch.setChecked(True)
    assert switch.isChecked()

    # Test keyboard accessibility (Space toggles switch)
    space_event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    switch.keyPressEvent(space_event)
    assert not switch.isChecked()

    # Test SettingsCard geometry and WinUI 3 structure
    card_with_ctrl = SettingsCard("Title", "Description", control=switch, icon_name="settings")
    assert card_with_ctrl.minimumHeight() >= 60

    card_with_chevron = SettingsCard("Drilldown", "Opens sub-page", control=None, icon_name="folder")
    assert card_with_chevron.minimumHeight() >= 60
    card_with_ctrl.close()
    card_with_chevron.close()


@pytest.mark.ui
def test_fluent_combobox_flyout_geometry_and_styling(qt_app: QApplication) -> None:
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QFrame, QMainWindow, QWidget, QVBoxLayout
    from mediaforge.ui.widgets.common import FluentComboBox

    win = QMainWindow()
    central = QWidget()
    layout = QVBoxLayout(central)
    cb = FluentComboBox(central)
    cb.addItems(["Item 1", "Item 2", "Item 3"])
    layout.addWidget(cb)
    win.setCentralWidget(central)
    win.resize(320, 240)
    win.show()

    cb.showPopup()
    container = cb.view().parentWidget()
    assert container is not None
    assert container.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    if isinstance(container, QFrame):
        assert container.frameShape() == QFrame.Shape.NoFrame
        assert container.lineWidth() == 0

    # Verify the 4px non-overlapping gap beneath the combobox control
    global_combo = cb.mapToGlobal(QPoint(0, 0))
    global_popup = container.mapToGlobal(QPoint(0, 0))
    expected_y = global_combo.y() + cb.height() + 4
    assert global_popup.y() == expected_y

    cb.hidePopup()
    win.close()


@pytest.mark.ui
def test_four_theme_full_matrix(qt_app: QApplication, tmp_path: Path) -> None:
    """Rigorous verification of the 4-theme matrix across all core components."""
    from mediaforge.ui.theme import (
        ALL_THEMES,
        LIGHT,
        DARK,
        WINDOWS_LIGHT,
        WINDOWS_DARK,
        apply_theme,
        get_resolved_colors,
        is_dark_theme,
        is_windows_theme,
    )
    from mediaforge.ui.icons import get_sf_icon, _get_theme_palette
    from mediaforge.ui.widgets.common import StatusBadge, ToggleSwitch
    from mediaforge.ui.pages.home import HomePage
    from mediaforge.ui.pages.queue import QueuePage
    from mediaforge.ui.pages.settings import SettingsPage

    expected_map = {
        "light": LIGHT,
        "dark": DARK,
        "windows_light": WINDOWS_LIGHT,
        "windows_dark": WINDOWS_DARK,
    }

    try:
        for theme_name, expected_colors in expected_map.items():
            applied = apply_theme(qt_app, theme_name)
            assert applied == theme_name
            assert qt_app.property("resolvedTheme") == theme_name
            colors = get_resolved_colors(qt_app)
            assert colors == expected_colors
            assert colors.window == expected_colors.window
            assert colors.surface == expected_colors.surface
            assert colors.accent == expected_colors.accent

            # Check dark / windows helpers
            if "dark" in theme_name:
                assert is_dark_theme(theme_name) is True
            else:
                assert is_dark_theme(theme_name) is False

            if "windows" in theme_name:
                assert is_windows_theme(theme_name) is True
            else:
                assert is_windows_theme(theme_name) is False

            # Verify icon palette resolution
            off_clr, hov_clr, on_clr = _get_theme_palette(on_pill=False)
            assert off_clr == colors.muted
            assert hov_clr == colors.text
            assert on_clr == colors.accent

            pill_off, pill_hov, pill_on = _get_theme_palette(on_pill=True)
            assert pill_off == colors.muted
            assert pill_hov == colors.text
            assert pill_on == colors.icon_on_accent

            # Test icons rendering on primary action
            action_icon = get_sf_icon("queue", on_accent=True, size=16)
            assert not action_icon.isNull()

            # Test StatusBadge across all semantic states
            badge = StatusBadge("Testing", state="completed")
            assert colors.success in badge.styleSheet()
            badge.set_badge("Warning", state="warning")
            assert colors.warning in badge.styleSheet()
            badge.set_badge("Failed", state="failed")
            assert colors.danger in badge.styleSheet()
            badge.set_badge("Active", state="downloading")
            assert colors.info in badge.styleSheet()
            badge.close()

            # Test ToggleSwitch renders without errors
            switch = ToggleSwitch()
            switch.setChecked(True)
            switch.setChecked(False)
            switch.close()

            # Test HomePage instantiation under this theme
            home = HomePage()
            assert home.analyze_button.property("role") == "primary"
            home.close()
            home.deleteLater()

            # Test QueuePage instantiation under this theme
            queue = QueuePage()
            queue.close()
            queue.deleteLater()

            # Test SettingsPage instantiation under this theme
            settings = SettingsPage()
            assert settings.theme.count() == 4
            settings.close()
            settings.deleteLater()
            qt_app.processEvents()

    finally:
        apply_theme(qt_app, "light")


@pytest.mark.ui
def test_queue_table_selection_color_consistency(qt_app: QApplication) -> None:
    """Ensure custom delegates (Status and Progress) render consistent selection background."""
    from PySide6.QtCore import QItemSelectionModel
    from PySide6.QtGui import QColor, QImage
    from mediaforge.ui.theme import apply_theme, get_resolved_colors

    try:
        for theme_name in ("windows_dark", "windows_light", "dark", "light"):
            apply_theme(qt_app, theme_name)
            page = QueuePage()
            table = page.table
            model = page.model
            colors = get_resolved_colors(qt_app)

            page.set_jobs([
                {
                    "id": "job-1",
                    "title": "Media Item 1",
                    "state": "completed",
                    "progress": 100,
                    "downloaded_bytes": 1024 * 1024 * 50,
                    "total_bytes": 1024 * 1024 * 50,
                    "status_text": "Completed 1 of 1",
                },
                {
                    "id": "job-2",
                    "title": "Media Item 2",
                    "state": "downloading",
                    "progress": 45,
                    "downloaded_bytes": 1024 * 1024 * 20,
                    "total_bytes": 1024 * 1024 * 50,
                    "status_text": "Downloading",
                },
            ])

            page.resize(1200, 500)
            page.show()
            qt_app.processEvents()

            # Select row 0
            table.selectionModel().select(
                model.index(0, 0),
                QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
            )
            qt_app.processEvents()

            viewport = table.viewport()
            img = QImage(viewport.size(), QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(QColor(0, 0, 0, 0))
            viewport.render(img)

            # Check selected color across all visible columns
            col_colors = {}
            for col in range(model.columnCount()):
                rect = table.visualRect(model.index(0, col))
                if rect.width() > 0 and rect.right() < viewport.width():
                    col_colors[col] = img.pixelColor(rect.left() + 4, rect.top() + 4).name()

            # Verify custom delegate columns (1 and 2) match default delegate columns (0 and 3)
            assert col_colors[1].lower() == colors.accent.lower(), f"Col 1 {col_colors[1]} != {colors.accent} in {theme_name}"
            assert col_colors[2].lower() == colors.accent.lower(), f"Col 2 {col_colors[2]} != {colors.accent} in {theme_name}"
            assert col_colors[0].lower() == col_colors[1].lower() == col_colors[2].lower() == col_colors[3].lower()

            page.close()
    finally:
        apply_theme(qt_app, "light")


@pytest.mark.ui
def test_collection_page_category_filtering_and_quick_selection(qt_app: QApplication) -> None:
    from mediaforge.ui.pages.collection import CollectionPage

    page = CollectionPage()
    try:
        entries = (
            MediaEntry(
                media_id="reel_1",
                title="Amazing Reel Video",
                url="https://www.instagram.com/reel/CODE1/",
                index=1,
                media_type=MediaType.VIDEO,
            ),
            MediaEntry(
                media_id="photo_1",
                title="Sunset Photo",
                url="https://www.instagram.com/p/CODE2/",
                index=2,
                media_type=MediaType.POST,
            ),
            MediaEntry(
                media_id="reel_2",
                title="Funny Reel",
                url="https://www.instagram.com/reel/CODE3/",
                index=3,
                media_type=MediaType.VIDEO,
            ),
        )
        metadata = MediaMetadata(
            media_id="user_test",
            source_url="https://www.instagram.com/testuser/",
            title="testuser — Instagram Profile",
            extractor="gallery-dl:instagram:user",
            media_type=MediaType.COLLECTION,
            entries=entries,
        )

        page.set_collection(metadata)

        # Verify category combo populated with live counts
        assert page.category_combo.count() == 3
        assert not page.category_combo.isHidden()
        assert not page.btn_select_videos.isHidden()
        assert not page.btn_select_photos.isHidden()

        # Check DisplayRole for Photo item in column 3 shows "Photo"
        photo_row = 1
        assert page.model.data(page.model.index(photo_row, 3), Qt.ItemDataRole.DisplayRole) == "Photo"

        # Initially all selected
        assert len(page.model.selected) == 3

        # Test Select Videos
        page._select_videos()
        assert page.model.selected == {0, 2}
        assert page.selected_label.text() == "2 selected"

        # Test Select Photos
        page._select_photos()
        assert page.model.selected == {1}
        assert page.selected_label.text() == "1 selected"

        # Test Category Filter combo
        page.proxy.set_category_mode("videos")
        assert page.proxy.rowCount() == 2

        page.proxy.set_category_mode("images")
        assert page.proxy.rowCount() == 1

        page.proxy.set_category_mode("all")
        assert page.proxy.rowCount() == 3

        # Test Select All and Deselect All
        page._select_all()
        assert len(page.model.selected) == 3
        page._select_none()
        assert len(page.model.selected) == 0

    finally:
        page.close()


def test_queue_snapshot_preserves_disambiguated_title_and_prevents_fake_children(tmp_path: Path) -> None:
    from mediaforge.downloader.models import JobState
    request = DownloadRequest(
        url="https://www.instagram.com/reel/DZpb_qagvJ4/",
        options=DownloadOptions(output_directory=tmp_path, allow_playlist=False),
        display_title="Post [DZpb_qagvJ4]",
    )
    job = DownloadJob(request)
    meta = MediaMetadata(
        media_id="DZpb_qagvJ4",
        source_url=request.url,
        title="Video by astro.cambodia",
        extractor="instagram",
        media_type=MediaType.VIDEO,
    )
    job.attach_metadata(meta)
    job.transition(JobState.QUEUED)
    job.transition(JobState.DOWNLOADING)
    job.apply_progress(
        ProgressEvent(
            request_id=request.request_id,
            stage=DownloadStage.DOWNLOADING,
            percent=100.0,
            item_id="DZpb_qagvJ4",
            downloaded_bytes=5 * 1024 * 1024,
            total_bytes=5 * 1024 * 1024,
            filename=tmp_path / "Video by astro.cambodia [DZpb_qagvJ4].mp4",
        )
    )

    snapshot = _queue_snapshot(job)
    assert snapshot["title"] == "Post [DZpb_qagvJ4]"
    assert snapshot["children"] == []
    assert snapshot["output_path"] == str(tmp_path / "Video by astro.cambodia [DZpb_qagvJ4].mp4")
    assert snapshot["downloaded_bytes"] == 5 * 1024 * 1024

    job.transition(JobState.COMPLETED)
    comp_snapshot = _queue_snapshot(job)
    assert comp_snapshot["title"] == "Post [DZpb_qagvJ4]"
    assert comp_snapshot["children"] == []
    assert comp_snapshot["status_text"] is None or "of" not in comp_snapshot["status_text"]
    assert comp_snapshot["output_path"] == str(tmp_path / "Video by astro.cambodia [DZpb_qagvJ4].mp4")








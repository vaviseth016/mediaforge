"""Home page: URL intake, analysis result, and download configuration (Windows 11 Fluent Design)."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from PySide6.QtCore import QByteArray, QSize, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from mediaforge.ui.icons import get_sf_icon
from mediaforge.ui.i18n import tr
from mediaforge.ui.widgets.common import (
    BusyPanel,
    Card,
    ElidedLabel,
    EmptyState,
    FluentComboBox,
    UrlDropEdit,
    format_duration,
    mapping_or_attr as _value,
)


def _enum_value(value: object) -> str:
    return str(getattr(value, "value", value or ""))


def _duration(seconds: object) -> str:
    return format_duration(seconds, empty_text=tr("Unknown duration"))


def _count(value: object) -> str:
    try:
        number = int(str(value))
    except (TypeError, ValueError):
        return "—"
    if number >= 1_000_000_000:
        return f"{number / 1_000_000_000:.1f}B"
    if number >= 1_000_000:
        return f"{number / 1_000_000:.1f}M"
    if number >= 1_000:
        return f"{number / 1_000:.1f}K"
    return f"{number:,}"


class HomePage(QWidget):
    """The primary Windows 11 Fluent media download workflow."""

    analyze_requested = Signal(str)
    quick_download_requested = Signal(str)
    download_requested = Signal(object)
    paste_requested = Signal()
    supported_sites_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._metadata: object | None = None
        self._build_ui()
        self.show_empty()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 22)
        root.setSpacing(16)

        # Header Title (WinUI 3 Fluent Typography)
        title_box = QVBoxLayout()
        title_box.setSpacing(3)
        title = QLabel("Download Hub")
        title.setObjectName("PageTitle")
        subtitle = QLabel(
            "Paste any video, playlist, or streaming link to inspect formats and queue downloads."
        )
        subtitle.setObjectName("Muted")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        root.addLayout(title_box)

        # Intake Card with Capsule styling
        intake = Card(margins=14)
        self.url_input = UrlDropEdit()
        self.url_input.textChanged.connect(self._update_buttons)
        self.url_input.content_dropped.connect(lambda _text: self._update_buttons())
        intake.content_layout.addWidget(self.url_input)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.paste_button = QPushButton("Paste Link")
        self.paste_button.setIcon(get_sf_icon("paste", size=15))
        self.paste_button.setIconSize(QSize(15, 15))
        self.paste_button.setToolTip("Paste link from clipboard (Ctrl+V)")
        self.paste_button.clicked.connect(self.paste_requested)

        self.analyze_button = QPushButton("Inspect Stream")
        self.analyze_button.setIcon(get_sf_icon("search", on_accent=True, size=15))
        self.analyze_button.setIconSize(QSize(15, 15))
        self.analyze_button.setProperty("role", "primary")
        self.analyze_button.setToolTip("Inspect media stream and available formats (Ctrl+Enter)")
        self.analyze_button.clicked.connect(self._request_analysis)

        self.quick_button = QPushButton("Quick Download")
        self.quick_button.setIcon(get_sf_icon("intake", size=15))
        self.quick_button.setIconSize(QSize(15, 15))
        self.quick_button.setToolTip("Download immediately using your saved preferences")
        self.quick_button.clicked.connect(self._request_quick_download)

        actions.addWidget(self.paste_button)
        actions.addStretch()
        actions.addWidget(self.quick_button)
        actions.addWidget(self.analyze_button)
        intake.content_layout.addLayout(actions)
        root.addWidget(intake)

        self.notice = QLabel("")
        self.notice.setWordWrap(True)
        self.notice.setVisible(False)
        root.addWidget(self.notice)

        self.content = QStackedWidget()
        self.content.setMinimumHeight(330)
        self.empty_state = EmptyState(
            "Ready to Download",
            "Download videos, songs, albums, playlists, and channel archives "
            "from supported platforms directly into your local library.",
            primary_text="Paste Link",
            secondary_text="Supported Websites",
            icon_name="intake",
        )
        self.empty_state.primary_clicked.connect(self.paste_requested)
        self.empty_state.secondary_clicked.connect(self.supported_sites_requested)
        self.loading_panel = BusyPanel("Connecting to stream and retrieving formats...")
        self.result_widget = self._build_result_widget()
        self.content.addWidget(self.empty_state)
        self.content.addWidget(self.loading_panel)
        self.content.addWidget(self.result_widget)
        root.addWidget(self.content, 1)
        self._update_buttons()

    def _build_result_widget(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        # Media Overview Card
        media = Card(margins=16)
        row = QHBoxLayout()
        row.setSpacing(18)
        self.thumbnail = QLabel("Cover Preview")
        self.thumbnail.setObjectName("Muted")
        self.thumbnail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumbnail.setFixedSize(196, 110)
        self.thumbnail.setStyleSheet(
            "border-radius: 8px; border: 1px solid palette(midlight); background: palette(alternate-base);"
        )

        info = QVBoxLayout()
        info.setSpacing(4)
        self.media_title = ElidedLabel("Untitled Media")
        self.media_title.setObjectName("HeroTitle")
        self.media_title.setMinimumHeight(32)

        self.media_subtitle = ElidedLabel("")
        self.media_subtitle.setObjectName("Muted")

        self.media_facts = QLabel("")
        self.media_facts.setWordWrap(True)
        self.media_facts.setObjectName("Muted")

        self.collection_hint = QLabel("")
        self.collection_hint.setProperty("state", "warning")
        self.collection_hint.setVisible(False)

        info.addWidget(self.media_title)
        info.addWidget(self.media_subtitle)
        info.addWidget(self.media_facts)
        info.addWidget(self.collection_hint)
        info.addStretch()

        row.addWidget(self.thumbnail)
        row.addLayout(info, 1)
        media.content_layout.addLayout(row)
        layout.addWidget(media)

        # Download Configuration Card (Windows 11 Fluent Settings Card Style)
        config = Card(margins=16)
        heading = QLabel("Format & Destination")
        heading.setObjectName("SectionTitle")
        config.content_layout.addWidget(heading)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)

        self.mode_combo = FluentComboBox()
        self.mode_combo.addItem("Video & Audio", "video")
        self.mode_combo.addItem("Audio Only", "audio")
        self.mode_combo.currentIndexChanged.connect(self._mode_changed)

        self.quality_combo = FluentComboBox()
        self.container_combo = FluentComboBox()
        self.output_edit = QLineEdit()
        self.output_edit.setAccessibleName("Download destination")

        browse = QPushButton("Browse...")
        browse.setIcon(get_sf_icon("folder", size=15))
        browse.setIconSize(QSize(15, 15))
        browse.clicked.connect(self._browse_output)

        grid.addWidget(QLabel("Media Type"), 0, 0)
        grid.addWidget(self.mode_combo, 1, 0)
        grid.addWidget(QLabel("Resolution / Quality"), 0, 1)
        grid.addWidget(self.quality_combo, 1, 1)
        grid.addWidget(QLabel("Container Format"), 0, 2)
        grid.addWidget(self.container_combo, 1, 2)

        grid.addWidget(QLabel("Destination Folder"), 2, 0, 1, 3)
        grid.addWidget(self.output_edit, 3, 0, 1, 2)
        grid.addWidget(browse, 3, 2)
        config.content_layout.addLayout(grid)

        option_row = QHBoxLayout()
        option_row.setSpacing(16)
        self.metadata_check = QCheckBox("Embed ID3 / media metadata")
        self.thumbnail_check = QCheckBox("Embed cover artwork")
        self.subtitles_check = QCheckBox("Include subtitles & captions")
        option_row.addWidget(self.metadata_check)
        option_row.addWidget(self.thumbnail_check)
        option_row.addWidget(self.subtitles_check)
        option_row.addStretch()
        config.content_layout.addLayout(option_row)

        bottom = QHBoxLayout()
        self.size_label = QLabel("Estimated Size: calculating...")
        self.size_label.setObjectName("Muted")
        self.download_button = QPushButton("Add to Download Queue")
        self.download_button.setIcon(get_sf_icon("queue", on_accent=True, size=16))
        self.download_button.setIconSize(QSize(16, 16))
        self.download_button.setProperty("role", "primary")
        self.download_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.download_button.clicked.connect(self._emit_download)

        bottom.addWidget(self.size_label)
        bottom.addStretch()
        bottom.addWidget(self.download_button)
        config.content_layout.addLayout(bottom)
        layout.addWidget(config)
        layout.addStretch()
        scroll.setWidget(body)
        return scroll

    def set_defaults(
        self,
        output_directory: str,
        quality: str,
        container: str,
        *,
        embed_metadata: bool = True,
        embed_thumbnail: bool = True,
        download_subtitles: bool = False,
    ) -> None:
        self.output_edit.setText(output_directory)
        self._preferred_quality = "best" if quality == "audio" else quality
        self._preferred_container = "auto" if container == "source" else container
        audio_default = quality == "audio" or container in {"mp3", "m4a", "flac", "opus", "wav", "aac"}
        mode_index = self.mode_combo.findData("audio" if audio_default else "video")
        self.mode_combo.blockSignals(True)
        self.mode_combo.setCurrentIndex(max(0, mode_index))
        self.mode_combo.blockSignals(False)
        self.metadata_check.setChecked(bool(embed_metadata))
        self.thumbnail_check.setChecked(bool(embed_thumbnail))
        self.subtitles_check.setChecked(bool(download_subtitles))
        self._mode_changed(use_preferred=True)

    def set_url(self, text: str) -> None:
        """Alias for set_url_text."""
        self.set_url_text(text)

    def set_url_text(self, text: str) -> None:
        self.url_input.setPlainText(text.strip())
        self.url_input.setFocus()

    def current_text(self) -> str:
        return self.url_input.toPlainText().strip()

    def show_empty(self) -> None:
        self._metadata = None
        self.content.setCurrentWidget(self.empty_state)
        self.notice.setVisible(False)

    def show_loading(self, message: str = "") -> None:
        message = message or tr("Connecting to stream metadata...")
        label = self.loading_panel.findChild(QLabel)
        if label is not None:
            label.setText(message)
        self.content.setCurrentWidget(self.loading_panel)
        self.set_busy(True)
        self.notice.setVisible(False)

    def show_error(self, message: str, technical: str = "") -> None:
        self.set_busy(False)
        self.notice.setText(
            message + ("\n" + tr("Details: {technical}", technical=technical) if technical else "")
        )
        self.notice.setProperty("state", "danger")
        self.notice.style().unpolish(self.notice)
        self.notice.style().polish(self.notice)
        self.notice.setVisible(True)
        if self._metadata is None:
            self.content.setCurrentWidget(self.empty_state)

    def set_busy(self, busy: bool) -> None:
        self.analyze_button.setEnabled(not busy and bool(self.current_text()))
        self.quick_button.setEnabled(not busy and bool(self.current_text()))
        self.paste_button.setEnabled(not busy)

    def show_metadata(self, metadata: object) -> None:
        self._metadata = metadata
        self.set_busy(False)
        self.notice.setVisible(False)
        title = str(_value(metadata, "title", tr("Untitled media")))
        uploader = str(_value(metadata, "uploader", tr("Unknown creator")) or tr("Unknown creator"))
        platform = str(
            _value(metadata, "platform", _value(metadata, "extractor", tr("Unknown platform")))
            or tr("Unknown platform")
        )
        media_type = _enum_value(_value(metadata, "media_type", "media")).replace("_", " ").title()
        duration = _duration(_value(metadata, "duration_seconds", _value(metadata, "duration")))
        views = _count(_value(metadata, "view_count"))
        entries = list(_value(metadata, "entries", ()) or ())
        self.media_title.setText(title)
        self.media_subtitle.setText(f"{uploader}  •  {platform}")
        self.media_facts.setText(
            f"{media_type}  •  {duration}  •  {tr('{views} views', views=views)}"
        )
        self.collection_hint.setText(
            tr(
                "Collection detected — review and select from {count} discovered items.",
                count=f"{len(entries):,}",
            )
        )
        self.collection_hint.setVisible(bool(entries))
        self.download_button.setText(tr("Review Collection") if entries else tr("Add to Queue"))
        self.download_button.setIcon(get_sf_icon("queue", on_accent=True, size=16))
        self._populate_quality(_value(metadata, "formats", ()) or ())
        self.content.setCurrentWidget(self.result_widget)

    def set_thumbnail_data(self, data: bytes) -> None:
        pixmap = QPixmap()
        if not pixmap.loadFromData(QByteArray(data)):
            return
        scaled = pixmap.scaled(
            self.thumbnail.size(),
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.thumbnail.setPixmap(scaled)

    def _populate_quality(self, formats: Iterable[object]) -> None:
        heights: set[int] = set()
        for item in formats:
            height = _value(item, "height")
            try:
                if height:
                    heights.add(int(height))
            except (TypeError, ValueError):
                continue
        self.quality_combo.clear()
        self.quality_combo.addItem(tr("Best available"), "best")
        for height in sorted(heights, reverse=True):
            if height in {2160, 1440, 1080, 720, 480, 360}:
                self.quality_combo.addItem(f"Up to {height}p", str(height))
        preferred = getattr(self, "_preferred_quality", "best")
        index = self.quality_combo.findData(preferred)
        self.quality_combo.setCurrentIndex(max(0, index))
        self._mode_changed()

    def _mode_changed(self, *_args: object, use_preferred: bool = False) -> None:
        audio = self.mode_combo.currentData() == "audio"
        current = None if use_preferred else self.container_combo.currentData()
        self.container_combo.clear()
        if audio:
            for label, value in (
                (tr("Best audio"), "best"),
                ("MP3", "mp3"),
                ("M4A", "m4a"),
                ("Opus", "opus"),
                ("FLAC", "flac"),
                ("WAV", "wav"),
            ):
                self.container_combo.addItem(label, value)
            self.quality_combo.setEnabled(False)
        else:
            for label, value in (
                (tr("Automatic"), "auto"),
                ("MP4", "mp4"),
                ("MKV", "mkv"),
                ("WebM", "webm"),
            ):
                self.container_combo.addItem(label, value)
            self.quality_combo.setEnabled(True)
        preferred = current if (current and self.container_combo.findData(current) >= 0) else getattr(self, "_preferred_container", "auto")
        index = self.container_combo.findData(preferred)
        self.container_combo.setCurrentIndex(max(0, index))

    def _browse_output(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self, tr("Choose download folder"), self.output_edit.text() or str(Path.home())
        )
        if selected:
            self.output_edit.setText(selected)

    def _request_analysis(self) -> None:
        text = self.current_text()
        if text:
            self.analyze_requested.emit(text)

    def _request_quick_download(self) -> None:
        text = self.current_text()
        if text:
            self.quick_download_requested.emit(text)

    def _emit_download(self) -> None:
        if self._metadata is None:
            return
        self.download_requested.emit(
            {
                "metadata": self._metadata,
                "url": str(
                    _value(
                        self._metadata,
                        "source_url",
                        _value(self._metadata, "webpage_url", self.current_text()),
                    )
                ),
                "mode": self.mode_combo.currentData(),
                "quality": self.quality_combo.currentData() or "best",
                "container": self.container_combo.currentData() or "auto",
                "output_directory": self.output_edit.text().strip(),
                "embed_metadata": self.metadata_check.isChecked(),
                "embed_thumbnail": self.thumbnail_check.isChecked(),
                "download_subtitles": self.subtitles_check.isChecked(),
            }
        )

    def _update_buttons(self) -> None:
        enabled = bool(self.current_text())
        self.analyze_button.setEnabled(enabled)
        self.quick_button.setEnabled(enabled)


__all__ = ["HomePage"]

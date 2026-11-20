"""Safe platform file actions."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices


def open_file(path: str | Path) -> bool:
    """Ask the operating system to open an existing regular file."""

    candidate = Path(path).expanduser()
    return candidate.is_file() and QDesktopServices.openUrl(
        QUrl.fromLocalFile(str(candidate.resolve()))
    )


def open_directory(path: str | Path) -> bool:
    """Open an existing directory, or the parent directory of a file path."""

    candidate = Path(path).expanduser()
    directory = candidate if candidate.is_dir() else candidate.parent
    return directory.is_dir() and QDesktopServices.openUrl(
        QUrl.fromLocalFile(str(directory.resolve()))
    )

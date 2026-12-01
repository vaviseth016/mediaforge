"""Safe platform file actions."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices


def _move_to_windows_recycle_bin(path: Path) -> bool:
    """Move *path* to the Windows Recycle Bin via SHFileOperationW."""

    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    class _SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    fo_delete = 0x0003
    fof_silent = 0x0004
    fof_noconfirmation = 0x0010
    fof_allowundo = 0x0040
    fof_noerrorui = 0x0400

    resolved = str(path.resolve(strict=False))
    from_buf = ctypes.create_unicode_buffer(resolved + "\0\0")
    op = _SHFILEOPSTRUCTW(
        hwnd=None,
        wFunc=fo_delete,
        pFrom=ctypes.cast(from_buf, wintypes.LPCWSTR),
        pTo=None,
        fFlags=fof_allowundo | fof_noconfirmation | fof_silent | fof_noerrorui,
        fAnyOperationsAborted=False,
        hNameMappings=None,
        lpszProgressTitle=None,
    )
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return False
    res = int(windll.shell32.SHFileOperationW(ctypes.byref(op)))
    return res == 0 and not op.fAnyOperationsAborted and not path.exists()


def delete_local_path(path: str | Path, *, permanent: bool = False) -> bool:
    """Delete a local file or directory, preferring the Windows Recycle Bin by default."""

    candidate = Path(path).expanduser()
    if not candidate.exists() and not candidate.is_symlink():
        return False
    if not permanent and sys.platform == "win32":
        try:
            if _move_to_windows_recycle_bin(candidate):
                return True
        except Exception:
            pass
    if candidate.is_dir() and not candidate.is_symlink():
        shutil.rmtree(candidate)
    else:
        candidate.unlink(missing_ok=True)
    return not candidate.exists()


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

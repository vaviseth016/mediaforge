"""Application exception hierarchy and user-facing error categorization."""

from __future__ import annotations

import errno
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any


class ErrorCategory(str, Enum):
    """Stable categories consumed by the UI and persisted job snapshots."""

    AUTHENTICATION_REQUIRED = "AUTHENTICATION_REQUIRED"
    CONTENT_UNAVAILABLE = "CONTENT_UNAVAILABLE"
    NETWORK_ERROR = "NETWORK_ERROR"
    RATE_LIMITED = "RATE_LIMITED"
    FORMAT_UNAVAILABLE = "FORMAT_UNAVAILABLE"
    FFMPEG_MISSING = "FFMPEG_MISSING"
    DISK_FULL = "DISK_FULL"
    OUTPUT_PERMISSION_ERROR = "OUTPUT_PERMISSION_ERROR"
    EXTRACTOR_ERROR = "EXTRACTOR_ERROR"
    CONFIGURATION_ERROR = "CONFIGURATION_ERROR"
    DATABASE_ERROR = "DATABASE_ERROR"
    CANCELLED = "CANCELLED"
    UNKNOWN_ERROR = "UNKNOWN_ERROR"


_MESSAGES: dict[ErrorCategory, tuple[str, str]] = {
    ErrorCategory.AUTHENTICATION_REQUIRED: (
        "This media requires authorized sign-in.",
        "Choose authorized browser cookies or import a cookies.txt file, then try again.",
    ),
    ErrorCategory.CONTENT_UNAVAILABLE: (
        "This media is unavailable.",
        "Check that the link is correct and that the media has not been removed, made private, or restricted in your region.",
    ),
    ErrorCategory.NETWORK_ERROR: (
        "The website could not be reached.",
        "Check your connection and proxy settings, then retry.",
    ),
    ErrorCategory.RATE_LIMITED: (
        "The website is temporarily limiting requests.",
        "Wait a few minutes before retrying, or reduce concurrent downloads.",
    ),
    ErrorCategory.FORMAT_UNAVAILABLE: (
        "The selected quality or format is not available.",
        "Analyze the media again and choose one of its available formats.",
    ),
    ErrorCategory.FFMPEG_MISSING: (
        "FFmpeg is required for this download but could not be found.",
        "Install FFmpeg or select its executable in Settings > Advanced > Tools.",
    ),
    ErrorCategory.DISK_FULL: (
        "There is not enough free disk space to finish the download.",
        "Free space or choose another destination, then retry.",
    ),
    ErrorCategory.OUTPUT_PERMISSION_ERROR: (
        "MediaForge cannot write to the selected destination.",
        "Choose a writable folder and verify that the file is not locked by another application.",
    ),
    ErrorCategory.EXTRACTOR_ERROR: (
        "The website could not be analyzed.",
        "Check for a yt-dlp update, then analyze the link again.",
    ),
    ErrorCategory.CONFIGURATION_ERROR: (
        "A MediaForge setting is invalid or could not be saved.",
        "Review the affected setting and verify that the application data folder is writable.",
    ),
    ErrorCategory.DATABASE_ERROR: (
        "MediaForge could not access its local database.",
        "Verify that the application data folder is writable and restart MediaForge.",
    ),
    ErrorCategory.CANCELLED: (
        "The operation was cancelled.",
        "You can start it again when ready.",
    ),
    ErrorCategory.UNKNOWN_ERROR: (
        "An unexpected error occurred.",
        "Retry the operation. If it continues, export a diagnostic log from Settings.",
    ),
}


@dataclass(frozen=True, slots=True)
class ErrorInfo:
    """Sanitized, serializable error data suitable for presentation."""

    category: ErrorCategory
    message: str
    suggestion: str
    technical_detail: str = ""
    retryable: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category.value,
            "message": self.message,
            "suggestion": self.suggestion,
            "technical_detail": self.technical_detail,
            "retryable": self.retryable,
        }


class MediaForgeError(Exception):
    """Base exception carrying a stable category and safe UI message."""

    default_category = ErrorCategory.UNKNOWN_ERROR

    def __init__(
        self,
        message: str | None = None,
        *,
        category: ErrorCategory | None = None,
        suggestion: str | None = None,
        technical_detail: str = "",
        retryable: bool = False,
    ) -> None:
        selected = category or self.default_category
        default_message, default_suggestion = _MESSAGES[selected]
        self.category = selected
        self.user_message = message or default_message
        self.suggestion = suggestion or default_suggestion
        self.technical_detail = technical_detail
        self.retryable = retryable
        super().__init__(self.user_message)

    def to_error_info(self) -> ErrorInfo:
        return ErrorInfo(
            category=self.category,
            message=self.user_message,
            suggestion=self.suggestion,
            technical_detail=self.technical_detail,
            retryable=self.retryable,
        )


class ConfigurationError(MediaForgeError):
    default_category = ErrorCategory.CONFIGURATION_ERROR


class SettingsError(ConfigurationError):
    """A settings file could not be loaded, validated, or saved."""


class SettingsCorruptError(SettingsError):
    """The settings file is not valid JSON or has an invalid shape."""


class SettingsVersionError(SettingsError):
    """The settings schema is newer than this application supports."""


class DatabaseError(MediaForgeError):
    default_category = ErrorCategory.DATABASE_ERROR


class DatabaseMigrationError(DatabaseError):
    """The on-disk database schema cannot safely be migrated."""


class RecordNotFoundError(DatabaseError):
    """A requested persistence record does not exist."""


class ToolError(MediaForgeError):
    """An external tool failed or is unavailable."""


class ToolMissingError(ToolError):
    """A required external executable is not installed."""


class DownloadError(MediaForgeError):
    """A download or media analysis operation failed."""


class OperationCancelledError(MediaForgeError):
    default_category = ErrorCategory.CANCELLED


_CATEGORY_PATTERNS: tuple[tuple[ErrorCategory, re.Pattern[str]], ...] = (
    (
        ErrorCategory.FFMPEG_MISSING,
        re.compile(
            r"(?:ffmpeg|ffprobe).{0,50}(?:not found|not installed|missing|unable to locate)", re.I
        ),
    ),
    (
        ErrorCategory.DISK_FULL,
        re.compile(
            r"(?:no space left|disk (?:is )?full|insufficient (?:disk )?space|errno\s*28)", re.I
        ),
    ),
    (
        ErrorCategory.OUTPUT_PERMISSION_ERROR,
        re.compile(
            r"(?:permission denied|access is denied|read-only file system|errno\s*13)", re.I
        ),
    ),
    (
        ErrorCategory.AUTHENTICATION_REQUIRED,
        re.compile(
            r"(?:sign[ -]?in required|login required|authentication required|members.only|private video|cookies.*required|not a bot)",
            re.I,
        ),
    ),
    (
        ErrorCategory.RATE_LIMITED,
        re.compile(r"(?:too many requests|rate.?limit|http error 429|status(?: code)? 429)", re.I),
    ),
    (
        ErrorCategory.FORMAT_UNAVAILABLE,
        re.compile(
            r"(?:requested format|format.{0,30}(?:unavailable|not available)|no video formats)",
            re.I,
        ),
    ),
    (
        ErrorCategory.CONTENT_UNAVAILABLE,
        re.compile(
            r"(?:video unavailable|content unavailable|has been removed|does not exist|geo.?restricted|not available in your country|http error 404)",
            re.I,
        ),
    ),
    (
        ErrorCategory.NETWORK_ERROR,
        re.compile(
            r"(?:timed? ?out|temporary failure|name resolution|connection (?:reset|refused|aborted)|network is unreachable|http error 5\d\d)",
            re.I,
        ),
    ),
    (
        ErrorCategory.EXTRACTOR_ERROR,
        re.compile(r"(?:extractor|unable to extract|unsupported url|no suitable extractor)", re.I),
    ),
)


def classify_error(error: BaseException | str) -> ErrorCategory:
    """Map a technical exception or error string to a stable category."""

    if isinstance(error, MediaForgeError):
        return error.category
    if isinstance(error, PermissionError):
        return ErrorCategory.OUTPUT_PERMISSION_ERROR
    if isinstance(error, (ConnectionError, TimeoutError)):
        return ErrorCategory.NETWORK_ERROR
    if isinstance(error, OSError):
        if error.errno == errno.ENOSPC:
            return ErrorCategory.DISK_FULL
        if error.errno in {errno.EACCES, errno.EPERM, errno.EROFS}:
            return ErrorCategory.OUTPUT_PERMISSION_ERROR

    detail = str(error)
    for category, pattern in _CATEGORY_PATTERNS:
        if pattern.search(detail):
            return category
    return ErrorCategory.UNKNOWN_ERROR


def error_info(error: BaseException | str, *, include_technical_detail: bool = True) -> ErrorInfo:
    """Return safe presentation metadata for an arbitrary failure."""

    if isinstance(error, MediaForgeError):
        return error.to_error_info()
    category = classify_error(error)
    message, suggestion = _MESSAGES[category]
    detail = str(error).strip() if include_technical_detail else ""
    retryable = category in {
        ErrorCategory.NETWORK_ERROR,
        ErrorCategory.RATE_LIMITED,
        ErrorCategory.EXTRACTOR_ERROR,
    }
    return ErrorInfo(category, message, suggestion, detail, retryable)


# A descriptive alias used by some service layers.
categorize_exception = classify_error

__all__ = [
    "ConfigurationError",
    "DatabaseError",
    "DatabaseMigrationError",
    "DownloadError",
    "ErrorCategory",
    "ErrorInfo",
    "MediaForgeError",
    "OperationCancelledError",
    "RecordNotFoundError",
    "SettingsCorruptError",
    "SettingsError",
    "SettingsVersionError",
    "ToolError",
    "ToolMissingError",
    "categorize_exception",
    "classify_error",
    "error_info",
]

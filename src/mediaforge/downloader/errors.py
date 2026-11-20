"""Typed, user-actionable errors for the downloader domain."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Final
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


class ErrorCategory(str, Enum):
    """Stable failure categories suitable for persistence and presentation."""

    AUTHENTICATION_REQUIRED = "authentication_required"
    CONTENT_UNAVAILABLE = "content_unavailable"
    NETWORK_ERROR = "network_error"
    RATE_LIMITED = "rate_limited"
    FORMAT_UNAVAILABLE = "format_unavailable"
    FFMPEG_MISSING = "ffmpeg_missing"
    DISK_FULL = "disk_full"
    OUTPUT_PERMISSION_ERROR = "output_permission_error"
    INVALID_URL = "invalid_url"
    EXTRACTOR_ERROR = "extractor_error"
    DEPENDENCY_MISSING = "dependency_missing"
    CANCELLED = "cancelled"
    UNKNOWN_ERROR = "unknown_error"


_MESSAGES: Final[dict[ErrorCategory, str]] = {
    ErrorCategory.AUTHENTICATION_REQUIRED: (
        "This media requires authentication. Use an authorized cookies file or "
        "browser-cookie source and try again."
    ),
    ErrorCategory.CONTENT_UNAVAILABLE: (
        "This media is unavailable, private, removed, or restricted in your region."
    ),
    ErrorCategory.NETWORK_ERROR: (
        "The website could not be reached reliably. Check your connection and try again."
    ),
    ErrorCategory.RATE_LIMITED: (
        "The website is temporarily limiting requests. Wait a while before retrying."
    ),
    ErrorCategory.FORMAT_UNAVAILABLE: (
        "The requested quality or format is not available for this media."
    ),
    ErrorCategory.FFMPEG_MISSING: (
        "FFmpeg is required to merge or convert the selected formats. Install FFmpeg "
        "or configure its location."
    ),
    ErrorCategory.DISK_FULL: "There is not enough free disk space for this download.",
    ErrorCategory.OUTPUT_PERMISSION_ERROR: (
        "MediaForge cannot write to the selected destination. Choose a writable folder."
    ),
    ErrorCategory.INVALID_URL: "Enter a valid HTTP or HTTPS media URL.",
    ErrorCategory.EXTRACTOR_ERROR: (
        "The website could not be analyzed. Updating yt-dlp may resolve this problem."
    ),
    ErrorCategory.DEPENDENCY_MISSING: (
        "A required download component is not installed or could not be loaded."
    ),
    ErrorCategory.CANCELLED: "The operation was cancelled.",
    ErrorCategory.UNKNOWN_ERROR: "The operation failed unexpectedly.",
}


_SENSITIVE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "access_token",
        "api_key",
        "apikey",
        "auth",
        "authorization",
        "cookie",
        "cookies",
        "credential",
        "key",
        "password",
        "passwd",
        "signature",
        "sig",
        "token",
    }
)
_HEADER_RE = re.compile(
    r"(?im)^(\s*(?:authorization|cookie|proxy-authorization|set-cookie)\s*:)\s*.*$"
)
_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(access[_-]?token|api[_-]?key|auth(?:orization)?|cookie|password|"
    r"passwd|signature|token)\s*([=:])\s*([^\s,;]+)"
)
_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


def redact_sensitive_text(value: object) -> str:
    """Return diagnostic text with common credentials and URL secrets removed."""

    text = str(value)
    text = _HEADER_RE.sub(lambda match: f"{match.group(1)} <redacted>", text)
    text = _ASSIGNMENT_RE.sub(lambda match: f"{match.group(1)}{match.group(2)}<redacted>", text)
    return _URL_RE.sub(lambda match: _redact_url(match.group(0)), text)


def _redact_url(url: str) -> str:
    trailing = ""
    while url and url[-1] in ".,;:!?)]}":
        trailing = url[-1] + trailing
        url = url[:-1]
    try:
        parts = urlsplit(url)
        hostname = parts.hostname or ""
        if not hostname:
            return url + trailing
        host = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
        if parts.port is not None:
            host = f"{host}:{parts.port}"
        if parts.username is not None:
            host = f"<redacted>@{host}"
        query = urlencode(
            [
                (key, "<redacted>" if key.casefold() in _SENSITIVE_KEYS else item)
                for key, item in parse_qsl(parts.query, keep_blank_values=True)
            ],
            doseq=True,
        )
        return urlunsplit((parts.scheme, host, parts.path, query, parts.fragment)) + trailing
    except (TypeError, ValueError):
        return "<redacted-url>" + trailing


@dataclass(frozen=True, slots=True)
class ErrorDetails:
    """A serializable failure safe to pass to a presentation layer."""

    category: ErrorCategory
    message: str
    technical_details: str = ""
    retryable: bool = False
    suggestion: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "category": self.category.value,
            "message": self.message,
            "technical_details": self.technical_details,
            "retryable": self.retryable,
            "suggestion": self.suggestion,
        }

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> ErrorDetails:
        return cls(
            category=ErrorCategory(str(value["category"])),
            message=str(value.get("message") or ""),
            technical_details=str(value.get("technical_details") or ""),
            retryable=bool(value.get("retryable", False)),
            suggestion=(str(value["suggestion"]) if value.get("suggestion") is not None else None),
        )


class DownloaderError(Exception):
    """Base exception carrying a categorized, sanitized error payload."""

    def __init__(
        self,
        category: ErrorCategory | str,
        message: str | None = None,
        *,
        technical_details: object = "",
        retryable: bool = False,
        suggestion: str | None = None,
    ) -> None:
        resolved_category: ErrorCategory
        resolved_message: str

        if isinstance(category, ErrorCategory):
            resolved_category = category
            resolved_message = message or _MESSAGES.get(category, "")
        elif isinstance(category, str):
            try:
                resolved_category = ErrorCategory(category)
                resolved_message = message or _MESSAGES.get(resolved_category, "")
            except ValueError:
                resolved_category = ErrorCategory.EXTRACTOR_ERROR
                resolved_message = category if message is None else message
        else:
            resolved_category = ErrorCategory.UNKNOWN_ERROR
            resolved_message = message or str(category)

        self.details = ErrorDetails(
            category=resolved_category,
            message=resolved_message,
            technical_details=redact_sensitive_text(technical_details),
            retryable=retryable,
            suggestion=suggestion,
        )
        super().__init__(self.details.message)

    @property
    def category(self) -> ErrorCategory:
        return self.details.category


class DownloadCancelled(DownloaderError):
    """Raised internally to unwind yt-dlp after cooperative cancellation."""

    def __init__(self, reason: str | None = None) -> None:
        super().__init__(
            ErrorCategory.CANCELLED,
            reason or _MESSAGES[ErrorCategory.CANCELLED],
            technical_details="Cancellation requested by the caller.",
            retryable=False,
        )


def categorize_exception(exc: BaseException) -> ErrorDetails:
    """Map an arbitrary engine exception to a stable and actionable category."""

    if isinstance(exc, DownloaderError):
        return exc.details

    detail = redact_sensitive_text(exc)
    lowered = detail.casefold()

    if isinstance(exc, (PermissionError, IsADirectoryError, NotADirectoryError)):
        category = ErrorCategory.OUTPUT_PERMISSION_ERROR
        retryable = False
    elif (isinstance(exc, OSError) and getattr(exc, "errno", None) == 28) or any(
        term in lowered for term in ("no space left", "disk full", "errno 28")
    ):
        category = ErrorCategory.DISK_FULL
        retryable = False
    elif any(
        term in lowered
        for term in (
            "sign in",
            "login required",
            "authentication required",
            "confirm your age",
            "members-only",
            "members only",
            "cookies are required",
            "use --cookies",
        )
    ):
        category = ErrorCategory.AUTHENTICATION_REQUIRED
        retryable = False
    elif any(term in lowered for term in ("429", "too many requests", "rate limit")):
        category = ErrorCategory.RATE_LIMITED
        retryable = True
    elif any(
        term in lowered
        for term in (
            "private video",
            "video unavailable",
            "media unavailable",
            "has been removed",
            "not available in your country",
            "geo restricted",
            "copyright",
        )
    ):
        category = ErrorCategory.CONTENT_UNAVAILABLE
        retryable = False
    elif any(
        term in lowered
        for term in ("requested format", "format is not available", "no video formats")
    ):
        category = ErrorCategory.FORMAT_UNAVAILABLE
        retryable = False
    elif "ffmpeg" in lowered and any(
        term in lowered for term in ("not found", "not installed", "required")
    ):
        category = ErrorCategory.FFMPEG_MISSING
        retryable = False
    elif any(
        term in lowered
        for term in (
            "permission denied",
            "access is denied",
            "read-only file system",
            "unable to create directory",
        )
    ):
        category = ErrorCategory.OUTPUT_PERMISSION_ERROR
        retryable = False
    elif any(
        term in lowered
        for term in (
            "timed out",
            "timeout",
            "temporary failure",
            "connection reset",
            "connection refused",
            "network is unreachable",
            "name resolution",
            "remote end closed",
            "http error 5",
        )
    ):
        category = ErrorCategory.NETWORK_ERROR
        retryable = True
    elif any(term in lowered for term in ("unsupported url", "not a valid url", "invalid url")):
        category = ErrorCategory.INVALID_URL
        retryable = False
    elif any(
        term in lowered for term in ("extractor", "unable to extract", "no suitable extractor")
    ):
        category = ErrorCategory.EXTRACTOR_ERROR
        retryable = False
    elif isinstance(exc, (ImportError, ModuleNotFoundError)):
        category = ErrorCategory.DEPENDENCY_MISSING
        retryable = False
    else:
        category = ErrorCategory.UNKNOWN_ERROR
        retryable = False

    suggestion: str | None = None
    resolved_message = _MESSAGES[category]

    if "facebook.com" in lowered and any(
        term in lowered
        for term in (
            "reels_tab",
            "/reels",
            "profile.php",
            "/profile",
            "/people/",
            "/pages/",
            "sk=reels",
            "sk=videos",
        )
    ):
        resolved_message = (
            "Facebook profile and timeline pages cannot be downloaded directly because they are dynamic feeds."
        )
        suggestion = (
            "Open an individual Post, Video, or Reel (e.g. facebook.com/reel/... or facebook.com/watch/?v=...) "
            "to copy its direct link, or use the MediaForge Browser Extension to download while browsing."
        )
    elif "tiktok.com" in lowered and "/video/" not in lowered and "@" in lowered:
        resolved_message = "TikTok profile page is not a direct video URL."
        suggestion = (
            "Open an individual TikTok video to copy its direct link (tiktok.com/@user/video/...)."
        )
    elif "instagram.com" in lowered and not any(
        term in lowered for term in ("/p/", "/reel/", "/tv/")
    ):
        resolved_message = "Instagram profile page is not a direct post or reel URL."
        suggestion = (
            "Open an individual Instagram Post or Reel to copy its direct link."
        )

    return ErrorDetails(
        category=category,
        message=resolved_message,
        technical_details=detail,
        retryable=retryable,
        suggestion=suggestion,
    )


__all__ = [
    "DownloadCancelled",
    "DownloaderError",
    "ErrorCategory",
    "ErrorDetails",
    "categorize_exception",
    "redact_sensitive_text",
]

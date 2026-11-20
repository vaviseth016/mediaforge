"""Runtime localization helpers for MediaForge (English-only)."""

from __future__ import annotations

DEFAULT_LANGUAGE = "en"
SUPPORTED_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("English", "en"),
)

_current_language = DEFAULT_LANGUAGE


def set_language(language: object) -> str:
    """Select an application language (English only)."""
    global _current_language
    _current_language = DEFAULT_LANGUAGE
    return DEFAULT_LANGUAGE


def current_language() -> str:
    """Return the normalized language currently used by the process."""
    return _current_language


def tr(source: str, /, **values: object) -> str:
    """Format an English source string with named values."""
    if not values:
        return source
    try:
        return source.format_map(_SafeValues(values))
    except (KeyError, ValueError):
        return source


class _SafeValues(dict[str, object]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


__all__ = [
    "DEFAULT_LANGUAGE",
    "SUPPORTED_LANGUAGES",
    "current_language",
    "set_language",
    "tr",
]

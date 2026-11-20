"""Cross-platform handling of untrusted media filenames and output paths."""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path, PurePath
from typing import Final

_WINDOWS_INVALID: Final[frozenset[str]] = frozenset('<>:"/\\|?*')
_PORTABLE_INVALID: Final[frozenset[str]] = _WINDOWS_INVALID
_RESERVED_NAMES: Final[frozenset[str]] = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CLOCK$"}
    | {f"COM{number}" for number in range(1, 10)}
    | {f"LPT{number}" for number in range(1, 10)}
)
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def sanitize_filename(
    value: str,
    *,
    replacement: str = "_",
    max_length: int = 240,
    portable: bool = True,
    fallback: str = "untitled",
) -> str:
    """Sanitize one filename component for Windows, macOS, and Linux.

    The default portable mode applies the strict Windows character set on every OS,
    which makes a configured library safe to move between platforms.
    """

    if max_length < 1:
        raise ValueError("max_length must be positive")
    _validate_replacement(replacement)
    if not fallback or any(character in fallback for character in "/\\\0"):
        raise ValueError("fallback must be a safe filename component")

    normalized = unicodedata.normalize("NFC", str(value))
    invalid = _PORTABLE_INVALID if portable else frozenset({"/", "\\" if os.name == "nt" else "/"})
    output: list[str] = []
    for character in normalized:
        category = unicodedata.category(character)
        if category.startswith("C") or character in invalid:
            output.append(replacement)
        else:
            output.append(character)

    sanitized = "".join(output).strip().rstrip(". ")
    if replacement:
        sanitized = _collapse_replacement(sanitized, replacement)
    if not sanitized or sanitized in {".", ".."}:
        sanitized = fallback
    if _is_windows_reserved(sanitized):
        sanitized = f"_{sanitized}"
    sanitized = _truncate_preserving_extension(sanitized, max_length).rstrip(". ")
    if not sanitized:
        sanitized = _truncate_preserving_extension(fallback, max_length)
    if _is_windows_reserved(sanitized):
        sanitized = _truncate_preserving_extension(f"_{sanitized}", max_length)
    return sanitized


def sanitize_relative_path(
    value: str | PurePath,
    *,
    replacement: str = "_",
    max_component_length: int = 240,
) -> Path:
    """Sanitize every component of a relative organization path."""

    raw = str(value).replace("\\", "/")
    if raw.startswith("/") or _DRIVE_RE.match(raw):
        raise ValueError("An output path must be relative")
    components = raw.split("/")
    if any(component in {"", ".", ".."} for component in components):
        raise ValueError("An output path contains an empty or traversal component")
    return Path(
        *(
            sanitize_filename(
                component,
                replacement=replacement,
                max_length=max_component_length,
                portable=True,
            )
            for component in components
        )
    )


def validate_output_template(template: str) -> str:
    """Validate that a yt-dlp template cannot escape its configured destination."""

    candidate = template.strip().replace("\\", "/")
    if not candidate or len(candidate) > 2048:
        raise ValueError("Output template is empty or too long")
    if any(character in candidate for character in ("\0", "\r", "\n")):
        raise ValueError("Output template contains control characters")
    if candidate.startswith("/") or _DRIVE_RE.match(candidate):
        raise ValueError("Output template must be relative")
    components = candidate.split("/")
    if any(component in {"", ".", ".."} for component in components):
        raise ValueError("Output template contains an unsafe path component")
    return candidate


def safe_output_path(base_directory: str | Path, relative_path: str | PurePath) -> Path:
    """Resolve a relative path and prove it stays beneath the destination."""

    base = Path(base_directory).expanduser().resolve(strict=False)
    raw = str(relative_path).replace("\\", "/")
    if raw.startswith("/") or _DRIVE_RE.match(raw):
        raise ValueError("Output path must be relative")
    candidate = (base / Path(*raw.split("/"))).resolve(strict=False)
    try:
        candidate.relative_to(base)
    except ValueError as exc:
        raise ValueError("Output path escapes its destination") from exc
    return candidate


def unique_path(path: str | Path, *, max_attempts: int = 10_000) -> Path:
    """Return an available sibling path using a deterministic `` (n)`` suffix."""

    candidate = Path(path)
    if not candidate.exists():
        return candidate
    for number in range(1, max_attempts + 1):
        alternative = candidate.with_name(f"{candidate.stem} ({number}){candidate.suffix}")
        if not alternative.exists():
            return alternative
    raise FileExistsError(f"Could not find a unique filename after {max_attempts} attempts")


def _validate_replacement(replacement: str) -> None:
    if len(replacement) > 8 or any(
        character in _PORTABLE_INVALID or unicodedata.category(character).startswith("C")
        for character in replacement
    ):
        raise ValueError("replacement contains unsafe characters")


def _collapse_replacement(value: str, replacement: str) -> str:
    doubled = replacement + replacement
    while doubled in value:
        value = value.replace(doubled, replacement)
    return value


def _is_windows_reserved(value: str) -> bool:
    stem = value.split(".", 1)[0].rstrip(" .").upper()
    return stem in _RESERVED_NAMES


def _truncate_preserving_extension(value: str, max_length: int) -> str:
    if len(value) <= max_length:
        return value
    dot = value.rfind(".")
    if dot > 0 and len(value) - dot <= min(32, max_length // 2):
        suffix = value[dot:]
        return value[: max_length - len(suffix)].rstrip(". ") + suffix
    return value[:max_length].rstrip(". ")


__all__ = [
    "safe_output_path",
    "sanitize_filename",
    "sanitize_relative_path",
    "unique_path",
    "validate_output_template",
]

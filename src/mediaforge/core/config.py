"""Validated application settings and atomic JSON persistence."""

from __future__ import annotations

import json
import math
import os
import tempfile
import threading
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from .constants import SETTINGS_SCHEMA_VERSION
from .errors import SettingsCorruptError, SettingsError, SettingsVersionError

_THEMES = frozenset({"system", "light", "dark"})
# Legacy values that are auto-migrated to a valid theme on load
_LEGACY_THEME_MIGRATIONS: dict[str, str] = {
    "default": "system",
    "auto": "system",
    "windows_light": "light",
    "windows_dark": "dark",
    "fluent_light": "light",
    "fluent_dark": "dark",
}
_LAUNCH_BEHAVIORS = frozenset({"normal", "minimized", "tray"})
_MINI_WIDGET_MODES = frozenset({"auto", "always", "off"})
_CONTAINERS = frozenset(
    {"source", "auto", "mp4", "mkv", "webm", "mp3", "m4a", "flac", "opus", "wav", "aac"}
)
_OVERWRITE_BEHAVIORS = frozenset({"rename", "skip", "overwrite"})
_DUPLICATE_BEHAVIORS = frozenset({"ask", "skip", "allow"})
_POST_QUEUE_ACTIONS = frozenset({"none", "open_folder", "exit_app", "sleep"})
_HDR_PREFERENCES = frozenset({"auto", "prefer_hdr", "prefer_sdr", "avoid_hdr"})
_AUDIO_FORMATS = frozenset({"best", "mp3", "m4a", "aac", "opus", "flac", "wav"})
_BROWSER_NAMES = frozenset(
    {
        "brave",
        "chrome",
        "chromium",
        "edge",
        "firefox",
        "opera",
        "safari",
        "vivaldi",
        "whale",
    }
)


def _downloads_default() -> str:
    home = Path.home()
    candidate = home / "Downloads"
    return str(candidate if candidate.exists() else home)


@dataclass(slots=True)
class Settings:
    """Complete JSON-safe application preference model.

    Paths are stored as strings so snapshots cross process and platform
    boundaries without a custom encoder. Authentication fields contain only a
    cookie-file path or browser name, never cookie contents.
    """

    schema_version: int = SETTINGS_SCHEMA_VERSION

    # General
    language: str = "en"
    theme: str = "system"
    launch_behavior: str = "normal"
    close_to_tray: bool = True
    minimize_to_tray: bool = True
    start_with_windows: bool = False
    remember_window_position: bool = True
    clipboard_detection: bool = False
    notifications_enabled: bool = True
    notify_on_complete: bool = True
    notify_on_failure: bool = True

    # Downloads
    download_directory: str = field(default_factory=_downloads_default)
    default_quality: str = "best"
    default_container: str = "source"
    concurrent_downloads: int = 2
    profile_item_limit: int = 300
    retries: int = 3
    retry_delay_seconds: float = 2.0
    rate_limit: str | None = None
    filename_template: str = "%(title)s [%(id)s].%(ext)s"
    overwrite_behavior: str = "rename"
    duplicate_behavior: str = "ask"
    skip_previously_downloaded: bool = True
    confirm_downloads: bool = True
    confirm_delete: bool = True
    category_routing_enabled: bool = True
    auto_resume_on_reconnect: bool = True
    schedule_enabled: bool = False
    schedule_start_time: str | None = None
    schedule_stop_time: str | None = None
    post_queue_action: str = "none"

    # Video and audio
    preferred_video_codecs: tuple[str, ...] = ("best",)
    hdr_preference: str = "auto"
    preferred_audio_format: str = "best"
    audio_bitrate: int = 192
    embed_metadata: bool = True
    embed_thumbnail: bool = True

    # Subtitles
    subtitle_languages: tuple[str, ...] = ("en",)
    download_subtitles: bool = False
    download_auto_captions: bool = False
    embed_subtitles: bool = False

    # Network
    proxy_url: str | None = None
    network_timeout_seconds: float = 30.0
    fragment_concurrency: int = 8
    aria2_enabled: bool = False

    # Authentication references (no secret values)
    cookies_file: str | None = None
    browser_cookies: str | None = None

    # Advanced
    ffmpeg_path: str | None = None
    ytdlp_path: str | None = None
    temp_directory: str | None = None
    extra_ytdlp_args: tuple[str, ...] = ()
    debug_logging: bool = False
    first_run_complete: bool = False
    auto_update_engine: bool = True
    release_repo: str | None = None

    # Window state
    window_width: int = 1180
    window_height: int = 760
    window_x: int | None = None
    window_y: int | None = None
    window_maximized: bool = False
    mini_widget_mode: str = "auto"
    mini_widget_x: int | None = None
    mini_widget_y: int | None = None

    # Unknown keys are retained to make read-modify-write forward compatible.
    _extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self.preferred_video_codecs = tuple(self.preferred_video_codecs)
        self.subtitle_languages = tuple(self.subtitle_languages)
        self.extra_ytdlp_args = tuple(self.extra_ytdlp_args)
        self._extra = dict(self._extra)
        self.validate()

    def validate(self) -> None:
        """Raise :class:`SettingsError` when a preference is unsafe or invalid."""

        if type(self.schema_version) is not int or self.schema_version < 1:
            raise SettingsError("The settings schema version must be a positive integer.")
        if self.schema_version > SETTINGS_SCHEMA_VERSION:
            raise SettingsVersionError(
                f"Settings schema {self.schema_version} is newer than supported schema "
                f"{SETTINGS_SCHEMA_VERSION}."
            )
        _require_nonempty("language", self.language)
        _require_choice("theme", self.theme, _THEMES)
        _require_choice("launch_behavior", self.launch_behavior, _LAUNCH_BEHAVIORS)
        _require_choice("mini_widget_mode", self.mini_widget_mode, _MINI_WIDGET_MODES)
        _require_nonempty("download_directory", self.download_directory)
        _require_nonempty("default_quality", self.default_quality)
        _require_choice("default_container", self.default_container, _CONTAINERS)
        _require_int_range("concurrent_downloads", self.concurrent_downloads, 1, 16)
        _require_int_range("profile_item_limit", self.profile_item_limit, 0, 100_000)
        _require_int_range("retries", self.retries, 0, 20)
        _require_number_range("retry_delay_seconds", self.retry_delay_seconds, 0.0, 300.0)
        _require_nonempty("filename_template", self.filename_template)
        _require_choice("overwrite_behavior", self.overwrite_behavior, _OVERWRITE_BEHAVIORS)
        _require_choice("duplicate_behavior", self.duplicate_behavior, _DUPLICATE_BEHAVIORS)
        _require_choice("post_queue_action", self.post_queue_action, _POST_QUEUE_ACTIONS)
        _require_choice("hdr_preference", self.hdr_preference, _HDR_PREFERENCES)
        _require_choice("preferred_audio_format", self.preferred_audio_format, _AUDIO_FORMATS)
        _require_int_range("audio_bitrate", self.audio_bitrate, 32, 1_536)
        _require_number_range("network_timeout_seconds", self.network_timeout_seconds, 1.0, 600.0)
        _require_int_range("fragment_concurrency", self.fragment_concurrency, 1, 32)
        _require_int_range("window_width", self.window_width, 640, 16_384)
        _require_int_range("window_height", self.window_height, 480, 16_384)

        _require_string_sequence("preferred_video_codecs", self.preferred_video_codecs)
        _require_string_sequence("subtitle_languages", self.subtitle_languages, allow_empty=True)
        _require_string_sequence("extra_ytdlp_args", self.extra_ytdlp_args, allow_empty=True)
        for name in (
            "remember_window_position",
            "clipboard_detection",
            "notifications_enabled",
            "notify_on_complete",
            "notify_on_failure",
            "skip_previously_downloaded",
            "confirm_downloads",
            "confirm_delete",
            "category_routing_enabled",
            "auto_resume_on_reconnect",
            "schedule_enabled",
            "embed_metadata",
            "embed_thumbnail",
            "download_subtitles",
            "download_auto_captions",
            "embed_subtitles",
            "aria2_enabled",
            "debug_logging",
            "first_run_complete",
            "auto_update_engine",
            "window_maximized",
        ):
            if type(getattr(self, name)) is not bool:
                raise SettingsError(f"Setting '{name}' must be true or false.")

        for name in (
            "rate_limit",
            "proxy_url",
            "cookies_file",
            "browser_cookies",
            "ffmpeg_path",
            "ytdlp_path",
            "temp_directory",
            "schedule_start_time",
            "schedule_stop_time",
            "release_repo",
        ):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise SettingsError(f"Setting '{name}' must be text or null.")
        if self.browser_cookies is not None:
            _require_choice("browser_cookies", self.browser_cookies.lower(), _BROWSER_NAMES)
        for name in ("window_x", "window_y", "mini_widget_x", "mini_widget_y"):
            value = getattr(self, name)
            if value is not None and type(value) is not int:
                raise SettingsError(f"Setting '{name}' must be an integer or null.")

        try:
            json.dumps(self._extra, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise SettingsError(
                "Unknown settings fields must contain JSON-compatible values."
            ) from exc

    def to_dict(self) -> dict[str, Any]:
        """Return a stable JSON document while preserving unknown fields."""

        result = dict(self._extra)
        for item in fields(self):
            if item.name == "_extra":
                continue
            value = getattr(self, item.name)
            result[item.name] = list(value) if isinstance(value, tuple) else value
        return result

    as_dict = to_dict

    @classmethod
    def from_dict(cls, document: Mapping[str, Any]) -> Settings:
        if not isinstance(document, Mapping):
            raise SettingsCorruptError("The settings document must contain a JSON object.")

        migrated = _migrate_document(dict(document))
        known = {item.name for item in fields(cls) if item.name != "_extra"}
        values = {key: value for key, value in migrated.items() if key in known}
        for key in ("preferred_video_codecs", "subtitle_languages", "extra_ytdlp_args"):
            if key in values:
                value = values[key]
                if not isinstance(value, (list, tuple)):
                    raise SettingsCorruptError(f"Setting '{key}' must contain a JSON array.")
                values[key] = tuple(value)
        values["_extra"] = {key: value for key, value in migrated.items() if key not in known}
        try:
            return cls(**values)
        except TypeError as exc:
            raise SettingsCorruptError("The settings document contains invalid fields.") from exc

    def with_updates(self, **changes: Any) -> Settings:
        """Return a validated settings copy."""

        unknown = set(changes) - {item.name for item in fields(self)}
        if unknown:
            names = ", ".join(sorted(unknown))
            raise SettingsError(f"Unknown setting(s): {names}")
        return replace(self, **changes)


AppSettings = Settings


class SettingsStore:
    """Thread-safe, atomic JSON settings storage."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()

    def load(self, default: Settings | None = None) -> Settings:
        """Load validated settings, returning defaults if the file is absent."""

        with self._lock:
            if not self.path.exists():
                return default or Settings()
            try:
                with self.path.open("r", encoding="utf-8") as handle:
                    document = json.load(handle)
            except json.JSONDecodeError as exc:
                raise SettingsCorruptError(
                    "The settings file is not valid JSON.", technical_detail=str(exc)
                ) from exc
            except OSError as exc:
                raise SettingsError(
                    "The settings file could not be read.", technical_detail=str(exc)
                ) from exc
            try:
                return Settings.from_dict(document)
            except SettingsError:
                raise
            except (TypeError, ValueError) as exc:
                raise SettingsCorruptError(
                    "The settings file contains invalid values.", technical_detail=str(exc)
                ) from exc

    def save(self, settings: Settings) -> None:
        """Durably replace the settings file without exposing a partial write."""

        if not isinstance(settings, Settings):
            raise TypeError("settings must be a Settings instance")
        settings.validate()
        with self._lock:
            try:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                payload = (
                    json.dumps(
                        settings.to_dict(),
                        ensure_ascii=False,
                        indent=2,
                        sort_keys=True,
                        allow_nan=False,
                    )
                    + "\n"
                )
                temporary = self._write_temporary(payload)
                os.replace(temporary, self.path)
                _restrict_file_permissions(self.path)
                _sync_directory(self.path.parent)
            except SettingsError:
                raise
            except (OSError, TypeError, ValueError) as exc:
                raise SettingsError(
                    "The settings file could not be saved.", technical_detail=str(exc)
                ) from exc

    def update(self, **changes: Any) -> Settings:
        """Atomically load, validate, save, and return changed settings."""

        with self._lock:
            changed = self.load().with_updates(**changes)
            self.save(changed)
            return changed

    def _write_temporary(self, payload: str) -> Path:
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary_path = Path(handle.name)
                _restrict_file_permissions(temporary_path)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            return temporary_path
        except BaseException:
            if temporary_path is not None:
                with suppress(OSError):
                    temporary_path.unlink(missing_ok=True)
            raise


def _migrate_document(document: dict[str, Any]) -> dict[str, Any]:
    raw_version = document.get("schema_version", 0)
    if type(raw_version) is not int or raw_version < 0:
        raise SettingsCorruptError("The settings schema version is invalid.")
    if raw_version > SETTINGS_SCHEMA_VERSION:
        raise SettingsVersionError(
            f"Settings schema {raw_version} is newer than supported schema "
            f"{SETTINGS_SCHEMA_VERSION}."
        )
    theme = document.get("theme")
    if isinstance(theme, str):
        norm = theme.strip().lower().replace("-", "_").replace(" ", "_")
        if norm not in _THEMES:
            document["theme"] = _LEGACY_THEME_MIGRATIONS.get(norm, "system")
        elif norm != theme:
            document["theme"] = norm
    elif theme is not None and theme not in _THEMES:
        document["theme"] = "system"
    if raw_version == 0:
        renames: dict[str, str] = {
            "download_folder": "download_directory",
            "download_dir": "download_directory",
            "concurrent_jobs": "concurrent_downloads",
            "default_format": "default_container",
            "container": "default_container",
            "quality_preset": "default_quality",
            "max_retries": "retries",
            "retry_delay": "retry_delay_seconds",
            "show_notifications": "notifications_enabled",
            "first_run_completed": "first_run_complete",
            "skip_downloaded": "skip_previously_downloaded",
            "auto_captions": "download_auto_captions",
            "proxy": "proxy_url",
            "http_timeout": "network_timeout_seconds",
            "use_aria2": "aria2_enabled",
            "cookies_browser": "browser_cookies",
            "cookies_file_path": "cookies_file",
            "custom_ytdlp_args": "extra_ytdlp_args",
            "temp_dir": "temp_directory",
            "debug_mode": "debug_logging",
            "audio_format": "preferred_audio_format",
            "post_notification": "notify_on_complete",
        }
        for old, new in renames.items():
            if old in document and new not in document:
                document[new] = document.pop(old)
            elif old in document:
                document.pop(old)

        languages = document.get("subtitle_languages")
        if isinstance(languages, str):
            document["subtitle_languages"] = [
                item.strip() for item in languages.split(",") if item.strip()
            ]

        expert_arguments = document.get("extra_ytdlp_args")
        if isinstance(expert_arguments, str):
            document["extra_ytdlp_args"] = [
                item.strip() for item in expert_arguments.splitlines() if item.strip()
            ]

        codec = document.pop("preferred_video_codec", None)
        if codec and "preferred_video_codecs" not in document:
            document["preferred_video_codecs"] = [str(codec)]

        if isinstance(document.get("audio_bitrate"), str):
            try:
                document["audio_bitrate"] = int(document["audio_bitrate"])
            except ValueError:
                document.pop("audio_bitrate")

        overwrite = document.pop("overwrite_existing", None)
        if "overwrite_behavior" not in document and isinstance(overwrite, bool):
            document["overwrite_behavior"] = "overwrite" if overwrite else "rename"

        prefer_hdr = document.pop("prefer_hdr", None)
        if "hdr_preference" not in document and isinstance(prefer_hdr, bool):
            document["hdr_preference"] = "prefer_hdr" if prefer_hdr else "auto"

        template = document.get("filename_template")
        if template == "Title":
            document["filename_template"] = "%(title)s.%(ext)s"

        for key in (
            "browser_cookies",
            "cookies_file",
            "ffmpeg_path",
            "ytdlp_path",
            "temp_directory",
            "proxy_url",
            "rate_limit",
        ):
            if document.get(key) == "":
                document[key] = None
        document["schema_version"] = 1
    return document


def _require_nonempty(name: str, value: object) -> None:
    if not isinstance(value, str) or not value.strip():
        raise SettingsError(f"Setting '{name}' must be non-empty text.")


def _require_choice(name: str, value: object, choices: frozenset[str]) -> None:
    if not isinstance(value, str) or value not in choices:
        raise SettingsError(f"Setting '{name}' must be one of: {', '.join(sorted(choices))}.")


def _require_int_range(name: str, value: object, minimum: int, maximum: int) -> None:
    if type(value) is not int or not minimum <= value <= maximum:
        raise SettingsError(f"Setting '{name}' must be between {minimum} and {maximum}.")


def _require_number_range(name: str, value: object, minimum: float, maximum: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SettingsError(f"Setting '{name}' must be a number.")
    numeric = float(value)
    if not math.isfinite(numeric) or not minimum <= numeric <= maximum:
        raise SettingsError(f"Setting '{name}' must be between {minimum:g} and {maximum:g}.")


def _require_string_sequence(name: str, value: object, *, allow_empty: bool = False) -> None:
    if not isinstance(value, tuple) or any(not isinstance(item, str) or not item for item in value):
        raise SettingsError(f"Setting '{name}' must contain only non-empty strings.")
    if not allow_empty and not value:
        raise SettingsError(f"Setting '{name}' must not be empty.")


def _restrict_file_permissions(path: Path) -> None:
    with suppress(OSError):
        path.chmod(0o600)


def _sync_directory(directory: Path) -> None:
    if os.name == "nt" or not hasattr(os, "O_DIRECTORY"):
        return
    try:
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


__all__ = ["AppSettings", "Settings", "SettingsStore"]

"""Constants shared by MediaForge's infrastructure modules."""

from __future__ import annotations

from mediaforge import APP_AUTHOR, APP_DISPLAY_NAME, APP_SLUG

SETTINGS_SCHEMA_VERSION = 1
DATABASE_FILENAME = "mediaforge.sqlite3"
SETTINGS_FILENAME = "settings.json"
LOG_FILENAME = "mediaforge.log"
ERROR_LOG_FILENAME = "mediaforge_errors.log"
PORTABLE_MARKER_FILENAME = "portable.mode"
PORTABLE_DATA_DIRECTORY = "MediaForgeData"
DEFAULT_GITHUB_RELEASE_REPO = "vaviseth016/mediaforge"

TERMINAL_JOB_STATES = frozenset({"COMPLETED", "FAILED", "CANCELLED"})
RESTORABLE_JOB_STATES = frozenset(
    {
        "CREATED",
        "ANALYZING",
        "QUEUED",
        "DOWNLOADING",
        "POST_PROCESSING",
        "PAUSED",
        "RETRYING",
    }
)

__all__ = [
    "APP_AUTHOR",
    "APP_DISPLAY_NAME",
    "APP_SLUG",
    "DATABASE_FILENAME",
    "DEFAULT_GITHUB_RELEASE_REPO",
    "ERROR_LOG_FILENAME",
    "LOG_FILENAME",
    "PORTABLE_DATA_DIRECTORY",
    "PORTABLE_MARKER_FILENAME",
    "RESTORABLE_JOB_STATES",
    "SETTINGS_FILENAME",
    "SETTINGS_SCHEMA_VERSION",
    "TERMINAL_JOB_STATES",
]

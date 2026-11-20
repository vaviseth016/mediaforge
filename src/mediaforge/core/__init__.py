"""Core application infrastructure.

The package deliberately has no Qt dependency so configuration, diagnostics,
logging, and persistence can be used by command-line tools and tests.
"""

from .config import AppSettings, Settings, SettingsStore
from .errors import ErrorCategory, ErrorInfo, MediaForgeError, classify_error
from .paths import AppPaths

__all__ = [
    "AppPaths",
    "AppSettings",
    "ErrorCategory",
    "ErrorInfo",
    "MediaForgeError",
    "Settings",
    "SettingsStore",
    "classify_error",
]

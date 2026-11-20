"""Deterministic application path resolution with an explicit portable mode."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from platformdirs import PlatformDirs

from .constants import (
    APP_AUTHOR,
    APP_SLUG,
    DATABASE_FILENAME,
    PORTABLE_DATA_DIRECTORY,
    PORTABLE_MARKER_FILENAME,
    SETTINGS_FILENAME,
)
from .errors import ConfigurationError

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


def _environment_flag(value: str | None) -> bool | None:
    if value is None or not value.strip():
        return None
    normalized = value.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ConfigurationError(
        "MEDIAFORGE_PORTABLE must be one of: 1, 0, true, false, yes, no, on, or off."
    )


def _default_application_dir() -> Path:
    if bool(getattr(sys, "frozen", False)):
        return Path(sys.executable).resolve().parent
    return Path.cwd().resolve()


@dataclass(frozen=True, slots=True)
class AppPaths:
    """All writable locations used by MediaForge.

    Resolution is side-effect free. Call :meth:`ensure_directories` during
    bootstrap once the selected locations have been reviewed.
    """

    application_dir: Path
    config_dir: Path
    data_dir: Path
    cache_dir: Path
    log_dir: Path
    temp_dir: Path
    downloads_dir: Path
    portable: bool = False

    @classmethod
    def discover(
        cls,
        *,
        app_name: str = APP_SLUG,
        app_author: str = APP_AUTHOR,
        portable: bool | None = None,
        application_dir: str | os.PathLike[str] | None = None,
        home_override: str | os.PathLike[str] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> AppPaths:
        """Resolve paths from explicit arguments, environment, then OS norms.

        ``MEDIAFORGE_HOME`` provides a deterministic root for tests and managed
        deployments. ``MEDIAFORGE_PORTABLE`` overrides marker detection when
        ``portable`` was not passed explicitly.
        """

        env = os.environ if environ is None else environ
        app_dir = (
            Path(application_dir).expanduser().resolve()
            if application_dir
            else _default_application_dir()
        )

        configured_home = home_override or env.get("MEDIAFORGE_HOME")
        if configured_home:
            root = Path(configured_home).expanduser().resolve()
            return cls(
                application_dir=app_dir,
                config_dir=root / "config",
                data_dir=root / "data",
                cache_dir=root / "cache",
                log_dir=root / "logs",
                temp_dir=root / "temp",
                downloads_dir=_default_downloads_dir(),
                portable=bool(portable),
            )

        portable_flag = portable
        if portable_flag is None:
            portable_flag = _environment_flag(env.get("MEDIAFORGE_PORTABLE"))
        if portable_flag is None:
            portable_flag = (app_dir / PORTABLE_MARKER_FILENAME).is_file()

        if portable_flag:
            root = app_dir / PORTABLE_DATA_DIRECTORY
            return cls(
                application_dir=app_dir,
                config_dir=root / "config",
                data_dir=root / "data",
                cache_dir=root / "cache",
                log_dir=root / "logs",
                temp_dir=root / "temp",
                downloads_dir=root / "downloads",
                portable=True,
            )

        dirs = PlatformDirs(
            appname=app_name, appauthor=app_author, roaming=False, ensure_exists=False
        )
        return cls(
            application_dir=app_dir,
            config_dir=Path(dirs.user_config_path),
            data_dir=Path(dirs.user_data_path),
            cache_dir=Path(dirs.user_cache_path),
            log_dir=Path(dirs.user_log_path),
            temp_dir=Path(dirs.user_cache_path) / "temp",
            downloads_dir=_default_downloads_dir(),
            portable=False,
        )

    @classmethod
    def from_environment(cls, **kwargs: object) -> AppPaths:
        """Compatibility alias for :meth:`discover`."""

        return cls.discover(**kwargs)  # type: ignore[arg-type]

    @property
    def settings_file(self) -> Path:
        return self.config_dir / SETTINGS_FILENAME

    @property
    def database_file(self) -> Path:
        return self.data_dir / DATABASE_FILENAME

    @property
    def thumbnail_cache_dir(self) -> Path:
        return self.cache_dir / "thumbnails"

    @property
    def authentication_dir(self) -> Path:
        return self.data_dir / "authentication"

    @property
    def engine_packages_dir(self) -> Path:
        return self.data_dir / "engine_packages"

    @property
    def updates_dir(self) -> Path:
        return self.temp_dir / "updates"

    def ensure_directories(self) -> None:
        """Create private application directories, never downloaded content."""

        directories = (
            self.config_dir,
            self.data_dir,
            self.cache_dir,
            self.log_dir,
            self.temp_dir,
            self.thumbnail_cache_dir,
            self.authentication_dir,
            self.engine_packages_dir,
            self.updates_dir,
        )
        try:
            for directory in directories:
                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                with suppress(OSError):
                    directory.chmod(0o700)
        except OSError as exc:
            raise ConfigurationError(
                f"Could not create the MediaForge data directory: {directory}",
                technical_detail=str(exc),
            ) from exc

    def as_dict(self) -> dict[str, str | bool]:
        return {
            "application_dir": str(self.application_dir),
            "config_dir": str(self.config_dir),
            "data_dir": str(self.data_dir),
            "cache_dir": str(self.cache_dir),
            "log_dir": str(self.log_dir),
            "temp_dir": str(self.temp_dir),
            "downloads_dir": str(self.downloads_dir),
            "settings_file": str(self.settings_file),
            "database_file": str(self.database_file),
            "portable": self.portable,
        }


def _default_downloads_dir() -> Path:
    home = Path.home()
    candidate = home / "Downloads"
    return candidate if candidate.exists() else home


__all__ = ["AppPaths"]

"""Hot-swappable extractor engine updater for yt-dlp and gallery-dl.

Supports two seamless upgrade strategies:
1. Pure-Python Wheel Hot-Swap (`install_wheel_from_pypi`): Downloads official
   `*-py3-none-any.whl` packages directly from PyPI, verifies their SHA-256
   digest, extracts them into `AppPaths.engine_packages_dir`, and injects that
   directory at `sys.path[0]`. Works in standalone/frozen `.exe` builds even on
   machines with zero Python or `pip` installed!
2. Environment `pip install --upgrade`: Upgrades packages directly inside the
   active Python virtual environment when running from source.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.metadata
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any
from urllib.request import Request, urlopen
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass

from mediaforge.core.paths import AppPaths
from mediaforge.downloader.site_headers import CHROME_USER_AGENT

logger = logging.getLogger(__name__)

DEFAULT_ENGINE_PACKAGES: tuple[str, ...] = ("yt-dlp", "gallery-dl")

# Keep retired module objects alive until process exit so in-flight download
# threads holding references to previous module globals do not hit NameError
# after CPython clears evicted module __dict__ objects during GC.
_RETIRED_ENGINE_MODULES: list[Any] = []


def ensure_urllib3_percent_re_safe(*, unwrap_all: bool = False) -> None:
    """Prevent double-wrapped ``yt_dlp.networking._requests.Urllib3PercentREOverride``.

    When ``yt_dlp`` is hot-reloaded in-process, ``yt_dlp.networking._requests`` wraps
    ``urllib3.util.url._PERCENT_RE`` in ``Urllib3PercentREOverride``. If wrapped a second time,
    calling ``.sub()`` raises ``AttributeError: 'Urllib3PercentREOverride' object has no attribute 'sub'``.
    Unwrapping nested wrappers restores the raw ``re.Pattern`` (or single wrapper when not reloading).
    """
    try:
        uu = sys.modules.get("urllib3.util.url")
        if uu is None:
            return
        cur = getattr(uu, "_PERCENT_RE", None)
        if cur is None:
            return
        # If unwrap_all is False, only heal when nested (>= 2 layers of .re)
        if not unwrap_all:
            inner = getattr(cur, "re", None)
            if inner is None or not hasattr(inner, "re"):
                return
        seen: set[int] = set()
        raw = cur
        while hasattr(raw, "re") and id(raw) not in seen:
            seen.add(id(raw))
            raw = raw.re
        if raw is not cur:
            uu._PERCENT_RE = raw
    except Exception:
        pass


@dataclass(frozen=True, slots=True)
class EngineVersionInfo:
    """Version comparison snapshot for a single extraction engine package."""

    package: str
    installed_version: str | None
    latest_version: str | None
    update_available: bool


@dataclass(frozen=True, slots=True)
class EngineUpdateReport:
    """Result of an engine check/upgrade operation."""

    success: bool
    results: tuple[EngineVersionInfo, ...]
    updated_packages: tuple[str, ...]
    message: str
    details: str = ""


def _normalize_version_tuple(version_str: str | None) -> tuple[int, ...]:
    if not version_str:
        return ()
    parts: list[int] = []
    for token in version_str.strip().split("."):
        digits = "".join(ch for ch in token if ch.isdigit())
        if digits:
            parts.append(int(digits))
    return tuple(parts)


def is_newer_version(installed: str | None, latest: str | None) -> bool:
    """Return True if *latest* represents a strictly newer release than *installed*."""
    if not latest:
        return False
    if not installed:
        return True
    inst_clean = installed.strip()
    lat_clean = latest.strip()
    if inst_clean == lat_clean:
        return False
    inst_tuple = _normalize_version_tuple(inst_clean)
    lat_tuple = _normalize_version_tuple(lat_clean)
    if inst_tuple and lat_tuple:
        if inst_tuple != lat_tuple:
            return lat_tuple > inst_tuple
        # Equal numeric tuples (e.g. yt-dlp CalVer "2026.03.17" vs PyPI PEP 440 "2026.3.17")
        # are the same release unless one has a pre/post/dev suffix.
        inst_pure = all(part.isdigit() for part in inst_clean.split("."))
        lat_pure = all(part.isdigit() for part in lat_clean.split("."))
        if inst_pure and lat_pure:
            return False
    return inst_clean != lat_clean


def activate_hot_swapped_engines(target_dir: Path | None = None) -> Path | None:
    """Prepend the local hot-swapped `engine_packages` directory to `sys.path[0]`."""
    try:
        engine_dir = (
            Path(target_dir).expanduser().resolve()
            if target_dir is not None
            else AppPaths.discover().engine_packages_dir
        )
    except Exception:
        return None

    if not engine_dir.is_dir():
        return None

    dir_str = str(engine_dir)
    if sys.path and sys.path[0] != dir_str:
        while dir_str in sys.path:
            sys.path.remove(dir_str)
        sys.path.insert(0, dir_str)
    importlib.invalidate_caches()
    return engine_dir


class EngineUpdateService:
    """Service responsible for checking and upgrading yt-dlp and gallery-dl."""

    def __init__(
        self,
        *,
        engine_packages_dir: Path | None = None,
        logger_instance: logging.Logger | None = None,
    ) -> None:
        self._engine_packages_dir = engine_packages_dir
        self._logger = logger_instance or logger

    def _resolved_engine_dir(self) -> Path:
        if self._engine_packages_dir is not None:
            return Path(self._engine_packages_dir).expanduser().resolve()
        return AppPaths.discover().engine_packages_dir

    @staticmethod
    def get_installed_version(package: str) -> str | None:
        """Return currently active package version, checking hot-swapped modules first."""
        mod_name = package.replace("-", "_")
        try:
            if mod_name == "yt_dlp":
                ver_mod = importlib.import_module("yt_dlp.version")
                ver = getattr(ver_mod, "__version__", None)
                if ver:
                    return str(ver)
            mod = importlib.import_module(mod_name)
            ver = getattr(mod, "__version__", None)
            if ver:
                return str(ver)
        except Exception:
            pass

        try:
            return importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            pass
        except Exception:
            pass
        return None

    @staticmethod
    def fetch_pypi_release_metadata(package: str, *, timeout: float = 10.0) -> dict[str, Any] | None:
        """Query PyPI JSON API for full release metadata (version + wheel URL + SHA-256)."""
        url = f"https://pypi.org/pypi/{package}/json"
        req = Request(
            url,
            headers={
                "User-Agent": CHROME_USER_AGENT,
                "Accept": "application/json",
            },
        )
        try:
            with urlopen(req, timeout=timeout) as resp:
                # yt-dlp's PyPI JSON payload exceeds 1.2 MB due to full release history;
                # cap at 10 MB so valid metadata is never truncated mid-JSON.
                raw = resp.read(10 * 1024 * 1024)
                payload = json.loads(raw.decode("utf-8", errors="replace"))
                if isinstance(payload, dict):
                    return payload
        except Exception as exc:
            logger.debug("PyPI metadata fetch failed for %s: %s", package, exc)
        return None

    @classmethod
    def fetch_latest_pypi_version(cls, package: str, *, timeout: float = 8.0) -> str | None:
        """Query PyPI JSON API for the latest stable release version of *package*."""
        payload = cls.fetch_pypi_release_metadata(package, timeout=timeout)
        if not payload:
            return None
        info = payload.get("info")
        if isinstance(info, dict) and info.get("version"):
            return str(info["version"]).strip()
        return None

    def install_wheel_from_pypi(
        self,
        package: str,
        *,
        target_dir: Path | None = None,
        timeout: float = 60.0,
    ) -> str:
        """Download, SHA-256 verify, and extract a pure-Python wheel from PyPI into `target_dir`.

        Works in standalone frozen `.exe` builds without requiring Python or `pip` on the host OS.
        Returns the newly installed version string.
        """
        dest_dir = Path(target_dir) if target_dir is not None else self._resolved_engine_dir()
        dest_dir.mkdir(parents=True, exist_ok=True)

        payload = self.fetch_pypi_release_metadata(package, timeout=timeout)
        if not payload:
            raise RuntimeError(f"Could not retrieve PyPI metadata for {package}")

        info = payload.get("info") or {}
        version = str(info.get("version") or "").strip()
        urls = payload.get("urls") or []
        wheel_entry: dict[str, Any] | None = None
        for entry in urls:
            if not isinstance(entry, dict):
                continue
            if entry.get("packagetype") == "bdist_wheel" and str(
                entry.get("filename") or ""
            ).endswith(".whl"):
                wheel_entry = entry
                break

        if wheel_entry is None or not wheel_entry.get("url"):
            raise RuntimeError(f"No compatible wheel found on PyPI for {package}")

        wheel_url = str(wheel_entry["url"]).strip()
        if not wheel_url.lower().startswith("https://"):
            raise RuntimeError(f"Refusing non-HTTPS wheel URL for {package}")
        expected_sha256 = (
            str((wheel_entry.get("digests") or {}).get("sha256") or "").strip().lower()
        )
        if not expected_sha256 or len(expected_sha256) != 64:
            raise RuntimeError(
                f"Refusing to install {package} wheel: PyPI SHA-256 digest is missing or malformed"
            )

        req = Request(wheel_url, headers={"User-Agent": CHROME_USER_AGENT})
        with urlopen(req, timeout=timeout) as resp:
            wheel_bytes = resp.read()

        actual_sha256 = hashlib.sha256(wheel_bytes).hexdigest().lower()
        if actual_sha256 != expected_sha256:
            raise RuntimeError(
                f"SHA-256 mismatch for {package} wheel (expected {expected_sha256[:12]}…, got {actual_sha256[:12]}…)"
            )

        tmp_wheel = dest_dir / f".{package}-{version}.whl.tmp"
        resolved_dest = dest_dir.resolve()
        try:
            tmp_wheel.write_bytes(wheel_bytes)
            with zipfile.ZipFile(tmp_wheel, "r") as zf:
                # Validate all archive members before modifying dest_dir (Zip-Slip protection)
                for member in zf.infolist():
                    member_name = member.filename
                    if member_name.startswith(("/", "\\")) or ".." in Path(member_name).parts:
                        raise RuntimeError(
                            f"Refusing unsafe wheel archive member path: {member_name}"
                        )
                    target_member = (resolved_dest / member_name).resolve()
                    try:
                        target_member.relative_to(resolved_dest)
                    except ValueError as exc:
                        raise RuntimeError(
                            f"Wheel archive path escapes target directory: {member_name}"
                        ) from exc

                mod_prefix = package.replace("-", "_")
                for existing in dest_dir.glob(f"{mod_prefix}*"):
                    if existing.is_dir():
                        shutil.rmtree(existing, ignore_errors=True)
                zf.extractall(resolved_dest)
        finally:
            tmp_wheel.unlink(missing_ok=True)

        activate_hot_swapped_engines(dest_dir)
        self._reload_engine_modules((package,))
        return version or (self.get_installed_version(package) or "updated")

    def check_for_updates(
        self,
        packages: Sequence[str] = DEFAULT_ENGINE_PACKAGES,
        *,
        timeout: float = 8.0,
    ) -> tuple[EngineVersionInfo, ...]:
        """Inspect installed and latest PyPI versions for all target engine packages."""
        activate_hot_swapped_engines(self._resolved_engine_dir())
        snapshots: list[EngineVersionInfo] = []
        for pkg in packages:
            installed = self.get_installed_version(pkg)
            latest = self.fetch_latest_pypi_version(pkg, timeout=timeout)
            snapshots.append(
                EngineVersionInfo(
                    package=pkg,
                    installed_version=installed,
                    latest_version=latest,
                    update_available=is_newer_version(installed, latest),
                )
            )
        return tuple(snapshots)

    def update_engines(
        self,
        packages: Sequence[str] = DEFAULT_ENGINE_PACKAGES,
        *,
        timeout: float = 120.0,
        force: bool = False,
    ) -> EngineUpdateReport:
        """Check for updates and upgrade out-of-date extraction engines."""
        initial = self.check_for_updates(packages)
        unreachable = [item.package for item in initial if item.latest_version is None]
        if force:
            targets = [item.package for item in initial]
        else:
            targets = [item.package for item in initial if item.update_available]

        if not targets:
            if unreachable and not force:
                return EngineUpdateReport(
                    success=False,
                    results=initial,
                    updated_packages=(),
                    message=(
                        "Could not reach PyPI to check for extraction engine updates. "
                        "Check your internet connection and try again."
                    ),
                    details="Unreachable packages: " + ", ".join(unreachable),
                )
            summary = ", ".join(
                f"{item.package} {item.installed_version or 'installed'}" for item in initial
            )
            return EngineUpdateReport(
                success=True,
                results=initial,
                updated_packages=(),
                message=f"All extraction engines are already up to date ({summary}).",
            )

        # In frozen (.exe) mode, hot-swap pure-Python wheels directly from PyPI without pip
        if getattr(sys, "frozen", False):
            return self._update_via_wheel_hotswap(initial, targets, timeout=timeout)

        cmd = [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--upgrade",
            "--disable-pip-version-check",
            "--no-input",
            *targets,
        ]
        startupinfo = None
        creationflags = 0
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = int(getattr(subprocess, "SW_HIDE", 0))
            creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
                startupinfo=startupinfo,
                creationflags=creationflags,
            )
        except Exception as exc:
            self._logger.info("pip unavailable (%s); falling back to wheel hot-swap", exc)
            return self._update_via_wheel_hotswap(initial, targets, timeout=timeout)

        if proc.returncode != 0:
            self._logger.info("pip returned %d; falling back to wheel hot-swap", proc.returncode)
            return self._update_via_wheel_hotswap(initial, targets, timeout=timeout)

        # Remove older shadowed wheel copies in engine_packages when pip upgraded .venv
        engine_dir = self._resolved_engine_dir()
        if engine_dir.is_dir():
            for pkg in targets:
                mod_prefix = pkg.replace("-", "_")
                for existing in engine_dir.glob(f"{mod_prefix}*"):
                    if existing.is_dir():
                        shutil.rmtree(existing, ignore_errors=True)

        self._reload_engine_modules(tuple(targets))
        final_snapshots: list[EngineVersionInfo] = []
        updated_list: list[str] = []
        for before in initial:
            after_ver = self.get_installed_version(before.package)
            if after_ver and after_ver != before.installed_version:
                updated_list.append(f"{before.package} ({before.installed_version} -> {after_ver})")
            final_snapshots.append(
                EngineVersionInfo(
                    package=before.package,
                    installed_version=after_ver,
                    latest_version=before.latest_version or after_ver,
                    update_available=is_newer_version(after_ver, before.latest_version),
                )
            )

        if updated_list:
            msg = "Updated: " + ", ".join(updated_list)
        else:
            summary = ", ".join(
                f"{item.package} {item.installed_version or 'installed'}"
                for item in final_snapshots
            )
            msg = f"All extraction engines are up to date ({summary})."

        return EngineUpdateReport(
            success=True,
            results=tuple(final_snapshots),
            updated_packages=tuple(updated_list),
            message=msg,
            details=(proc.stdout or "").strip()[-1000:],
        )

    def _update_via_wheel_hotswap(
        self,
        initial: tuple[EngineVersionInfo, ...],
        targets: Sequence[str],
        *,
        timeout: float = 60.0,
    ) -> EngineUpdateReport:
        """Hot-swap pure-Python wheels from PyPI into `engine_packages_dir`."""
        errors: list[str] = []
        updated_list: list[str] = []
        before_map = {item.package: item for item in initial}

        for pkg in targets:
            try:
                new_ver = self.install_wheel_from_pypi(pkg, timeout=timeout)
                old_ver = before_map[pkg].installed_version if pkg in before_map else None
                if new_ver and new_ver != old_ver:
                    updated_list.append(f"{pkg} ({old_ver or 'bundled'} -> {new_ver})")
            except Exception as exc:
                self._logger.warning("Engine hot-swap failed for %s: %s", pkg, exc, exc_info=True)
                errors.append(f"{pkg}: {exc}")

        final_snapshots: list[EngineVersionInfo] = []
        for before in initial:
            after_ver = self.get_installed_version(before.package)
            final_snapshots.append(
                EngineVersionInfo(
                    package=before.package,
                    installed_version=after_ver,
                    latest_version=before.latest_version or after_ver,
                    update_available=is_newer_version(after_ver, before.latest_version),
                )
            )

        if errors and not updated_list:
            return EngineUpdateReport(
                success=False,
                results=tuple(final_snapshots),
                updated_packages=(),
                message="Engine hot-swap update encountered an error.",
                details="; ".join(errors),
            )

        if updated_list:
            msg = "Updated: " + ", ".join(updated_list)
        else:
            summary = ", ".join(
                f"{item.package} {item.installed_version or 'installed'}"
                for item in final_snapshots
            )
            msg = f"All extraction engines are up to date ({summary})."

        return EngineUpdateReport(
            success=True,
            results=tuple(final_snapshots),
            updated_packages=tuple(updated_list),
            message=msg,
            details="; ".join(errors) if errors else "Hot-swapped from official PyPI wheels.",
        )

    @staticmethod
    def _reload_engine_modules(packages: Sequence[str] = DEFAULT_ENGINE_PACKAGES) -> None:
        """Evict cached engine submodules so hot-swapped wheels on sys.path[0] take effect live."""
        importlib.invalidate_caches()
        prefixes = tuple(pkg.replace("-", "_") for pkg in packages)
        loaded_roots = [root for root in prefixes if root in sys.modules]
        retired: list[Any] = []
        for mod_name in list(sys.modules):
            if any(mod_name == root or mod_name.startswith(f"{root}.") for root in prefixes):
                mod = sys.modules.pop(mod_name, None)
                if mod is not None:
                    retired.append(mod)
        if retired:
            _RETIRED_ENGINE_MODULES.extend(retired)
            if len(_RETIRED_ENGINE_MODULES) > 2048:
                del _RETIRED_ENGINE_MODULES[:-2048]
        if "yt_dlp" in prefixes:
            ensure_urllib3_percent_re_safe(unwrap_all=True)
        importlib.invalidate_caches()
        for root in loaded_roots:
            try:
                importlib.import_module(root)
            except Exception:
                pass
        if "yt_dlp" in prefixes:
            ensure_urllib3_percent_re_safe(unwrap_all=False)
            opts_mod = sys.modules.get("mediaforge.downloader.options")
            if opts_mod is not None:
                try:
                    opts_mod._DEFAULT_YDL_OPTS_CACHE = None
                except Exception:
                    pass
            eng_mod = sys.modules.get("mediaforge.downloader.engine")
            if eng_mod is not None and hasattr(eng_mod, "_reset_aria2_hook"):
                try:
                    eng_mod._reset_aria2_hook()
                except Exception:
                    pass


__all__ = [
    "DEFAULT_ENGINE_PACKAGES",
    "EngineUpdateReport",
    "EngineUpdateService",
    "EngineVersionInfo",
    "activate_hot_swapped_engines",
    "ensure_urllib3_percent_re_safe",
    "is_newer_version",
]

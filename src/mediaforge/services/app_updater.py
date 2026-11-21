"""Closed-source application auto-updater powered by GitHub Releases.

Allows MediaForge's Python source code to remain 100% private while users
receive automatic application updates from a dedicated public Releases-only
GitHub repository (or custom release repository).
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import subprocess
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from mediaforge import __version__
from mediaforge.core.constants import DEFAULT_GITHUB_RELEASE_REPO
from mediaforge.core.paths import AppPaths
from mediaforge.downloader.site_headers import CHROME_USER_AGENT
from mediaforge.downloader.verification import verify_file_checksum
from mediaforge.services.engine_updater import is_newer_version

logger = logging.getLogger(__name__)

_SHA256_BODY_RE = re.compile(r"\b(?:sha-?256\s*[:=]\s*)?([0-9a-fA-F]{64})\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class AppReleaseInfo:
    """Metadata for a published MediaForge application release."""

    version: str
    tag_name: str
    release_notes: str
    installer_url: str | None = None
    installer_name: str | None = None
    installer_size: int | None = None
    expected_sha256: str | None = None
    html_url: str | None = None


@dataclass(frozen=True, slots=True)
class AppUpdateCheckResult:
    """Outcome of checking the public GitHub Releases endpoint."""

    current_version: str
    latest_version: str | None
    update_available: bool
    release: AppReleaseInfo | None
    message: str
    error: str | None = None


def _clean_version_tag(tag: str) -> str:
    cleaned = tag.strip()
    if cleaned.lower().startswith("v"):
        cleaned = cleaned[1:].strip()
    return cleaned


class AppUpdateService:
    """Service for checking, downloading, verifying, and launching MediaForge app updates."""

    def __init__(
        self,
        *,
        release_repo: str | None = None,
        updates_dir: Path | None = None,
        logger_instance: logging.Logger | None = None,
    ) -> None:
        self._release_repo = release_repo
        self._updates_dir = updates_dir
        self._logger = logger_instance or logger

    def resolve_release_repo(self, override_repo: str | None = None) -> str:
        """Return the `owner/repo` slug used for GitHub Releases checks."""
        for candidate in (
            override_repo,
            self._release_repo,
            os.environ.get("MEDIAFORGE_RELEASE_REPO"),
            DEFAULT_GITHUB_RELEASE_REPO,
        ):
            if candidate and str(candidate).strip() and "/" in str(candidate):
                return str(candidate).strip().strip("/")
        return DEFAULT_GITHUB_RELEASE_REPO

    def _resolved_updates_dir(self) -> Path:
        if self._updates_dir is not None:
            return Path(self._updates_dir).expanduser().resolve()
        return AppPaths.discover().updates_dir

    def check_for_app_update(
        self,
        *,
        repo: str | None = None,
        current_version: str = __version__,
        timeout: float = 10.0,
    ) -> AppUpdateCheckResult:
        """Query GitHub Releases API for the latest published MediaForge installer."""
        target_repo = self.resolve_release_repo(repo)
        api_url = f"https://api.github.com/repos/{target_repo}/releases/latest"
        req = Request(
            api_url,
            headers={
                "User-Agent": CHROME_USER_AGENT,
                "Accept": "application/vnd.github+json",
            },
        )
        try:
            with urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read(512_000).decode("utf-8", errors="replace"))
        except HTTPError as exc:
            if exc.code == 404:
                hint = (
                    "Configure your GitHub Releases repository (owner/repo) in Settings → Advanced → App Update Repository."
                    if target_repo == DEFAULT_GITHUB_RELEASE_REPO
                    else f"No published release found yet at {target_repo}."
                )
                return AppUpdateCheckResult(
                    current_version=current_version,
                    latest_version=current_version,
                    update_available=False,
                    release=None,
                    message=f"You are running MediaForge v{current_version}. ({hint})",
                )
            return AppUpdateCheckResult(
                current_version=current_version,
                latest_version=None,
                update_available=False,
                release=None,
                message="Could not check for application updates at this time.",
                error=f"HTTP {exc.code}: {exc.reason}",
            )
        except (URLError, OSError, ValueError) as exc:
            return AppUpdateCheckResult(
                current_version=current_version,
                latest_version=None,
                update_available=False,
                release=None,
                message="Could not connect to the update server.",
                error=str(exc),
            )

        if not isinstance(payload, dict):
            return AppUpdateCheckResult(
                current_version=current_version,
                latest_version=None,
                update_available=False,
                release=None,
                message="Received invalid response from update server.",
            )

        release = self._parse_github_release(payload)
        if release is None:
            return AppUpdateCheckResult(
                current_version=current_version,
                latest_version=current_version,
                update_available=False,
                release=None,
                message=f"MediaForge v{current_version} is up to date.",
            )

        newer = is_newer_version(current_version, release.version)
        if newer:
            msg = f"A new version of MediaForge (v{release.version}) is available!"
        else:
            msg = f"MediaForge v{current_version} is already the latest version."

        return AppUpdateCheckResult(
            current_version=current_version,
            latest_version=release.version,
            update_available=newer,
            release=release,
            message=msg,
        )

    @staticmethod
    def _parse_github_release(payload: dict[str, Any]) -> AppReleaseInfo | None:
        raw_tag = str(payload.get("tag_name") or payload.get("name") or "").strip()
        if not raw_tag:
            return None
        version = _clean_version_tag(raw_tag)
        if not version:
            return None

        body = str(payload.get("body") or "").strip()
        html_url = str(payload.get("html_url") or "").strip() or None
        assets = payload.get("assets")
        installer_url: str | None = None
        installer_name: str | None = None
        installer_size: int | None = None
        expected_sha256: str | None = None

        if isinstance(assets, list):
            # Prefer .exe installer assets, then .msi / .zip
            sorted_assets = sorted(
                (a for a in assets if isinstance(a, dict)),
                key=lambda a: (
                    0
                    if str(a.get("name") or "").lower().endswith(".exe")
                    else (1 if str(a.get("name") or "").lower().endswith(".msi") else 2)
                ),
            )
            for asset in sorted_assets:
                dl_url = str(asset.get("browser_download_url") or "").strip()
                name = str(asset.get("name") or "").strip()
                if not dl_url or not name:
                    continue
                if name.lower().endswith((".exe", ".msi", ".zip")):
                    installer_url = dl_url
                    installer_name = name
                    size_val = asset.get("size")
                    installer_size = int(size_val) if isinstance(size_val, int) else None
                    digest_val = str(asset.get("digest") or "").strip()
                    if digest_val.lower().startswith("sha256:"):
                        expected_sha256 = digest_val.split(":", 1)[1].strip().lower()
                    break

        if not expected_sha256 and body:
            m = _SHA256_BODY_RE.search(body)
            if m:
                expected_sha256 = m.group(1).lower()

        return AppReleaseInfo(
            version=version,
            tag_name=raw_tag,
            release_notes=body,
            installer_url=installer_url,
            installer_name=installer_name,
            installer_size=installer_size,
            expected_sha256=expected_sha256,
            html_url=html_url,
        )

    def download_installer(
        self,
        release: AppReleaseInfo,
        *,
        target_dir: Path | None = None,
        timeout: float = 120.0,
        require_checksum: bool = True,
    ) -> Path:
        """Download and SHA-256 verify the release installer binary."""
        if not release.installer_url:
            raise ValueError("This release does not contain a direct installer asset URL.")
        if not release.installer_url.strip().lower().startswith("https://"):
            raise ValueError("Installer downloads must use HTTPS.")
        if require_checksum and not release.expected_sha256:
            raise ValueError(
                "Refusing to download unverified installer: expected SHA-256 digest is missing."
            )

        dest_dir = Path(target_dir) if target_dir is not None else self._resolved_updates_dir()
        dest_dir.mkdir(parents=True, exist_ok=True)
        filename = release.installer_name or f"MediaForge-Setup-{release.version}.exe"
        safe_name = re.sub(r'[^A-Za-z0-9._-]', "_", filename)
        dest_path = dest_dir / safe_name
        part_path = dest_dir / f"{safe_name}.part"

        req = Request(release.installer_url, headers={"User-Agent": CHROME_USER_AGENT})
        with urlopen(req, timeout=timeout) as resp, open(part_path, "wb") as out_f:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out_f.write(chunk)

        if release.expected_sha256:
            if not verify_file_checksum(part_path, release.expected_sha256):
                part_path.unlink(missing_ok=True)
                raise ValueError(
                    "Downloaded installer failed SHA-256 integrity verification."
                )

        os.replace(part_path, dest_path)
        return dest_path

    @staticmethod
    def launch_installer_upgrade(installer_path: Path, *, silent: bool = True) -> bool:
        """Spawn the downloaded Windows installer to upgrade MediaForge in-place.

        Uses ShellExecuteW on Windows so UAC elevation prompts work reliably when upgrading
        a per-machine installation under C:\\Program Files (avoids WinError 740).
        """
        target = Path(installer_path).expanduser().resolve()
        if not target.is_file():
            return False

        extra_args: list[str] = []
        if silent and target.suffix.lower() == ".exe":
            extra_args = ["/SILENT", "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS"]

        if os.name == "nt":
            try:
                import ctypes

                params = " ".join(extra_args) if extra_args else None
                rc = int(
                    ctypes.windll.shell32.ShellExecuteW(
                        None,
                        "open",
                        str(target),
                        params,
                        str(target.parent),
                        1,  # SW_SHOWNORMAL
                    )
                )
                if rc > 32:
                    return True
                logger.warning("ShellExecuteW returned %d for %s; falling back to Popen", rc, target)
            except Exception as exc:
                logger.debug("ShellExecuteW unavailable for %s: %s", target, exc)

        cmd = [str(target), *extra_args]
        try:
            subprocess.Popen(cmd, close_fds=True)
            return True
        except Exception as exc:
            logger.error("Failed to launch installer upgrade %s: %s", target, exc)
            return False


__all__ = [
    "AppReleaseInfo",
    "AppUpdateCheckResult",
    "AppUpdateService",
]

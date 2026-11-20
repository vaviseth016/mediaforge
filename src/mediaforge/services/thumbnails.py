"""Bounded on-disk thumbnail cache."""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


class ThumbnailError(RuntimeError):
    """A thumbnail could not be safely retrieved."""


class ThumbnailCache:
    """Thread-safe-enough content cache using atomic file replacement."""

    def __init__(
        self,
        directory: Path,
        *,
        max_cache_bytes: int = 200 * 1024 * 1024,
        max_item_bytes: int = 10 * 1024 * 1024,
        timeout_seconds: float = 15.0,
    ) -> None:
        self.directory = directory
        self.max_cache_bytes = max_cache_bytes
        self.max_item_bytes = max_item_bytes
        self.timeout_seconds = timeout_seconds
        self.directory.mkdir(parents=True, exist_ok=True)

    def get(self, url: str) -> bytes:
        """Return cached bytes or fetch an HTTP(S) thumbnail with strict bounds."""

        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ThumbnailError("Thumbnail URL is not a valid HTTP or HTTPS address")
        target = self._target(url)
        try:
            data = target.read_bytes()
            os.utime(target, None)
            return data
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise ThumbnailError(f"Unable to read thumbnail cache: {exc}") from exc
        request = Request(url, headers={"User-Agent": "MediaForge/0.1 thumbnail-cache"})
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                content_type = response.headers.get_content_type()
                if not content_type.startswith("image/"):
                    raise ThumbnailError("The thumbnail response was not an image")
                declared = response.headers.get("Content-Length")
                if declared and int(declared) > self.max_item_bytes:
                    raise ThumbnailError("The thumbnail exceeds the configured size limit")
                data = bytes(response.read(self.max_item_bytes + 1))
        except ThumbnailError:
            raise
        except Exception as exc:
            raise ThumbnailError(f"Thumbnail request failed: {exc}") from exc
        if len(data) > self.max_item_bytes:
            raise ThumbnailError("The thumbnail exceeds the configured size limit")
        temporary = target.with_suffix(f".{os.getpid()}.{time.time_ns()}.tmp")
        try:
            temporary.write_bytes(data)
            temporary.replace(target)
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            raise ThumbnailError(f"Unable to write thumbnail cache: {exc}") from exc
        self.prune()
        return data

    def clear(self) -> int:
        """Clear cache files and return the count removed."""

        removed = 0
        for path in self.directory.glob("*.image"):
            try:
                path.unlink()
                removed += 1
            except OSError:
                continue
        return removed

    def prune(self) -> None:
        """Remove least-recently-used entries until the cache fits its bound."""

        files: list[tuple[Path, int, float]] = []
        total = 0
        for path in self.directory.glob("*.image"):
            try:
                stat = path.stat()
            except OSError:
                continue
            files.append((path, stat.st_size, stat.st_atime))
            total += stat.st_size
        for path, size, _atime in sorted(files, key=lambda item: item[2]):
            if total <= self.max_cache_bytes:
                break
            try:
                path.unlink()
                total -= size
            except OSError:
                continue

    def _target(self, url: str) -> Path:
        digest = hashlib.sha256(url.encode("utf-8", errors="strict")).hexdigest()
        return self.directory / f"{digest}.image"

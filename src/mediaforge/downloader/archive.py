"""Download archive protocol and local, yt-dlp-compatible implementations."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class ArchiveRecord:
    extractor: str
    media_id: str
    downloaded_at: datetime | None = None
    source_url: str | None = None
    metadata: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        extractor, media_id = validate_archive_identity(self.extractor, self.media_id)
        object.__setattr__(self, "extractor", extractor)
        object.__setattr__(self, "media_id", media_id)
        if self.downloaded_at is not None and self.downloaded_at.tzinfo is None:
            raise ValueError("downloaded_at must be timezone-aware")
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))

    @property
    def key(self) -> str:
        return archive_key(self.extractor, self.media_id)


@runtime_checkable
class ArchiveStore(Protocol):
    """Minimal interface implemented by file, memory, or database archives."""

    def contains(self, extractor: str, media_id: str) -> bool: ...

    def add(self, extractor: str, media_id: str, **metadata: object) -> bool: ...

    def discard(self, extractor: str, media_id: str) -> bool: ...

    def iter_records(self) -> Iterable[ArchiveRecord]: ...


def validate_archive_identity(extractor: str, media_id: str) -> tuple[str, str]:
    normalized_extractor = extractor.strip().casefold()
    normalized_id = media_id.strip()
    if not normalized_extractor or len(normalized_extractor) > 256:
        raise ValueError("Archive extractor is empty or too long")
    if not normalized_id or len(normalized_id) > 4096:
        raise ValueError("Archive media ID is empty or too long")
    if any(character in normalized_extractor for character in "\r\n\0\t "):
        raise ValueError("Archive extractor contains whitespace or control characters")
    if any(character in normalized_id for character in "\r\n\0"):
        raise ValueError("Archive media ID contains control characters")
    return normalized_extractor, normalized_id


def archive_key(extractor: str, media_id: str) -> str:
    normalized_extractor, normalized_id = validate_archive_identity(extractor, media_id)
    return f"{normalized_extractor} {normalized_id}"


class InMemoryDownloadArchive:
    """Thread-safe archive useful for ephemeral sessions and tests."""

    def __init__(self, records: Iterable[ArchiveRecord] = ()) -> None:
        self._lock = threading.RLock()
        self._records: dict[str, ArchiveRecord] = {}
        for record in records:
            self._records[record.key] = record

    def contains(self, extractor: str, media_id: str) -> bool:
        with self._lock:
            return archive_key(extractor, media_id) in self._records

    def add(self, extractor: str, media_id: str, **metadata: object) -> bool:
        key = archive_key(extractor, media_id)
        with self._lock:
            if key in self._records:
                return False
            source_url = metadata.pop("source_url", None)
            downloaded_at = metadata.pop("downloaded_at", None)
            if downloaded_at is None:
                downloaded_at = datetime.now(timezone.utc)
            if not isinstance(downloaded_at, datetime):
                raise TypeError("downloaded_at must be a datetime")
            record = ArchiveRecord(
                extractor=extractor,
                media_id=media_id,
                downloaded_at=downloaded_at,
                source_url=str(source_url) if source_url is not None else None,
                metadata=metadata,
            )
            self._records[key] = record
            return True

    def discard(self, extractor: str, media_id: str) -> bool:
        with self._lock:
            return self._records.pop(archive_key(extractor, media_id), None) is not None

    def iter_records(self) -> Iterable[ArchiveRecord]:
        with self._lock:
            return tuple(self._records.values())

    def clear(self) -> int:
        with self._lock:
            count = len(self._records)
            self._records.clear()
            return count

    def __len__(self) -> int:
        with self._lock:
            return len(self._records)


class FileDownloadArchive:
    """Thread-safe adapter for yt-dlp's UTF-8 ``extractor media_id`` archive."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()
        if self.path.exists() and not self.path.is_file():
            raise ValueError("Archive path is not a regular file")
        self._lock = threading.RLock()
        self._keys: set[str] = set()
        self._signature: tuple[int, int] | None = None

    @property
    def yt_dlp_archive_path(self) -> Path:
        return self.path.resolve(strict=False)

    def contains(self, extractor: str, media_id: str) -> bool:
        with self._lock:
            self._refresh_if_changed()
            return archive_key(extractor, media_id) in self._keys

    def add(self, extractor: str, media_id: str, **metadata: object) -> bool:
        del metadata  # The compatible text format intentionally stores no private metadata.
        key = archive_key(extractor, media_id)
        with self._lock:
            self._refresh_if_changed()
            if key in self._keys:
                return False
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(key + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            _restrict_owner_permissions(self.path)
            self._keys.add(key)
            self._signature = self._stat_signature()
            return True

    def discard(self, extractor: str, media_id: str) -> bool:
        key = archive_key(extractor, media_id)
        with self._lock:
            self._refresh_if_changed()
            if key not in self._keys:
                return False
            self._keys.remove(key)
            self._rewrite()
            return True

    def iter_records(self) -> Iterable[ArchiveRecord]:
        with self._lock:
            self._refresh_if_changed()
            records: list[ArchiveRecord] = []
            for key in sorted(self._keys):
                extractor, media_id = key.split(" ", 1)
                records.append(ArchiveRecord(extractor, media_id))
            return tuple(records)

    def import_file(self, source: str | Path) -> int:
        """Merge another compatible archive, returning the number of new records."""

        source_path = Path(source).expanduser()
        if not source_path.is_file():
            raise FileNotFoundError(source_path)
        imported = 0
        for extractor, media_id in _read_archive_lines(source_path):
            if self.add(extractor, media_id):
                imported += 1
        return imported

    def __len__(self) -> int:
        with self._lock:
            self._refresh_if_changed()
            return len(self._keys)

    def _refresh_if_changed(self) -> None:
        signature = self._stat_signature()
        if signature == self._signature:
            return
        self._keys = {
            archive_key(extractor, media_id)
            for extractor, media_id in _read_archive_lines(self.path)
        }
        self._signature = signature

    def _stat_signature(self) -> tuple[int, int] | None:
        try:
            file_stat = self.path.stat()
        except FileNotFoundError:
            return None
        return file_stat.st_mtime_ns, file_stat.st_size

    def _rewrite(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as stream:
                for key in sorted(self._keys):
                    stream.write(key + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            _restrict_owner_permissions(temporary)
            temporary.replace(self.path)
            self._signature = self._stat_signature()
        finally:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


def _read_archive_lines(path: Path) -> Iterator[tuple[str, str]]:
    try:
        stream = path.open("r", encoding="utf-8-sig", errors="replace")
    except FileNotFoundError:
        return
    with stream:
        for raw_line in stream:
            line = raw_line.strip()
            if not line or line.startswith("#") or " " not in line:
                continue
            extractor, media_id = line.split(" ", 1)
            try:
                yield validate_archive_identity(extractor, media_id)
            except ValueError:
                continue


def _restrict_owner_permissions(path: Path) -> None:
    if os.name != "nt":
        with suppress(OSError):
            path.chmod(0o600)


__all__ = [
    "ArchiveRecord",
    "ArchiveStore",
    "FileDownloadArchive",
    "InMemoryDownloadArchive",
    "archive_key",
    "validate_archive_identity",
]

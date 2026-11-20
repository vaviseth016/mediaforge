"""Persistence record models kept independent from downloader domain models."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from mediaforge.downloader.models import utc_now

JsonDict = dict[str, Any]


@dataclass(frozen=True, slots=True)
class ArchiveRecord:
    """A media identity compatible with the downloader ArchiveStore protocol."""

    extractor: str
    media_id: str
    downloaded_at: datetime | None = None
    source_url: str | None = None
    metadata: Mapping[str, object] = field(default_factory=dict)

    def to_dict(self) -> JsonDict:
        return {
            "extractor": self.extractor,
            "media_id": self.media_id,
            "source_url": self.source_url,
            "downloaded_at": (
                self.downloaded_at.astimezone(timezone.utc)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z")
                if self.downloaded_at is not None
                else None
            ),
            "metadata": dict(self.metadata),
        }


__all__ = [
    "ArchiveRecord",
    "JsonDict",
    "utc_now",
]

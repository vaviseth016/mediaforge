"""Thread-safe cancellation and normalized engine progress events."""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol
from uuid import UUID

from .errors import DownloadCancelled
from .models import DownloadMode, DownloadStage, utc_now


class CancellationToken:
    """A cooperative cancellation primitive safe to share across worker threads."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._reason: str | None = None

    def cancel(self, reason: str | None = None) -> bool:
        with self._lock:
            if self._event.is_set():
                return False
            self._reason = reason
            self._event.set()
            return True

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    @property
    def reason(self) -> str | None:
        with self._lock:
            return self._reason

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)

    def raise_if_cancelled(self) -> None:
        if self.is_cancelled:
            raise DownloadCancelled(self.reason)


@dataclass(frozen=True, slots=True)
class ProgressEvent:
    request_id: UUID
    stage: DownloadStage
    timestamp: datetime = field(default_factory=utc_now)
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    total_bytes_estimate: int | None = None
    speed_bytes_per_second: float | None = None
    eta_seconds: float | None = None
    elapsed_seconds: float | None = None
    percent: float | None = None
    filename: Path | None = None
    fragment_index: int | None = None
    fragment_count: int | None = None
    message: str | None = None
    item_id: str | None = None
    item_title: str | None = None
    item_url: str | None = None
    item_index: int | None = None
    item_count: int | None = None
    transfer_engine: str | None = None
    transfer_protocol: str | None = None
    connection_count: int | None = None

    def __post_init__(self) -> None:
        if self.timestamp.tzinfo is None:
            raise ValueError("Progress timestamps must be timezone-aware")
        for name in (
            "downloaded_bytes",
            "total_bytes",
            "total_bytes_estimate",
            "fragment_index",
            "fragment_count",
            "item_index",
            "item_count",
            "connection_count",
        ):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise ValueError(f"{name} cannot be negative")
        for name in ("speed_bytes_per_second", "eta_seconds", "elapsed_seconds"):
            value = getattr(self, name)
            if value is not None and (not math.isfinite(value) or value < 0):
                raise ValueError(f"{name} must be a finite non-negative value")
        if self.percent is not None and (
            not math.isfinite(self.percent) or not 0.0 <= self.percent <= 100.0
        ):
            raise ValueError("percent must be between 0 and 100")

    @property
    def best_total_bytes(self) -> int | None:
        return self.total_bytes or self.total_bytes_estimate

    def to_dict(self) -> dict[str, object]:
        return {
            "request_id": str(self.request_id),
            "stage": self.stage.value,
            "timestamp": self.timestamp.isoformat(),
            "downloaded_bytes": self.downloaded_bytes,
            "total_bytes": self.total_bytes,
            "total_bytes_estimate": self.total_bytes_estimate,
            "speed_bytes_per_second": self.speed_bytes_per_second,
            "eta_seconds": self.eta_seconds,
            "elapsed_seconds": self.elapsed_seconds,
            "percent": self.percent,
            "filename": str(self.filename) if self.filename is not None else None,
            "fragment_index": self.fragment_index,
            "fragment_count": self.fragment_count,
            "message": self.message,
            "item_id": self.item_id,
            "item_title": self.item_title,
            "item_url": self.item_url,
            "item_index": self.item_index,
            "item_count": self.item_count,
            "transfer_engine": self.transfer_engine,
            "transfer_protocol": self.transfer_protocol,
            "connection_count": self.connection_count,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> ProgressEvent:
        return cls(
            request_id=UUID(str(value["request_id"])),
            stage=DownloadStage(str(value["stage"])),
            timestamp=datetime.fromisoformat(str(value["timestamp"])),
            downloaded_bytes=_integer(value.get("downloaded_bytes")) or 0,
            total_bytes=_integer(value.get("total_bytes")),
            total_bytes_estimate=_integer(value.get("total_bytes_estimate")),
            speed_bytes_per_second=_number(value.get("speed_bytes_per_second")),
            eta_seconds=_number(value.get("eta_seconds")),
            elapsed_seconds=_number(value.get("elapsed_seconds")),
            percent=_number(value.get("percent")),
            filename=Path(str(value["filename"])) if value.get("filename") else None,
            fragment_index=_integer(value.get("fragment_index")),
            fragment_count=_integer(value.get("fragment_count")),
            message=str(value["message"]) if value.get("message") else None,
            item_id=str(value["item_id"]) if value.get("item_id") else None,
            item_title=str(value["item_title"]) if value.get("item_title") else None,
            item_url=str(value["item_url"]) if value.get("item_url") else None,
            item_index=_integer(value.get("item_index")),
            item_count=_integer(value.get("item_count")),
            transfer_engine=(
                str(value["transfer_engine"]) if value.get("transfer_engine") else None
            ),
            transfer_protocol=(
                str(value["transfer_protocol"]) if value.get("transfer_protocol") else None
            ),
            connection_count=_integer(value.get("connection_count")),
        )


class ProgressCallback(Protocol):
    def __call__(self, event: ProgressEvent) -> None: ...


def event_from_progress_hook(
    request_id: UUID, data: Mapping[str, object], mode: DownloadMode
) -> ProgressEvent:
    """Normalize a yt-dlp progress-hook mapping without relying on display strings."""

    status = str(data.get("status") or "").casefold()
    if status == "error":
        stage = DownloadStage.FAILED
    elif status == "finished":
        stage = DownloadStage.FINALIZING
    elif mode is DownloadMode.AUDIO:
        stage = DownloadStage.DOWNLOADING_AUDIO
    else:
        info = data.get("info_dict")
        audio_only = isinstance(info, Mapping) and str(info.get("vcodec") or "") == "none"
        stage = DownloadStage.DOWNLOADING_AUDIO if audio_only else DownloadStage.DOWNLOADING_VIDEO

    downloaded = _integer(data.get("downloaded_bytes")) or 0
    total = _integer(data.get("total_bytes"))
    estimate = _integer(data.get("total_bytes_estimate"))
    denominator = total or estimate
    percent = min(100.0, downloaded * 100.0 / denominator) if denominator else None
    filename = data.get("filename") or data.get("tmpfilename")
    info = data.get("info_dict")
    item_id, item_title, item_url, item_index, item_count = _item_fields(info)
    protocol = _optional_text(info.get("protocol")) if isinstance(info, Mapping) else None
    return ProgressEvent(
        request_id=request_id,
        stage=stage,
        downloaded_bytes=downloaded,
        total_bytes=total,
        total_bytes_estimate=estimate,
        speed_bytes_per_second=_number(data.get("speed")),
        eta_seconds=_number(data.get("eta")),
        elapsed_seconds=_number(data.get("elapsed")),
        percent=percent,
        filename=Path(str(filename)) if filename else None,
        fragment_index=_integer(data.get("fragment_index")),
        fragment_count=_integer(data.get("fragment_count")),
        item_id=item_id,
        item_title=item_title,
        item_url=item_url,
        item_index=item_index,
        item_count=item_count,
        transfer_protocol=protocol,
    )


def event_from_postprocessor_hook(request_id: UUID, data: Mapping[str, object]) -> ProgressEvent:
    processor = str(data.get("postprocessor") or data.get("key") or "").casefold()
    status = str(data.get("status") or "").casefold()
    if status == "error":
        stage = DownloadStage.FAILED
    elif "merger" in processor or "merge" in processor:
        stage = DownloadStage.MERGING
    elif "extractaudio" in processor or "convert" in processor:
        stage = DownloadStage.CONVERTING
    elif "subtitle" in processor:
        stage = DownloadStage.EMBEDDING_SUBTITLES
    elif "thumbnail" in processor:
        stage = DownloadStage.EMBEDDING_THUMBNAIL
    elif "metadata" in processor:
        stage = DownloadStage.EMBEDDING_METADATA
    else:
        stage = DownloadStage.FINALIZING
    info = data.get("info_dict")
    filename: Path | None = None
    if isinstance(info, Mapping):
        raw_filename = info.get("filepath") or info.get("_filename")
        if raw_filename:
            filename = Path(str(raw_filename))
    item_id, item_title, item_url, item_index, item_count = _item_fields(info)
    return ProgressEvent(
        request_id=request_id,
        stage=stage,
        filename=filename,
        message=str(data.get("postprocessor") or "Post-processing"),
        item_id=item_id,
        item_title=item_title,
        item_url=item_url,
        item_index=item_index,
        item_count=item_count,
    )


def _item_fields(
    value: object,
) -> tuple[str | None, str | None, str | None, int | None, int | None]:
    if not isinstance(value, Mapping):
        return None, None, None, None, None
    item_id = _optional_text(value.get("id"))
    if not item_id:
        return None, None, None, None, None
    return (
        item_id,
        _optional_text(value.get("title") or value.get("fulltitle") or value.get("episode")),
        _optional_text(value.get("webpage_url") or value.get("original_url") or value.get("url")),
        _integer(value.get("playlist_index") or value.get("playlist_autonumber")),
        _integer(value.get("playlist_count") or value.get("n_entries")),
    )


def _integer(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = int(value) if isinstance(value, (str, bytes, bytearray, int, float)) else -1
    except (TypeError, ValueError, OverflowError):
        return None
    return result if result >= 0 else None


def _number(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value) if isinstance(value, (str, bytes, bytearray, int, float)) else -1.0
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) and result >= 0 else None


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(getattr(value, "value", value)).strip()
    return text or None


def safe_emit_progress(
    callback: ProgressCallback | None,
    event: ProgressEvent,
    logger: logging.Logger,
) -> None:
    if callback is None:
        return
    try:
        callback(event)
    except Exception:
        logger.exception("Progress callback failed")


_safe_emit = safe_emit_progress


__all__ = [
    "CancellationToken",
    "ProgressCallback",
    "ProgressEvent",
    "_optional_text",
    "_safe_emit",
    "event_from_postprocessor_hook",
    "event_from_progress_hook",
    "safe_emit_progress",
]

"""Explicit, thread-safe download job state machine."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from .errors import ErrorDetails, categorize_exception
from .models import (
    DownloadRequest,
    DownloadResult,
    DownloadStage,
    JobState,
    MediaEntry,
    MediaMetadata,
    MediaType,
    ResultStatus,
    utc_now,
)
from .progress import ProgressEvent


class InvalidStateTransition(ValueError):
    def __init__(self, current: JobState, requested: JobState) -> None:
        self.current = current
        self.requested = requested
        super().__init__(f"Cannot transition a job from {current.value} to {requested.value}")


_ALLOWED_TRANSITIONS: dict[JobState, frozenset[JobState]] = {
    JobState.CREATED: frozenset({JobState.ANALYZING, JobState.QUEUED, JobState.CANCELLED}),
    JobState.ANALYZING: frozenset({JobState.QUEUED, JobState.FAILED, JobState.CANCELLED}),
    JobState.QUEUED: frozenset(
        {
            JobState.ANALYZING,
            JobState.DOWNLOADING,
            JobState.PAUSED,
            JobState.FAILED,
            JobState.CANCELLED,
        }
    ),
    JobState.DOWNLOADING: frozenset(
        {
            JobState.POST_PROCESSING,
            JobState.PAUSED,
            JobState.COMPLETED,
            JobState.FAILED,
            JobState.CANCELLED,
        }
    ),
    JobState.POST_PROCESSING: frozenset(
        {JobState.PAUSED, JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED}
    ),
    JobState.PAUSED: frozenset({JobState.QUEUED, JobState.CANCELLED}),
    JobState.FAILED: frozenset({JobState.QUEUED, JobState.ANALYZING, JobState.CANCELLED}),
    JobState.CANCELLED: frozenset({JobState.QUEUED}),
    JobState.COMPLETED: frozenset(),
}


@dataclass(frozen=True, slots=True)
class JobTransition:
    previous: JobState
    current: JobState
    timestamp: datetime
    reason: str | None = None

    def __post_init__(self) -> None:
        if self.timestamp.tzinfo is None:
            raise ValueError("Transition timestamp must be timezone-aware")

    def to_dict(self) -> dict[str, object]:
        return {
            "previous": self.previous.value,
            "current": self.current.value,
            "timestamp": self.timestamp.isoformat(),
            "reason": self.reason,
        }


@dataclass(slots=True)
class DownloadJob:
    request: DownloadRequest
    job_id: UUID = field(default_factory=uuid4)
    parent_job_id: UUID | None = None
    collection_item_id: str | None = None
    collection_item_index: int | None = None
    is_collection_parent: bool = False
    state: JobState = JobState.CREATED
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    attempt_count: int = 0
    metadata: MediaMetadata | None = None
    latest_progress: ProgressEvent | None = None
    collection_items: tuple[MediaEntry, ...] = ()
    item_progress: dict[str, ProgressEvent] = field(default_factory=dict)
    result: DownloadResult | None = None
    error: ErrorDetails | None = None
    transitions: list[JobTransition] = field(default_factory=list)
    transfer_engine: str | None = None
    transfer_protocol: str | None = None
    connection_count: int | None = None
    verified_size_bytes: int | None = None
    output_verified: bool = False
    _lock: Any = field(default_factory=threading.RLock, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.created_at.tzinfo is None or self.updated_at.tzinfo is None:
            raise ValueError("Job timestamps must be timezone-aware")
        if self.attempt_count < 0:
            raise ValueError("attempt_count cannot be negative")
        if self.parent_job_id == self.job_id:
            raise ValueError("A job cannot be its own parent")
        if self.collection_item_index is not None and self.collection_item_index < 1:
            raise ValueError("collection_item_index must be positive")
        if self.connection_count is not None and self.connection_count < 1:
            raise ValueError("connection_count must be positive")
        if self.verified_size_bytes is not None and self.verified_size_bytes < 0:
            raise ValueError("verified_size_bytes cannot be negative")

    @property
    def can_retry(self) -> bool:
        return self.state in (JobState.FAILED, JobState.CANCELLED)

    @property
    def is_terminal(self) -> bool:
        return self.state in (JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED)

    def transition(
        self, new_state: JobState, *, reason: str | None = None, at: datetime | None = None
    ) -> JobTransition:
        timestamp = at or utc_now()
        if timestamp.tzinfo is None:
            raise ValueError("Transition timestamp must be timezone-aware")
        with self._lock:
            if new_state is self.state:
                raise InvalidStateTransition(self.state, new_state)
            if new_state not in _ALLOWED_TRANSITIONS[self.state]:
                raise InvalidStateTransition(self.state, new_state)
            previous = self.state
            self.state = new_state
            self.updated_at = timestamp
            if new_state is JobState.DOWNLOADING:
                if self.started_at is None:
                    self.started_at = timestamp
                self.attempt_count += 1
            if new_state in (JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED):
                self.finished_at = timestamp
            elif new_state in (JobState.QUEUED, JobState.ANALYZING):
                self.finished_at = None
            if new_state in (JobState.QUEUED, JobState.ANALYZING, JobState.DOWNLOADING):
                self.error = None
                self.result = None
            transition = JobTransition(previous, new_state, timestamp, reason)
            self.transitions.append(transition)
            return transition

    def attach_metadata(self, metadata: MediaMetadata) -> None:
        with self._lock:
            if self.state not in (JobState.CREATED, JobState.ANALYZING, JobState.QUEUED):
                raise InvalidStateTransition(self.state, JobState.QUEUED)
            self.metadata = metadata
            if metadata.entries and not self.collection_items:
                self.collection_items = metadata.entries
            self.updated_at = utc_now()

    def set_collection_items(self, entries: tuple[MediaEntry, ...]) -> None:
        with self._lock:
            if self.state not in (JobState.CREATED, JobState.ANALYZING, JobState.QUEUED):
                raise InvalidStateTransition(self.state, JobState.QUEUED)
            unique: dict[str, MediaEntry] = {}
            for entry in entries:
                unique.setdefault(entry.media_id, entry)
            self.collection_items = tuple(unique.values())
            self.updated_at = utc_now()

    def collection_snapshot(self) -> tuple[tuple[MediaEntry, ...], dict[str, ProgressEvent]]:
        with self._lock:
            return self.collection_items, dict(self.item_progress)

    def apply_progress(self, event: ProgressEvent) -> None:
        if event.request_id != self.request.request_id:
            raise ValueError("Progress event belongs to a different request")
        with self._lock:
            if self.state in (JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED):
                raise InvalidStateTransition(self.state, self.state)
            post_processing = event.stage in {
                DownloadStage.MERGING,
                DownloadStage.CONVERTING,
                DownloadStage.EMBEDDING_METADATA,
                DownloadStage.EMBEDDING_SUBTITLES,
                DownloadStage.EMBEDDING_THUMBNAIL,
                DownloadStage.VERIFYING,
            }
            finalizing_single_item = (
                event.stage is DownloadStage.FINALIZING and event.item_id is None
            )
            collection_download = bool(self.collection_items)
            if (
                (post_processing or finalizing_single_item)
                and not collection_download
                and self.state is JobState.DOWNLOADING
            ):
                self.transition(JobState.POST_PROCESSING)
            self.latest_progress = event
            if event.transfer_engine:
                self.transfer_engine = event.transfer_engine
            if event.transfer_protocol:
                self.transfer_protocol = event.transfer_protocol
            if event.connection_count:
                self.connection_count = event.connection_count
            if event.item_id:
                self.item_progress[event.item_id] = event
            self.updated_at = event.timestamp

    def complete(self, result: DownloadResult) -> None:
        if result.request_id != self.request.request_id:
            raise ValueError("Download result belongs to a different request")
        if result.status not in (ResultStatus.COMPLETED, ResultStatus.SKIPPED):
            raise ValueError("complete() requires a successful or skipped result")
        with self._lock:
            if self.state not in (JobState.DOWNLOADING, JobState.POST_PROCESSING):
                raise InvalidStateTransition(self.state, JobState.COMPLETED)
            self.result = result
            self.error = None
            self.verified_size_bytes = result.bytes_downloaded
            self.output_verified = bool(result.output_files) or result.status is ResultStatus.SKIPPED
            if result.metadata is not None:
                self.metadata = result.metadata
            self.transition(JobState.COMPLETED, at=result.finished_at)

    def fail(self, error: ErrorDetails | BaseException) -> None:
        details = error if isinstance(error, ErrorDetails) else categorize_exception(error)
        with self._lock:
            if JobState.FAILED not in _ALLOWED_TRANSITIONS[self.state]:
                raise InvalidStateTransition(self.state, JobState.FAILED)
            self.error = details
            self.transition(JobState.FAILED, reason=details.message)

    def cancel(self, reason: str | None = None) -> None:
        with self._lock:
            if self.state is JobState.CANCELLED:
                return
            self.transition(JobState.CANCELLED, reason=reason)

    def pause(self) -> None:
        with self._lock:
            if self.state is JobState.PAUSED:
                return
            self.transition(JobState.PAUSED, reason="Paused by user")

    def resume(self) -> None:
        with self._lock:
            if self.state is not JobState.PAUSED:
                raise InvalidStateTransition(self.state, JobState.QUEUED)
            self.transition(JobState.QUEUED, reason="Resumed by user")

    def retry(self) -> None:
        with self._lock:
            if not self.can_retry:
                raise InvalidStateTransition(self.state, JobState.QUEUED)
            self.latest_progress = None
            self.item_progress.clear()
            self.transition(JobState.QUEUED, reason="Retry requested")

    def to_dict(self) -> dict[str, object]:
        """Create a JSON-safe queue snapshot; raw metadata and secrets are excluded."""

        with self._lock:
            return {
                "job_id": str(self.job_id),
                "parent_job_id": str(self.parent_job_id) if self.parent_job_id else None,
                "collection_item_id": self.collection_item_id,
                "collection_item_index": self.collection_item_index,
                "is_collection_parent": self.is_collection_parent,
                "request": self.request.to_dict(),
                "state": self.state.value,
                "created_at": self.created_at.isoformat(),
                "updated_at": self.updated_at.isoformat(),
                "started_at": self.started_at.isoformat() if self.started_at else None,
                "finished_at": self.finished_at.isoformat() if self.finished_at else None,
                "attempt_count": self.attempt_count,
                "latest_progress": (
                    self.latest_progress.to_dict() if self.latest_progress is not None else None
                ),
                "collection_items": [_media_entry_to_dict(item) for item in self.collection_items],
                "item_progress": {
                    item_id: progress.to_dict() for item_id, progress in self.item_progress.items()
                },
                "error": self.error.to_dict() if self.error is not None else None,
                "result": _result_to_dict(self.result),
                "transitions": [transition.to_dict() for transition in self.transitions],
                "metadata_summary": _metadata_summary(self.metadata),
                "transfer_engine": self.transfer_engine,
                "transfer_protocol": self.transfer_protocol,
                "connection_count": self.connection_count,
                "verified_size_bytes": self.verified_size_bytes,
                "output_verified": self.output_verified,
            }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> DownloadJob:
        state = JobState(str(value.get("state", JobState.CREATED.value)))
        # Work interrupted by process exit is safely re-queued and resumed from .part.
        if state in (JobState.ANALYZING, JobState.DOWNLOADING, JobState.POST_PROCESSING):
            state = JobState.QUEUED
        latest = value.get("latest_progress")
        raw_collection_items = value.get("collection_items")
        raw_item_progress = value.get("item_progress")
        error = value.get("error")
        raw_result = value.get("result")
        raw_req = dict(_as_mapping(value["request"]))
        if not raw_req.get("display_title"):
            summary_map = value.get("metadata_summary")
            fallback_title = value.get("title") or (
                summary_map.get("title") if isinstance(summary_map, Mapping) else None
            )
            if fallback_title and str(fallback_title).strip():
                raw_req["display_title"] = str(fallback_title).strip()
        request = DownloadRequest.from_dict(raw_req)
        restored_metadata = _metadata_from_summary(value, request.url)
        transitions: list[JobTransition] = []
        raw_transitions = value.get("transitions", ())
        if isinstance(raw_transitions, (list, tuple)):
            for item in raw_transitions:
                if isinstance(item, Mapping):
                    transitions.append(
                        JobTransition(
                            previous=JobState(str(item["previous"])),
                            current=JobState(str(item["current"])),
                            timestamp=datetime.fromisoformat(str(item["timestamp"])),
                            reason=str(item["reason"]) if item.get("reason") else None,
                        )
                    )
        return cls(
            request=request,
            job_id=UUID(str(value["job_id"])),
            parent_job_id=(
                UUID(str(value["parent_job_id"])) if value.get("parent_job_id") else None
            ),
            collection_item_id=(
                str(value["collection_item_id"]) if value.get("collection_item_id") else None
            ),
            collection_item_index=(
                int(value["collection_item_index"])
                if value.get("collection_item_index") is not None
                else None
            ),
            is_collection_parent=bool(
                value.get("is_collection_parent", bool(raw_collection_items))
            ),
            state=state,
            created_at=datetime.fromisoformat(str(value["created_at"])),
            updated_at=datetime.fromisoformat(str(value["updated_at"])),
            started_at=_optional_datetime(value.get("started_at")),
            finished_at=(
                None if state is JobState.QUEUED else _optional_datetime(value.get("finished_at"))
            ),
            attempt_count=int(value.get("attempt_count", 0)),
            metadata=restored_metadata,
            latest_progress=(
                ProgressEvent.from_dict(_as_mapping(latest))
                if isinstance(latest, Mapping)
                else None
            ),
            collection_items=(
                tuple(
                    _media_entry_from_dict(item)
                    for item in raw_collection_items
                    if isinstance(item, Mapping)
                )
                if isinstance(raw_collection_items, (list, tuple))
                else ()
            ),
            item_progress=(
                {
                    str(item_id): ProgressEvent.from_dict(_as_mapping(progress))
                    for item_id, progress in raw_item_progress.items()
                    if isinstance(progress, Mapping)
                }
                if isinstance(raw_item_progress, Mapping)
                else {}
            ),
            error=(ErrorDetails.from_dict(dict(error)) if isinstance(error, Mapping) else None),
            result=(
                _result_from_dict(raw_result, request_id=request.request_id)
                if isinstance(raw_result, Mapping)
                else _legacy_result_from_snapshot(value, state)
            ),
            transitions=transitions,
            transfer_engine=(
                str(value["transfer_engine"]) if value.get("transfer_engine") else None
            ),
            transfer_protocol=(
                str(value["transfer_protocol"]) if value.get("transfer_protocol") else None
            ),
            connection_count=(
                int(value["connection_count"]) if value.get("connection_count") else None
            ),
            verified_size_bytes=(
                int(value["verified_size_bytes"])
                if value.get("verified_size_bytes") is not None
                else None
            ),
            output_verified=bool(value.get("output_verified", False)),
        )


def allowed_transitions(state: JobState) -> frozenset[JobState]:
    return _ALLOWED_TRANSITIONS[state]


def _metadata_summary(metadata: MediaMetadata | None) -> dict[str, object] | None:
    if metadata is None:
        return None
    return {
        "media_id": metadata.media_id,
        "title": metadata.title,
        "extractor": metadata.extractor,
        "media_type": metadata.media_type.value,
        "uploader": metadata.uploader,
    }


def _metadata_from_summary(value: Mapping[str, Any], source_url: str) -> MediaMetadata | None:
    summary = value.get("metadata_summary")
    if isinstance(summary, Mapping):
        raw_type = str(summary.get("media_type") or value.get("media_type") or "unknown").lower()
        try:
            mtype = MediaType(raw_type)
        except ValueError:
            mtype = MediaType.UNKNOWN
        title = str(summary.get("title") or value.get("title") or source_url).strip()
        extractor = str(summary.get("extractor") or value.get("platform") or "generic").strip()
        media_id = str(summary.get("media_id") or value.get("id") or "restored").strip()
        uploader = str(summary["uploader"]) if summary.get("uploader") else None
        return MediaMetadata(
            media_id=media_id or "restored",
            source_url=source_url,
            title=title or source_url,
            extractor=extractor or "generic",
            media_type=mtype,
            uploader=uploader,
        )
    if value.get("title") or value.get("platform"):
        raw_type = str(value.get("media_type") or "unknown").lower()
        try:
            mtype = MediaType(raw_type)
        except ValueError:
            mtype = MediaType.UNKNOWN
        return MediaMetadata(
            media_id=str(value.get("id") or value.get("job_id") or "restored"),
            source_url=source_url,
            title=str(value.get("title") or source_url),
            extractor=str(value.get("platform") or "generic"),
            media_type=mtype,
        )
    return None


def _media_entry_to_dict(entry: MediaEntry) -> dict[str, object]:
    return {
        "media_id": entry.media_id,
        "title": entry.title,
        "url": entry.url,
        "index": entry.index,
        "duration_seconds": entry.duration_seconds,
        "thumbnail_url": entry.thumbnail_url,
        "uploader": entry.uploader,
        "upload_date": entry.upload_date.isoformat() if entry.upload_date else None,
        "media_type": entry.media_type.value,
        "availability": entry.availability,
    }


def _media_entry_from_dict(value: Mapping[str, Any]) -> MediaEntry:
    raw_date = value.get("upload_date")
    return MediaEntry(
        media_id=str(value["media_id"]),
        title=str(value.get("title") or value["media_id"]),
        url=str(value["url"]) if value.get("url") else None,
        index=int(value["index"]) if value.get("index") is not None else None,
        duration_seconds=(
            float(value["duration_seconds"]) if value.get("duration_seconds") is not None else None
        ),
        thumbnail_url=(str(value["thumbnail_url"]) if value.get("thumbnail_url") else None),
        uploader=str(value["uploader"]) if value.get("uploader") else None,
        upload_date=date.fromisoformat(str(raw_date)) if raw_date else None,
        media_type=MediaType(str(value.get("media_type", MediaType.UNKNOWN.value))),
        availability=str(value["availability"]) if value.get("availability") else None,
    )


def _result_to_dict(result: DownloadResult | None) -> dict[str, object] | None:
    if result is None:
        return None
    return {
        "request_id": str(result.request_id),
        "source_url": result.source_url,
        "status": result.status.value,
        "started_at": result.started_at.isoformat(),
        "finished_at": result.finished_at.isoformat(),
        "output_files": [str(path) for path in result.output_files],
        "bytes_downloaded": result.bytes_downloaded,
        "skipped_count": result.skipped_count,
        "error": result.error.to_dict() if result.error else None,
        "warnings": list(result.warnings),
    }


def _result_from_dict(value: Mapping[str, Any], *, request_id: UUID) -> DownloadResult:
    raw_error = value.get("error")
    return DownloadResult(
        request_id=request_id,
        source_url=str(value.get("source_url") or ""),
        status=ResultStatus(str(value["status"])),
        started_at=datetime.fromisoformat(str(value["started_at"])),
        finished_at=datetime.fromisoformat(str(value["finished_at"])),
        output_files=tuple(Path(str(path)) for path in value.get("output_files", ())),
        bytes_downloaded=int(value.get("bytes_downloaded", 0)),
        skipped_count=int(value.get("skipped_count", 0)),
        error=ErrorDetails.from_dict(dict(raw_error)) if isinstance(raw_error, Mapping) else None,
        warnings=tuple(str(item) for item in value.get("warnings", ())),
    )


def _legacy_result_from_snapshot(
    value: Mapping[str, Any], state: JobState
) -> DownloadResult | None:
    if state not in {JobState.COMPLETED, JobState.CANCELLED, JobState.FAILED}:
        return None
    request = DownloadRequest.from_dict(_as_mapping(value["request"]))
    raw_error = value.get("error")
    error = ErrorDetails.from_dict(dict(raw_error)) if isinstance(raw_error, Mapping) else None
    if state is JobState.COMPLETED:
        status = ResultStatus.COMPLETED
    elif state is JobState.CANCELLED:
        status = ResultStatus.CANCELLED
    else:
        status = ResultStatus.FAILED
    if status is not ResultStatus.COMPLETED and error is None:
        return None
    output = value.get("output_path")
    started = _optional_datetime(value.get("started_at")) or datetime.fromisoformat(
        str(value["created_at"])
    )
    finished = _optional_datetime(value.get("finished_at")) or utc_now()
    return DownloadResult(
        request_id=request.request_id,
        source_url=request.url,
        status=status,
        started_at=started,
        finished_at=finished,
        output_files=(Path(str(output)),) if output else (),
        bytes_downloaded=int(value.get("verified_size_bytes") or 0),
        error=error,
    )


def _optional_datetime(value: object) -> datetime | None:
    return datetime.fromisoformat(str(value)) if value else None


def _as_mapping(value: object) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError("Expected a mapping")
    return value


__all__ = [
    "DownloadJob",
    "InvalidStateTransition",
    "JobTransition",
    "allowed_transitions",
]

"""Thread-safe in-memory queue orchestration over explicit ``DownloadJob`` models."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol
from uuid import UUID

from .errors import ErrorCategory, ErrorDetails
from .jobs import DownloadJob, InvalidStateTransition
from .models import DownloadRequest, DownloadResult, JobState, ResultStatus, utc_now


class QueueEventType(str, Enum):
    ADDED = "added"
    UPDATED = "updated"
    REMOVED = "removed"


@dataclass(frozen=True, slots=True)
class QueueEvent:
    event_type: QueueEventType
    job: DownloadJob


class QueueCallback(Protocol):
    def __call__(self, event: QueueEvent) -> None: ...


class SnapshotCallback(Protocol):
    def __call__(self, snapshot: Mapping[str, object]) -> None: ...


class DeleteSnapshotCallback(Protocol):
    def __call__(self, job_id: UUID) -> None: ...


class DownloadQueue:
    """A small queue controller; execution policy remains outside the domain model."""

    def __init__(
        self,
        *,
        event_callback: QueueCallback | None = None,
        snapshot_callback: SnapshotCallback | None = None,
        delete_snapshot_callback: DeleteSnapshotCallback | None = None,
    ) -> None:
        self._condition = threading.Condition(threading.RLock())
        self._jobs: OrderedDict[UUID, DownloadJob] = OrderedDict()
        self._pending: deque[UUID] = deque()
        self._event_callback = event_callback
        self._snapshot_callback = snapshot_callback
        self._delete_snapshot_callback = delete_snapshot_callback

    def add(self, value: DownloadRequest | DownloadJob, *, enqueue: bool = True) -> DownloadJob:
        job = value if isinstance(value, DownloadJob) else DownloadJob(value)
        enqueue = enqueue and not job.is_collection_parent
        with self._condition:
            if job.job_id in self._jobs:
                raise ValueError(f"Job {job.job_id} is already in the queue")
            if job.state is JobState.CREATED:
                job.transition(JobState.QUEUED)
            elif job.state is not JobState.QUEUED:
                raise InvalidStateTransition(job.state, JobState.QUEUED)
            self._jobs[job.job_id] = job
            if enqueue:
                self._pending.append(job.job_id)
                self._condition.notify()
        self._publish(QueueEventType.ADDED, job)
        return job

    def restore(self, snapshots: Iterable[Mapping[str, Any]]) -> tuple[DownloadJob, ...]:
        """Restore persisted jobs, re-queuing work interrupted by process shutdown."""

        restored: list[DownloadJob] = []
        for snapshot in snapshots:
            job = DownloadJob.from_dict(snapshot)
            with self._condition:
                if job.job_id in self._jobs:
                    continue
                self._jobs[job.job_id] = job
                if job.state is JobState.QUEUED and not job.is_collection_parent:
                    self._pending.append(job.job_id)
                restored.append(job)
        if restored:
            with self._condition:
                self._condition.notify_all()
            for job in restored:
                self._emit_event(QueueEvent(QueueEventType.ADDED, job))
        return tuple(restored)

    def claim_next(self, timeout: float | None = None) -> DownloadJob | None:
        """Wait for and atomically claim one queued job for a worker."""

        if timeout is not None and timeout < 0:
            raise ValueError("timeout cannot be negative")
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._condition:
            while True:
                while self._pending:
                    job_id = self._pending.popleft()
                    job = self._jobs.get(job_id)
                    if job is None or job.state is not JobState.QUEUED:
                        continue
                    job.transition(JobState.DOWNLOADING)
                    break
                else:
                    if timeout == 0:
                        return None
                    remaining = None if deadline is None else deadline - time.monotonic()
                    if remaining is not None and remaining <= 0:
                        return None
                    self._condition.wait(remaining)
                    continue
                break
        self._publish(QueueEventType.UPDATED, job)
        return job

    def get(self, job_id: UUID) -> DownloadJob | None:
        with self._condition:
            return self._jobs.get(job_id)

    def list_jobs(self, *states: JobState) -> tuple[DownloadJob, ...]:
        with self._condition:
            if not states:
                return tuple(self._jobs.values())
            accepted = frozenset(states)
            return tuple(job for job in self._jobs.values() if job.state in accepted)

    def children_of(self, parent_job_id: UUID) -> tuple[DownloadJob, ...]:
        with self._condition:
            return tuple(
                job for job in self._jobs.values() if job.parent_job_id == parent_job_id
            )

    def finish(self, job_id: UUID, result: DownloadResult) -> DownloadJob:
        job = self._require(job_id)
        if result.status in (ResultStatus.COMPLETED, ResultStatus.SKIPPED):
            job.complete(result)
        elif result.status is ResultStatus.CANCELLED:
            job.error = result.error
            job.cancel(result.error.message if result.error else None)
            job.result = result
        else:
            assert result.error is not None
            job.result = result
            job.fail(result.error)
        self._publish(QueueEventType.UPDATED, job)
        return job

    def cancel(self, job_id: UUID, reason: str | None = None) -> DownloadJob:
        job = self._require(job_id)
        job.cancel(reason)
        with self._condition:
            self._remove_pending(job_id)
        self._publish(QueueEventType.UPDATED, job)
        return job

    def pause(self, job_id: UUID) -> DownloadJob:
        job = self._require(job_id)
        job.pause()
        with self._condition:
            self._remove_pending(job_id)
        self._publish(QueueEventType.UPDATED, job)
        return job

    def resume(self, job_id: UUID) -> DownloadJob:
        job = self._require(job_id)
        job.resume()
        with self._condition:
            if not job.is_collection_parent:
                self._pending.append(job_id)
                self._condition.notify()
        self._publish(QueueEventType.UPDATED, job)
        return job

    def retry(self, job_id: UUID) -> DownloadJob:
        job = self._require(job_id)
        job.retry()
        with self._condition:
            if not job.is_collection_parent:
                self._pending.append(job_id)
                self._condition.notify()
        self._publish(QueueEventType.UPDATED, job)
        return job

    def remove(self, job_id: UUID, *, allow_active: bool = False) -> DownloadJob:
        with self._condition:
            job = self._jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            if not allow_active and job.state in {
                JobState.ANALYZING,
                JobState.DOWNLOADING,
                JobState.POST_PROCESSING,
            }:
                raise ValueError("An active job must be cancelled before removal")
            del self._jobs[job_id]
            self._remove_pending(job_id)
        self._emit_event(QueueEvent(QueueEventType.REMOVED, job))
        if self._delete_snapshot_callback is not None:
            self._delete_snapshot_callback(job_id)
        return job

    def clear_terminal(self, *, include_failed: bool = False) -> tuple[DownloadJob, ...]:
        states = {JobState.COMPLETED, JobState.CANCELLED}
        if include_failed:
            states.add(JobState.FAILED)
        removed: list[DownloadJob] = []
        for job in self.list_jobs():
            if job.state in states:
                removed.append(self.remove(job.job_id))
        return tuple(removed)

    def finish_collection_parent(self, parent_job_id: UUID) -> DownloadJob | None:
        """Finalize a collection parent after every durable child becomes terminal."""

        parent = self._require(parent_job_id)
        if not parent.is_collection_parent or parent.is_terminal or parent.state is JobState.PAUSED:
            return None
        children = self.children_of(parent_job_id)
        if not children or any(not child.is_terminal for child in children):
            return None
        failed = tuple(child for child in children if child.state is JobState.FAILED)
        cancelled = tuple(child for child in children if child.state is JobState.CANCELLED)
        if failed:
            parent.fail(
                ErrorDetails(
                    ErrorCategory.UNKNOWN_ERROR,
                    f"{len(failed)} of {len(children)} collection items failed.",
                    technical_details="Retry the collection to retry failed items only.",
                    retryable=True,
                    suggestion="Review the failed children and choose Retry.",
                )
            )
        elif cancelled:
            parent.cancel(f"{len(cancelled)} collection item(s) were cancelled")
        else:
            outputs = tuple(
                path
                for child in children
                if child.result is not None
                for path in child.result.output_files
            )
            byte_count = sum(
                child.result.bytes_downloaded
                for child in children
                if child.result is not None
            )
            skipped = sum(
                child.result.skipped_count
                for child in children
                if child.result is not None
            )
            started = min(
                (child.started_at for child in children if child.started_at is not None),
                default=parent.created_at,
            )
            if parent.state is JobState.QUEUED:
                parent.transition(JobState.DOWNLOADING)
            parent.complete(
                DownloadResult(
                    request_id=parent.request.request_id,
                    source_url=parent.request.url,
                    status=(ResultStatus.SKIPPED if skipped == len(children) else ResultStatus.COMPLETED),
                    started_at=started,
                    finished_at=utc_now(),
                    output_files=outputs,
                    metadata=parent.metadata,
                    bytes_downloaded=byte_count,
                    skipped_count=skipped,
                )
            )
        self._publish(QueueEventType.UPDATED, parent)
        return parent

    def remove_tree(self, job_id: UUID, *, allow_active: bool = False) -> tuple[DownloadJob, ...]:
        job = self._require(job_id)
        root_id = job.parent_job_id or job.job_id
        root = self._require(root_id)
        children = self.children_of(root_id)
        removed: list[DownloadJob] = []
        for child in children:
            removed.append(self.remove(child.job_id, allow_active=allow_active))
        removed.append(self.remove(root.job_id, allow_active=allow_active))
        return tuple(removed)

    def snapshots(self) -> tuple[dict[str, object], ...]:
        return tuple(job.to_dict() for job in self.list_jobs())

    def __len__(self) -> int:
        with self._condition:
            return len(self._jobs)

    def _require(self, job_id: UUID) -> DownloadJob:
        job = self.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def _remove_pending(self, job_id: UUID) -> None:
        self._pending = deque(item for item in self._pending if item != job_id)

    def _publish(self, event_type: QueueEventType, job: DownloadJob) -> None:
        if self._snapshot_callback is not None:
            self._snapshot_callback(job.to_dict())
        self._emit_event(QueueEvent(event_type, job))

    def _emit_event(self, event: QueueEvent) -> None:
        if self._event_callback is not None:
            self._event_callback(event)


__all__ = [
    "DeleteSnapshotCallback",
    "DownloadQueue",
    "QueueCallback",
    "QueueEvent",
    "QueueEventType",
    "SnapshotCallback",
]

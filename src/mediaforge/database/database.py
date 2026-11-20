"""Thread-safe SQLite persistence with JSON snapshot boundaries."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mediaforge.core.constants import RESTORABLE_JOB_STATES
from mediaforge.core.errors import DatabaseError, RecordNotFoundError

from .migrations import CURRENT_SCHEMA_VERSION, apply_migrations
from .models import ArchiveRecord, utc_now


class Database:
    """Serialized SQLite connection for durable MediaForge state.

    Public CRUD methods exchange detached JSON-compatible dictionaries. A
    single instance may safely be shared by UI and worker threads.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        timeout_seconds: float = 10.0,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        path_text = os.fspath(path)
        self.path = Path(path_text)
        self._database_name = path_text
        self._timeout_seconds = timeout_seconds
        self._lock = threading.RLock()
        self._connection: sqlite3.Connection | None = None
        self._initialized = False
        self._closed = False

    def initialize(self) -> int:
        """Open the database, apply migrations, and return its schema version."""

        with self._lock:
            connection = self._ensure_connection()
            try:
                version = apply_migrations(connection)
                self._initialized = True
                if self._database_name != ":memory:":
                    _restrict_file_permissions(self.path)
                return version
            except DatabaseError:
                raise
            except sqlite3.Error as exc:
                raise _database_failure("initialize the database", exc) from exc

    @property
    def schema_version(self) -> int:
        with self._lock:
            connection = self._ensure_initialized()
            try:
                return int(connection.execute("PRAGMA user_version").fetchone()[0])
            except sqlite3.Error as exc:
                raise _database_failure("read the database schema version", exc) from exc

    def integrity_check(self) -> tuple[bool, tuple[str, ...]]:
        """Run SQLite's non-mutating integrity check."""

        with self._lock:
            try:
                rows = self._ensure_initialized().execute("PRAGMA integrity_check").fetchall()
            except sqlite3.Error as exc:
                raise _database_failure("check database integrity", exc) from exc
        messages = tuple(str(row[0]) for row in rows)
        return messages == ("ok",), messages

    def close(self) -> None:
        """Close the connection; a closed instance cannot be reused."""

        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
            self._initialized = False
            self._closed = True

    def __enter__(self) -> Database:
        self.initialize()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    # -- Persistent job queue -------------------------------------------------

    def create_job(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        """Insert a new downloader job snapshot, rejecting duplicate IDs."""

        record = _normalize_job(snapshot)
        with self._transaction() as connection:
            try:
                connection.execute(_JOB_INSERT_SQL, _job_parameters(record))
            except sqlite3.IntegrityError as exc:
                raise DatabaseError(
                    f"A job with ID '{record['id']}' already exists.", technical_detail=str(exc)
                ) from exc
        return self.get_job(str(record["id"])) or record

    def upsert_job(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        """Create or fully replace the indexed representation of a job snapshot."""

        record = _normalize_job(snapshot)
        with self._transaction() as connection:
            connection.execute(_JOB_UPSERT_SQL, _job_parameters(record))
        return self.get_job(str(record["id"])) or record

    save_job = upsert_job

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            try:
                row = (
                    self._ensure_initialized()
                    .execute("SELECT * FROM jobs WHERE id = ?", (str(job_id),))
                    .fetchone()
                )
            except sqlite3.Error as exc:
                raise _database_failure("read a queue job", exc) from exc
        return _job_from_row(row) if row is not None else None

    def list_jobs(
        self,
        *,
        states: str | Iterable[str] | None = None,
        search: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        normalized_states = _normalize_states(states)
        if normalized_states:
            placeholders = ",".join("?" for _ in normalized_states)
            clauses.append(f"state IN ({placeholders})")
            parameters.extend(normalized_states)
        if search:
            clauses.append("(title LIKE ? ESCAPE '\\' OR source_url LIKE ? ESCAPE '\\')")
            pattern = f"%{_escape_like(search)}%"
            parameters.extend([pattern, pattern])
        sql = "SELECT * FROM jobs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY position ASC, created_at ASC, id ASC"
        sql, parameters = _add_pagination(sql, parameters, limit, offset)
        with self._lock:
            try:
                rows = self._ensure_initialized().execute(sql, parameters).fetchall()
            except sqlite3.Error as exc:
                raise _database_failure("list queue jobs", exc) from exc
        return [_job_from_row(row) for row in rows]

    def list_recoverable_jobs(self) -> list[dict[str, Any]]:
        """Return unfinished jobs in stable queue order after an application restart."""

        return self.list_jobs(states=RESTORABLE_JOB_STATES)

    restore_jobs = list_recoverable_jobs

    def update_job(
        self,
        job_id: str,
        changes: Mapping[str, Any] | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """Merge fields into an existing opaque snapshot and persist it."""

        with self._lock:
            current = self.get_job(job_id)
            if current is None:
                raise RecordNotFoundError(f"Queue job '{job_id}' does not exist.")
            if changes:
                current.update(dict(changes))
            current.update(fields)
            current["id"] = str(job_id)
            return self.upsert_job(current)

    def claim_next_job(
        self,
        *,
        eligible_states: Iterable[str] = ("CREATED", "QUEUED", "RETRYING"),
        new_state: str = "ANALYZING",
    ) -> dict[str, Any] | None:
        """Atomically claim the first eligible queue item for a worker."""

        states = _normalize_states(eligible_states)
        if not states:
            return None
        placeholders = ",".join("?" for _ in states)
        claimed: dict[str, Any] | None = None
        with self._transaction() as connection:
            row = connection.execute(
                f"SELECT * FROM jobs WHERE state IN ({placeholders}) "
                "ORDER BY position ASC, created_at ASC, id ASC LIMIT 1",
                list(states),
            ).fetchone()
            if row is None:
                return None
            claimed = _job_from_row(row)
            claimed["state"] = _state_value(new_state)
            claimed["updated_at"] = utc_now()
            if not claimed.get("started_at"):
                claimed["started_at"] = claimed["updated_at"]
            normalized = _normalize_job(claimed)
            connection.execute(_JOB_UPSERT_SQL, _job_parameters(normalized))
        return claimed

    def resequence_jobs(self, job_ids: Sequence[str]) -> None:
        """Persist a complete queue ordering in one transaction."""

        ids = [str(job_id) for job_id in job_ids]
        if len(ids) != len(set(ids)):
            raise ValueError("job_ids cannot contain duplicates")
        now = utc_now()
        with self._transaction() as connection:
            existing = (
                {
                    str(row[0])
                    for row in connection.execute(
                        f"SELECT id FROM jobs WHERE id IN ({','.join('?' for _ in ids)})", ids
                    ).fetchall()
                }
                if ids
                else set()
            )
            missing = set(ids) - existing
            if missing:
                raise RecordNotFoundError(
                    f"Queue job(s) do not exist: {', '.join(sorted(missing))}"
                )
            connection.executemany(
                "UPDATE jobs SET position = ?, updated_at = ? WHERE id = ?",
                ((position, now, job_id) for position, job_id in enumerate(ids)),
            )

    def delete_job(self, job_id: str) -> bool:
        with self._transaction() as connection:
            cursor = connection.execute("DELETE FROM jobs WHERE id = ?", (str(job_id),))
        return cursor.rowcount > 0

    remove_job = delete_job

    def clear_jobs(self, states: str | Iterable[str] | None = None) -> int:
        normalized = _normalize_states(states)
        sql = "DELETE FROM jobs"
        parameters: Sequence[Any] = ()
        if normalized:
            sql += f" WHERE state IN ({','.join('?' for _ in normalized)})"
            parameters = normalized
        with self._transaction() as connection:
            cursor = connection.execute(sql, parameters)
        return cursor.rowcount

    def clear_completed_jobs(self) -> int:
        return self.clear_jobs(states=("COMPLETED",))

    def mark_active_jobs_for_recovery(self) -> int:
        """Return interrupted active work to QUEUED while preserving snapshots."""

        active = ("ANALYZING", "DOWNLOADING", "POST_PROCESSING")
        count = 0
        for job in self.list_jobs(states=active):
            self.update_job(job["id"], state="QUEUED", updated_at=utc_now())
            count += 1
        return count

    # -- Download history -----------------------------------------------------

    def add_history(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        """Insert or update a history record without touching downloaded files."""

        record = _normalize_history(entry)
        with self._transaction() as connection:
            connection.execute(_HISTORY_UPSERT_SQL, _history_parameters(record))
        return self.get_history(str(record["id"])) or record

    upsert_history = add_history

    def get_history(self, history_id: str) -> dict[str, Any] | None:
        with self._lock:
            try:
                row = (
                    self._ensure_initialized()
                    .execute("SELECT * FROM history WHERE id = ?", (str(history_id),))
                    .fetchone()
                )
            except sqlite3.Error as exc:
                raise _database_failure("read a history record", exc) from exc
        return _history_from_row(row) if row is not None else None

    def list_history(
        self,
        *,
        search: str | None = None,
        status: str | Iterable[str] | None = None,
        platform: str | None = None,
        limit: int | None = 200,
        offset: int = 0,
        order_by: str = "timestamp",
        descending: bool = True,
    ) -> list[dict[str, Any]]:
        """Search and filter history using an allow-listed sort column."""

        sort_columns = {
            "timestamp": "timestamp",
            "title": "title COLLATE NOCASE",
            "platform": "platform COLLATE NOCASE",
            "status": "status",
            "size": "size_bytes",
        }
        try:
            sort_column = sort_columns[order_by]
        except KeyError as exc:
            raise ValueError(f"Unsupported history sort column: {order_by}") from exc
        clauses: list[str] = []
        parameters: list[Any] = []
        if search:
            pattern = f"%{_escape_like(search)}%"
            clauses.append(
                "(title LIKE ? ESCAPE '\\' OR source_url LIKE ? ESCAPE '\\' "
                "OR downloaded_filename LIKE ? ESCAPE '\\' OR output_path LIKE ? ESCAPE '\\')"
            )
            parameters.extend([pattern] * 4)
        statuses = _normalize_states(status)
        if statuses:
            clauses.append(f"status IN ({','.join('?' for _ in statuses)})")
            parameters.extend(statuses)
        if platform:
            clauses.append("platform = ? COLLATE NOCASE")
            parameters.append(platform)
        sql = "SELECT * FROM history"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += f" ORDER BY {sort_column} {'DESC' if descending else 'ASC'}, id ASC"
        sql, parameters = _add_pagination(sql, parameters, limit, offset)
        with self._lock:
            try:
                rows = self._ensure_initialized().execute(sql, parameters).fetchall()
            except sqlite3.Error as exc:
                raise _database_failure("list download history", exc) from exc
        return [_history_from_row(row) for row in rows]

    def update_history(
        self,
        history_id: str,
        changes: Mapping[str, Any] | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        with self._lock:
            current = self.get_history(history_id)
            if current is None:
                raise RecordNotFoundError(f"History record '{history_id}' does not exist.")
            if changes:
                current.update(dict(changes))
            current.update(fields)
            current["id"] = str(history_id)
            return self.add_history(current)

    def delete_history(self, history_id: str) -> bool:
        """Delete only the database record; the media file is never removed."""

        with self._transaction() as connection:
            cursor = connection.execute("DELETE FROM history WHERE id = ?", (str(history_id),))
        return cursor.rowcount > 0

    remove_history = delete_history

    def clear_history(self, status: str | Iterable[str] | None = None) -> int:
        statuses = _normalize_states(status)
        sql = "DELETE FROM history"
        parameters: Sequence[Any] = ()
        if statuses:
            sql += f" WHERE status IN ({','.join('?' for _ in statuses)})"
            parameters = statuses
        with self._transaction() as connection:
            cursor = connection.execute(sql, parameters)
        return cursor.rowcount

    # -- Download archive -----------------------------------------------------

    def archive_contains(self, extractor: str, media_id: str) -> bool:
        extractor, media_id = _archive_identity(extractor, media_id)
        with self._lock:
            try:
                row = (
                    self._ensure_initialized()
                    .execute(
                        'SELECT 1 FROM "archive" WHERE extractor = ? AND media_id = ?',
                        (extractor, media_id),
                    )
                    .fetchone()
                )
            except sqlite3.Error as exc:
                raise _database_failure("query the download archive", exc) from exc
        return row is not None

    contains = archive_contains

    def add_archive(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        """Upsert one rich archive entry and return its detached representation."""

        record = _normalize_archive(entry)
        with self._transaction() as connection:
            connection.execute(_ARCHIVE_UPSERT_SQL, _archive_parameters(record))
        return self.get_archive(str(record["extractor"]), str(record["media_id"])) or record

    def add(
        self,
        extractor: str,
        media_id: str,
        **metadata: object,
    ) -> bool:
        """Implement ``ArchiveStore.add``; return false for an existing key."""

        extractor, media_id = _archive_identity(extractor, media_id)
        source_url = metadata.pop("source_url", None)
        downloaded_at = metadata.pop("downloaded_at", None)
        if downloaded_at is None:
            downloaded_at = datetime.now(timezone.utc)
        if not isinstance(downloaded_at, datetime):
            raise TypeError("downloaded_at must be a datetime")
        if downloaded_at.tzinfo is None:
            raise ValueError("downloaded_at must be timezone-aware")
        record = _normalize_archive(
            {
                "extractor": extractor,
                "media_id": media_id,
                "source_url": str(source_url) if source_url is not None else None,
                "downloaded_at": downloaded_at,
                "metadata": metadata,
            }
        )
        with self._transaction() as connection:
            cursor = connection.execute(_ARCHIVE_INSERT_IGNORE_SQL, _archive_parameters(record))
        return cursor.rowcount > 0

    def get_archive(self, extractor: str, media_id: str) -> dict[str, Any] | None:
        extractor, media_id = _archive_identity(extractor, media_id)
        with self._lock:
            try:
                row = (
                    self._ensure_initialized()
                    .execute(
                        'SELECT * FROM "archive" WHERE extractor = ? AND media_id = ?',
                        (extractor, media_id),
                    )
                    .fetchone()
                )
            except sqlite3.Error as exc:
                raise _database_failure("read a download archive entry", exc) from exc
        return _archive_from_row(row) if row is not None else None

    def list_archive(
        self,
        *,
        extractor: str | None = None,
        search: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if extractor:
            clauses.append("extractor = ? COLLATE NOCASE")
            parameters.append(extractor)
        if search:
            pattern = f"%{_escape_like(search)}%"
            clauses.append(
                "(media_id LIKE ? ESCAPE '\\' OR title LIKE ? ESCAPE '\\' OR source_url LIKE ? ESCAPE '\\')"
            )
            parameters.extend([pattern, pattern, pattern])
        sql = 'SELECT * FROM "archive"'
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY downloaded_at DESC, extractor ASC, media_id ASC"
        sql, parameters = _add_pagination(sql, parameters, limit, offset)
        with self._lock:
            try:
                rows = self._ensure_initialized().execute(sql, parameters).fetchall()
            except sqlite3.Error as exc:
                raise _database_failure("list the download archive", exc) from exc
        return [_archive_from_row(row) for row in rows]

    def iter_records(self) -> Iterator[ArchiveRecord]:
        """Implement the downloader ``ArchiveStore`` protocol with detached rows."""

        records = []
        for item in self.list_archive():
            records.append(
                ArchiveRecord(
                    extractor=item["extractor"],
                    media_id=item["media_id"],
                    downloaded_at=_parse_timestamp(item.get("downloaded_at")),
                    source_url=item.get("source_url"),
                    metadata=dict(item.get("metadata") or {}),
                )
            )
        return iter(records)

    def discard(self, extractor: str, media_id: str) -> bool:
        extractor, media_id = _archive_identity(extractor, media_id)
        with self._transaction() as connection:
            cursor = connection.execute(
                'DELETE FROM "archive" WHERE extractor = ? AND media_id = ?',
                (extractor, media_id),
            )
        return cursor.rowcount > 0

    remove_archive = discard

    def clear_archive(self, extractor: str | None = None) -> int:
        with self._transaction() as connection:
            if extractor is None:
                cursor = connection.execute('DELETE FROM "archive"')
            else:
                cursor = connection.execute(
                    'DELETE FROM "archive" WHERE extractor = ? COLLATE NOCASE', (extractor,)
                )
        return cursor.rowcount

    def import_ytdlp_archive(self, source: str | os.PathLike[str]) -> int:
        """Import standard ``extractor media_id`` yt-dlp archive lines."""

        path = Path(source)
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except OSError as exc:
            raise DatabaseError(
                "The archive file could not be read.", technical_detail=str(exc)
            ) from exc
        entries: dict[tuple[str, str], dict[str, Any]] = {}
        for number, raw_line in enumerate(lines, start=1):
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(maxsplit=1)
            if len(parts) != 2 or not all(parts):
                raise DatabaseError(f"Invalid archive record on line {number}.")
            extractor, media_id = _archive_identity(parts[0], parts[1])
            entries[(extractor, media_id)] = _normalize_archive(
                {"extractor": extractor, "media_id": media_id}
            )
        if not entries:
            return 0
        with self._transaction() as connection:
            connection.executemany(
                _ARCHIVE_UPSERT_SQL,
                (_archive_parameters(entry) for entry in entries.values()),
            )
        return len(entries)

    def export_ytdlp_archive(self, destination: str | os.PathLike[str]) -> Path:
        """Atomically export sorted yt-dlp-compatible archive records."""

        path = Path(destination)
        rows = self.list_archive()
        content = "".join(
            f"{item['extractor']} {item['media_id']}\n"
            for item in sorted(rows, key=lambda value: (value["extractor"], value["media_id"]))
        )
        return _atomic_text_write(path, content)

    # -- Saved sources --------------------------------------------------------

    def save_source(self, source: Mapping[str, Any]) -> dict[str, Any]:
        document = _mapping_copy(source, "saved source")
        with self._lock:
            source_url = document.get("source_url") or document.get("url")
            if not document.get("id") and source_url:
                existing = self.get_source_by_url(str(source_url))
                if existing is not None:
                    existing.update(document)
                    document = existing
            record = _normalize_source(document)
            with self._transaction() as connection:
                connection.execute(_SOURCE_UPSERT_SQL, _source_parameters(record))
        return self.get_source(str(record["id"])) or record

    upsert_saved_source = save_source

    def get_source(self, source_id: str) -> dict[str, Any] | None:
        with self._lock:
            try:
                row = (
                    self._ensure_initialized()
                    .execute("SELECT * FROM saved_sources WHERE id = ?", (str(source_id),))
                    .fetchone()
                )
            except sqlite3.Error as exc:
                raise _database_failure("read a saved source", exc) from exc
        return _source_from_row(row) if row is not None else None

    get_saved_source = get_source

    def get_source_by_url(self, source_url: str) -> dict[str, Any] | None:
        with self._lock:
            try:
                row = (
                    self._ensure_initialized()
                    .execute("SELECT * FROM saved_sources WHERE source_url = ?", (source_url,))
                    .fetchone()
                )
            except sqlite3.Error as exc:
                raise _database_failure("read a saved source", exc) from exc
        return _source_from_row(row) if row is not None else None

    def list_sources(
        self,
        *,
        enabled: bool | None = None,
        platform: str | None = None,
        search: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if enabled is not None:
            clauses.append("enabled = ?")
            parameters.append(int(enabled))
        if platform:
            clauses.append("platform = ? COLLATE NOCASE")
            parameters.append(platform)
        if search:
            pattern = f"%{_escape_like(search)}%"
            clauses.append("(name LIKE ? ESCAPE '\\' OR source_url LIKE ? ESCAPE '\\')")
            parameters.extend([pattern, pattern])
        sql = "SELECT * FROM saved_sources"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY name COLLATE NOCASE ASC, created_at ASC"
        sql, parameters = _add_pagination(sql, parameters, limit, offset)
        with self._lock:
            try:
                rows = self._ensure_initialized().execute(sql, parameters).fetchall()
            except sqlite3.Error as exc:
                raise _database_failure("list saved sources", exc) from exc
        return [_source_from_row(row) for row in rows]

    list_saved_sources = list_sources

    def update_source(
        self,
        source_id: str,
        changes: Mapping[str, Any] | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        with self._lock:
            current = self.get_source(source_id)
            if current is None:
                raise RecordNotFoundError(f"Saved source '{source_id}' does not exist.")
            if changes:
                current.update(dict(changes))
            current.update(fields)
            current["id"] = str(source_id)
            current["updated_at"] = utc_now()
            return self.save_source(current)

    update_saved_source = update_source

    def delete_source(self, source_id: str) -> bool:
        with self._transaction() as connection:
            cursor = connection.execute("DELETE FROM saved_sources WHERE id = ?", (str(source_id),))
        return cursor.rowcount > 0

    delete_saved_source = delete_source

    def _ensure_connection(self) -> sqlite3.Connection:
        if self._closed:
            raise DatabaseError("The database has already been closed.")
        if self._connection is not None:
            return self._connection
        try:
            if self._database_name != ":memory:":
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            connection = sqlite3.connect(
                self._database_name,
                timeout=self._timeout_seconds,
                isolation_level=None,
                check_same_thread=False,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute(f"PRAGMA busy_timeout = {int(self._timeout_seconds * 1000)}")
            connection.execute("PRAGMA secure_delete = ON")
            if self._database_name != ":memory:":
                connection.execute("PRAGMA journal_mode = WAL")
                connection.execute("PRAGMA synchronous = NORMAL")
            self._connection = connection
            return connection
        except sqlite3.Error as exc:
            raise _database_failure("open the database", exc) from exc

    def _ensure_initialized(self) -> sqlite3.Connection:
        connection = self._ensure_connection()
        if not self._initialized:
            apply_migrations(connection)
            self._initialized = True
        return connection

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            connection = self._ensure_initialized()
            try:
                connection.execute("BEGIN IMMEDIATE")
                yield connection
                connection.execute("COMMIT")
            except sqlite3.Error as exc:
                with suppress(sqlite3.Error):
                    connection.execute("ROLLBACK")
                raise _database_failure("write to the database", exc) from exc
            except BaseException:
                with suppress(sqlite3.Error):
                    connection.execute("ROLLBACK")
                raise


_JOB_COLUMNS = (
    "id",
    "source_url",
    "state",
    "parent_job_id",
    "item_id",
    "item_index",
    "is_collection_parent",
    "title",
    "platform",
    "media_type",
    "thumbnail_url",
    "destination_path",
    "output_path",
    "progress",
    "position",
    "retry_count",
    "created_at",
    "updated_at",
    "started_at",
    "completed_at",
    "error_category",
    "error_message",
    "transfer_engine",
    "transfer_protocol",
    "connection_count",
    "verified_size_bytes",
    "output_verified",
    "payload_json",
)
_JOB_INSERT_SQL = (
    f"INSERT INTO jobs ({', '.join(_JOB_COLUMNS)}) "
    f"VALUES ({', '.join(':' + column for column in _JOB_COLUMNS)})"
)
_JOB_UPSERT_SQL = (
    _JOB_INSERT_SQL
    + " ON CONFLICT(id) DO UPDATE SET "
    + ", ".join(f"{column} = excluded.{column}" for column in _JOB_COLUMNS if column != "id")
)


def _job_parameters(record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **{column: record.get(column) for column in _JOB_COLUMNS[:-1]},
        "payload_json": _encode_json(record, "job snapshot"),
    }


def _job_from_row(row: sqlite3.Row) -> dict[str, Any]:
    result = _decode_json(row["payload_json"], "job snapshot")
    for column in _JOB_COLUMNS[:-1]:
        result[column] = row[column]
    # Domain snapshots use lower-case enum values; indexed database states are
    # upper-case so filtering remains compatible with legacy records.
    result["state"] = str(row["state"]).lower()
    return result


_HISTORY_COLUMNS = (
    "id",
    "job_id",
    "title",
    "source_url",
    "platform",
    "downloaded_filename",
    "output_path",
    "timestamp",
    "quality",
    "format",
    "status",
    "size_bytes",
    "payload_json",
)
_HISTORY_INSERT_SQL = (
    f"INSERT INTO history ({', '.join(_HISTORY_COLUMNS)}) "
    f"VALUES ({', '.join(':' + column for column in _HISTORY_COLUMNS)})"
)
_HISTORY_UPSERT_SQL = (
    _HISTORY_INSERT_SQL
    + " ON CONFLICT(id) DO UPDATE SET "
    + ", ".join(f"{column} = excluded.{column}" for column in _HISTORY_COLUMNS if column != "id")
)


def _normalize_history(entry: Mapping[str, Any]) -> dict[str, Any]:
    document = _mapping_copy(entry, "history record")
    output_path = _optional_text(document.get("output_path") or document.get("path"))
    filename = _optional_text(document.get("downloaded_filename") or document.get("filename"))
    if filename is None and output_path:
        filename = Path(output_path).name
    raw_size = document.get("size_bytes", document.get("size"))
    size_bytes = None if raw_size is None else _nonnegative_integer(raw_size, "size_bytes")
    timestamp = _timestamp_value(
        document.get("timestamp") or document.get("downloaded_at") or document.get("completed_at")
    )
    record = dict(document)
    record.update(
        {
            "id": _identifier(document.get("id") or uuid.uuid4(), "history id"),
            "job_id": _optional_text(document.get("job_id")),
            "title": _required_text(document.get("title") or filename or "Untitled", "title"),
            "source_url": _required_text(
                document.get("source_url") or document.get("url"), "source_url"
            ),
            "platform": _optional_text(document.get("platform") or document.get("extractor")) or "",
            "downloaded_filename": filename,
            "output_path": output_path,
            "timestamp": timestamp,
            "quality": _optional_text(document.get("quality")),
            "format": _optional_text(document.get("format") or document.get("format_id")),
            "status": _state_value(document.get("status") or "COMPLETED"),
            "size_bytes": size_bytes,
        }
    )
    return _json_mapping(record, "history record")


def _history_parameters(record: Mapping[str, Any]) -> dict[str, Any]:
    parameters = {column: record.get(column) for column in _HISTORY_COLUMNS[:-1]}
    parameters["payload_json"] = _encode_json(record, "history record")
    return parameters


def _history_from_row(row: sqlite3.Row) -> dict[str, Any]:
    result = _decode_json(row["payload_json"], "history record")
    for column in _HISTORY_COLUMNS[:-1]:
        result[column] = row[column]
    return result


_ARCHIVE_COLUMNS = (
    "extractor",
    "media_id",
    "source_url",
    "title",
    "downloaded_at",
    "payload_json",
)
_ARCHIVE_INSERT_SQL = (
    f'INSERT INTO "archive" ({", ".join(_ARCHIVE_COLUMNS)}) '
    f"VALUES ({', '.join(':' + column for column in _ARCHIVE_COLUMNS)})"
)
_ARCHIVE_INSERT_IGNORE_SQL = _ARCHIVE_INSERT_SQL.replace("INSERT INTO", "INSERT OR IGNORE INTO", 1)
_ARCHIVE_UPSERT_SQL = _ARCHIVE_INSERT_SQL + (
    " ON CONFLICT(extractor, media_id) DO UPDATE SET "
    'source_url = COALESCE(excluded.source_url, "archive".source_url), '
    'title = COALESCE(excluded.title, "archive".title), '
    "downloaded_at = excluded.downloaded_at, payload_json = excluded.payload_json"
)


def _normalize_archive(entry: Mapping[str, Any]) -> dict[str, Any]:
    document = _mapping_copy(entry, "archive record")
    extractor, media_id = _archive_identity(document.get("extractor"), document.get("media_id"))
    metadata_value = document.get("metadata", {})
    metadata = dict(metadata_value) if isinstance(metadata_value, Mapping) else {}
    record = dict(document)
    record.update(
        {
            "extractor": extractor,
            "media_id": media_id,
            "source_url": _optional_text(document.get("source_url") or metadata.get("source_url")),
            "title": _optional_text(document.get("title") or metadata.get("title")),
            "downloaded_at": _timestamp_value(document.get("downloaded_at")),
            "metadata": metadata,
        }
    )
    return _json_mapping(record, "archive record")


def _archive_parameters(record: Mapping[str, Any]) -> dict[str, Any]:
    parameters = {column: record.get(column) for column in _ARCHIVE_COLUMNS[:-1]}
    parameters["payload_json"] = _encode_json(record, "archive record")
    return parameters


def _archive_from_row(row: sqlite3.Row) -> dict[str, Any]:
    result = _decode_json(row["payload_json"], "archive record")
    for column in _ARCHIVE_COLUMNS[:-1]:
        result[column] = row[column]
    metadata = result.get("metadata")
    result["metadata"] = dict(metadata) if isinstance(metadata, Mapping) else {}
    return result


_SOURCE_COLUMNS = (
    "id",
    "source_url",
    "name",
    "platform",
    "source_type",
    "enabled",
    "last_checked_at",
    "last_item_id",
    "created_at",
    "updated_at",
    "payload_json",
)
_SOURCE_INSERT_SQL = (
    f"INSERT INTO saved_sources ({', '.join(_SOURCE_COLUMNS)}) "
    f"VALUES ({', '.join(':' + column for column in _SOURCE_COLUMNS)})"
)
_SOURCE_UPSERT_SQL = (
    _SOURCE_INSERT_SQL
    + " ON CONFLICT(id) DO UPDATE SET "
    + ", ".join(
        f"{column} = excluded.{column}"
        for column in _SOURCE_COLUMNS
        if column not in {"id", "created_at"}
    )
)


def _normalize_source(source: Mapping[str, Any]) -> dict[str, Any]:
    document = _mapping_copy(source, "saved source")
    now = utc_now()
    record = dict(document)
    record.update(
        {
            "id": _identifier(document.get("id") or uuid.uuid4(), "saved source id"),
            "source_url": _required_text(
                document.get("source_url") or document.get("url"), "source_url"
            ),
            "name": _required_text(document.get("name") or document.get("title"), "name"),
            "platform": _optional_text(document.get("platform") or document.get("extractor")) or "",
            "source_type": _optional_text(document.get("source_type") or document.get("type"))
            or "unknown",
            "enabled": bool(document.get("enabled", True)),
            "last_checked_at": _optional_timestamp(document.get("last_checked_at")),
            "last_item_id": _optional_text(document.get("last_item_id")),
            "created_at": _timestamp_value(document.get("created_at") or now),
            "updated_at": _timestamp_value(document.get("updated_at") or now),
        }
    )
    return _json_mapping(record, "saved source")


def _source_parameters(record: Mapping[str, Any]) -> dict[str, Any]:
    parameters = {column: record.get(column) for column in _SOURCE_COLUMNS[:-1]}
    parameters["enabled"] = int(bool(record.get("enabled")))
    parameters["payload_json"] = _encode_json(record, "saved source")
    return parameters


def _source_from_row(row: sqlite3.Row) -> dict[str, Any]:
    result = _decode_json(row["payload_json"], "saved source")
    for column in _SOURCE_COLUMNS[:-1]:
        result[column] = bool(row[column]) if column == "enabled" else row[column]
    return result


def _mapping_copy(value: Mapping[str, Any], label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{label} must be a mapping")
    return dict(value)


def _child_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _normalize_states(states: str | Iterable[str] | None) -> tuple[str, ...]:
    if states is None:
        return ()
    values = (states,) if isinstance(states, str) else tuple(states)
    return tuple(dict.fromkeys(_state_value(value) for value in values))


def _state_value(value: Any) -> str:
    raw = getattr(value, "value", value)
    text = str(raw).strip().upper()
    if not text:
        raise DatabaseError("A job or history state cannot be empty.")
    return text


def _archive_identity(extractor: Any, media_id: Any) -> tuple[str, str]:
    normalized_extractor = str(extractor).strip().casefold()
    normalized_id = str(media_id).strip()
    if not normalized_extractor or len(normalized_extractor) > 256:
        raise ValueError("Archive extractor is empty or too long")
    if not normalized_id or len(normalized_id) > 4096:
        raise ValueError("Archive media ID is empty or too long")
    if any(character in normalized_extractor for character in "\r\n\0\t "):
        raise ValueError("Archive extractor contains whitespace or control characters")
    if any(character in normalized_id for character in "\r\n\0"):
        raise ValueError("Archive media ID contains control characters")
    return normalized_extractor, normalized_id


def _identifier(value: Any, label: str) -> str:
    text = str(getattr(value, "value", value)).strip()
    if not text:
        raise DatabaseError(f"The {label} cannot be empty.")
    if len(text) > 512:
        raise DatabaseError(f"The {label} is too long.")
    return text


def _required_text(value: Any, label: str) -> str:
    if value is None:
        raise DatabaseError(f"The {label} is required.")
    text = str(getattr(value, "value", value)).strip()
    if not text:
        raise DatabaseError(f"The {label} is required.")
    return text


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(getattr(value, "value", value)).strip()
    return text or None


def _nonnegative_integer(value: Any, label: str) -> int:
    if type(value) is bool:
        raise DatabaseError(f"The {label} must be a non-negative integer.")
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise DatabaseError(f"The {label} must be a non-negative integer.") from exc
    if result < 0:
        raise DatabaseError(f"The {label} must be a non-negative integer.")
    return result


def _positive_integer(value: Any, label: str) -> int:
    result = _nonnegative_integer(value, label)
    if result < 1:
        raise DatabaseError(f"The {label} must be a positive integer.")
    return result


def _progress_value(document: Mapping[str, Any]) -> float:
    has_explicit_progress = "progress" in document and document.get("progress") is not None
    raw = document.get("progress")
    if raw is None:
        raw = document.get("latest_progress", 0.0)
    if isinstance(raw, Mapping):
        if raw.get("percent") is not None:
            raw = raw["percent"]
        elif raw.get("percentage") is not None:
            raw = raw["percentage"]
        elif raw.get("fraction") is not None:
            raw = float(raw["fraction"]) * 100.0
        else:
            raw = 0.0
    try:
        result = float(raw or 0.0)
    except (TypeError, ValueError) as exc:
        raise DatabaseError("Job progress must be a number from 0 to 100.") from exc
    if not has_explicit_progress and str(document.get("state") or "").strip().upper() == "COMPLETED" and result == 0.0:
        result = 100.0
    if not 0.0 <= result <= 100.0:
        raise DatabaseError("Job progress must be a number from 0 to 100.")
    return result


def _normalize_job(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    document = _mapping_copy(snapshot, "job snapshot")
    request = _child_mapping(document.get("request"))
    options = _child_mapping(document.get("options") or request.get("options"))
    metadata = _child_mapping(document.get("metadata") or document.get("metadata_summary"))
    progress = _child_mapping(document.get("progress") or document.get("latest_progress"))
    result_map = _child_mapping(document.get("result"))
    result_files = result_map.get("output_files")
    first_result_file = (
        result_files[0]
        if isinstance(result_files, (list, tuple)) and result_files
        else None
    )
    error = _child_mapping(document.get("error"))
    now = utc_now()
    source_url = (
        document.get("source_url")
        or document.get("url")
        or request.get("source_url")
        or request.get("url")
    )
    record = dict(document)
    destination = (
        document.get("destination_path")
        or document.get("destination")
        or request.get("destination_path")
        or options.get("destination_path")
        or options.get("output_directory")
    )
    raw_retry = document.get(
        "retry_count",
        document.get("attempt_count", document.get("retries", document.get("attempt", 0))),
    )
    raw_position = document.get("position", document.get("queue_position", 0))
    record.update(
        {
            "id": _identifier(
                document.get("id") or document.get("job_id") or uuid.uuid4(), "job id"
            ),
            "source_url": _required_text(source_url, "source_url"),
            "state": _state_value(document.get("state") or document.get("status") or "CREATED"),
            "parent_job_id": _optional_text(document.get("parent_job_id")),
            "item_id": _optional_text(document.get("collection_item_id") or document.get("item_id")),
            "item_index": (
                _positive_integer(document.get("collection_item_index") or document.get("item_index"), "item_index")
                if document.get("collection_item_index") is not None
                or document.get("item_index") is not None
                else None
            ),
            "is_collection_parent": int(bool(document.get("is_collection_parent", False))),
            "title": _optional_text(
                document.get("title") or metadata.get("title") or request.get("display_title")
            )
            or "",
            "platform": _optional_text(
                document.get("platform") or metadata.get("platform") or metadata.get("extractor")
            )
            or "",
            "media_type": _optional_text(
                document.get("media_type") or metadata.get("media_type") or metadata.get("_type")
            )
            or "",
            "thumbnail_url": _optional_text(
                document.get("thumbnail_url")
                or metadata.get("thumbnail_url")
                or metadata.get("thumbnail")
            ),
            "destination_path": _optional_text(destination),
            "output_path": _optional_text(
                document.get("output_path")
                or document.get("filepath")
                or first_result_file
                or progress.get("filename")
            ),
            "progress": _progress_value(document),
            "position": _nonnegative_integer(raw_position or 0, "position"),
            "retry_count": _nonnegative_integer(raw_retry or 0, "retry_count"),
            "created_at": _timestamp_value(document.get("created_at") or now),
            "updated_at": _timestamp_value(document.get("updated_at") or now),
            "started_at": _optional_timestamp(document.get("started_at")),
            "completed_at": _optional_timestamp(
                document.get("completed_at") or document.get("finished_at")
            ),
            "error_category": _optional_text(
                document.get("error_category") or error.get("category")
            ),
            "error_message": _optional_text(document.get("error_message") or error.get("message")),
            "transfer_engine": _optional_text(document.get("transfer_engine")),
            "transfer_protocol": _optional_text(document.get("transfer_protocol")),
            "connection_count": (
                _positive_integer(document.get("connection_count"), "connection_count")
                if document.get("connection_count") is not None
                else None
            ),
            "verified_size_bytes": (
                _nonnegative_integer(document.get("verified_size_bytes"), "verified_size_bytes")
                if document.get("verified_size_bytes") is not None
                else None
            ),
            "output_verified": int(bool(document.get("output_verified", False))),
        }
    )
    return _json_mapping(record, "job snapshot")


def _timestamp_value(value: Any) -> str:
    if value is None:
        return utc_now()
    if isinstance(value, datetime):
        timestamp = value
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        return (
            timestamp.astimezone(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
    text = str(value).strip()
    if not text:
        return utc_now()
    return text


def _optional_timestamp(value: Any) -> str | None:
    return None if value is None or str(value).strip() == "" else _timestamp_value(value)


def _parse_timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _json_mapping(value: Mapping[str, Any], label: str) -> dict[str, Any]:
    safe = _json_safe(dict(value))
    if not isinstance(safe, dict):
        raise DatabaseError(f"The {label} must be a JSON object.")
    try:
        json.dumps(safe, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise DatabaseError(
            f"The {label} is not JSON compatible.", technical_detail=str(exc)
        ) from exc
    return safe


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, datetime):
        return _timestamp_value(value)
    if isinstance(value, os.PathLike):
        return os.fspath(value)
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if hasattr(value, "value"):
        return _json_safe(value.value)
    raise DatabaseError(f"Value of type {type(value).__name__} is not JSON compatible.")


def _encode_json(value: Mapping[str, Any], label: str) -> str:
    try:
        return json.dumps(
            _json_mapping(value, label),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise DatabaseError(
            f"The {label} is not JSON compatible.", technical_detail=str(exc)
        ) from exc


def _decode_json(value: str, label: str) -> dict[str, Any]:
    try:
        decoded = json.loads(value)
    except (TypeError, json.JSONDecodeError) as exc:
        raise DatabaseError(f"A stored {label} is corrupt.", technical_detail=str(exc)) from exc
    if not isinstance(decoded, dict):
        raise DatabaseError(f"A stored {label} does not contain a JSON object.")
    return decoded


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _add_pagination(
    sql: str,
    parameters: list[Any],
    limit: int | None,
    offset: int,
) -> tuple[str, list[Any]]:
    if type(offset) is not int or offset < 0:
        raise ValueError("offset must be a non-negative integer")
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("limit must be a positive integer or None")
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        parameters.extend([limit, offset])
    elif offset:
        sql += " LIMIT -1 OFFSET ?"
        parameters.append(offset)
    return sql, parameters


def _atomic_text_write(path: Path, content: str) -> Path:
    temporary: Path | None = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            _restrict_file_permissions(temporary)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _restrict_file_permissions(path)
        return path
    except OSError as exc:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)
        raise DatabaseError(
            "The archive file could not be written.", technical_detail=str(exc)
        ) from exc


def _restrict_file_permissions(path: Path) -> None:
    try:
        if path.exists():
            path.chmod(0o600)
    except OSError:
        pass


def _database_failure(action: str, error: sqlite3.Error) -> DatabaseError:
    return DatabaseError(f"MediaForge could not {action}.", technical_detail=str(error))


__all__ = ["CURRENT_SCHEMA_VERSION", "Database"]

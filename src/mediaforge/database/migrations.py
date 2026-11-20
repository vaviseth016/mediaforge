"""Transactional, checksum-verified SQLite schema migrations."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from mediaforge.core.errors import DatabaseMigrationError


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    statements: tuple[str, ...]

    @property
    def checksum(self) -> str:
        content = "\n-- statement --\n".join(statement.strip() for statement in self.statements)
        return hashlib.sha256(content.encode("utf-8")).hexdigest()


MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        1,
        "initial persistence schema",
        (
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY NOT NULL,
                source_url TEXT NOT NULL,
                state TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                platform TEXT NOT NULL DEFAULT '',
                media_type TEXT NOT NULL DEFAULT '',
                thumbnail_url TEXT,
                destination_path TEXT,
                output_path TEXT,
                progress REAL NOT NULL DEFAULT 0 CHECK (progress >= 0 AND progress <= 100),
                position INTEGER NOT NULL DEFAULT 0,
                retry_count INTEGER NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                error_category TEXT,
                error_message TEXT,
                payload_json TEXT NOT NULL DEFAULT '{}'
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS history (
                id TEXT PRIMARY KEY NOT NULL,
                job_id TEXT,
                title TEXT NOT NULL,
                source_url TEXT NOT NULL,
                platform TEXT NOT NULL DEFAULT '',
                downloaded_filename TEXT,
                output_path TEXT,
                timestamp TEXT NOT NULL,
                quality TEXT,
                format TEXT,
                status TEXT NOT NULL,
                size_bytes INTEGER CHECK (size_bytes IS NULL OR size_bytes >= 0),
                payload_json TEXT NOT NULL DEFAULT '{}'
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS "archive" (
                extractor TEXT NOT NULL,
                media_id TEXT NOT NULL,
                source_url TEXT,
                title TEXT,
                downloaded_at TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY (extractor, media_id)
            ) WITHOUT ROWID
            """,
            """
            CREATE TABLE IF NOT EXISTS saved_sources (
                id TEXT PRIMARY KEY NOT NULL,
                source_url TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                platform TEXT NOT NULL DEFAULT '',
                source_type TEXT NOT NULL DEFAULT 'unknown',
                enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
                last_checked_at TEXT,
                last_item_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}'
            )
            """,
        ),
    ),
    Migration(
        2,
        "query indexes and archive compatibility view",
        (
            "CREATE INDEX IF NOT EXISTS idx_jobs_queue ON jobs (state, position, created_at)",
            "CREATE INDEX IF NOT EXISTS idx_jobs_updated ON jobs (updated_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_history_timestamp ON history (timestamp DESC)",
            "CREATE INDEX IF NOT EXISTS idx_history_status ON history (status, timestamp DESC)",
            "CREATE INDEX IF NOT EXISTS idx_history_platform ON history (platform, timestamp DESC)",
            "CREATE INDEX IF NOT EXISTS idx_saved_sources_enabled ON saved_sources (enabled, name COLLATE NOCASE)",
            'CREATE VIEW IF NOT EXISTS archives AS SELECT * FROM "archive"',
        ),
    ),
    Migration(
        3,
        "durable collection children and transfer telemetry",
        (
            "ALTER TABLE jobs ADD COLUMN parent_job_id TEXT",
            "ALTER TABLE jobs ADD COLUMN item_id TEXT",
            "ALTER TABLE jobs ADD COLUMN item_index INTEGER CHECK (item_index IS NULL OR item_index > 0)",
            "ALTER TABLE jobs ADD COLUMN is_collection_parent INTEGER NOT NULL DEFAULT 0 CHECK (is_collection_parent IN (0, 1))",
            "ALTER TABLE jobs ADD COLUMN transfer_engine TEXT",
            "ALTER TABLE jobs ADD COLUMN transfer_protocol TEXT",
            "ALTER TABLE jobs ADD COLUMN connection_count INTEGER CHECK (connection_count IS NULL OR connection_count > 0)",
            "ALTER TABLE jobs ADD COLUMN verified_size_bytes INTEGER CHECK (verified_size_bytes IS NULL OR verified_size_bytes >= 0)",
            "ALTER TABLE jobs ADD COLUMN output_verified INTEGER NOT NULL DEFAULT 0 CHECK (output_verified IN (0, 1))",
            "CREATE INDEX IF NOT EXISTS idx_jobs_parent ON jobs (parent_job_id, item_index, created_at)",
        ),
    ),
)

CURRENT_SCHEMA_VERSION = MIGRATIONS[-1].version


def apply_migrations(connection: sqlite3.Connection) -> int:
    """Apply every pending migration and return the resulting schema version."""

    _validate_migration_sequence(MIGRATIONS)
    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                checksum TEXT NOT NULL,
                applied_at TEXT NOT NULL DEFAULT (
                    strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                )
            )
            """
        )
        current = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if current > CURRENT_SCHEMA_VERSION:
            raise DatabaseMigrationError(
                f"Database schema {current} is newer than supported schema {CURRENT_SCHEMA_VERSION}."
            )
        _verify_applied_checksums(connection)

        for migration in MIGRATIONS:
            if migration.version <= current:
                continue
            connection.execute("BEGIN IMMEDIATE")
            try:
                for statement in migration.statements:
                    connection.execute(statement)
                connection.execute(
                    "INSERT INTO schema_migrations (version, name, checksum) VALUES (?, ?, ?)",
                    (migration.version, migration.name, migration.checksum),
                )
                connection.execute(f"PRAGMA user_version = {migration.version}")
                connection.commit()
                current = migration.version
            except BaseException:
                connection.rollback()
                raise
        return current
    except DatabaseMigrationError:
        raise
    except sqlite3.Error as exc:
        raise DatabaseMigrationError(
            "The MediaForge database schema could not be initialized.", technical_detail=str(exc)
        ) from exc


def _verify_applied_checksums(connection: sqlite3.Connection) -> None:
    known = {migration.version: migration for migration in MIGRATIONS}
    rows = connection.execute(
        "SELECT version, name, checksum FROM schema_migrations ORDER BY version"
    ).fetchall()
    for row in rows:
        version = int(row[0])
        migration = known.get(version)
        if migration is None:
            if version <= CURRENT_SCHEMA_VERSION:
                raise DatabaseMigrationError(f"Database contains unknown migration {version}.")
            continue
        if str(row[2]) != migration.checksum:
            raise DatabaseMigrationError(
                f"Database migration {version} ({row[1]}) does not match this application build."
            )


def _validate_migration_sequence(migrations: Iterable[Migration]) -> None:
    expected = 1
    for migration in migrations:
        if migration.version != expected:
            raise DatabaseMigrationError(
                f"Internal migration sequence is invalid at version {migration.version}; expected {expected}."
            )
        expected += 1


__all__ = ["CURRENT_SCHEMA_VERSION", "MIGRATIONS", "Migration", "apply_migrations"]

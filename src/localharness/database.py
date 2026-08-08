from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .core import STATE_DIR

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY,
    language TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    mtime_ns INTEGER NOT NULL,
    git_commit TEXT,
    indexed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS symbols (
    id INTEGER PRIMARY KEY,
    file_path TEXT NOT NULL REFERENCES files(path) ON DELETE CASCADE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    signature TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name);
CREATE INDEX IF NOT EXISTS idx_symbols_file ON symbols(file_path);
CREATE TABLE IF NOT EXISTS imports (
    id INTEGER PRIMARY KEY,
    file_path TEXT NOT NULL REFERENCES files(path) ON DELETE CASCADE,
    imported TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_imports_file ON imports(file_path);
CREATE INDEX IF NOT EXISTS idx_imports_imported ON imports(imported);
CREATE TABLE IF NOT EXISTS dependencies (
    source_path TEXT NOT NULL,
    target_path TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'import',
    PRIMARY KEY (source_path, target_path, kind)
);
CREATE INDEX IF NOT EXISTS idx_dependencies_source ON dependencies(source_path);
CREATE INDEX IF NOT EXISTS idx_dependencies_target ON dependencies(target_path);
CREATE TABLE IF NOT EXISTS tests (
    path TEXT PRIMARY KEY,
    framework TEXT,
    target_path TEXT
);
CREATE TABLE IF NOT EXISTS test_results (
    id INTEGER PRIMARY KEY,
    command TEXT NOT NULL,
    exit_code INTEGER NOT NULL,
    duration_ms INTEGER NOT NULL,
    output TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hashes (
    path TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    tool_version TEXT NOT NULL,
    config_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    prompt TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS context_ledger (
    id INTEGER PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    file_hash TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(task_id, file_path, file_hash, start_line, end_line)
);
CREATE TABLE IF NOT EXISTS cache_entries (
    key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    hits INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

MIGRATIONS = {1: SCHEMA}


class SchemaVersionError(RuntimeError):
    pass


def database_path(root: Path) -> Path:
    return root / STATE_DIR / "index.sqlite"


def schema_version(connection: sqlite3.Connection) -> int:
    return int(connection.execute("PRAGMA user_version").fetchone()[0])


def migrate(connection: sqlite3.Connection) -> None:
    current = schema_version(connection)
    if current > SCHEMA_VERSION:
        raise SchemaVersionError(
            f"database schema version {current} is newer than supported version "
            f"{SCHEMA_VERSION}; upgrade LocalHarness"
        )
    if current == SCHEMA_VERSION:
        return
    connection.execute("PRAGMA journal_mode=WAL")
    while current < SCHEMA_VERSION:
        target = current + 1
        script = MIGRATIONS.get(target)
        if script is None:
            raise SchemaVersionError(f"no migration available for schema version {target}")
        try:
            connection.executescript(
                f"BEGIN IMMEDIATE;\n{script}\nPRAGMA user_version={target};\nCOMMIT;"
            )
        except sqlite3.Error:
            if connection.in_transaction:
                connection.rollback()
            raise
        current = target


def connect(root: Path, create: bool = False) -> sqlite3.Connection:
    path = database_path(root)
    if not create and not path.exists():
        raise FileNotFoundError("LocalHarness is not initialized; run `lh init` first")
    connection = sqlite3.connect(path)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        migrate(connection)
        return connection
    except Exception:
        connection.close()
        raise


@contextmanager
def transaction(root: Path, create: bool = False) -> Iterator[sqlite3.Connection]:
    connection = connect(root, create=create)
    try:
        with connection:
            yield connection
    finally:
        connection.close()

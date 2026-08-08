from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterator

from . import __version__
from .config import Config
from .core import (
    DEFAULT_IGNORES,
    git_commit,
    hash_file,
    is_probably_binary,
    relative_posix,
    stable_hash,
)
from .database import connect
from .dependencies import rebuild_dependencies
from .ignore import IgnoreRule, is_ignored, load_rules
from .symbols import extract, language_for


@dataclass
class IndexMetrics:
    files_considered: int = 0
    files_indexed: int = 0
    files_unchanged: int = 0
    files_deleted: int = 0
    files_skipped: int = 0
    symbols_indexed: int = 0
    dependencies_indexed: int = 0
    bytes_hashed: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    duration_ms: int = 0

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


def iter_files(root: Path, ignores: set[str] | None = None) -> Iterator[Path]:
    ignored = ignores or DEFAULT_IGNORES
    pending: list[tuple[Path, tuple[IgnoreRule, ...]]] = [(root, ())]
    while pending:
        directory, inherited_rules = pending.pop()
        rules = inherited_rules + load_rules(directory / ".gitignore", root)
        try:
            entries = os.scandir(directory)
        except OSError:
            continue
        with entries:
            for entry in entries:
                if entry.name in ignored or entry.name.endswith(".egg-info"):
                    continue
                try:
                    path = Path(entry.path)
                    relative = relative_posix(path, root)
                    if entry.is_dir(follow_symlinks=False):
                        if not is_ignored(relative, True, rules):
                            pending.append((path, rules))
                    elif entry.is_file(follow_symlinks=False):
                        if not is_ignored(relative, False, rules):
                            yield path
                except OSError:
                    continue


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _cache_touch(connection, key: str, hit: bool, now: str) -> None:
    if hit:
        connection.execute(
            """INSERT INTO cache_entries(key, kind, hits, created_at, last_used_at)
               VALUES (?, 'file-analysis', 1, ?, ?)
               ON CONFLICT(key) DO UPDATE SET hits=hits+1, last_used_at=excluded.last_used_at""",
            (key, now, now),
        )
        return
    connection.execute(
        """INSERT INTO cache_entries(key, kind, hits, created_at, last_used_at)
           VALUES (?, 'file-analysis', 0, ?, ?)
           ON CONFLICT(key) DO UPDATE SET last_used_at=excluded.last_used_at""",
        (key, now, now),
    )


def index_repository(root: Path, config: Config) -> IndexMetrics:
    started = time.monotonic()
    metrics = IndexMetrics()
    commit = git_commit(root)
    connection = connect(root, create=True)
    connection.execute("CREATE TEMP TABLE seen_paths(path TEXT PRIMARY KEY)")
    try:
        with connection:
            for path in iter_files(root, set(config.ignores)):
                metrics.files_considered += 1
                relative = relative_posix(path, root)
                connection.execute("INSERT INTO seen_paths(path) VALUES (?)", (relative,))
                try:
                    stat = path.stat()
                except OSError:
                    metrics.files_skipped += 1
                    continue
                previous = connection.execute(
                    "SELECT size, mtime_ns, sha256 FROM files WHERE path=?", (relative,)
                ).fetchone()
                if (
                    previous
                    and previous["size"] == stat.st_size
                    and previous["mtime_ns"] == stat.st_mtime_ns
                ):
                    metrics.files_unchanged += 1
                    metrics.cache_hits += 1
                    key = stable_hash(previous["sha256"] + __version__ + config.digest)
                    _cache_touch(connection, key, True, _now())
                    continue

                if stat.st_size > config.max_file_bytes or is_probably_binary(path):
                    removed = connection.execute(
                        "DELETE FROM files WHERE path=?", (relative,)
                    ).rowcount
                    connection.execute("DELETE FROM tests WHERE path=?", (relative,))
                    metrics.files_deleted += removed
                    metrics.files_skipped += 1
                    continue

                digest = hash_file(path)
                metrics.bytes_hashed += stat.st_size
                if previous and previous["sha256"] == digest:
                    connection.execute(
                        "UPDATE files SET size=?, mtime_ns=?, git_commit=?, indexed_at=? WHERE path=?",
                        (stat.st_size, stat.st_mtime_ns, commit, _now(), relative),
                    )
                    metrics.files_unchanged += 1
                    metrics.cache_hits += 1
                    key = stable_hash(digest + __version__ + config.digest)
                    _cache_touch(connection, key, True, _now())
                    continue

                language = language_for(path)
                symbols, imports = extract(path, language)
                now = _now()
                connection.execute(
                    """INSERT INTO files(path, language, size, sha256, mtime_ns, git_commit, indexed_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(path) DO UPDATE SET
                         language=excluded.language, size=excluded.size,
                         sha256=excluded.sha256, mtime_ns=excluded.mtime_ns,
                         git_commit=excluded.git_commit, indexed_at=excluded.indexed_at""",
                    (relative, language, stat.st_size, digest, stat.st_mtime_ns, commit, now),
                )
                connection.execute("DELETE FROM symbols WHERE file_path=?", (relative,))
                connection.execute("DELETE FROM imports WHERE file_path=?", (relative,))
                connection.executemany(
                    """INSERT INTO symbols(file_path, name, kind, start_line, end_line, signature)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    [
                        (
                            relative,
                            symbol.name,
                            symbol.kind,
                            symbol.start_line,
                            symbol.end_line,
                            symbol.signature,
                        )
                        for symbol in symbols
                    ],
                )
                connection.executemany(
                    "INSERT INTO imports(file_path, imported) VALUES (?, ?)",
                    [(relative, imported) for imported in imports],
                )
                connection.execute(
                    """INSERT INTO hashes(path, sha256, tool_version, config_hash)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(path) DO UPDATE SET sha256=excluded.sha256,
                         tool_version=excluded.tool_version, config_hash=excluded.config_hash""",
                    (relative, digest, __version__, config.digest),
                )
                if "test" in Path(relative).stem.lower() or "tests" in Path(relative).parts:
                    framework = "pytest" if language == "python" else "unknown"
                    connection.execute(
                        """INSERT INTO tests(path, framework) VALUES (?, ?)
                           ON CONFLICT(path) DO UPDATE SET framework=excluded.framework""",
                        (relative, framework),
                    )
                key = stable_hash(digest + __version__ + config.digest)
                _cache_touch(connection, key, False, now)
                metrics.files_indexed += 1
                metrics.symbols_indexed += len(symbols)
                metrics.cache_misses += 1

            deleted = connection.execute(
                "SELECT COUNT(*) FROM files WHERE path NOT IN (SELECT path FROM seen_paths)"
            ).fetchone()[0]
            connection.execute(
                "DELETE FROM files WHERE path NOT IN (SELECT path FROM seen_paths)"
            )
            connection.execute(
                "DELETE FROM tests WHERE path NOT IN (SELECT path FROM seen_paths)"
            )
            connection.execute(
                "DELETE FROM hashes WHERE path NOT IN (SELECT path FROM seen_paths)"
            )
            metrics.files_deleted += deleted
            if metrics.files_indexed or metrics.files_deleted:
                metrics.dependencies_indexed = rebuild_dependencies(connection)
            metrics.duration_ms = round((time.monotonic() - started) * 1000)
            connection.execute(
                "INSERT INTO runs(kind, metrics_json, created_at) VALUES ('index', ?, ?)",
                (json.dumps(metrics.to_dict(), sort_keys=True), _now()),
            )
    finally:
        connection.close()
    return metrics

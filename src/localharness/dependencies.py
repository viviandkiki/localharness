from __future__ import annotations

import posixpath
import sqlite3
from pathlib import PurePosixPath

SCRIPT_EXTENSIONS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")


def _first_existing(connection: sqlite3.Connection, candidates: list[str]) -> str | None:
    for candidate in dict.fromkeys(candidates):
        normalized = posixpath.normpath(candidate).lstrip("./")
        if normalized == ".." or normalized.startswith("../"):
            continue
        if connection.execute("SELECT 1 FROM files WHERE path=?", (normalized,)).fetchone():
            return normalized
    return None


def _python_candidates(source_path: str, imported: str) -> list[str]:
    source = PurePosixPath(source_path)
    if imported.startswith("."):
        level = len(imported) - len(imported.lstrip("."))
        base = source.parent
        for _ in range(max(0, level - 1)):
            base = base.parent
        module = imported[level:].replace(".", "/")
        stem = (base / module).as_posix() if module else base.as_posix()
        stems = [stem]
    else:
        module = imported.replace(".", "/")
        stems = [module, f"src/{module}"]
        if source.parts and source.parts[0] not in {"src", "tests"}:
            stems.append(f"{source.parts[0]}/{module}")
    candidates: list[str] = []
    for stem in stems:
        candidates.extend([f"{stem}.py", f"{stem}/__init__.py"])
    return candidates


def _script_candidates(source_path: str, imported: str) -> list[str]:
    if not imported.startswith("."):
        return []
    base = PurePosixPath(source_path).parent
    stem = posixpath.normpath((base / imported).as_posix())
    candidates = [stem]
    suffix = PurePosixPath(stem).suffix
    if not suffix:
        candidates.extend(stem + extension for extension in SCRIPT_EXTENSIONS)
        candidates.extend(f"{stem}/index{extension}" for extension in SCRIPT_EXTENSIONS)
    return candidates


def resolve_import(
    connection: sqlite3.Connection, source_path: str, language: str, imported: str
) -> str | None:
    if language == "python":
        return _first_existing(connection, _python_candidates(source_path, imported))
    if language in {"javascript", "typescript"}:
        return _first_existing(connection, _script_candidates(source_path, imported))
    return None


def rebuild_dependencies(connection: sqlite3.Connection) -> int:
    connection.execute("DELETE FROM dependencies")
    count = 0
    rows = connection.execute(
        """SELECT imports.file_path, files.language, imports.imported
           FROM imports JOIN files ON files.path=imports.file_path
           ORDER BY imports.file_path, imports.imported"""
    )
    for row in rows:
        target = resolve_import(connection, row["file_path"], row["language"], row["imported"])
        if not target or target == row["file_path"]:
            continue
        cursor = connection.execute(
            "INSERT OR IGNORE INTO dependencies(source_path, target_path, kind) VALUES (?, ?, 'import')",
            (row["file_path"], target),
        )
        count += cursor.rowcount
    return count

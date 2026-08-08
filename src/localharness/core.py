from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Iterable

STATE_DIR = ".localharness"
DEFAULT_IGNORES = {
    ".git",
    ".hg",
    ".svn",
    STATE_DIR,
    ".venv",
    "venv",
    "node_modules",
    "dist",
    "build",
    "target",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    ".coverage",
    "coverage",
    "htmlcov",
}
DEFAULT_MAX_FILE_BYTES = 1_000_000


def find_root(start: Path | None = None) -> Path:
    path = (start or Path.cwd()).resolve()
    for candidate in (path, *path.parents):
        if (candidate / STATE_DIR).is_dir() or (candidate / ".git").exists():
            return candidate
    return path


def state_path(root: Path) -> Path:
    return root / STATE_DIR


def stable_hash(value: str | bytes) -> str:
    if isinstance(value, str):
        value = value.encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def hash_file(path: Path, chunk_size: int = 128 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_probably_binary(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            sample = stream.read(8192)
    except OSError:
        return True
    return b"\0" in sample


def run_readonly(
    args: list[str], root: Path, timeout: int = 10
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            args,
            cwd=root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout.decode(errors="replace") if isinstance(error.stdout, bytes) else (error.stdout or "")
        stderr = error.stderr.decode(errors="replace") if isinstance(error.stderr, bytes) else (error.stderr or "")
        return subprocess.CompletedProcess(args, 124, stdout, stderr)
    except OSError as error:
        return subprocess.CompletedProcess(args, 127, "", str(error))


def git_output(root: Path, args: Iterable[str]) -> str:
    result = run_readonly(["git", *args], root)
    return result.stdout.strip() if result.returncode == 0 else ""


def git_commit(root: Path) -> str | None:
    return git_output(root, ["rev-parse", "HEAD"]) or None


def json_dumps(value: object) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False)


def relative_posix(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def terminal_width(default: int = 88) -> int:
    try:
        return os.get_terminal_size().columns
    except OSError:
        return default

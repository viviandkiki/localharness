from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import sqlite3
import sys
from pathlib import Path

from . import __version__
from .benchmark import benchmark, benchmark_suite
from .config import initialize, load_config
from .context import compile_context, render_context
from .core import STATE_DIR, find_root, git_output, json_dumps
from .database import connect, database_path
from .indexer import index_repository
from .search import rank
from .verify import detect_commands, run_verification


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lh",
        description="Index first. Compute locally. Reason last.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--repo", type=Path, help="repository path (defaults to current repository)")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init", help="initialize .localharness state")
    index = subparsers.add_parser("index", help="incrementally index repository files")
    index.add_argument("--format", choices=("text", "json"), default="text")
    subparsers.add_parser("status", help="show index and working tree status")

    search = subparsers.add_parser("search", help="rank files and symbols for a query")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=10)
    search.add_argument("--format", choices=("text", "json"), default="text")

    context = subparsers.add_parser("context", help="compile a bounded context packet")
    context.add_argument("task")
    context.add_argument("--task-id")
    context.add_argument("--format", choices=("text", "json"), default="text")
    context.add_argument("--max-bytes", type=int)
    context.add_argument("--max-files", type=int)
    context.add_argument("--max-symbols", type=int)

    verify = subparsers.add_parser("verify", help="detect and run local verification")
    verify.add_argument("--dry-run", action="store_true", help="only show detected commands")
    verify.add_argument("--format", choices=("text", "json"), default="text")
    verify.add_argument("--timeout", type=int)

    subparsers.add_parser("stats", help="show persisted index and cache statistics")
    subparsers.add_parser("doctor", help="check local prerequisites and repository state")
    bench = subparsers.add_parser("benchmark", help="measure index and context reduction")
    bench.add_argument("task", nargs="?", default="repository architecture")
    bench.add_argument("--format", choices=("text", "json"), default="text")
    bench.add_argument(
        "--expect-file", action="append", default=[], help="expected relevant file (repeatable)"
    )
    bench.add_argument(
        "--expect-symbol",
        action="append",
        default=[],
        help="expected relevant symbol (repeatable)",
    )
    suite = subparsers.add_parser(
        "benchmark-suite", help="measure ranking quality for a labeled JSON suite"
    )
    suite.add_argument("cases", type=Path)
    suite.add_argument("--format", choices=("text", "json"), default="text")
    suite.add_argument("--min-file-recall", type=float)
    suite.add_argument("--min-symbol-recall", type=float)
    return parser


def _root(argument: Path | None) -> Path:
    return find_root(argument.resolve() if argument else None)


def _require_initialized(root: Path) -> None:
    if not database_path(root).exists():
        raise FileNotFoundError(f"{root} is not initialized; run `lh init` first")


def _init(root: Path) -> int:
    state, created = initialize(root)
    connection = connect(root, create=True)
    connection.close()
    verb = "Initialized" if created else "Already initialized"
    print(f"{verb} LocalHarness at {state}")
    return 0


def _index(root: Path, output_format: str) -> int:
    _require_initialized(root)
    metrics = index_repository(root, load_config(root))
    if output_format == "json":
        print(json_dumps(metrics.to_dict()))
    else:
        print(
            f"Indexed {metrics.files_indexed}; unchanged {metrics.files_unchanged}; "
            f"deleted {metrics.files_deleted}; skipped {metrics.files_skipped}; "
            f"dependencies {metrics.dependencies_indexed}; "
            f"cache {metrics.cache_hits} hit(s)/{metrics.cache_misses} miss(es); "
            f"{metrics.duration_ms} ms"
        )
    return 0


def _status(root: Path) -> int:
    path = database_path(root)
    if not path.exists():
        print(f"Repository: {root}\nInitialized: no\nNext: lh init")
        return 0
    connection = connect(root)
    try:
        files = connection.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        last = connection.execute(
            "SELECT metrics_json, created_at FROM runs WHERE kind='index' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        connection.close()
    changes = git_output(root, ["status", "--porcelain"]).splitlines()
    print(f"Repository: {root}")
    print("Initialized: yes")
    print(f"Indexed files: {files}")
    print(f"Working tree changes: {len(changes)}")
    if last:
        metrics = json.loads(last["metrics_json"])
        print(f"Last index: {last['created_at']} ({metrics.get('duration_ms', 0)} ms)")
    else:
        print("Last index: never\nNext: lh index")
    return 0


def _search(root: Path, query: str, limit: int, output_format: str) -> int:
    _require_initialized(root)
    files, symbols = rank(root, query, limit=max(1, limit))
    if output_format == "json":
        print(json_dumps({"query": query, "files": [item.to_dict() for item in files], "symbols": [item.to_dict() for item in symbols]}))
        return 0
    if not files:
        print("No indexed matches. Run `lh index` after repository changes.")
        return 0
    for item in files:
        print(f"{item.path}  score={item.score:.2f}")
        for reason in item.reasons:
            print(f"  - {reason}")
    return 0


def _context(root: Path, args: argparse.Namespace) -> int:
    _require_initialized(root)
    config = load_config(root)
    max_bytes = max(1, args.max_bytes or config.max_context_bytes)
    packet = compile_context(
        root,
        args.task,
        task_id=args.task_id,
        max_files=max(1, args.max_files or config.max_files),
        max_symbols=max(1, args.max_symbols or config.max_symbols),
        max_bytes=max_bytes,
        output_format=args.format,
    )
    sys.stdout.write(render_context(packet, args.format, max_bytes))
    return 0


def _verify(root: Path, args: argparse.Namespace) -> int:
    _require_initialized(root)
    commands = detect_commands(root)
    if args.dry_run:
        values = [command.to_dict() for command in commands]
        if args.format == "json":
            print(json_dumps(values))
        elif not commands:
            print("No supported verification commands detected.")
        else:
            for command in commands:
                print(f"{' '.join(command.argv)}  # {command.reason}")
        return 0
    results = run_verification(root, args.timeout or load_config(root).verify_timeout_seconds)
    if args.format == "json":
        print(json_dumps([result.to_dict() for result in results]))
    elif not results:
        print("No supported verification commands detected.")
    else:
        for result in results:
            status = "PASS" if result.exit_code == 0 else "FAIL"
            print(f"[{status}] {result.name} ({result.duration_ms} ms)")
            if result.output:
                print(result.output.rstrip())
    return 1 if any(result.exit_code != 0 for result in results) else 0


def _stats(root: Path) -> int:
    _require_initialized(root)
    connection = connect(root)
    try:
        file_row = connection.execute(
            "SELECT COUNT(*) AS count, COALESCE(SUM(size), 0) AS bytes FROM files"
        ).fetchone()
        values = {
            "files": file_row["count"],
            "repository_bytes": file_row["bytes"],
            "symbols": connection.execute("SELECT COUNT(*) FROM symbols").fetchone()[0],
            "imports": connection.execute("SELECT COUNT(*) FROM imports").fetchone()[0],
            "dependencies": connection.execute("SELECT COUNT(*) FROM dependencies").fetchone()[0],
            "tests": connection.execute("SELECT COUNT(*) FROM tests").fetchone()[0],
            "tasks": connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],
            "context_ranges_sent": connection.execute("SELECT COUNT(*) FROM context_ledger").fetchone()[0],
            "cache_entries": connection.execute("SELECT COUNT(*) FROM cache_entries").fetchone()[0],
            "cache_hits": connection.execute("SELECT COALESCE(SUM(hits), 0) FROM cache_entries").fetchone()[0],
        }
    finally:
        connection.close()
    print(json_dumps(values))
    return 0


def _doctor(root: Path) -> int:
    tree_sitter_modules = (
        "tree_sitter",
        "tree_sitter_javascript",
        "tree_sitter_typescript",
    )
    tree_sitter_ready = all(
        importlib.util.find_spec(module) is not None for module in tree_sitter_modules
    )
    checks = [
        ("python", sys.version_info >= (3, 11), f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"),
        ("sqlite", sqlite3.sqlite_version_info >= (3, 24), sqlite3.sqlite_version),
        ("git", shutil.which("git") is not None, shutil.which("git") or "not found"),
        ("ripgrep (optional)", shutil.which("rg") is not None, shutil.which("rg") or "Python/path ranking still works"),
        (
            "tree-sitter JS/TS (optional)",
            tree_sitter_ready,
            (
                "enabled"
                if tree_sitter_ready
                else "install localharness[treesitter] for AST ranges"
            ),
        ),
        ("repository", root.exists(), str(root)),
        ("initialized", (root / STATE_DIR).is_dir(), str(root / STATE_DIR)),
    ]
    for name, okay, detail in checks:
        print(f"[{'OK' if okay else 'WARN'}] {name}: {detail}")
    critical = {"python", "sqlite", "git", "repository"}
    return 1 if any(not okay for name, okay, _ in checks if name in critical) else 0


def _benchmark(
    root: Path,
    task: str,
    output_format: str,
    expected_files: tuple[str, ...],
    expected_symbols: tuple[str, ...],
) -> int:
    _require_initialized(root)
    metrics = benchmark(
        root,
        load_config(root),
        task,
        expected_files=expected_files,
        expected_symbols=expected_symbols,
    )
    if output_format == "json":
        print(json_dumps(metrics))
    else:
        for key, value in metrics.items():
            print(f"{key}: {value}")
    return 0


def _benchmark_suite(
    root: Path,
    cases: Path,
    output_format: str,
    min_file_recall: float | None,
    min_symbol_recall: float | None,
) -> int:
    _require_initialized(root)
    for name, value in (
        ("--min-file-recall", min_file_recall),
        ("--min-symbol-recall", min_symbol_recall),
    ):
        if value is not None and not 0 <= value <= 1:
            raise ValueError(f"{name} must be between 0 and 1")
    cases_path = cases if cases.is_absolute() else root / cases
    metrics = benchmark_suite(root, load_config(root), cases_path)
    if output_format == "json":
        print(json_dumps(metrics))
    else:
        for key, value in metrics.items():
            print(f"{key}: {value}")
    for name, minimum, quality in (
        ("file", min_file_recall, metrics["file_quality"]),
        ("symbol", min_symbol_recall, metrics["symbol_quality"]),
    ):
        if minimum is None:
            continue
        actual = quality["recall_at_limit"]
        if actual is None:
            raise ValueError(f"suite has no expected {name} targets")
        if actual < minimum:
            print(
                f"lh: {name} recall {actual} is below required {minimum}",
                file=sys.stderr,
            )
            return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    root = _root(args.repo)
    try:
        if args.command == "init":
            return _init(root)
        if args.command == "index":
            return _index(root, args.format)
        if args.command == "status":
            return _status(root)
        if args.command == "search":
            return _search(root, args.query, args.limit, args.format)
        if args.command == "context":
            return _context(root, args)
        if args.command == "verify":
            return _verify(root, args)
        if args.command == "stats":
            return _stats(root)
        if args.command == "doctor":
            return _doctor(root)
        if args.command == "benchmark":
            return _benchmark(
                root,
                args.task,
                args.format,
                tuple(args.expect_file),
                tuple(args.expect_symbol),
            )
        if args.command == "benchmark-suite":
            return _benchmark_suite(
                root,
                args.cases,
                args.format,
                args.min_file_recall,
                args.min_symbol_recall,
            )
    except (FileNotFoundError, OSError, ValueError, sqlite3.Error) as error:
        print(f"lh: {error}", file=sys.stderr)
        return 2
    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

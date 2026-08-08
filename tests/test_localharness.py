from __future__ import annotations

import importlib.util
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from localharness.benchmark import benchmark, benchmark_suite, load_benchmark_cases
from localharness.cli import main
from localharness.config import initialize, load_config
from localharness.context import compile_context, render_context
from localharness.core import git_output, run_readonly
from localharness.database import SCHEMA_VERSION, SchemaVersionError, connect, database_path
from localharness.indexer import index_repository
from localharness.search import _content_matches, query_terms, rank, traceback_references
from localharness.verify import VerificationCommand, detect_commands, run_verification


FIXTURE = Path(__file__).parent / "fixtures" / "sample_repo"
TREE_SITTER_AVAILABLE = all(
    importlib.util.find_spec(module) is not None
    for module in ("tree_sitter", "tree_sitter_javascript", "tree_sitter_typescript")
)


class RepositoryCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "repo"
        shutil.copytree(FIXTURE, self.root)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def initialize(self) -> None:
        initialize(self.root)
        connection = connect(self.root, create=True)
        connection.close()

    def test_init_creates_state_and_schema(self) -> None:
        output = StringIO()
        with redirect_stdout(output):
            exit_code = main(["--repo", str(self.root), "init"])
        self.assertEqual(exit_code, 0)
        self.assertTrue(database_path(self.root).exists())
        self.assertTrue((self.root / ".localharness/config.toml").exists())
        connection = sqlite3.connect(database_path(self.root))
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        connection.close()
        self.assertTrue({"files", "symbols", "tasks", "context_ledger", "cache_entries"} <= tables)
        self.assertEqual(version, SCHEMA_VERSION)

    def test_schema_migration_preserves_existing_data(self) -> None:
        self.initialize()
        raw = sqlite3.connect(database_path(self.root))
        raw.execute(
            "INSERT INTO tasks(id, prompt, created_at, updated_at) VALUES (?, ?, ?, ?)",
            ("keep-me", "preserved", "2026-01-01", "2026-01-01"),
        )
        raw.execute("PRAGMA user_version=0")
        raw.commit()
        raw.close()

        migrated = connect(self.root)
        version = migrated.execute("PRAGMA user_version").fetchone()[0]
        task = migrated.execute("SELECT prompt FROM tasks WHERE id='keep-me'").fetchone()
        migrated.close()
        self.assertEqual(version, SCHEMA_VERSION)
        self.assertEqual(task[0], "preserved")

    def test_newer_schema_is_rejected_without_downgrade(self) -> None:
        self.initialize()
        future = SCHEMA_VERSION + 1
        raw = sqlite3.connect(database_path(self.root))
        raw.execute(f"PRAGMA user_version={future}")
        raw.close()

        with self.assertRaisesRegex(SchemaVersionError, "newer than supported"):
            connect(self.root, create=True)
        unchanged = sqlite3.connect(database_path(self.root))
        version = unchanged.execute("PRAGMA user_version").fetchone()[0]
        unchanged.close()
        self.assertEqual(version, future)

    def test_first_and_incremental_index_use_cache(self) -> None:
        self.initialize()
        first = index_repository(self.root, load_config(self.root))
        second = index_repository(self.root, load_config(self.root))
        self.assertGreater(first.files_indexed, 0)
        self.assertEqual(first.cache_hits, 0)
        self.assertEqual(second.files_indexed, 0)
        self.assertEqual(second.cache_hits, first.files_indexed)
        self.assertEqual(second.bytes_hashed, 0)

    def test_incremental_index_does_not_open_unchanged_files(self) -> None:
        self.initialize()
        index_repository(self.root, load_config(self.root))
        with patch("localharness.indexer.is_probably_binary") as binary_probe:
            metrics = index_repository(self.root, load_config(self.root))
        binary_probe.assert_not_called()
        self.assertEqual(metrics.files_indexed, 0)

    def test_modified_file_is_reindexed(self) -> None:
        self.initialize()
        index_repository(self.root, load_config(self.root))
        target = self.root / "src/auth/session.py"
        target.write_text(target.read_text() + "\n\ndef refresh_session():\n    return True\n")
        metrics = index_repository(self.root, load_config(self.root))
        self.assertEqual(metrics.files_indexed, 1)
        connection = connect(self.root)
        row = connection.execute("SELECT name FROM symbols WHERE name='refresh_session'").fetchone()
        connection.close()
        self.assertIsNotNone(row)

    def test_supported_language_symbol_and_import_extraction(self) -> None:
        self.initialize()
        metrics = index_repository(self.root, load_config(self.root))
        self.assertGreaterEqual(metrics.symbols_indexed, 15)
        connection = connect(self.root)
        names = {row[0] for row in connection.execute("SELECT name FROM symbols")}
        imports = {row[0] for row in connection.execute("SELECT imported FROM imports")}
        connection.close()
        self.assertTrue(
            {
                "SessionExpired",
                "validate_session",
                "fetchSession",
                "clearSession",
                "Queue",
                "Runner",
                "NewQueue",
                "Drain",
                "Worker",
                "State",
                "Runnable",
                "run",
                "process",
            }
            <= names
        )
        self.assertTrue(
            {
                "context",
                "example.com/project/jobs",
                "std::collections::HashMap",
                "crate::errors::WorkerError",
                "serde",
                "retry",
            }
            <= imports
    )

    @unittest.skipUnless(TREE_SITTER_AVAILABLE, "tree-sitter extra is not installed")
    def test_tree_sitter_extracts_multiline_typescript_ranges_and_bare_imports(
        self,
    ) -> None:
        self.initialize()
        index_repository(self.root, load_config(self.root))
        connection = connect(self.root)
        refresh = connection.execute(
            "SELECT start_line, end_line FROM symbols WHERE name='refresh'"
        ).fetchone()
        bare_import = connection.execute(
            "SELECT 1 FROM imports WHERE file_path='src/web/client.ts' AND imported='./setup'"
        ).fetchone()
        connection.close()
        self.assertIsNotNone(refresh)
        self.assertGreater(refresh[1], refresh[0])
        self.assertIsNotNone(bare_import)

    def test_search_ranks_explainably(self) -> None:
        self.initialize()
        index_repository(self.root, load_config(self.root))
        files, symbols = rank(self.root, "expired session error", limit=5)
        self.assertIn("src/auth/session.py", [item.path for item in files[:2]])
        self.assertIn("tests/test_session.py", [item.path for item in files[:2]])
        self.assertTrue(files[0].reasons)
        self.assertTrue(any(symbol.name == "SessionExpired" for symbol in symbols))

    def test_traceback_path_and_line_are_top_ranking_signals(self) -> None:
        self.initialize()
        index_repository(self.root, load_config(self.root))
        traceback = (
            f'Traceback (most recent call last):\n  File "{self.root}/src/auth/session.py", '
            'line 9, in validate_session\nSessionExpired: session expired'
        )
        files, symbols = rank(self.root, "fix error", diagnostic_text=traceback, limit=5)
        self.assertEqual(files[0].path, "src/auth/session.py")
        self.assertTrue(any("traceback reference" in reason for reason in files[0].reasons))
        validate = next(symbol for symbol in symbols if symbol.name == "validate_session")
        self.assertTrue(any("contains traceback line" in reason for reason in validate.reasons))
        windows = r"C:\work\repo\src\auth\session.py:9:4"
        self.assertIn((r"C:\work\repo\src\auth\session.py", 9), traceback_references(windows))
        windows_files, _ = rank(
            self.root, "fix Windows failure", diagnostic_text=windows, limit=5
        )
        self.assertEqual(windows_files[0].path, "src/auth/session.py")

    def test_context_uses_latest_failing_traceback_for_ranking(self) -> None:
        self.initialize()
        index_repository(self.root, load_config(self.root))
        output = (
            f'Traceback (most recent call last):\n  File "{self.root}/src/auth/session.py", '
            'line 9, in validate_session\nSessionExpired: session expired'
        )
        connection = connect(self.root)
        with connection:
            connection.execute(
                """INSERT INTO test_results(command, exit_code, duration_ms, output, created_at)
                   VALUES ('python -m unittest', 1, 5, ?, '2026-01-03')""",
                (output,),
            )
        connection.close()
        packet = compile_context(
            self.root,
            "fix the failure",
            task_id="failing-traceback",
            max_bytes=20_000,
            output_format="json",
            record_ledger=False,
        )
        self.assertEqual(packet["top_relevant_files"][0]["path"], "src/auth/session.py")
        self.assertIsNotNone(packet["failing_tests"])

    def test_context_cap_and_ledger_delta(self) -> None:
        self.initialize()
        index_repository(self.root, load_config(self.root))
        connection = connect(self.root)
        with connection:
            connection.execute(
                "INSERT INTO test_results(command, exit_code, duration_ms, output, created_at) VALUES ('test', 1, 1, 'old failure', '2026-01-01')"
            )
            connection.execute(
                "INSERT INTO test_results(command, exit_code, duration_ms, output, created_at) VALUES ('test', 0, 1, 'passed', '2026-01-02')"
            )
        connection.close()
        first = compile_context(
            self.root,
            "expired session error",
            task_id="task-1",
            max_bytes=20_000,
            output_format="json",
        )
        rendered = render_context(first, "json", 20_000)
        self.assertLessEqual(len(rendered.encode()), 20_000)
        self.assertTrue(first["relevant_code_ranges"])
        self.assertIn("traceback", first)
        self.assertIsNone(first["failing_tests"])
        second = compile_context(
            self.root,
            "expired session error",
            task_id="task-1",
            max_bytes=20_000,
            output_format="json",
        )
        self.assertEqual(second["relevant_code_ranges"], [])
        self.assertTrue(second["already_seen_context"])
        unrecorded = compile_context(
            self.root,
            "expired session error",
            task_id="task-1",
            max_bytes=20_000,
            output_format="json",
            record_ledger=False,
        )
        self.assertTrue(unrecorded["relevant_code_ranges"])

    def test_ignored_directory_is_not_indexed(self) -> None:
        self.initialize()
        index_repository(self.root, load_config(self.root))
        connection = connect(self.root)
        ignored = connection.execute(
            "SELECT 1 FROM files WHERE path LIKE 'node_modules/%' OR path LIKE '%.egg-info/%'"
        ).fetchone()
        connection.close()
        self.assertIsNone(ignored)

    def test_gitignore_nested_negation_anchoring_and_double_star(self) -> None:
        self.initialize()
        index_repository(self.root, load_config(self.root))
        connection = connect(self.root)
        indexed = {row[0] for row in connection.execute("SELECT path FROM files")}
        connection.close()
        self.assertNotIn("debug.log", indexed)
        self.assertNotIn("root-only.txt", indexed)
        self.assertNotIn("generated/keep.txt", indexed)
        self.assertNotIn("docs/v1/draft-plan.md", indexed)
        self.assertNotIn("src/private.py", indexed)
        self.assertIn("important.log", indexed)
        self.assertIn("nested/root-only.txt", indexed)
        self.assertIn("docs/v1/final.md", indexed)
        self.assertIn("src/keep.py", indexed)

    def test_dependency_resolution_and_ranking_reason(self) -> None:
        self.initialize()
        metrics = index_repository(self.root, load_config(self.root))
        connection = connect(self.root)
        dependencies = {
            (row[0], row[1])
            for row in connection.execute(
                "SELECT source_path, target_path FROM dependencies"
            )
        }
        connection.close()
        self.assertGreaterEqual(metrics.dependencies_indexed, 3)
        self.assertIn(("src/auth/service.py", "src/auth/session.py"), dependencies)
        self.assertIn(("src/web/client.ts", "src/web/token.ts"), dependencies)
        files, _ = rank(self.root, "validate_session", limit=10)
        test_match = next(item for item in files if item.path == "tests/test_session.py")
        self.assertTrue(any("imports relevant file" in reason for reason in test_match.reasons))

    def test_changed_binary_file_removes_stale_index_row(self) -> None:
        self.initialize()
        index_repository(self.root, load_config(self.root))
        target = self.root / "src/auth/session.py"
        target.write_bytes(b"\x00new binary content")
        metrics = index_repository(self.root, load_config(self.root))
        connection = connect(self.root)
        stale = connection.execute(
            "SELECT 1 FROM files WHERE path='src/auth/session.py'"
        ).fetchone()
        connection.close()
        self.assertIsNone(stale)
        self.assertEqual(metrics.files_deleted, 1)

    def test_sqlite_persists_across_connections(self) -> None:
        self.initialize()
        index_repository(self.root, load_config(self.root))
        first = connect(self.root)
        count = first.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        first.close()
        second = connect(self.root)
        self.assertEqual(second.execute("SELECT COUNT(*) FROM files").fetchone()[0], count)
        second.close()

    def test_sqlite_wal_lock_handoff_stress(self) -> None:
        self.initialize()
        first = connect(self.root)
        second = connect(self.root)
        try:
            self.assertEqual(first.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            first.execute("BEGIN IMMEDIATE")
            first.execute(
                "INSERT INTO tasks(id, prompt, created_at, updated_at) VALUES (?, ?, ?, ?)",
                ("locked", "pending", "2026-01-01", "2026-01-01"),
            )
            self.assertIsNone(
                second.execute("SELECT 1 FROM tasks WHERE id='locked'").fetchone()
            )
            first.commit()
            self.assertIsNotNone(
                second.execute("SELECT 1 FROM tasks WHERE id='locked'").fetchone()
            )

            for index in range(20):
                writer, reader = (first, second) if index % 2 == 0 else (second, first)
                writer.execute(
                    "INSERT INTO tasks(id, prompt, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    (f"handoff-{index}", "stress", "2026-01-01", "2026-01-01"),
                )
                writer.commit()
                count = reader.execute(
                    "SELECT COUNT(*) FROM tasks WHERE id LIKE 'handoff-%'"
                ).fetchone()[0]
                self.assertEqual(count, index + 1)
        finally:
            first.close()
            second.close()

    def test_doctor_and_verify_detection(self) -> None:
        self.initialize()
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(StringIO()):
            exit_code = main(["--repo", str(self.root), "doctor"])
        self.assertEqual(exit_code, 0)
        self.assertIn("sqlite", output.getvalue())
        self.assertIn("tree-sitter JS/TS (optional)", output.getvalue())
        commands = detect_commands(self.root)
        self.assertTrue(commands)
        self.assertIn(commands[0].name, {"pytest", "unittest"})

    def test_manifestless_unittest_suite_is_detected(self) -> None:
        self.initialize()
        (self.root / "pyproject.toml").unlink()
        with patch("localharness.verify.importlib.util.find_spec", return_value=None):
            commands = detect_commands(self.root)
        self.assertTrue(commands)
        self.assertEqual(commands[0].name, "unittest")
        self.assertEqual(
            commands[0].argv,
            (sys.executable, "-m", "unittest", "discover", "-s", "tests"),
        )

    def test_changed_typescript_source_selects_targeted_test(self) -> None:
        self.initialize()
        with (
            patch("localharness.verify._changed_paths", return_value=["src/web/client.ts"]),
            patch(
                "localharness.verify.shutil.which",
                side_effect=lambda executable: f"/tools/{executable}" if executable == "npm" else None,
            ),
        ):
            commands = detect_commands(self.root)
        test_command = next(command for command in commands if command.name == "test")
        self.assertEqual(test_command.argv[:4], ("npm", "run", "test", "--"))
        self.assertIn("src/web/client.test.ts", test_command.argv)
        self.assertIn("targeted", test_command.reason)

    def test_missing_verification_executable_is_recorded(self) -> None:
        self.initialize()
        command = VerificationCommand("missing", ("missing-runner", "test"), "test")
        with (
            patch("localharness.verify.detect_commands", return_value=[command]),
            patch("localharness.verify.subprocess.run", side_effect=FileNotFoundError("not found")),
        ):
            results = run_verification(self.root, timeout=1)
        self.assertEqual(results[0].exit_code, 127)
        self.assertIn("Unable to execute", results[0].output)

    def test_configured_verification_uses_safe_argv_array(self) -> None:
        self.initialize()
        (self.root / ".localharness/config.toml").write_text(
            """[index]
max_file_bytes = 12345
[context]
max_bytes = 4096
max_files = 3
max_symbols = 5
[verify]
timeout_seconds = 30
[[verify.commands]]
name = "focused"
argv = ["python", "-m", "unittest", "tests.test_session"]
reason = "project-specific focused tests"
[[verify.commands]]
name = "invalid"
argv = "python -m unittest"
""",
            encoding="utf-8",
        )
        config = load_config(self.root)
        self.assertEqual(config.max_file_bytes, 12_345)
        self.assertEqual(config.verify_timeout_seconds, 30)
        self.assertEqual(len(config.verify_commands), 1)
        commands = detect_commands(self.root)
        self.assertEqual(commands[0].name, "focused")
        self.assertEqual(
            commands[0].argv,
            ("python", "-m", "unittest", "tests.test_session"),
        )
        self.assertEqual(commands[0].reason, "project-specific focused tests")

    def test_malformed_toml_falls_back_to_defaults(self) -> None:
        self.initialize()
        (self.root / ".localharness/config.toml").write_text("[verify\n", encoding="utf-8")
        self.assertEqual(load_config(self.root).verify_timeout_seconds, 120)

    def test_verification_detection_tolerates_metadata_read_timeout(self) -> None:
        self.initialize()
        with patch.object(Path, "read_text", side_effect=TimeoutError("timed out")):
            commands = detect_commands(self.root)
        self.assertTrue(commands)
        self.assertEqual(commands[0].name, "unittest")

    def test_json_cli_output(self) -> None:
        self.initialize()
        index_repository(self.root, load_config(self.root))
        output = StringIO()
        with redirect_stdout(output):
            exit_code = main(
                ["--repo", str(self.root), "search", "session", "--format", "json"]
            )
        self.assertEqual(exit_code, 0)
        self.assertTrue(json.loads(output.getvalue())["files"])

    def test_tiny_text_context_cap_is_respected(self) -> None:
        rendered = render_context({"task": {"prompt": "x" * 100}, "truncated": True}, "text", 8)
        self.assertLessEqual(len(rendered.encode()), 8)
        multibyte = {"task": {"prompt": "セッション期限切れ" * 20}, "truncated": True}
        for maximum in range(1, 65):
            text_value = render_context(multibyte, "text", maximum)
            json_value = render_context(multibyte, "json", maximum)
            self.assertLessEqual(len(text_value.encode()), maximum)
            self.assertLessEqual(len(json_value.encode()), maximum)
            json.loads(json_value)

    def test_ranges_removed_by_byte_cap_are_not_ledgered(self) -> None:
        self.initialize()
        index_repository(self.root, load_config(self.root))
        small = compile_context(
            self.root,
            "expired session",
            task_id="tiny-ledger",
            max_bytes=500,
            output_format="text",
        )
        self.assertFalse(small.get("relevant_code_ranges"))
        self.assertLessEqual(len(render_context(small, "text", 500).encode()), 500)
        connection = connect(self.root)
        count = connection.execute(
            "SELECT COUNT(*) FROM context_ledger WHERE task_id='tiny-ledger'"
        ).fetchone()[0]
        connection.close()
        self.assertEqual(count, 0)
        large = compile_context(
            self.root,
            "expired session",
            task_id="tiny-ledger",
            max_bytes=20_000,
            output_format="text",
        )
        self.assertTrue(large["relevant_code_ranges"])

    def test_stop_words_and_git_timeout_fallback(self) -> None:
        self.assertNotIn("and", query_terms("context and git"))
        timeout = subprocess.TimeoutExpired(["git", "status"], 1)
        with patch("localharness.core.subprocess.run", side_effect=timeout):
            self.assertEqual(git_output(self.root, ["status"]), "")

    def test_streaming_content_search_terminates_after_timeout(self) -> None:
        released = threading.Event()

        class BlockingStream:
            def __iter__(self):
                return self

            def __next__(self):
                released.wait(1)
                raise StopIteration

            def close(self) -> None:
                pass

        class HangingProcess:
            def __init__(self) -> None:
                self.stdout = BlockingStream()
                self.returncode = None
                self.terminated = False

            def poll(self):
                return self.returncode

            def terminate(self) -> None:
                self.terminated = True
                self.returncode = -15
                released.set()

            def wait(self, timeout=None):
                return self.returncode

            def kill(self) -> None:
                self.returncode = -9
                released.set()

        process = HangingProcess()
        started = time.monotonic()
        with (
            patch("localharness.search.shutil.which", return_value="/tools/rg"),
            patch("localharness.search.subprocess.Popen", return_value=process),
        ):
            matches = _content_matches(self.root, ["never"], timeout_seconds=0.01)
        self.assertEqual(matches, {})
        self.assertTrue(process.terminated)
        self.assertLess(time.monotonic() - started, 0.5)

    def test_readonly_subprocess_normalizes_portable_failures(self) -> None:
        timeout = subprocess.TimeoutExpired(
            ["tool.exe", "scan"], 2, output=b"partial\xff", stderr=b"timed out"
        )
        with patch("localharness.core.subprocess.run", side_effect=timeout) as mocked:
            result = run_readonly(["tool.exe", "scan"], self.root, timeout=2)
        self.assertEqual(result.returncode, 124)
        self.assertEqual(result.stdout, "partial�")
        self.assertEqual(result.stderr, "timed out")
        self.assertEqual(mocked.call_args.kwargs["cwd"], self.root)
        self.assertNotIn("shell", mocked.call_args.kwargs)

        with patch(
            "localharness.core.subprocess.run",
            side_effect=OSError("The system cannot find the file specified"),
        ):
            missing = run_readonly(["missing.exe"], self.root)
        self.assertEqual(missing.returncode, 127)
        self.assertIn("cannot find", missing.stderr)

    def test_benchmark_reports_signal_ablations_without_reranking_context(self) -> None:
        self.initialize()
        with patch(
            "localharness.context.rank",
            side_effect=AssertionError("context must reuse benchmark ranking"),
        ), patch(
            "localharness.search._content_matches",
            return_value={
                "src/auth/session.py": [(11, 'raise SessionExpired("session expired")')]
            },
        ):
            metrics = benchmark(self.root, load_config(self.root), "expired session")
        contributions = metrics["ranking_signal_contributions"]
        ablations = metrics["ranking_signal_ablations"]
        self.assertIn("content", contributions)
        self.assertIn("content", ablations)
        self.assertIn("baseline_overlap", ablations["content"])
        self.assertTrue(ablations["content"]["top_files"])

    def test_benchmark_measures_expected_ranking_quality(self) -> None:
        self.initialize()
        metrics = benchmark(
            self.root,
            load_config(self.root),
            "expired session",
            expected_files=(
                "src/auth/session.py",
                "tests/test_session.py",
                "missing.py",
            ),
            expected_symbols=("SessionExpired", "validate_session", "missing"),
        )
        quality = metrics["ranking_quality"]
        self.assertEqual(quality["files"]["recall_at_limit"], 0.666667)
        self.assertEqual(quality["symbols"]["recall_at_limit"], 0.666667)
        self.assertIsNotNone(quality["files"]["ranks"]["src/auth/session.py"])
        self.assertIsNone(quality["files"]["ranks"]["missing.py"])

        output = StringIO()
        with redirect_stdout(output):
            exit_code = main(
                [
                    "--repo",
                    str(self.root),
                    "benchmark",
                    "expired session",
                    "--format",
                    "json",
                    "--expect-file",
                    "src/auth/session.py",
                    "--expect-symbol",
                    "SessionExpired",
                ]
            )
        self.assertEqual(exit_code, 0)
        cli_quality = json.loads(output.getvalue())["ranking_quality"]
        self.assertEqual(cli_quality["files"]["recall_at_limit"], 1.0)
        self.assertEqual(cli_quality["symbols"]["recall_at_limit"], 1.0)

    def test_benchmark_suite_indexes_once_and_aggregates_quality(self) -> None:
        self.initialize()
        cases_path = self.root / "benchmark-cases.json"
        with patch("localharness.benchmark.index_repository", wraps=index_repository) as indexed:
            metrics = benchmark_suite(self.root, load_config(self.root), cases_path)
        indexed.assert_called_once()
        self.assertEqual(metrics["case_count"], 2)
        self.assertEqual(metrics["cases_file"], "benchmark-cases.json")
        self.assertEqual(metrics["file_quality"]["expected"], 4)
        self.assertEqual(metrics["file_quality"]["recall_at_limit"], 1.0)
        self.assertEqual(metrics["symbol_quality"]["recall_at_limit"], 1.0)

        output = StringIO()
        with redirect_stdout(output):
            exit_code = main(
                [
                    "--repo",
                    str(self.root),
                    "benchmark-suite",
                    "benchmark-cases.json",
                    "--format",
                    "json",
                    "--min-file-recall",
                    "1.0",
                    "--min-symbol-recall",
                    "1.0",
                ]
            )
        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(output.getvalue())["case_count"], 2)

        invalid = self.root / "invalid-benchmark-cases.json"
        invalid.write_text('{"version": 2, "cases": []}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "version 1"):
            load_benchmark_cases(invalid)

        error = StringIO()
        with redirect_stderr(error):
            invalid_threshold = main(
                [
                    "--repo",
                    str(self.root),
                    "benchmark-suite",
                    "benchmark-cases.json",
                    "--min-file-recall",
                    "1.1",
                ]
            )
        self.assertEqual(invalid_threshold, 2)
        self.assertIn("between 0 and 1", error.getvalue())


if __name__ == "__main__":
    unittest.main()

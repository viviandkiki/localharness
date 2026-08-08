from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from .config import load_config
from .core import git_output
from .database import connect

SCRIPT_EXTENSIONS = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx")
COMMON_TEST_RUNNERS = ("jest", "vitest", "mocha", "ava", "node --test", "tsx --test")


@dataclass(frozen=True)
class VerificationCommand:
    name: str
    argv: tuple[str, ...]
    reason: str

    def to_dict(self) -> dict[str, object]:
        value = asdict(self)
        value["argv"] = list(self.argv)
        return value


@dataclass
class VerificationResult:
    name: str
    argv: list[str]
    exit_code: int
    duration_ms: int
    output: str
    timed_out: bool = False

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _changed_paths(root: Path) -> list[str]:
    paths = git_output(root, ["diff", "--name-only", "HEAD"]).splitlines()
    untracked = git_output(root, ["ls-files", "--others", "--exclude-standard"]).splitlines()
    return list(dict.fromkeys([*paths, *untracked]))


def _targeted_python_tests(root: Path) -> list[str]:
    test_root = root / "tests"
    if not test_root.is_dir():
        return []
    targets: list[str] = []
    for changed in _changed_paths(root):
        path = Path(changed)
        if path.parts and path.parts[0] == "tests" and path.suffix == ".py":
            targets.append(changed)
            continue
        if path.suffix == ".py":
            candidate = test_root / f"test_{path.stem}.py"
            if candidate.exists():
                targets.append(candidate.relative_to(root).as_posix())
    return list(dict.fromkeys(targets))


def _package_scripts(root: Path) -> dict[str, str]:
    package = root / "package.json"
    if not package.exists():
        return {}
    try:
        value = json.loads(package.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    scripts = value.get("scripts", {})
    return scripts if isinstance(scripts, dict) else {}


def _is_script_test(path: Path) -> bool:
    lowered_parts = {part.lower() for part in path.parts}
    stem = path.stem.lower()
    return (
        "tests" in lowered_parts
        or "test" in lowered_parts
        or "__tests__" in lowered_parts
        or stem.endswith(".test")
        or stem.endswith(".spec")
    )


def _targeted_script_tests(root: Path) -> list[str]:
    targets: list[str] = []
    for changed in _changed_paths(root):
        source = Path(changed)
        if source.suffix.lower() not in SCRIPT_EXTENSIONS or source.name.endswith(".d.ts"):
            continue
        if _is_script_test(source) and (root / source).is_file():
            targets.append(source.as_posix())
            continue
        candidates: list[Path] = []
        for extension in SCRIPT_EXTENSIONS:
            candidates.extend(
                [
                    source.with_name(f"{source.stem}.test{extension}"),
                    source.with_name(f"{source.stem}.spec{extension}"),
                    source.parent / "__tests__" / f"{source.stem}{extension}",
                    source.parent / "__tests__" / f"{source.stem}.test{extension}",
                ]
            )
            if source.parts and source.parts[0] in {"src", "lib", "app"}:
                relative = Path(*source.parts[1:])
                candidates.extend(
                    [
                        Path("tests") / relative.parent / f"{source.stem}.test{extension}",
                        Path("tests") / relative.parent / f"{source.stem}.spec{extension}",
                    ]
                )
        targets.extend(
            candidate.as_posix() for candidate in candidates if (root / candidate).is_file()
        )
    return list(dict.fromkeys(targets))


def _package_manager(root: Path) -> str | None:
    if (root / "pnpm-lock.yaml").exists() and shutil.which("pnpm"):
        return "pnpm"
    if (root / "yarn.lock").exists() and shutil.which("yarn"):
        return "yarn"
    return "npm" if shutil.which("npm") else None


def _has_unittest_suite(root: Path) -> bool:
    test_root = root / "tests"
    if not test_root.is_dir():
        return False
    for path in test_root.rglob("test*.py"):
        try:
            with path.open(encoding="utf-8") as stream:
                sample = stream.read(65_536)
        except (OSError, UnicodeDecodeError):
            continue
        if "unittest.TestCase" in sample or "from unittest" in sample or "import unittest" in sample:
            return True
    return False


def _has_python_test_files(root: Path) -> bool:
    test_root = root / "tests"
    if not test_root.is_dir():
        return False
    return next(test_root.rglob("test*.py"), None) is not None


def detect_commands(root: Path) -> list[VerificationCommand]:
    config = load_config(root)
    commands = [
        VerificationCommand(command.name, command.argv, command.reason)
        for command in config.verify_commands
    ]
    has_python = (
        (root / "pyproject.toml").exists()
        or (root / "setup.py").exists()
        or _has_python_test_files(root)
    )
    if has_python:
        pyproject = root / "pyproject.toml"
        try:
            pyproject_text = pyproject.read_text(errors="ignore") if pyproject.exists() else ""
        except OSError:
            pyproject_text = ""
        targets = _targeted_python_tests(root)
        if importlib.util.find_spec("pytest") is not None and (root / "tests").is_dir():
            argv = (sys.executable, "-m", "pytest", *(targets or ["tests"]))
            reason = "changed-file targeted pytest" if targets else "Python tests detected"
            commands.append(VerificationCommand("pytest", argv, reason))
        elif _has_unittest_suite(root):
            commands.append(
                VerificationCommand(
                    "unittest",
                    (sys.executable, "-m", "unittest", "discover", "-s", "tests"),
                    "Python tests detected; pytest unavailable",
                )
            )
        if shutil.which("ruff") and (
            (root / "ruff.toml").exists() or "ruff" in pyproject_text
        ):
            commands.append(VerificationCommand("ruff", ("ruff", "check", "."), "ruff configuration detected"))
        if shutil.which("mypy") and (
            (root / "mypy.ini").exists() or "mypy" in pyproject_text
        ):
            commands.append(VerificationCommand("mypy", ("mypy", "."), "mypy configuration detected"))

    scripts = _package_scripts(root)
    if scripts:
        manager = _package_manager(root)
        for name in ("test", "lint", "typecheck"):
            if name in scripts and manager:
                argv = (manager, "run", name)
                reason = f"package.json script `{name}` detected"
                script = str(scripts[name]).lower()
                if name == "test" and any(runner in script for runner in COMMON_TEST_RUNNERS):
                    targets = _targeted_script_tests(root)
                    if targets:
                        argv = (*argv, "--", *targets)
                        reason = "changed-source targeted JavaScript/TypeScript tests"
                commands.append(
                    VerificationCommand(name, argv, reason)
                )

    if (root / "Cargo.toml").exists() and shutil.which("cargo"):
        commands.append(VerificationCommand("cargo-test", ("cargo", "test"), "Rust package detected"))
        if shutil.which("cargo-clippy"):
            commands.append(VerificationCommand("cargo-clippy", ("cargo", "clippy"), "clippy available"))
    if (root / "go.mod").exists() and shutil.which("go"):
        commands.append(VerificationCommand("go-test", ("go", "test", "./..."), "Go module detected"))
    unique: list[VerificationCommand] = []
    seen: set[tuple[str, ...]] = set()
    for command in commands:
        if command.argv not in seen:
            unique.append(command)
            seen.add(command.argv)
        if len(unique) >= 4:
            break
    return unique


def run_verification(root: Path, timeout: int) -> list[VerificationResult]:
    results: list[VerificationResult] = []
    for command in detect_commands(root):
        started = time.monotonic()
        timed_out = False
        try:
            process = subprocess.run(
                command.argv,
                cwd=root,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=False,
            )
            exit_code = process.returncode
            output = process.stdout
        except subprocess.TimeoutExpired as error:
            timed_out = True
            exit_code = 124
            stdout = error.stdout.decode() if isinstance(error.stdout, bytes) else (error.stdout or "")
            output = stdout + f"\nTimed out after {timeout}s"
        except OSError as error:
            exit_code = 127
            output = f"Unable to execute {command.argv[0]}: {error}"
        duration_ms = round((time.monotonic() - started) * 1000)
        result = VerificationResult(
            command.name,
            list(command.argv),
            exit_code,
            duration_ms,
            output[-20_000:],
            timed_out,
        )
        results.append(result)
        connection = connect(root)
        try:
            with connection:
                connection.execute(
                    """INSERT INTO test_results(command, exit_code, duration_ms, output, created_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (
                        " ".join(command.argv),
                        exit_code,
                        duration_ms,
                        result.output,
                        datetime.now(UTC).isoformat(),
                    ),
                )
        finally:
            connection.close()
        if exit_code != 0:
            break
    return results

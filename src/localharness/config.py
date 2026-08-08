from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from .core import DEFAULT_IGNORES, DEFAULT_MAX_FILE_BYTES, STATE_DIR, stable_hash


@dataclass(frozen=True)
class CommandConfig:
    name: str
    argv: tuple[str, ...]
    reason: str = "configured verification command"


@dataclass(frozen=True)
class Config:
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_context_bytes: int = 50_000
    max_files: int = 8
    max_symbols: int = 16
    verify_timeout_seconds: int = 120
    verify_commands: tuple[CommandConfig, ...] = ()
    ignores: tuple[str, ...] = tuple(sorted(DEFAULT_IGNORES))

    @property
    def digest(self) -> str:
        return stable_hash(repr(self))


DEFAULT_CONFIG = """# LocalHarness v0.1 configuration
[index]
max_file_bytes = 1000000

[context]
max_bytes = 50000
max_files = 8
max_symbols = 16

[verify]
timeout_seconds = 120

# Commands are argv arrays and never pass through a shell.
# [[verify.commands]]
# name = "unit"
# argv = ["python", "-m", "unittest", "discover", "-s", "tests"]
"""


def _positive_integer(section: object, key: str, default: int) -> int:
    if not isinstance(section, dict):
        return default
    value = section.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        return max(1, value)
    return default


def _verify_commands(section: object) -> tuple[CommandConfig, ...]:
    if not isinstance(section, dict) or not isinstance(section.get("commands"), list):
        return ()
    commands: list[CommandConfig] = []
    for item in section["commands"]:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        argv = item.get("argv")
        reason = item.get("reason", "configured verification command")
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > 64
            or not isinstance(argv, list)
            or not argv
            or len(argv) > 64
            or not all(
                isinstance(argument, str) and argument and "\0" not in argument and len(argument) <= 4_096
                for argument in argv[:64]
            )
            or not isinstance(reason, str)
        ):
            continue
        commands.append(CommandConfig(name.strip(), tuple(argv[:64]), reason[:240]))
        if len(commands) >= 4:
            break
    return tuple(commands)


def load_config(root: Path) -> Config:
    path = root / STATE_DIR / "config.toml"
    if not path.exists():
        return Config()
    try:
        with path.open("rb") as stream:
            data = tomllib.load(stream)
    except (OSError, tomllib.TOMLDecodeError):
        return Config()
    index = data.get("index", {})
    context = data.get("context", {})
    verify = data.get("verify", {})
    return Config(
        max_file_bytes=_positive_integer(index, "max_file_bytes", DEFAULT_MAX_FILE_BYTES),
        max_context_bytes=_positive_integer(context, "max_bytes", 50_000),
        max_files=_positive_integer(context, "max_files", 8),
        max_symbols=_positive_integer(context, "max_symbols", 16),
        verify_timeout_seconds=_positive_integer(verify, "timeout_seconds", 120),
        verify_commands=_verify_commands(verify),
    )


def initialize(root: Path) -> tuple[Path, bool]:
    state = root / STATE_DIR
    created = not state.exists()
    (state / "cache").mkdir(parents=True, exist_ok=True)
    (state / "ledger").mkdir(parents=True, exist_ok=True)
    config = state / "config.toml"
    if not config.exists():
        config.write_text(DEFAULT_CONFIG, encoding="utf-8")
    ignore = state / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    return state, created

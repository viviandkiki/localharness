from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .core import DEFAULT_IGNORES, DEFAULT_MAX_FILE_BYTES, STATE_DIR, stable_hash


@dataclass(frozen=True)
class Config:
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_context_bytes: int = 50_000
    max_files: int = 8
    max_symbols: int = 16
    verify_timeout_seconds: int = 120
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
"""


def _integer(text: str, key: str, default: int) -> int:
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        candidate, value = (part.strip() for part in line.split("=", 1))
        if candidate == key:
            try:
                return max(1, int(value))
            except ValueError:
                return default
    return default


def load_config(root: Path) -> Config:
    path = root / STATE_DIR / "config.toml"
    if not path.exists():
        return Config()
    text = path.read_text(encoding="utf-8")
    # v0.1 deliberately supports only the shipped scalar keys. Section names
    # disambiguate future additions; current names are unique.
    return Config(
        max_file_bytes=_integer(text, "max_file_bytes", DEFAULT_MAX_FILE_BYTES),
        max_context_bytes=_integer(text, "max_bytes", 50_000),
        max_files=_integer(text, "max_files", 8),
        max_symbols=_integer(text, "max_symbols", 16),
        verify_timeout_seconds=_integer(text, "timeout_seconds", 120),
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

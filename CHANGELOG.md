# Changelog

All notable changes to LocalHarness will be documented in this file. The
format follows Keep a Changelog, and releases use semantic versioning.

## Unreleased

### Added

- Local-first CLI for incremental indexing, ranked search, bounded context,
  verification, diagnostics, statistics, and benchmarks.
- SQLite-backed hashes, symbols, imports, dependencies, context ledger, and
  run history with guarded schema migrations.
- Python AST extraction; lightweight JavaScript/TypeScript, Go, and Rust
  extraction; and an optional tree-sitter JavaScript/TypeScript extra.
- Traceback, Git, content, symbol, import, and dependency ranking signals with
  explainable score contributions and ablations.
- Labeled ranking quality metrics and bounded regression suites with CI recall
  thresholds.
- Cross-platform Python 3.11–3.14 CI, optional parser CI, and built-wheel smoke
  testing.
- Test-runner detection for manifestless repositories containing standard
  `tests/test*.py` Python suites.

### Security

- Core operations remain local and read-mostly. Verification uses argv arrays
  without shell parsing; push, deployment, credentials, and source mutation
  remain outside LocalHarness core.

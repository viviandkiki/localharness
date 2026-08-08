# Issue-ready roadmap

The repository began with only a placeholder README and MIT license. The v0.1
MVP now covers initialization, incremental indexing, symbol extraction, ranked
search, context compilation and ledgering, verification detection, persistence,
and benchmark foundations. The following items are intentionally scoped so each
can become one GitHub issue.

## Completed v0.1 foundations

- Streaming root/nested `.gitignore` evaluation with negation, anchoring, `**`,
  built-in safety excludes, and normalized POSIX matching on every platform.
- Python relative/absolute and JS/TS relative import resolution into persisted
  dependency edges with bounded ranking signals.
- Format-aware context byte fitting before ledger persistence, including very
  small cap tests.
- Safe Git timeout fallback and lexical stop-word filtering discovered through
  LocalHarness dogfooding.

## P1 — ranking and verification

1. Parse traceback/file-line references as a first-class exact ranking signal.
2. Map changed JS/TS sources to targeted test commands for common runners.
3. Add explicit user-configured verification commands with safe argv parsing.
4. Record per-signal benchmark ablations without introducing model ranking.

## P2 — language and portability

5. Add optional tree-sitter JS/TS extraction behind an extra dependency.
6. Add lightweight Go and Rust symbol/import extraction.
7. Add Windows CI for path, subprocess, SQLite locking, and command detection.
8. Add schema migration tests before changing `PRAGMA user_version`.

Optional local models and embeddings remain post-v0.1 extensions and must not
become core dependencies.

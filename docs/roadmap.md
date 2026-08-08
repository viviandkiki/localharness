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
- Exact traceback `file:line` ranking from user input and persisted failures.
- GitHub Actions coverage for Python 3.11–3.14 on Linux, Windows, and macOS.
- Changed-source targeted test selection for common JavaScript/TypeScript
  runners without repository-wide test discovery.
- Project-configured verification through bounded TOML argv arrays without
  shell parsing.
- Per-signal score contributions and bounded ranking ablations that reuse one
  repository search result.
- Lightweight Go and Rust symbol/import extraction without mandatory parser
  dependencies.
- Transactional schema migration tests that preserve existing data and reject
  unsupported future database versions without downgrading them.
- Windows-matrix portability coverage for drive-letter traceback resolution,
  subprocess failures, and repeated SQLite WAL lock handoffs.
- Optional tree-sitter JavaScript/TypeScript extraction with dependency-free
  fallback and a dedicated CI job.

## P2 — language and portability

The currently planned P2 items are complete. New language work should begin as
a measured proposal with corpus fixtures and context-reduction benchmarks.

Optional local models and embeddings remain post-v0.1 extensions and must not
become core dependencies.

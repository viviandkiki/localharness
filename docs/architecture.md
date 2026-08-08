# Architecture

LocalHarness is a synchronous, local-first CLI. It has no daemon and keeps all
repository state in `.localharness/`.

## Data flow

```text
filesystem metadata
  -> built-in + nested .gitignore filtering
  -> changed-file hashing
  -> lazy symbol/import extraction
  -> import-to-file dependency resolution
  -> SQLite index and cache
  -> lexical + dependency + traceback + Git ranking
  -> bounded code-range reads
  -> context ledger filtering
  -> text or JSON context packet
  -> local verification
  -> failure delta for the next packet
```

Each stage reduces candidates before the next, more expensive stage. Directory
walking is iterative, file hashing is chunked, database writes are transactional,
and only selected files are opened by the context compiler.

Traceback paths are resolved only against indexed files. Python
`File "...", line N` and common `path:line:column` stack entries receive a
bounded exact-reference score; the smallest indexed symbol containing that line
is promoted with the file.

## Cost levels

| Level | Mechanism | v0.1 use |
| --- | --- | --- |
| 0 | Filesystem, hashes, metadata | Always; primary incremental gate. |
| 1 | ripgrep/grep | Optional content match after indexing. |
| 2 | Git | Bounded status, diff, and recent history signals. |
| 3 | AST/parser | Python `ast`; lightweight JS/TS extraction. |
| 4 | Compiler/linter/tests | Detected and executed by `lh verify`. |
| 5 | Optional local model | Not implemented or required. |
| 6 | Cloud agent | Receives the compiled packet, outside core. |

## State and cache invariants

The SQLite schema contains `files`, `symbols`, `imports`, `dependencies`,
`tests`, `test_results`, `hashes`, `tasks`, `context_ledger`, `cache_entries`,
and measurement `runs`. Numbered migrations run in immediate transactions;
databases newer than the supported `PRAGMA user_version` are rejected without
modification.

A file analysis cache key derives from:

```text
sha256(file hash + tool version + config hash)
```

Unchanged size and nanosecond mtime avoid hashing and parsing. If metadata
changes but the content hash does not, symbol/import rows are reused. Changed
hashes replace those rows in the same transaction. A temporary SQLite table
tracks paths seen during streaming traversal, allowing deleted rows to be
removed without retaining the entire path set in application memory.

The context ledger uniqueness key is task ID, file path, file hash, start line,
and end line. Changing a file hash makes its ranges eligible again; an unchanged
range becomes delta metadata rather than repeated code. Ledger writes happen
after format-aware byte fitting, so a range removed from the final packet is not
marked as sent.

## Module boundaries

- `core.py`: paths, hashing, bounded subprocess helpers, Git reads.
- `database.py`: schema and transaction setup.
- `ignore.py`: nested Git ignore parsing and deterministic path matching.
- `indexer.py`: streaming discovery and incremental persistence.
- `symbols.py`: language detection, AST-backed Python, optional tree-sitter
  JavaScript/TypeScript, and lightweight regex/Go/Rust extraction.
- `dependencies.py`: conventional Python and relative JS/TS file resolution.
- `search.py`: deterministic signal scoring with reasons.
- `context.py`: range selection, ledger, packet assembly, byte caps.
- `verify.py`: bounded command detection and execution.
- `benchmark.py`: reproducible local measurements.
- `cli.py`: argument parsing and serialization only.

Streaming ripgrep output is consumed incrementally and guarded by a watchdog;
the search process is terminated after ten seconds instead of waiting
indefinitely on a stalled filesystem or subprocess.

Core source mutation is intentionally absent. Verification commands inherit the
user's environment and are not a security sandbox; inspect untrusted projects
with `lh verify --dry-run`.

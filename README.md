# LocalHarness

Your coding agent should not think about things your computer can already know.

LocalHarness performs repository search, indexing, symbol extraction, caching,
testing, verification, and context reduction locally before expensive AI
reasoning begins.

No GPU required. No cloud service required. Works with your coding agent.

> DON'T READ WHAT YOU CAN INDEX.
> DON'T REASON ABOUT WHAT YOU CAN COMPUTE.
> DON'T REPEAT WHAT YOU CAN CACHE.

LocalHarness is an experimental, agent-neutral CLI. Its v0.1 core uses Python's
standard library, SQLite, filesystem metadata, Git, and ripgrep when available.
It does not require a daemon, vector database, embedding model, or local LLM.

## Quick start

LocalHarness requires Python 3.11 or newer.

```console
git clone https://github.com/viviandkiki/localharness.git
cd localharness
python -m pip install -e .

cd /path/to/your/repository
lh init
lh index
lh context "Fix expired session 500 error"
lh verify
```

For AST-accurate JavaScript and TypeScript declaration ranges, install the
optional extra with `python -m pip install -e ".[treesitter]"`. Without it,
LocalHarness keeps using its dependency-free regex extractor.

`lh init` creates repository-local state under `.localharness/`. Its own
`.gitignore` keeps the database, cache, configuration, and ledger out of Git.

## Commands

| Command | Purpose |
| --- | --- |
| `lh init` | Create the local state directory, config, cache, ledger, and SQLite schema. |
| `lh index` | Incrementally hash changed files and refresh symbols/imports. |
| `lh status` | Report initialization, index, and working-tree state. |
| `lh search "query"` | Rank files and symbols with explicit scoring reasons. |
| `lh context "task"` | Compile a bounded task packet from top-ranked ranges. |
| `lh verify` | Detect and run available test/lint/typecheck commands. |
| `lh stats` | Report persisted index, symbol, task, ledger, and cache counts. |
| `lh doctor` | Check Python, SQLite, Git, optional ripgrep, and local state. |
| `lh benchmark` | Measure indexing, memory, cache behavior, and context reduction. |
| `lh benchmark-suite cases.json` | Evaluate labeled ranking cases after one index. |

Machine-readable output is available on indexing, search, context, verify, and
benchmark commands:

```console
lh search "session expiry" --format json
lh context "Fix expired session" --format json \
  --max-bytes 50000 --max-files 8 --max-symbols 16
lh verify --dry-run --format json
```

Global `--repo PATH` may be used before the command when invoking LocalHarness
outside the target repository.

## What happens locally

1. A streaming directory walk applies built-in safety excludes plus root and
   nested `.gitignore` rules, including negation, anchoring, and `**` patterns.
2. Size and nanosecond mtime are compared with SQLite metadata.
3. Only changed candidates are hashed; only new hashes are parsed again.
4. Python symbols use the standard `ast` module. JavaScript and TypeScript use
   tree-sitter when the optional extra is installed, otherwise the lightweight
   regex extractor. Go and Rust remain dependency-free lightweight extractors.
5. Resolvable Python and JS/TS imports become file dependency edges.
6. Search combines filename, path, symbol, import, dependency, content,
   traceback `file:line`, recent Git, and current-diff signals. Exact traceback
   references receive the strongest score and every score includes reasons.
7. Context compilation opens only top-ranked files and emits bounded code
   ranges, failure data, relevant history, and diff.
8. After final format-aware byte fitting, the context ledger records only ranges
   that remain in the packet. An unchanged range is listed as already seen.

The standard ignore set includes `.git`, `.localharness`, `node_modules`,
`.venv`, `dist`, `build`, `target`, coverage data, and common tool caches.
Files larger than 1 MB and probable binary files are skipped by default.

## Verification

`lh verify` detects configuration that already exists; it never installs a
dependency. It supports pytest/unittest, ruff, mypy, package scripts through
npm/pnpm/yarn, Cargo tests and clippy, and Go tests. At most four commands are
selected. For Python, changed tests or matching `test_<module>.py` files are
preferred before the test directory fallback. For Jest, Vitest, Mocha, AVA, and
Node test scripts, changed JS/TS sources are mapped to existing co-located,
`__tests__`, or `tests/` candidates without scanning every test. Execution stops
after the first failure and stores a bounded log for the next context packet.

Inspect detection without executing anything:

```console
lh verify --dry-run
```

Project-specific commands can be added to `.localharness/config.toml` as argv
arrays. They run before auto-detected commands and never pass through a shell:

```toml
[[verify.commands]]
name = "focused"
argv = ["python", "-m", "pytest", "tests/test_session.py"]
reason = "project-specific focused tests"
```

At most four unique configured and detected commands are executed.

## Benchmarking

LocalHarness reports measurements, not marketing estimates. Run:

```console
lh benchmark "your representative task" --format json
```

The context reduction ratio is computed as:

```text
1 - (LocalHarness context bytes / naive indexed candidate bytes)
```

The naive baseline is intentionally transparent: the combined size of indexed
non-binary files. Results depend on the repository, task wording, configured
caps, Git state, warm filesystem cache, and hardware. See
[docs/benchmarking.md](docs/benchmarking.md) for a reproducible protocol.

Benchmark JSON also reports score contributions per ranking signal and a local
ablation for each signal: the top files after subtracting that signal,
baseline overlap, and changed positions. The same bounded ranking result is
reused for context compilation instead of searching the repository twice.
Labeled runs can repeat `--expect-file` and `--expect-symbol` to report ranks,
recall at the configured context limits, and mean reciprocal rank.

## Current limitations

- Python has AST-accurate symbol end ranges by default. JavaScript/TypeScript
  gain accurate declaration ranges with the optional tree-sitter extra.
- Regex fallback extraction and Go/Rust extraction are intentionally
  incomplete. Go and Rust symbols currently use declaration-line ranges.
- Global Git excludes and `.git/info/exclude` are not imported. Escaped trailing
  whitespace in `.gitignore` patterns is not fully emulated.
- Dependency resolution covers conventional Python roots/`src` layouts and
  relative JS/TS imports; aliases, workspace packages, and dynamic imports are
  not resolved. Go and Rust imports are indexed for search but do not yet
  become file dependency edges.
- Targeted verification remains conservative for Go, Rust, and custom JS/TS
  runners.
- Context ranking is lexical and deterministic; no semantic embeddings are used.
- Very small context byte caps may reduce the packet to task metadata only.
- CI covers Python 3.11–3.14 on Linux, Windows, and macOS, but large-repository
  performance regression thresholds are not yet enforced.

## Project docs

- [Architecture](docs/architecture.md)
- [Philosophy](docs/philosophy.md)
- [Benchmarking](docs/benchmarking.md)
- [Releasing](docs/releasing.md)
- [Changelog](CHANGELOG.md)
- [Issue-ready roadmap](docs/roadmap.md)
- [Contributing](CONTRIBUTING.md)
- [Security](SECURITY.md)

LocalHarness core is read-mostly. Initialization writes only `.localharness/`,
and verification runs commands already declared by the repository. It does not
edit source, install dependencies, push, deploy, or access credentials.

## License

MIT © 2026 Koki Ogino. See [LICENSE](LICENSE).

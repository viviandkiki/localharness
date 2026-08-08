# Benchmarking

LocalHarness benchmarks answer a narrow question: how much indexed candidate
material survives into a task-specific context packet, and what did the local
computation cost?

## Reproducible protocol

1. Record the repository commit, dirty state, OS, Python version, CPU, and RAM.
2. Install LocalHarness without optional services or models.
3. Run `lh init` and choose a representative task stated before measurement.
4. Run `lh benchmark "task" --format json`.
5. Repeat on a cold checkout if measuring first-index cost. Report warm and
   incremental runs separately.
6. Preserve raw JSON alongside any published summary.

The command performs an index, an immediate incremental index, and a context
compilation with ledger recording disabled. Python `tracemalloc` reports peak
Python allocation; it is not total process RSS.

## Metrics

- `repository_files`: indexed non-binary files under the configured size cap.
- `repository_bytes`: their combined byte size.
- `candidate_context_bytes`: v0.1 naive baseline, equal to repository bytes.
- `localharness_context_bytes`: serialized bounded text packet size.
- `context_reduction_ratio`: `1 - context / candidate`.
- `files_considered`: files visited by the index walk.
- `files_selected` and `symbols_selected`: survivors after ranking and caps.
- `index_time_ms` and `incremental_index_time_ms`: wall-clock durations.
- `peak_memory_bytes`: peak traced Python allocation during the command.
- `cache_hits` and `cache_misses`: file-analysis reuse in the incremental run.
- `test_time_ms`: latest persisted verification-command duration, or null when
  verification has not run.
- `ranking_signal_contributions`: summed score contribution by signal among the
  selected baseline files.
- `ranking_signal_ablations`: bounded counterfactual top files, baseline overlap,
  and changed positions after subtracting one signal's contribution.

A negative reduction ratio is possible for a tiny repository because packet
metadata can exceed source bytes. Do not clamp, hide, or generalize that result.

## Interpretation rules

Never publish a universal reduction percentage from one repository. Compare
the same commit and task when evaluating code changes. Report configured caps,
whether ripgrep was installed, and whether the filesystem cache was warm.
Context bytes are a reproducible transport proxy, not a tokenizer-specific
token count or a claim about model quality.

For a labeled task, repeat `--expect-file` and `--expect-symbol` to measure
whether known-relevant targets survive the configured context limits:

```console
lh benchmark "fix expired session" --format json \
  --expect-file src/auth/session.py \
  --expect-file tests/test_session.py \
  --expect-symbol validate_session
```

The `ranking_quality` object reports one-based ranks, recall at the configured
file/symbol limits, and mean reciprocal rank across expected targets. Missing
targets have a null rank and contribute zero to both quality metrics. Empty
expectation lists produce null metrics rather than implying perfect quality.

For regression suites, store up to 100 labeled cases in a JSON file and run one
index followed by bounded ranking for each case:

```json
{
  "version": 1,
  "cases": [
    {
      "name": "expired session",
      "task": "fix expired session error",
      "expected_files": ["src/auth/session.py", "tests/test_session.py"],
      "expected_symbols": ["SessionExpired", "validate_session"]
    }
  ]
}
```

```console
lh benchmark-suite benchmarks/cases.json \
  --min-file-recall 1.0 \
  --min-symbol-recall 1.0 \
  --format json
```

Suite files are capped at 1 MB. The output includes per-case ranks and
micro-averaged file/symbol recall and reciprocal rank across all labeled
targets. This makes ranking changes reviewable without repeatedly indexing the
repository.

Optional recall thresholds make the command exit with status 1 when a ranking
change drops known-relevant targets outside the configured context limits.

Ablations reuse one ranking result and do not rerun repository search. They
measure score sensitivity within the bounded candidate set, not causal model
quality or recall outside that set.

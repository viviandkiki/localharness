# Contributing to LocalHarness

Thank you for helping coding agents consume less context. Keep changes small,
deterministic, measurable, and usable without network access or special
hardware.

## Development setup

```console
python -m venv .venv
. .venv/bin/activate
python -m pip install -e .
python -m unittest discover -s tests -v
```

Before opening a pull request:

1. Add or update a focused test.
2. Run the unit suite and `lh verify`.
3. Run `lh benchmark` when changing indexing, ranking, context, or caching.
   Ranking changes must also pass `lh benchmark-suite benchmarks/cases.json`.
4. Document measured tradeoffs; do not claim unmeasured token savings.
5. Avoid mandatory services, model runtimes, embeddings, or heavy parsers.

Use feature branches and concise commits. Explain the problem, design choice,
tests, memory impact, and compatibility impact in the pull request. By
contributing, you agree that your contribution is licensed under the MIT
License.

---
name: localharness
description: Use LocalHarness before broad repository exploration to index locally, compile task-specific code context, avoid rereading unchanged ranges, and verify coding-agent edits.
---

# LocalHarness

1. Run `lh status`.
2. Run `lh init` if uninitialized, then `lh index`; otherwise index after repository changes.
3. Run `lh context "<user task>"` and inspect high-score files, symbols, and ranges first.
4. Avoid broad scans or rereading unchanged code unless the packet is insufficient.
5. After edits, run `lh verify`.
6. On failure, rerun `lh context "<same task>"` with the same `--task-id` when one was set; use the new failure and delta context.

Keep repository analysis in the CLI, not in this skill.

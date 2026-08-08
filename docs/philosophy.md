# Philosophy

## Index first. Compute locally. Reason last.

Coding agents are valuable where judgment is needed. File discovery, hashing,
exact search, Git inspection, parser output, and test results are facts a local
computer can establish more cheaply and reproducibly. LocalHarness computes
those facts first and asks an agent to reason only over the surviving evidence.

The competitive advantage is not a model. It is the mechanism deciding what a
model never needs to receive.

## Low-spec is the baseline

The target is an ordinary machine with two CPU cores, 4 GB RAM, no GPU, no
local model, no always-running service, no vector database, and no required
network connection. Fast developer hardware may improve latency but must not
become an architectural assumption.

This means streaming instead of repository-wide in-memory documents, SQLite
instead of a service, bounded subprocesses instead of autonomous orchestration,
incremental hashes instead of repeated parsing, and optional enhancements
instead of mandatory model infrastructure.

## Evidence over opacity

Every ranking signal should be inspectable. Benchmarks must state their
baseline and environment. Verification should report the exact command and
exit status. A cache hit must have a deterministic key. LocalHarness should be
boring in the best systems-programming sense: observable, bounded, and easy to
replace piece by piece.

## Agent-neutral by design

Codex, Claude Code, Cursor, OpenCode, Aider, and future agents should consume
the same CLI output. Integrations teach an agent only the short invocation
workflow. Repository analysis, caching, and ranking belong in normal programs,
not copied prompt instructions.

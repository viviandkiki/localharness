from __future__ import annotations

import json
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path

from .config import Config
from .context import compile_context, render_context
from .database import connect
from .indexer import index_repository


def benchmark(root: Path, config: Config, task: str) -> dict[str, object]:
    tracemalloc.start()
    first = index_repository(root, config)
    _, peak_first = tracemalloc.get_traced_memory()
    tracemalloc.reset_peak()
    second = index_repository(root, config)
    _, peak_second = tracemalloc.get_traced_memory()
    packet = compile_context(
        root,
        task,
        task_id="benchmark",
        max_files=config.max_files,
        max_symbols=config.max_symbols,
        max_bytes=config.max_context_bytes,
        output_format="text",
        record_ledger=False,
    )
    rendered = render_context(packet, "text", config.max_context_bytes)
    _, peak_total = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    connection = connect(root)
    try:
        row = connection.execute(
            "SELECT COUNT(*) AS files, COALESCE(SUM(size), 0) AS bytes FROM files"
        ).fetchone()
        symbols = connection.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
        latest_test = connection.execute(
            "SELECT duration_ms FROM test_results ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        connection.close()
    naive_bytes = int(row["bytes"])
    context_bytes = len(rendered.encode("utf-8"))
    reduction = 1 - (context_bytes / naive_bytes) if naive_bytes else 0.0
    metrics: dict[str, object] = {
        "repository_files": row["files"],
        "repository_bytes": naive_bytes,
        "candidate_context_bytes": naive_bytes,
        "localharness_context_bytes": context_bytes,
        "context_reduction_ratio": round(reduction, 6),
        "files_considered": first.files_considered,
        "files_selected": len(packet.get("top_relevant_files", [])),
        "symbols_indexed": symbols,
        "symbols_selected": len(packet.get("top_relevant_symbols", [])),
        "index_time_ms": first.duration_ms,
        "incremental_index_time_ms": second.duration_ms,
        "peak_memory_bytes": max(peak_first, peak_second, peak_total),
        "cache_hits": second.cache_hits,
        "cache_misses": second.cache_misses,
        "test_time_ms": latest_test["duration_ms"] if latest_test else None,
        "task": task,
    }
    connection = connect(root)
    try:
        with connection:
            connection.execute(
                "INSERT INTO runs(kind, metrics_json, created_at) VALUES ('benchmark', ?, ?)",
                (json.dumps(metrics, sort_keys=True), datetime.now(UTC).isoformat()),
            )
    finally:
        connection.close()
    return metrics

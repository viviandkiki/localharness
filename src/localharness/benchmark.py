from __future__ import annotations

import json
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path

from .config import Config
from .context import compile_context, render_context
from .database import connect
from .indexer import index_repository
from .search import FileMatch, SymbolMatch, rank


def _signal_ablations(
    candidates: list[FileMatch], limit: int
) -> tuple[dict[str, float], dict[str, dict[str, object]]]:
    baseline = [item.path for item in candidates[:limit]]
    contributions: dict[str, float] = {}
    for item in candidates[:limit]:
        for signal, score in item.contributions.items():
            contributions[signal] = contributions.get(signal, 0.0) + score
    signals = sorted({signal for item in candidates for signal in item.contributions})
    ablations: dict[str, dict[str, object]] = {}
    for signal in signals:
        ranked = sorted(
            candidates,
            key=lambda item: (-(item.score - item.contributions.get(signal, 0.0)), item.path),
        )
        selected = [item.path for item in ranked[:limit]]
        ablations[signal] = {
            "top_files": selected,
            "baseline_overlap": len(set(baseline) & set(selected)),
            "changed_positions": sum(
                left != right for left, right in zip(baseline, selected, strict=False)
            ),
        }
    return (
        {key: round(value, 6) for key, value in sorted(contributions.items())},
        ablations,
    )


def _expected_ranking_quality(
    file_matches: list[FileMatch],
    symbol_matches: list[SymbolMatch],
    expected_files: tuple[str, ...],
    expected_symbols: tuple[str, ...],
    file_limit: int,
    symbol_limit: int,
) -> dict[str, object]:
    def summarize(
        actual: list[str], expected: tuple[str, ...], selected_limit: int
    ) -> dict[str, object]:
        unique_expected = list(dict.fromkeys(expected))
        positions: dict[str, int] = {}
        for position, value in enumerate(actual, start=1):
            positions.setdefault(value, position)
        ranks = {value: positions.get(value) for value in unique_expected}
        if not unique_expected:
            return {
                "expected": [],
                "ranks": {},
                "recall_at_limit": None,
                "mean_reciprocal_rank": None,
            }
        recall = sum(
            rank is not None and rank <= selected_limit for rank in ranks.values()
        ) / len(unique_expected)
        reciprocal_rank = sum(
            1 / rank if rank is not None else 0.0 for rank in ranks.values()
        ) / len(unique_expected)
        return {
            "expected": unique_expected,
            "ranks": ranks,
            "recall_at_limit": round(recall, 6),
            "mean_reciprocal_rank": round(reciprocal_rank, 6),
        }

    return {
        "file_limit": file_limit,
        "symbol_limit": symbol_limit,
        "files": summarize(
            [item.path for item in file_matches], expected_files, file_limit
        ),
        "symbols": summarize(
            [item.name for item in symbol_matches], expected_symbols, symbol_limit
        ),
    }


def benchmark(
    root: Path,
    config: Config,
    task: str,
    expected_files: tuple[str, ...] = (),
    expected_symbols: tuple[str, ...] = (),
) -> dict[str, object]:
    tracemalloc.start()
    first = index_repository(root, config)
    _, peak_first = tracemalloc.get_traced_memory()
    tracemalloc.reset_peak()
    second = index_repository(root, config)
    _, peak_second = tracemalloc.get_traced_memory()
    ranking = rank(
        root,
        task,
        limit=max(50, config.max_files * 10, config.max_symbols),
    )
    packet = compile_context(
        root,
        task,
        task_id="benchmark",
        max_files=config.max_files,
        max_symbols=config.max_symbols,
        max_bytes=config.max_context_bytes,
        output_format="text",
        record_ledger=False,
        ranked_results=ranking,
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
    signal_contributions, signal_ablations = _signal_ablations(
        ranking[0], config.max_files
    )
    ranking_quality = _expected_ranking_quality(
        ranking[0],
        ranking[1],
        expected_files,
        expected_symbols,
        config.max_files,
        config.max_symbols,
    )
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
        "ranking_signal_contributions": signal_contributions,
        "ranking_signal_ablations": signal_ablations,
        "ranking_quality": ranking_quality,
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

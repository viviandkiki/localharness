from __future__ import annotations

import json
import tracemalloc
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

from .config import Config
from .context import compile_context, render_context
from .database import connect
from .indexer import index_repository
from .search import FileMatch, SymbolMatch, rank

MAX_SUITE_BYTES = 1_000_000
MAX_SUITE_CASES = 100


@dataclass(frozen=True)
class BenchmarkCase:
    name: str
    task: str
    expected_files: tuple[str, ...]
    expected_symbols: tuple[str, ...]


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


def _record_run(root: Path, kind: str, metrics: dict[str, object]) -> None:
    connection = connect(root)
    try:
        with connection:
            connection.execute(
                "INSERT INTO runs(kind, metrics_json, created_at) VALUES (?, ?, ?)",
                (kind, json.dumps(metrics, sort_keys=True), datetime.now(UTC).isoformat()),
            )
    finally:
        connection.close()


def load_benchmark_cases(path: Path) -> list[BenchmarkCase]:
    if path.stat().st_size > MAX_SUITE_BYTES:
        raise ValueError(f"benchmark suite exceeds {MAX_SUITE_BYTES} bytes")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise ValueError("benchmark suite must be an object with version 1")
    cases = raw.get("cases")
    if not isinstance(cases, list) or not cases or len(cases) > MAX_SUITE_CASES:
        raise ValueError(f"benchmark suite must contain 1..{MAX_SUITE_CASES} cases")

    def strings(value: object, field: str) -> tuple[str, ...]:
        if not isinstance(value, list) or len(value) > 100:
            raise ValueError(f"{field} must be a list with at most 100 entries")
        if any(not isinstance(item, str) or not item.strip() for item in value):
            raise ValueError(f"{field} entries must be non-empty strings")
        cleaned = [item.strip() for item in value]
        if field == "expected_files":
            cleaned = [item.replace("\\", "/").removeprefix("./") for item in cleaned]
        return tuple(dict.fromkeys(cleaned))

    parsed: list[BenchmarkCase] = []
    for index, item in enumerate(cases, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"benchmark case {index} must be an object")
        task = item.get("task")
        name = item.get("name", f"case-{index}")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"benchmark case {index} name must be a non-empty string")
        if not isinstance(task, str) or not task.strip():
            raise ValueError(f"benchmark case {index} task must be a non-empty string")
        parsed.append(
            BenchmarkCase(
                name.strip(),
                task.strip(),
                strings(item.get("expected_files", []), "expected_files"),
                strings(item.get("expected_symbols", []), "expected_symbols"),
            )
        )
    return parsed


def benchmark_suite(root: Path, config: Config, cases_path: Path) -> dict[str, object]:
    started = perf_counter()
    cases = load_benchmark_cases(cases_path)
    index_metrics = index_repository(root, config)
    candidate_limit = max(50, config.max_files * 10, config.max_symbols)
    results: list[dict[str, object]] = []
    file_ranks: list[int | None] = []
    symbol_ranks: list[int | None] = []
    for case in cases:
        file_matches, symbol_matches = rank(root, case.task, limit=candidate_limit)
        quality = _expected_ranking_quality(
            file_matches,
            symbol_matches,
            case.expected_files,
            case.expected_symbols,
            config.max_files,
            config.max_symbols,
        )
        file_ranks.extend(quality["files"]["ranks"].values())
        symbol_ranks.extend(quality["symbols"]["ranks"].values())
        results.append(
            {
                "name": case.name,
                "task": case.task,
                "ranking_quality": quality,
            }
        )

    def aggregate(ranks: list[int | None], limit: int) -> dict[str, object]:
        if not ranks:
            return {
                "expected": 0,
                "recall_at_limit": None,
                "mean_reciprocal_rank": None,
            }
        return {
            "expected": len(ranks),
            "recall_at_limit": round(
                sum(rank is not None and rank <= limit for rank in ranks) / len(ranks), 6
            ),
            "mean_reciprocal_rank": round(
                sum(1 / rank if rank is not None else 0.0 for rank in ranks) / len(ranks),
                6,
            ),
        }

    try:
        cases_label = cases_path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        cases_label = str(cases_path.resolve())
    metrics: dict[str, object] = {
        "cases_file": cases_label,
        "cases": results,
        "case_count": len(results),
        "file_quality": aggregate(file_ranks, config.max_files),
        "symbol_quality": aggregate(symbol_ranks, config.max_symbols),
        "index_time_ms": index_metrics.duration_ms,
        "cache_hits": index_metrics.cache_hits,
        "cache_misses": index_metrics.cache_misses,
        "duration_ms": int((perf_counter() - started) * 1000),
    }
    _record_run(root, "benchmark_suite", metrics)
    return metrics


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
    _record_run(root, "benchmark", metrics)
    return metrics

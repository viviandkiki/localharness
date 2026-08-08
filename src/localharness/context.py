from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

from .core import DEFAULT_IGNORES, git_output, stable_hash
from .database import connect
from .search import FileMatch, SymbolMatch, rank


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _summary(connection) -> dict[str, object]:
    row = connection.execute(
        "SELECT COUNT(*) AS count, COALESCE(SUM(size), 0) AS bytes FROM files"
    ).fetchone()
    languages = {
        item["language"]: item["count"]
        for item in connection.execute(
            "SELECT language, COUNT(*) AS count FROM files GROUP BY language ORDER BY count DESC"
        )
    }
    return {"files": row["count"], "bytes": row["bytes"], "languages": languages}


def _read_range(path: Path, start: int, end: int) -> str:
    selected: list[str] = []
    try:
        with path.open(encoding="utf-8") as stream:
            for number, line in enumerate(stream, start=1):
                if number > end:
                    break
                if number >= start:
                    selected.append(f"{number:>6} | {line.rstrip()}")
    except (OSError, UnicodeDecodeError):
        return ""
    return "\n".join(selected)


def _candidate_range(file_match: FileMatch, symbols: list[SymbolMatch]) -> tuple[int, int]:
    related = [symbol for symbol in symbols if symbol.file_path == file_match.path]
    if related:
        symbol = related[0]
        return max(1, symbol.start_line - 3), min(symbol.end_line + 3, symbol.start_line + 120)
    if file_match.matched_lines:
        line = file_match.matched_lines[0][0]
        return max(1, line - 5), line + 8
    return 1, 80


def _traceback_excerpt(output: str) -> str:
    marker = output.rfind("Traceback (most recent call last):")
    if marker >= 0:
        return output[marker:][-4_000:]
    return ""


def _already_seen(connection, task_id: str, path: str, digest: str, start: int, end: int) -> bool:
    return (
        connection.execute(
            """SELECT 1 FROM context_ledger
               WHERE task_id=? AND file_path=? AND file_hash=?
                 AND start_line=? AND end_line=?""",
            (task_id, path, digest, start, end),
        ).fetchone()
        is not None
    )


def compile_context(
    root: Path,
    task: str,
    *,
    task_id: str | None = None,
    max_files: int = 8,
    max_symbols: int = 16,
    max_bytes: int = 50_000,
    output_format: str = "text",
    record_ledger: bool = True,
    ranked_results: tuple[list[FileMatch], list[SymbolMatch]] | None = None,
) -> dict[str, object]:
    identifier = task_id or stable_hash(task.strip().lower())[:16]
    connection = connect(root)
    try:
        latest_result = connection.execute(
            """SELECT command, exit_code, output, created_at FROM test_results
               ORDER BY id DESC LIMIT 1"""
        ).fetchone()
        failure = latest_result if latest_result and latest_result["exit_code"] != 0 else None
    finally:
        connection.close()
    diagnostic_text = str(failure["output"]) if failure else ""
    if ranked_results is None:
        file_matches, symbol_matches = rank(
            root,
            task,
            limit=max(max_files * 2, max_symbols),
            diagnostic_text=diagnostic_text,
        )
    else:
        file_matches, symbol_matches = ranked_results
    selected_files = file_matches[:max_files]
    selected_symbols = symbol_matches[:max_symbols]
    connection = connect(root)
    now = _now()
    ledger_candidates: dict[tuple[str, int, int], str] = {}
    try:
        with connection:
            connection.execute(
                """INSERT INTO tasks(id, prompt, created_at, updated_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET prompt=excluded.prompt, updated_at=excluded.updated_at""",
                (identifier, task, now, now),
            )
            summary = _summary(connection)
            code_ranges: list[dict[str, object]] = []
            already_seen: list[dict[str, object]] = []
            # Keep headroom for metadata, git data, and JSON/text framing.
            code_budget = max(0, max_bytes - 8_000)
            used = 0
            for match in selected_files:
                row = connection.execute(
                    "SELECT sha256 FROM files WHERE path=?", (match.path,)
                ).fetchone()
                if not row:
                    continue
                start, end = _candidate_range(match, selected_symbols)
                if record_ledger and _already_seen(
                    connection, identifier, match.path, row["sha256"], start, end
                ):
                    already_seen.append(
                        {"path": match.path, "sha256": row["sha256"], "start_line": start, "end_line": end}
                    )
                    continue
                code = _read_range(root / match.path, start, end)
                encoded_size = len(code.encode("utf-8"))
                if not code or used + encoded_size > code_budget:
                    continue
                code_ranges.append(
                    {"path": match.path, "start_line": start, "end_line": end, "code": code}
                )
                used += encoded_size
                if record_ledger:
                    ledger_candidates[(match.path, start, end)] = row["sha256"]

    finally:
        connection.close()

    paths = [item.path for item in selected_files]
    history_args = ["log", "-3", "--oneline"]
    if paths:
        history_args.extend(["--", *paths])
    recent = git_output(root, history_args)
    diff = git_output(root, ["diff", "--", *paths]) if paths else git_output(root, ["diff"])
    failure_value = dict(failure) if failure else None
    packet: dict[str, object] = {
        "task": {"id": identifier, "prompt": task},
        "repository_summary": summary,
        "top_relevant_files": [item.to_dict() for item in selected_files],
        "top_relevant_symbols": [item.to_dict() for item in selected_symbols],
        "relevant_code_ranges": code_ranges,
        "failing_tests": failure_value,
        "traceback": _traceback_excerpt(str(failure_value["output"])) if failure_value else "",
        "recent_related_git_change": recent[:4_000],
        "current_diff": diff[:8_000],
        "already_seen_context": already_seen,
        "excluded_paths": sorted(DEFAULT_IGNORES),
        "truncated": False,
    }
    fitted = _fit_packet(packet, max_bytes, output_format)
    if record_ledger and fitted.get("relevant_code_ranges"):
        connection = connect(root)
        try:
            with connection:
                for item in fitted["relevant_code_ranges"]:
                    key = (item["path"], item["start_line"], item["end_line"])
                    digest = ledger_candidates.get(key)
                    if digest:
                        connection.execute(
                            """INSERT OR IGNORE INTO context_ledger
                               (task_id, file_path, file_hash, start_line, end_line, created_at)
                               VALUES (?, ?, ?, ?, ?, ?)""",
                            (identifier, item["path"], digest, item["start_line"], item["end_line"], now),
                        )
        finally:
            connection.close()
    return fitted


def _packet_size(packet: dict[str, object], output_format: str) -> int:
    if output_format == "json":
        value = json.dumps(
            packet, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
    else:
        value = _render_text(packet)
    return len(value.encode("utf-8"))


def _fit_packet(
    packet: dict[str, object], max_bytes: int, output_format: str
) -> dict[str, object]:
    fitted = copy.deepcopy(packet)
    if _packet_size(fitted, output_format) <= max_bytes:
        return fitted
    fitted["truncated"] = True
    for key in ("current_diff", "recent_related_git_change", "traceback"):
        fitted[key] = ""
        if _packet_size(fitted, output_format) <= max_bytes:
            return fitted
    failure = fitted.get("failing_tests")
    if isinstance(failure, dict) and "output" in failure:
        failure["output"] = str(failure["output"])[-2_000:]
    while fitted["relevant_code_ranges"] and _packet_size(fitted, output_format) > max_bytes:
        fitted["relevant_code_ranges"].pop()
    while fitted["top_relevant_symbols"] and _packet_size(fitted, output_format) > max_bytes:
        fitted["top_relevant_symbols"].pop()
    while fitted["top_relevant_files"] and _packet_size(fitted, output_format) > max_bytes:
        fitted["top_relevant_files"].pop()
    if _packet_size(fitted, output_format) > max_bytes:
        return {"task": fitted["task"], "truncated": True}
    return fitted


def _render_text(packet: dict[str, object]) -> str:
    lines = ["TASK", json.dumps(packet.get("task"), ensure_ascii=False), "", "REPOSITORY SUMMARY"]
    lines.append(json.dumps(packet.get("repository_summary"), ensure_ascii=False))
    sections = (
        ("TOP RELEVANT FILES", "top_relevant_files"),
        ("TOP RELEVANT SYMBOLS", "top_relevant_symbols"),
        ("RELEVANT CODE RANGES", "relevant_code_ranges"),
        ("FAILING TESTS", "failing_tests"),
        ("TRACEBACK", "traceback"),
        ("RECENT RELATED GIT CHANGE", "recent_related_git_change"),
        ("CURRENT DIFF", "current_diff"),
        ("ALREADY-SEEN CONTEXT", "already_seen_context"),
        ("EXCLUDED PATHS", "excluded_paths"),
    )
    for title, key in sections:
        lines.extend(["", title])
        value = packet.get(key)
        if key == "relevant_code_ranges" and isinstance(value, list):
            for item in value:
                lines.append(f"\n--- {item['path']}:{item['start_line']} ---")
                lines.append(str(item["code"]))
        elif isinstance(value, str):
            lines.append(value)
        else:
            lines.append(json.dumps(value, ensure_ascii=False, indent=2))
    return "\n".join(lines)


def render_context(packet: dict[str, object], output_format: str, max_bytes: int) -> str:
    if output_format == "json":
        rendered = json.dumps(packet, ensure_ascii=False, sort_keys=True, indent=2)
        if len(rendered.encode("utf-8")) <= max_bytes:
            return rendered
        compact = json.dumps(packet, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if len(compact.encode("utf-8")) <= max_bytes:
            return compact
        minimal = json.dumps({"truncated": True}, separators=(",", ":"))
        if len(minimal) <= max_bytes:
            return minimal
        return "{}" if max_bytes >= 2 else "0"

    rendered = _render_text(packet)
    encoded = rendered.encode("utf-8")
    if len(encoded) <= max_bytes:
        return rendered
    marker = "\n[TRUNCATED BY --max-bytes]"
    if max_bytes <= len(marker.encode("utf-8")):
        return encoded[:max_bytes].decode("utf-8", errors="ignore")
    room = max(0, max_bytes - len(marker.encode("utf-8")))
    return encoded[:room].decode("utf-8", errors="ignore") + marker

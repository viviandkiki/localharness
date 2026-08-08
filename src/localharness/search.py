from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .core import DEFAULT_IGNORES, git_output
from .database import connect

STOP_WORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "the",
    "to",
    "with",
}


@dataclass
class FileMatch:
    path: str
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    matched_lines: list[tuple[int, str]] = field(default_factory=list)
    contributions: dict[str, float] = field(default_factory=dict)

    def add(self, score: float, reason: str, signal: str) -> None:
        if reason in self.reasons:
            return
        self.score += score
        self.reasons.append(reason)
        self.contributions[signal] = self.contributions.get(signal, 0.0) + score

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class SymbolMatch:
    file_path: str
    name: str
    kind: str
    start_line: int
    end_line: int
    signature: str
    score: float
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        value = asdict(self)
        value["reasons"] = list(self.reasons)
        return value


def query_terms(query: str) -> list[str]:
    return list(
        dict.fromkeys(
            part.lower()
            for part in re.findall(r"[\w./:$-]+", query)
            if len(part) > 1 and part.lower() not in STOP_WORDS
        )
    )


PYTHON_TRACE = re.compile(r'File\s+["\'](?P<path>[^"\']+)["\'],\s+line\s+(?P<line>\d+)')
GENERIC_TRACE = re.compile(
    r"(?P<path>(?:file://)?(?:[A-Za-z]:)?[A-Za-z0-9_./\\ -]+\."
    r"(?:py|pyi|js|jsx|mjs|cjs|ts|tsx|go|rs)):(?P<line>\d+)(?::\d+)?"
)


def traceback_references(text: str) -> list[tuple[str, int]]:
    references: list[tuple[str, int]] = []
    for pattern in (PYTHON_TRACE, GENERIC_TRACE):
        for match in pattern.finditer(text):
            value = (match.group("path").strip(), int(match.group("line")))
            if value not in references:
                references.append(value)
    return references[:50]


def _reference_paths(connection, root: Path, raw_path: str) -> list[str]:
    normalized = raw_path.removeprefix("file://").replace("\\", "/")
    root_text = root.resolve().as_posix().rstrip("/")
    if normalized.lower().startswith((root_text + "/").lower()):
        normalized = normalized[len(root_text) + 1 :]
    normalized = normalized.removeprefix("./")
    if connection.execute("SELECT 1 FROM files WHERE path=?", (normalized,)).fetchone():
        return [normalized]
    basename = normalized.rsplit("/", 1)[-1]
    rows = [
        row["path"]
        for row in connection.execute(
            """SELECT path FROM files WHERE path=? OR path LIKE ?
               ORDER BY LENGTH(path), path LIMIT 10""",
            (basename, f"%/{basename}"),
        )
    ]
    suffix_matches = [path for path in rows if normalized.lower().endswith(path.lower())]
    if suffix_matches:
        return suffix_matches
    return rows if len(rows) == 1 else []


def _content_matches(
    root: Path,
    terms: list[str],
    max_matching_files: int = 2_000,
    timeout_seconds: float = 10,
) -> dict[str, list[tuple[int, str]]]:
    if not terms or not shutil.which("rg"):
        return {}
    pattern = "|".join(re.escape(term) for term in terms)
    args = ["rg", "--json", "-i", "--max-count", "3"]
    for ignored in sorted(DEFAULT_IGNORES):
        args.extend(["-g", f"!{ignored}/**"])
    args.extend(["-g", "!*.egg-info/**"])
    args.extend(["-e", pattern, "."])
    matches: dict[str, list[tuple[int, str]]] = {}
    process = subprocess.Popen(
        args,
        cwd=root,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert process.stdout is not None

    def terminate_if_running() -> None:
        try:
            if process.poll() is None:
                process.terminate()
        except OSError:
            pass

    watchdog = threading.Timer(timeout_seconds, terminate_if_running)
    watchdog.daemon = True
    watchdog.start()
    try:
        for raw_line in process.stdout:
            try:
                event = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if event.get("type") != "match":
                continue
            data = event["data"]
            path = data["path"]["text"].removeprefix("./")
            if path not in matches and len(matches) >= max_matching_files:
                process.terminate()
                break
            text = data["lines"]["text"].strip()[:500]
            matches.setdefault(path, []).append((data["line_number"], text))
    finally:
        watchdog.cancel()
        process.stdout.close()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    return matches


def rank(
    root: Path, query: str, limit: int = 20, diagnostic_text: str = ""
) -> tuple[list[FileMatch], list[SymbolMatch]]:
    terms = query_terms(query)
    lowered_query = query.lower().strip()
    files: dict[str, FileMatch] = {}
    connection = connect(root)
    try:
        for row in connection.execute("SELECT path FROM files"):
            path = row["path"]
            lowered_path = path.lower()
            name = Path(path).name.lower()
            match = FileMatch(path)
            if lowered_query and lowered_query in lowered_path:
                match.add(6.0, f'exact query in path: "{query}"', "path")
            for term in terms:
                if term in name:
                    match.add(3.0, f'filename matches "{term}"', "filename")
                elif term in lowered_path:
                    match.add(1.5, f'path matches "{term}"', "path")
            if match.score:
                files[path] = match

        symbol_matches: list[SymbolMatch] = []
        for row in connection.execute(
            "SELECT file_path, name, kind, start_line, end_line, signature FROM symbols"
        ):
            name = row["name"].lower()
            exact = next((term for term in terms if name == term), None)
            partial = next((term for term in terms if term in name or name in term), None)
            if not exact and not partial:
                continue
            score = 7.0 if exact else 3.5
            reason = f'exact symbol match: "{exact}"' if exact else f'symbol matches "{partial}"'
            symbol_matches.append(
                SymbolMatch(
                    row["file_path"],
                    row["name"],
                    row["kind"],
                    row["start_line"],
                    row["end_line"],
                    row["signature"],
                    score,
                    (reason,),
                )
            )
            files.setdefault(row["file_path"], FileMatch(row["file_path"])).add(
                score, reason, "symbol"
            )

        for row in connection.execute("SELECT file_path, imported FROM imports"):
            imported = row["imported"].lower()
            term = next((term for term in terms if term in imported), None)
            if term:
                files.setdefault(row["file_path"], FileMatch(row["file_path"])).add(
                    1.0, f'import matches "{term}"', "import"
                )

        for raw_path, line in traceback_references(f"{query}\n{diagnostic_text}"):
            for path in _reference_paths(connection, root, raw_path):
                reason = f"traceback reference: {path}:{line}"
                files.setdefault(path, FileMatch(path)).add(30.0, reason, "traceback")
                symbol = connection.execute(
                    """SELECT file_path, name, kind, start_line, end_line, signature
                       FROM symbols WHERE file_path=? AND start_line<=? AND end_line>=?
                       ORDER BY (end_line-start_line), start_line LIMIT 1""",
                    (path, line, line),
                ).fetchone()
                if symbol:
                    symbol_matches.append(
                        SymbolMatch(
                            symbol["file_path"],
                            symbol["name"],
                            symbol["kind"],
                            symbol["start_line"],
                            symbol["end_line"],
                            symbol["signature"],
                            30.0,
                            (f"contains traceback line: {path}:{line}",),
                        )
                    )
    finally:
        connection.close()

    connection = connect(root)
    try:
        for path, lines in _content_matches(root, terms).items():
            if connection.execute("SELECT 1 FROM files WHERE path=?", (path,)).fetchone() is None:
                continue
            match = files.setdefault(path, FileMatch(path))
            match.matched_lines.extend(lines)
            line_text = " ".join(text.lower() for _, text in lines)
            if lowered_query and lowered_query in line_text:
                match.add(5.0, "exact query in content", "content")
            matched = [term for term in terms if term in line_text]
            if matched:
                match.add(
                    min(4.0, float(len(matched))),
                    f"content keywords: {', '.join(matched[:5])}",
                    "content",
                )
    finally:
        connection.close()

    seed_matches = sorted(files.values(), key=lambda item: (-item.score, item.path))[:50]
    if seed_matches:
        dependency_reasons: dict[str, list[str]] = {}

        def add_dependency_reason(path: str, reason: str) -> None:
            if path not in dependency_reasons and len(dependency_reasons) >= 500:
                return
            reasons = dependency_reasons.setdefault(path, [])
            if reason not in reasons and len(reasons) < 2:
                reasons.append(reason)

        connection = connect(root)
        try:
            for seed in seed_matches:
                for row in connection.execute(
                    """SELECT source_path FROM dependencies
                       WHERE target_path=? ORDER BY source_path LIMIT 25""",
                    (seed.path,),
                ):
                    add_dependency_reason(
                        row["source_path"], f"imports relevant file: {seed.path}"
                    )
                for row in connection.execute(
                    """SELECT target_path FROM dependencies
                       WHERE source_path=? ORDER BY target_path LIMIT 25""",
                    (seed.path,),
                ):
                    add_dependency_reason(
                        row["target_path"], f"imported by relevant file: {seed.path}"
                    )
        finally:
            connection.close()
        for path, reasons in dependency_reasons.items():
            match = files.setdefault(path, FileMatch(path))
            for reason in reasons:
                match.add(0.75, reason, "dependency")

    recent = set(git_output(root, ["log", "-5", "--name-only", "--pretty=format:"]).splitlines())
    changed = set(git_output(root, ["diff", "--name-only", "HEAD"]).splitlines())
    for path, match in files.items():
        if path in recent:
            match.add(0.5, "modified in recent git history", "git_recent")
        if path in changed:
            match.add(1.5, "present in current diff", "git_diff")
    ranked_files = sorted(files.values(), key=lambda item: (-item.score, item.path))[:limit]
    merged_symbols: dict[tuple[str, str, int, int], SymbolMatch] = {}
    for item in symbol_matches:
        key = (item.file_path, item.name, item.start_line, item.end_line)
        previous = merged_symbols.get(key)
        if previous:
            merged_symbols[key] = SymbolMatch(
                item.file_path,
                item.name,
                item.kind,
                item.start_line,
                item.end_line,
                item.signature,
                previous.score + item.score,
                tuple(dict.fromkeys((*previous.reasons, *item.reasons))),
            )
        else:
            merged_symbols[key] = item
    ranked_symbols = sorted(
        merged_symbols.values(), key=lambda item: (-item.score, item.file_path, item.start_line)
    )[:limit]
    return ranked_files, ranked_symbols

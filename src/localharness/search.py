from __future__ import annotations

import json
import re
import shutil
import subprocess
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

    def add(self, score: float, reason: str) -> None:
        self.score += score
        if reason not in self.reasons:
            self.reasons.append(reason)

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


def _content_matches(
    root: Path, terms: list[str], max_matching_files: int = 2_000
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
        process.stdout.close()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    return matches


def rank(root: Path, query: str, limit: int = 20) -> tuple[list[FileMatch], list[SymbolMatch]]:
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
                match.add(6.0, f'exact query in path: "{query}"')
            for term in terms:
                if term in name:
                    match.add(3.0, f'filename matches "{term}"')
                elif term in lowered_path:
                    match.add(1.5, f'path matches "{term}"')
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
            files.setdefault(row["file_path"], FileMatch(row["file_path"])).add(score, reason)

        for row in connection.execute("SELECT file_path, imported FROM imports"):
            imported = row["imported"].lower()
            term = next((term for term in terms if term in imported), None)
            if term:
                files.setdefault(row["file_path"], FileMatch(row["file_path"])).add(
                    1.0, f'import matches "{term}"'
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
                match.add(5.0, "exact query in content")
            matched = [term for term in terms if term in line_text]
            if matched:
                match.add(min(4.0, float(len(matched))), f"content keywords: {', '.join(matched[:5])}")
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
                match.add(0.75, reason)

    recent = set(git_output(root, ["log", "-5", "--name-only", "--pretty=format:"]).splitlines())
    changed = set(git_output(root, ["diff", "--name-only", "HEAD"]).splitlines())
    for path, match in files.items():
        if path in recent:
            match.add(0.5, "modified in recent git history")
        if path in changed:
            match.add(1.5, "present in current diff")
    ranked_files = sorted(files.values(), key=lambda item: (-item.score, item.path))[:limit]
    ranked_symbols = sorted(
        symbol_matches, key=lambda item: (-item.score, item.file_path, item.start_line)
    )[:limit]
    return ranked_files, ranked_symbols

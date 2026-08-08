from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


def _glob_regex(pattern: str) -> str:
    output: list[str] = []
    index = 0
    while index < len(pattern):
        character = pattern[index]
        if character == "*":
            if index + 1 < len(pattern) and pattern[index + 1] == "*":
                index += 1
                if index + 1 < len(pattern) and pattern[index + 1] == "/":
                    index += 1
                    output.append("(?:.*/)?")
                else:
                    output.append(".*")
            else:
                output.append("[^/]*")
        elif character == "?":
            output.append("[^/]")
        elif character == "[":
            closing = pattern.find("]", index + 1)
            if closing < 0:
                output.append(r"\[")
            else:
                content = pattern[index + 1 : closing]
                if content.startswith("!"):
                    content = "^" + content[1:]
                output.append("[" + content.replace("\\", r"\\") + "]")
                index = closing
        else:
            output.append(re.escape(character))
        index += 1
    return "".join(output)


@dataclass(frozen=True)
class IgnoreRule:
    base: str
    pattern: str
    negated: bool
    directory_only: bool
    regex: re.Pattern[str]

    def matches(self, relative_path: str, is_directory: bool) -> bool:
        if self.directory_only and not is_directory:
            return False
        if self.base:
            prefix = self.base + "/"
            if not relative_path.startswith(prefix):
                return False
            local_path = relative_path[len(prefix) :]
        else:
            local_path = relative_path
        return self.regex.fullmatch(local_path) is not None


def _parse_line(raw_line: str, base: str) -> IgnoreRule | None:
    line = raw_line.rstrip("\n\r")
    if not line:
        return None
    if line.startswith(r"\#") or line.startswith(r"\!"):
        line = line[1:]
    elif line.startswith("#"):
        return None
    negated = line.startswith("!")
    if negated:
        line = line[1:]
    line = line.rstrip()
    if not line:
        return None
    directory_only = line.endswith("/")
    line = line.rstrip("/")
    anchored = line.startswith("/")
    line = line.lstrip("/").replace("\\", "/")
    if not line:
        return None
    contains_slash = "/" in line
    expression = _glob_regex(line)
    if not anchored and not contains_slash:
        expression = rf"(?:.*/)?{expression}"
    return IgnoreRule(
        base=base,
        pattern=line,
        negated=negated,
        directory_only=directory_only,
        regex=re.compile(expression),
    )


def load_rules(ignore_file: Path, root: Path) -> tuple[IgnoreRule, ...]:
    try:
        base_path = ignore_file.parent.relative_to(root).as_posix()
        base = "" if base_path == "." else base_path
        lines = ignore_file.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError, ValueError):
        return ()
    rules: list[IgnoreRule] = []
    for line in lines:
        rule = _parse_line(line, base)
        if rule:
            rules.append(rule)
    return tuple(rules)


def is_ignored(relative_path: str, is_directory: bool, rules: tuple[IgnoreRule, ...]) -> bool:
    ignored = False
    for rule in rules:
        if rule.matches(relative_path, is_directory):
            ignored = not rule.negated
    return ignored

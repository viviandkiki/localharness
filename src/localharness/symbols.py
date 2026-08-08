from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Symbol:
    name: str
    kind: str
    start_line: int
    end_line: int
    signature: str = ""


LANGUAGES = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".json": "json",
    ".toml": "toml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".md": "markdown",
    ".sh": "shell",
}


def language_for(path: Path) -> str:
    return LANGUAGES.get(path.suffix.lower(), "text")


def _python_signature(node: ast.AST) -> str:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        args = [argument.arg for argument in node.args.args]
        return f"{node.name}({', '.join(args)})"
    if isinstance(node, ast.ClassDef):
        bases = [ast.unparse(base) for base in node.bases]
        return f"class {node.name}({', '.join(bases)})" if bases else f"class {node.name}"
    return ""


def python_symbols(text: str) -> tuple[list[Symbol], list[str]]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return [], []
    found: list[Symbol] = []
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            kind = "class" if isinstance(node, ast.ClassDef) else "function"
            found.append(
                Symbol(
                    node.name,
                    kind,
                    node.lineno,
                    getattr(node, "end_lineno", node.lineno),
                    _python_signature(node),
                )
            )
        elif isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * node.level
            if node.module:
                base = prefix + node.module
                imported.append(base)
                imported.extend(f"{base}.{alias.name}" for alias in node.names)
            else:
                imported.extend(prefix + alias.name for alias in node.names)
    return sorted(found, key=lambda item: item.start_line), sorted(set(imported))


JS_SYMBOL = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?"
    r"(?:(?P<kind>async\s+function|function|class|interface|type|enum)\s+"
    r"(?P<name>[A-Za-z_$][\w$]*)|"
    r"(?:const|let|var)\s+(?P<var>[A-Za-z_$][\w$]*)\s*=\s*"
    r"(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>)"
)
JS_IMPORT = re.compile(
    r"(?:from\s+|require\s*\(\s*|import\s*\(\s*)['\"]([^'\"]+)['\"]"
)


def javascript_symbols(text: str) -> tuple[list[Symbol], list[str]]:
    found: list[Symbol] = []
    imports: set[str] = set()
    for line_number, line in enumerate(text.splitlines(), start=1):
        match = JS_SYMBOL.match(line)
        if match:
            raw_kind = (match.group("kind") or "function").replace("async ", "")
            name = match.group("name") or match.group("var")
            found.append(Symbol(name, raw_kind, line_number, line_number, line.strip()[:240]))
        imports.update(JS_IMPORT.findall(line))
    return found, sorted(imports)


def extract(path: Path, language: str) -> tuple[list[Symbol], list[str]]:
    if language not in {"python", "javascript", "typescript"}:
        return [], []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return [], []
    if language == "python":
        return python_symbols(text)
    return javascript_symbols(text)

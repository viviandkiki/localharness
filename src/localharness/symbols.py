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


TREE_SITTER_KINDS = {
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "method_definition": "function",
    "method_signature": "function",
    "abstract_method_signature": "function",
    "class_declaration": "class",
    "abstract_class_declaration": "class",
    "interface_declaration": "interface",
    "type_alias_declaration": "type",
    "enum_declaration": "enum",
}


def tree_sitter_javascript_symbols(
    text: str, language: str, suffix: str
) -> tuple[list[Symbol], list[str]] | None:
    try:
        from tree_sitter import Language, Parser

        if language == "javascript":
            import tree_sitter_javascript as grammar

            capsule = grammar.language()
        else:
            import tree_sitter_typescript as grammar

            capsule = (
                grammar.language_tsx()
                if suffix == ".tsx"
                else grammar.language_typescript()
            )
        parser = Parser(Language(capsule))
        source = text.encode("utf-8")
        tree = parser.parse(source)
    except (ImportError, AttributeError, TypeError, ValueError, RuntimeError):
        return None

    found: list[Symbol] = []
    imports = {item for line in text.splitlines() for item in JS_IMPORT.findall(line)}
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type in {"import_statement", "export_statement"}:
            imported = node.child_by_field_name("source")
            if imported is not None:
                value = source[imported.start_byte : imported.end_byte].decode(
                    "utf-8", errors="replace"
                )
                imports.add(value.strip("'\"`"))
        kind = TREE_SITTER_KINDS.get(node.type)
        name_node = node.child_by_field_name("name")
        if node.type == "variable_declarator":
            value_node = node.child_by_field_name("value")
            if value_node is not None and value_node.type in {
                "arrow_function",
                "function_expression",
                "generator_function",
            }:
                kind = "function"
        if kind is None or name_node is None:
            continue
        name = source[name_node.start_byte : name_node.end_byte].decode(
            "utf-8", errors="replace"
        )
        signature = source[node.start_byte : node.end_byte].decode(
            "utf-8", errors="replace"
        ).splitlines()[0][:240]
        found.append(
            Symbol(
                name,
                kind,
                node.start_point.row + 1,
                node.end_point.row + 1,
                signature,
            )
        )
    unique = {
        (item.name, item.kind, item.start_line, item.end_line): item for item in found
    }
    return sorted(unique.values(), key=lambda item: item.start_line), sorted(imports)


GO_FUNCTION = re.compile(
    r"^\s*func\s+(?:\([^)]*\)\s*)?(?P<name>[A-Za-z_]\w*)\s*\("
)
GO_TYPE = re.compile(
    r"^\s*type\s+(?P<name>[A-Za-z_]\w*)\b"
    r"(?:\s*\[[^]]*\])?\s*(?P<kind>struct|interface)?"
)
GO_IMPORT = re.compile(
    r"^\s*(?:[._A-Za-z][\w.]*\s+)?[\"`]([^\"`]+)[\"`]\s*$"
)


def go_symbols(text: str) -> tuple[list[Symbol], list[str]]:
    found: list[Symbol] = []
    imports: set[str] = set()
    import_block = False
    for line_number, line in enumerate(text.splitlines(), start=1):
        code = line.split("//", 1)[0].strip()
        if import_block:
            if code.startswith(")"):
                import_block = False
                continue
            match = GO_IMPORT.match(code)
            if match:
                imports.add(match.group(1))
            continue
        if re.match(r"^import\s*\(", code):
            import_block = True
            continue
        single_import = re.match(r"^import\s+(.+)$", code)
        if single_import:
            match = GO_IMPORT.match(single_import.group(1))
            if match:
                imports.add(match.group(1))
            continue
        function = GO_FUNCTION.match(code)
        if function:
            found.append(
                Symbol(function.group("name"), "function", line_number, line_number, code[:240])
            )
            continue
        declared_type = GO_TYPE.match(code)
        if declared_type:
            found.append(
                Symbol(
                    declared_type.group("name"),
                    declared_type.group("kind") or "type",
                    line_number,
                    line_number,
                    code[:240],
                )
            )
    return found, sorted(imports)


RUST_SYMBOL = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?"
    r"(?:(?:async|const|unsafe)\s+)*"
    r"(?P<kind>fn|struct|enum|trait|type|mod)\s+(?P<name>[A-Za-z_]\w*)\b"
)
RUST_USE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?use\s+(.+?)\s*;\s*$")
RUST_EXTERN_CRATE = re.compile(
    r"^\s*(?:pub\s+)?extern\s+crate\s+([A-Za-z_]\w*)\s*;\s*$"
)


def rust_symbols(text: str) -> tuple[list[Symbol], list[str]]:
    found: list[Symbol] = []
    imports: set[str] = set()
    for line_number, line in enumerate(text.splitlines(), start=1):
        code = line.split("//", 1)[0].strip()
        used = RUST_USE.match(code)
        if used:
            imports.add(used.group(1))
        external = RUST_EXTERN_CRATE.match(code)
        if external:
            imports.add(external.group(1))
        symbol = RUST_SYMBOL.match(code)
        if symbol:
            kind = "function" if symbol.group("kind") == "fn" else symbol.group("kind")
            found.append(Symbol(symbol.group("name"), kind, line_number, line_number, code[:240]))
            if symbol.group("kind") == "mod" and code.endswith(";"):
                imports.add(symbol.group("name"))
    return found, sorted(imports)


def extract(path: Path, language: str) -> tuple[list[Symbol], list[str]]:
    if language not in {"python", "javascript", "typescript", "go", "rust"}:
        return [], []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return [], []
    if language == "python":
        return python_symbols(text)
    if language in {"javascript", "typescript"}:
        parsed = tree_sitter_javascript_symbols(text, language, path.suffix.lower())
        if parsed is not None:
            return parsed
        return javascript_symbols(text)
    if language == "go":
        return go_symbols(text)
    return rust_symbols(text)

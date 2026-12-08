"""Lightweight repository map: per-file symbols ranked against a query.

Python is parsed with `ast`; other languages use conservative line regexes.
The index is cached in `.panda/index.json` keyed by mtime and size, so a
query costs one stat sweep instead of a full reparse. No tree-sitter.
"""

from __future__ import annotations

import ast
import json
import os
import re
from pathlib import Path
from typing import Any

from panda_core.atomic import atomic_write_text

INDEX_VERSION = 1
MAX_FILE_BYTES = 512 * 1024
MAX_FILES = 4000
IGNORED_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".panda",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
}
TEXT_EXTENSIONS = {
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".go", ".rs", ".java", ".kt", ".rb", ".php", ".cs", ".c", ".h",
    ".cc", ".cpp", ".hpp", ".sh", ".ps1", ".sql",
}

_REGEX_PATTERNS = (
    (
        re.compile(
            r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)"
        ),
        "function",
    ),
    (re.compile(r"^\s*(?:export\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)"), "class"),
    (re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*="), "const"),
    (re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)"), "function"),
    (re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)"), "function"),
    (re.compile(r"^\s*def\s+([A-Za-z_]\w*)"), "function"),
    (re.compile(r"^\s*class\s+([A-Za-z_]\w*)"), "class"),
)


def _python_symbols(text: str) -> list[dict[str, Any]]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    symbols: list[dict[str, Any]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.append({"name": node.name, "line": node.lineno, "kind": "function"})
        elif isinstance(node, ast.ClassDef):
            symbols.append({"name": node.name, "line": node.lineno, "kind": "class"})
    return symbols


def _regex_symbols(text: str) -> list[dict[str, Any]]:
    symbols: list[dict[str, Any]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        for pattern, kind in _REGEX_PATTERNS:
            match = pattern.match(line)
            if match:
                symbols.append({"name": match.group(1), "line": number, "kind": kind})
                break
    return symbols


def _file_symbols(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    return _python_symbols(text) if path.suffix == ".py" else _regex_symbols(text)


def _walk(root: Path) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames if name not in IGNORED_DIRS)
        for filename in sorted(filenames):
            if len(found) >= MAX_FILES:
                return found
            path = Path(dirpath) / filename
            if path.suffix.lower() not in TEXT_EXTENSIONS:
                continue
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    continue
            except OSError:
                continue
            found.append(path)
    return found


def _cache_path(root: Path) -> Path:
    return root / ".panda" / "index.json"


def load_index(root: Path) -> dict[str, Any]:
    try:
        payload = json.loads(_cache_path(root).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": INDEX_VERSION, "files": {}}
    if payload.get("version") != INDEX_VERSION or not isinstance(payload.get("files"), dict):
        return {"version": INDEX_VERSION, "files": {}}
    return payload


def refresh_index(root: Path, *, force: bool = False) -> dict[str, Any]:
    """Rebuild only the entries whose mtime/size changed, then persist."""

    old = load_index(root)
    old_files = old["files"]
    files: dict[str, Any] = {}
    for path in _walk(root):
        try:
            stat = path.stat()
        except OSError:
            continue
        relative = path.relative_to(root).as_posix()
        cached = old_files.get(relative)
        if (
            not force
            and isinstance(cached, dict)
            and cached.get("mtime_ns") == stat.st_mtime_ns
            and cached.get("size") == stat.st_size
        ):
            files[relative] = cached
            continue
        files[relative] = {
            "mtime_ns": stat.st_mtime_ns,
            "size": stat.st_size,
            "symbols": _file_symbols(path),
        }
    index = {"version": INDEX_VERSION, "files": files}
    if index != old:
        cache = _cache_path(root)
        cache.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(cache, json.dumps(index), mode=0o644)
    return index


def rank(index: dict[str, Any], query: str, *, limit: int = 20) -> list[dict[str, Any]]:
    needle = query.strip().lower()
    scored: list[dict[str, Any]] = []
    for path, entry in index.get("files", {}).items():
        path_bonus = 2 if needle and needle in path.lower() else 0
        symbols = entry.get("symbols") if isinstance(entry, dict) else None
        for symbol in symbols if isinstance(symbols, list) else []:
            name = str(symbol.get("name", ""))
            lowered = name.lower()
            if not needle:
                score = 1
            elif lowered == needle:
                score = 6
            elif lowered.startswith(needle):
                score = 5
            elif needle in lowered:
                score = 4
            elif needle in path.lower():
                score = 2
            else:
                score = 0
            if score:
                scored.append(
                    {
                        "score": score + path_bonus,
                        "path": path,
                        "line": symbol.get("line"),
                        "kind": symbol.get("kind"),
                        "name": name,
                    }
                )
    scored.sort(key=lambda item: (-item["score"], item["path"], item["line"] or 0))
    return scored[:limit]


def suggest(root: Path, query: str, *, limit: int = 20) -> list[dict[str, Any]]:
    return rank(refresh_index(root), query, limit=limit)


__all__ = [
    "IGNORED_DIRS",
    "INDEX_VERSION",
    "TEXT_EXTENSIONS",
    "load_index",
    "rank",
    "refresh_index",
    "suggest",
]

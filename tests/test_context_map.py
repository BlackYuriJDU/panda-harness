"""Repository map: symbol extraction, mtime cache, and ranking."""

from __future__ import annotations

import os

from panda_core.context_map import load_index, rank, refresh_index, suggest


def write(root, name: str, text: str):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def symbols(index, path: str) -> list[str]:
    return [symbol["name"] for symbol in index["files"][path]["symbols"]]


def test_index_extracts_python_and_js_symbols(tmp_path) -> None:
    write(
        tmp_path,
        "pkg/mod.py",
        "class Widget:\n    pass\n\ndef build_widget():\n    return Widget()\n",
    )
    write(tmp_path, "web/app.js", "export function renderMenu() {}\nconst cache = 1;\n")
    index = refresh_index(tmp_path)
    assert symbols(index, "pkg/mod.py") == ["Widget", "build_widget"]
    assert set(symbols(index, "web/app.js")) == {"renderMenu", "cache"}


def test_cache_rebuilds_only_when_mtime_changes(tmp_path) -> None:
    path = write(tmp_path, "a.py", "def first():\n    pass\n")
    assert symbols(refresh_index(tmp_path), "a.py") == ["first"]
    path.write_text("def second():\n    pass\n", encoding="utf-8")
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    assert symbols(refresh_index(tmp_path), "a.py") == ["second"]


def test_rank_prefers_exact_then_prefix(tmp_path) -> None:
    write(
        tmp_path,
        "core/agent.py",
        "class Agent:\n    pass\n\ndef agent_loop():\n    pass\n",
    )
    write(tmp_path, "core/agent_extra.py", "def agent_helper():\n    pass\n")
    ranked = rank(refresh_index(tmp_path), "agent", limit=10)
    assert [item["name"] for item in ranked][0] == "Agent"


def test_suggest_persists_the_index(tmp_path) -> None:
    write(tmp_path, "a.py", "def needle():\n    pass\n")
    assert suggest(tmp_path, "needle")[0]["name"] == "needle"
    assert load_index(tmp_path)["files"]

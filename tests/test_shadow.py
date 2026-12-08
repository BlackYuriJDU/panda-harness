"""R3: the shadow fixture is deterministic and exports its anchor."""

from __future__ import annotations

from pathlib import Path

from panda_core.shadow import SHADOW_SESSION_ID, build_shadow_policy, build_shadow_session


def test_shadow_session_is_deterministic(tmp_path: Path) -> None:
    first_path, first = build_shadow_session(tmp_path / "one")
    second_path, second = build_shadow_session(tmp_path / "two")
    assert first_path.name == f"{SHADOW_SESSION_ID}.jsonl"
    assert first_path.with_suffix(".anchor.json").is_file()
    assert second_path.with_suffix(".anchor.json").is_file()
    assert first == second
    assert first["ok"] is True
    assert first["events"] > 0
    assert first["event_types"][0] == "session.start"
    assert first["event_types"][-1] == "session.end"
    assert "tool.result" in first["event_types"]

def test_policy_shadow_corpus_is_deterministic(tmp_path: Path) -> None:
    first = build_shadow_policy(tmp_path / "one")
    second = build_shadow_policy(tmp_path / "two")
    assert first["expected"] == second["expected"]
    assert (tmp_path / "one" / "policy.json").is_file()
    assert (tmp_path / "one" / "cases.json").is_file()
    rows = {(row["action"], row["resource"]): row for row in first["expected"]}
    assert rows[("read", "corpus/studies/a.md")]["effect"] == "allow"
    assert rows[("read", ".env")]["effect"] == "hard_deny"
    assert rows[("write", "corpus/studies/a.md")]["allowed"] is True
    assert rows[("write", "README.md")]["effect"] == "deny"
    assert rows[("write", "corpus/releases/v1.json")]["effect"] == "ask"
    assert rows[("git", "push --force")]["effect"] == "hard_deny"
    assert rows[("release", "publish")]["effect"] == "hard_deny"
    assert rows[("tool", "panda_validate")]["allowed"] is True

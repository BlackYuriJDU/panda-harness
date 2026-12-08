"""R3: the shadow fixture is deterministic and exports its anchor."""

from __future__ import annotations

from pathlib import Path

from panda_core.shadow import SHADOW_SESSION_ID, build_shadow_session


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

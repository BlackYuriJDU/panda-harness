"""R0: the frozen formats documented in `docs/FORMATS.md` are reproducible."""

from __future__ import annotations

import json
from pathlib import Path

from panda_core.goldens import GOLDEN_SCHEMA, build_goldens


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def test_goldens_are_current() -> None:
    built = build_goldens()
    directory = repo_root() / "goldens"
    committed = {path.stem for path in directory.glob("*.json")}
    assert committed == set(built), "golden files and builders disagree"
    for name, payload in built.items():
        stored = json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))
        assert stored == payload, f"golden {name} drifted; run scripts/generate_goldens.py"


def test_goldens_carry_the_schema_and_frozen_formats() -> None:
    built = build_goldens()
    for payload in built.values():
        assert payload["schema"] == GOLDEN_SCHEMA
    session = built["session"]
    assert session["event_schema"] == "panda.session.event.v1"
    assert session["anchor_schema"] == "panda.session.anchor.v1"
    assert session["verify_ok"] is True
    assert session["seq_is_contiguous"] is True
    assert session["ts_utc"] is True
    assert session["hash_hex"] is True
    assert session["prev_hex"] is True
    config_keys = set(built["config"]["shape"])
    assert {"schema_version", "model", "provider", "context", "mcp"} <= config_keys
    policy_effects = {rule["effect"] for rule in built["policy"]["value"]["rules"]}
    assert {"allow", "deny", "ask", "hard_deny"} <= policy_effects
    corpus = built["corpus"]
    assert corpus["evidence"]["path"] == "corpus/evidence/evidence.jsonl"
    assert corpus["numbers"]["path"] == "corpus/numbers.json"
    assert corpus["claim"]["frontmatter_keys"] == [
        "claim_id",
        "study_id",
        "status",
        "evidence_ids",
        "number_ids",
    ]

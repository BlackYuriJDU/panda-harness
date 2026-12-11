"""Fixes for the review of the policy and file hardening (part 1 of the #1 split)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from panda_core.errors import ConfigError
from panda_core.policy import Policy, PolicyEngine, _rule, load_policy
from panda_core.redact import REDACTED, redact_text
from panda_core.registry import load_registry
from panda_core.shell_policy import classify_shell
from panda_core.validator import validator_sha256


def test_unterminated_private_keys_are_redacted_in_linear_time() -> None:
    marker = "-----BEGIN PRIVATE KEY-----\n"
    text = "intro\n" + marker * 40_000  # about 1.1 MB, never closed
    started = time.monotonic()
    out = redact_text(text)
    assert time.monotonic() - started < 2.0
    assert out == "intro\n" + REDACTED
    assert "PRIVATE KEY" not in out


def test_a_closed_private_key_keeps_the_text_around_it() -> None:
    key = "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----"
    assert redact_text(f"before {key} after") == f"before {REDACTED} after"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlinked_study_index_is_refused(workspace) -> None:
    index = workspace.root / "corpus" / "studies" / "INDEX.md"
    outside = workspace.root.parent / "outside-index.md"
    outside.write_text(index.read_text(encoding="utf-8"), encoding="utf-8")
    index.unlink()
    index.symlink_to(outside)
    with pytest.raises(ConfigError):
        load_registry(workspace.root)


def test_an_oversized_policy_is_refused_explicitly(workspace) -> None:
    path = workspace.policy_path
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["padding"] = "x" * 1_100_000
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ConfigError, match="larger than"):
        load_policy(path)


def test_a_repeated_workspace_rule_still_wins_when_it_comes_last() -> None:
    ask = _rule("notes-ask", ["write"], ["notes/*"], "ask", "medium")
    deny = _rule("notes-deny", ["write"], ["notes/*"], "deny", "high")
    engine = PolicyEngine(Policy(rules=(ask, deny, ask), default="ask"))
    decision = engine.decide("write", "notes/a.md")
    assert decision.effect == "ask"
    assert decision.rule_id == "notes-ask"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_a_fifo_validator_is_not_opened(tmp_path: Path) -> None:
    fifo = tmp_path / "validate.mjs"
    os.mkfifo(fifo)
    assert validator_sha256(tmp_path, fifo) is None


def test_git_option_values_are_not_read_paths() -> None:
    verdict = classify_shell(["git", "log", "--grep", ".npmrc"])
    assert verdict is not None
    assert ".npmrc" not in verdict.read_paths


# ---- second review round ------------------------------------------------------------
@pytest.mark.parametrize(
    "argv",
    [
        ["git", "log", "--pretty", "--output=/tmp/review-output"],
        ["git", "log", "-p", "--pretty", ".npmrc"],
    ],
)
def test_bare_pretty_does_not_hide_the_next_argument(argv) -> None:
    from panda_core.policy import default_policy

    decision = PolicyEngine(default_policy()).decide_shell(argv)
    assert decision.effect in {"deny", "hard_deny"}


def test_grep_value_is_still_not_a_path() -> None:
    from panda_core.policy import default_policy

    decision = PolicyEngine(default_policy()).decide_shell(["git", "log", "--grep", ".npmrc"])
    assert decision.effect == "allow"


def test_an_oversized_study_index_is_refused(workspace) -> None:
    index = workspace.root / "corpus" / "studies" / "INDEX.md"
    index.write_text(index.read_text(encoding="utf-8") + "x" * 2_100_000, encoding="utf-8")
    with pytest.raises(ConfigError, match="larger than"):
        load_registry(workspace.root)


def test_denied_files_do_not_take_listing_slots(workspace) -> None:
    from test_w1 import call, make_registry

    folder = workspace.root / "corpus" / "keys"
    folder.mkdir()
    for name in ("a.key", "b.key"):
        (folder / name).write_text("secret\n", encoding="utf-8")
    (folder / "c.md").write_text("ok\n", encoding="utf-8")
    registry, _ = make_registry(workspace)
    result = call(registry, "list_files", pattern="corpus/keys/*", limit=1)
    assert result.data["entries"] == ["corpus/keys/c.md"]
    assert result.data["omitted_by_policy"] == 2


def test_auto_validate_obeys_a_validate_deny(workspace) -> None:
    import asyncio

    from test_w1 import make_registry

    raw = json.loads(workspace.policy_path.read_text(encoding="utf-8"))
    raw["rules"].append(
        {
            "id": "no-validate",
            "actions": ["validate"],
            "resources": ["*"],
            "effect": "deny",
            "risk": "medium",
        }
    )
    workspace.policy_path.write_text(json.dumps(raw), encoding="utf-8")
    registry, _ = make_registry(workspace)
    report = asyncio.run(registry._auto_validate())
    assert report is not None and report.get("skipped") is True


def _secret_dir_engine() -> PolicyEngine:
    rules = (
        _rule("shell-default-ask", ["shell"], ["*"], "ask", "medium"),
        _rule("read-default", ["read"], ["*"], "allow"),
        _rule("read-secret-dir", ["read"], ["secret/*"], "deny", "high", "private notes"),
    )
    return PolicyEngine(Policy(rules=rules, default="ask"))


def test_git_read_paths_are_checked_from_the_command_directory() -> None:
    engine = _secret_dir_engine()
    argv = ["git", "diff", "--", "data.txt"]
    assert engine.decide_shell(argv).effect == "allow"
    inside = engine.decide_shell(argv, cwd="secret")
    assert inside.effect == "deny"
    assert inside.rule_id == "read-secret-dir"
    assert engine.decide_shell(argv, cwd="secret/").effect == "deny"
    assert engine.decide_shell(["git", "diff", "--", "../secret/data.txt"], cwd="notes").effect != (
        "allow"
    )


def test_run_shell_passes_its_directory_to_the_policy(workspace) -> None:
    import asyncio

    from panda_core.tools import ToolContext, ToolRegistry

    (workspace.root / "secret").mkdir()
    (workspace.root / "secret" / "data.txt").write_text("hidden\n", encoding="utf-8")
    context = ToolContext(workspace=workspace, policy=_secret_dir_engine(), session=None)
    result = asyncio.run(
        ToolRegistry(context).call(
            "run_shell", {"argv": ["git", "diff", "--", "data.txt"], "cwd": "secret"}
        )
    )
    assert not result.ok
    assert result.data.get("rule") == "read-secret-dir"


def test_a_validator_in_a_dot_directory_is_protected(workspace) -> None:
    from types import SimpleNamespace

    from panda_core.policy import default_policy, engine_for

    fake = SimpleNamespace(
        root=workspace.root,
        policy_path=workspace.policy_path,
        config=SimpleNamespace(validator=".checks/validate.mjs"),
    )
    engine = engine_for(fake, default_policy(), from_file=False)
    assert engine.decide("write", ".checks/validate.mjs").effect == "hard_deny"
    assert engine.decide("write", ".checks/helper.mjs").effect == "hard_deny"
    assert engine.decide("write", "checks/validate.mjs").effect != "hard_deny"


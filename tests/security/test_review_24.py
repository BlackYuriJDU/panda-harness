"""Fixes for the first review of the ported R2 wave (part 7 of the #1 split)."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from panda_core.display import _sink_text
from panda_core.policy import Policy, PolicyEngine, _rule, default_policy, engine_for
from panda_core.provider import _tool_input, convert_messages_for_anthropic
from panda_core.redact import REDACTED, redact_text
from panda_core.shell_policy import classify_shell
from panda_core.tools import _schema_problem


def _engine(*rules) -> PolicyEngine:
    base = (
        _rule("shell-default-ask", ["shell"], ["*"], "ask", "medium"),
        _rule("read-default", ["read"], ["*"], "allow"),
    )
    return PolicyEngine(Policy(rules=base + rules, default="ask"))


# ---- shell strings -------------------------------------------------------------


def test_a_newline_ends_a_command_in_a_shell_string() -> None:
    verdict = classify_shell(["sh", "-c", "pytest -q\nssh example.invalid true"])
    assert verdict is not None and verdict.effect_class == "network"
    commented = classify_shell(["sh", "-c", "pytest -q # note\nssh example.invalid"])
    assert commented is not None and commented.effect_class == "network"


def test_an_unclassified_command_keeps_the_string_from_auto_approval() -> None:
    verdict = classify_shell(["sh", "-c", 'pytest -q; python3 -c "print(1)"'])
    assert verdict is not None
    assert verdict.effect == "ask" and verdict.effect_class == "exec_unknown"
    alone = classify_shell(["sh", "-c", "pytest -q"])
    assert alone is not None and alone.effect_class == "exec_local"


def test_command_substitution_is_not_classified_as_local() -> None:
    verdict = classify_shell(["sh", "-c", "pytest -q $(cat payload)"])
    assert verdict is not None and verdict.effect_class != "exec_local"


def test_every_child_read_path_is_checked() -> None:
    engine = _engine(_rule("read-secret", ["read"], ["secret/*"], "deny", "high", "private"))
    decision = engine.decide_shell(["sh", "-c", "pytest -q; git diff -- secret/data.txt"])
    assert decision.effect == "deny"
    assert decision.effect_class != "exec_local"


def test_harmless_suffixes_are_not_rescanned() -> None:
    started = time.monotonic()
    assert classify_shell(["unknown", *(["rm"] * 200)]) is None
    assert time.monotonic() - started < 1.0
    dangerous = classify_shell(["unknown", *(["rm"] * 50), "-rf", "/"])
    assert dangerous is not None and dangerous.effect == "ask"


# ---- terminal sink -------------------------------------------------------------


def test_a_nul_cannot_hide_an_osc_52_sequence() -> None:
    out = _sink_text("a\x1b\x00]52;c;U1lOVEg=\x1b\x00\\b")
    assert "\x1b]" not in out and "52;" not in out
    assert out.startswith("a") and out.endswith("b")


def test_conceal_is_removed_and_colours_stay() -> None:
    assert _sink_text("\x1b[8mHIDDEN\x1b[0m") == "HIDDEN\x1b[0m"
    assert _sink_text("\x1b[1;8;31mX") == "\x1b[1;31mX"
    assert _sink_text("\x1b[38;5;8mgrey") == "\x1b[38;5;8mgrey"
    assert "\x1b" not in _sink_text("\x1b\x1b[8mX")


# ---- redaction -----------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ['DB_PASSWORD="ab,c d$ef"', "clientSecretKey=abc123def", '"password": "pw, with comma"'],
)
def test_credential_values_are_redacted(text: str) -> None:
    out = redact_text(text)
    assert REDACTED in out
    assert "abc123def" not in out and "ab,c" not in out and "with comma" not in out


@pytest.mark.parametrize("text", ["Secretion: tissue sample", "Tokenization: abcdefgh"])
def test_prose_with_credential_words_stays(text: str) -> None:
    assert redact_text(text) == text


def test_read_file_redacts_a_key_before_cutting_a_long_line(workspace) -> None:
    from panda_core.tools import ToolContext, ToolRegistry

    body = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo="
    text = (
        " " * 1990
        + "-----BEGIN RSA PRIVATE KEY-----\n"
        + f"{body}\n{body}\n-----END RSA PRIVATE KEY-----\nafter\n"
    )
    (workspace.root / "corpus" / "sample.md").write_text(text, encoding="utf-8")
    ctx = ToolContext(workspace=workspace, policy=PolicyEngine(default_policy()), session=None)
    result = asyncio.run(ToolRegistry(ctx).call("read_file", {"path": "corpus/sample.md"}))
    assert result.ok
    assert body not in result.content
    assert "    5  after" in result.content  # line numbers are kept


# ---- approval previews ---------------------------------------------------------


def test_a_cut_preview_is_marked_incomplete(workspace) -> None:
    from panda_core.tools import PREVIEW_LIMIT, ToolContext, ToolRegistry

    seen: list = []

    async def approver(request) -> bool:
        seen.append(request)
        return False

    engine = PolicyEngine(default_policy(), root=workspace.root)
    ctx = ToolContext(workspace=workspace, policy=engine, approve=approver)
    content = "line\n" * (PREVIEW_LIMIT // 4)
    args = {"path": "tests/large.md", "content": content}
    asyncio.run(ToolRegistry(ctx).call("write_file", args))
    assert seen and seen[0].preview_complete is False
    small: list = []
    ctx.approve = lambda request: small.append(request) or asyncio.sleep(0, False)
    asyncio.run(ToolRegistry(ctx).call("write_file", {"path": "tests/small.md", "content": "x\n"}))
    assert small and small[0].preview_complete is True


# ---- policy --------------------------------------------------------------------


def test_the_validator_path_is_protected_literally(workspace) -> None:
    fake = SimpleNamespace(
        root=workspace.root,
        policy_path=workspace.policy_path,
        config=SimpleNamespace(validator="tools[1]/check*.mjs"),
    )
    engine = engine_for(fake, default_policy(), from_file=False)
    assert engine.decide("write", "tools[1]/check*.mjs").effect == "hard_deny"
    assert engine.decide("write", "tools[1]/helper.mjs").effect == "hard_deny"
    assert engine.decide("write", "tools1/check.mjs").effect != "hard_deny"


def test_a_workspace_ask_for_read_only_git_is_kept() -> None:
    workspace_policy = Policy(
        rules=(
            _rule("shell-default-ask", ["shell"], ["*"], "ask", "medium"),
            _rule("ask-status", ["shell"], ["git status*"], "ask", "low"),
        ),
        default="ask",
    )
    engine = PolicyEngine(workspace_policy, baseline=default_policy())
    assert engine.decide_shell(["git", "status"]).effect == "ask"
    assert PolicyEngine(default_policy()).decide_shell(["git", "status"]).effect == "allow"


def test_git_paths_are_normalized_at_the_root_too() -> None:
    engine = _engine(_rule("read-notes", ["read"], ["notes.txt"], "deny"))
    assert engine.decide_shell(["git", "diff", "--", "./notes.txt"]).effect == "deny"
    assert engine.decide_shell(["git", "diff", "--", "notes.txt"], cwd=".").effect == "deny"


# ---- tools and providers -------------------------------------------------------


def test_an_advertised_schema_without_additional_properties_accepts_extra_keys() -> None:
    assert _schema_problem({"type": "object", "properties": {}}, {"key": "value"}) is None
    strict = {"type": "object", "properties": {}, "additionalProperties": False}
    assert _schema_problem(strict, {"key": "value"}) is not None


def test_replayed_anthropic_tool_uses_follow_renamed_ids() -> None:
    messages: list[dict] = [{"role": "user", "content": "go"}]
    for index in range(2):
        messages.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": "X", "type": "function",
                     "function": {"name": "read_file", "arguments": "{}"}}
                ],
                "provider_meta": {
                    "anthropic_content": [
                        {"type": "thinking", "thinking": "t", "signature": "s"},
                        {"type": "tool_use", "id": "X", "name": "read_file", "input": {}},
                    ]
                },
            }
        )
        messages.append({"role": "tool", "tool_call_id": "X", "content": f"result {index}"})
    _, converted = convert_messages_for_anthropic(messages)
    uses = [b["id"] for m in converted for b in m["content"]
            if isinstance(b, dict) and b.get("type") == "tool_use"]
    results = [b["tool_use_id"] for m in converted for b in m["content"]
               if isinstance(b, dict) and b.get("type") == "tool_result"]
    assert uses == ["X", "X_2"] and results == ["X", "X_2"]
    assert converted[3]["content"][0] == {"type": "thinking", "thinking": "t", "signature": "s"}


def test_deeply_nested_tool_arguments_do_not_abort_the_replay() -> None:
    assert _tool_input("[" * 100_000 + "]" * 100_000) == {}
    assert _tool_input('{"a": 1}') == {"a": 1}

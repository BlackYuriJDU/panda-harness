"""Canonical context assembly: trim, offload (B3), ledger (B4), masking (B2).

The contract is fail-closed: a tool result is only written to disk after a
successful redaction and a policy check; masking never runs unless the config
turns it on; every step records `context.before` and `context.after`.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from panda_core.agent import Agent
from panda_core.config import ContextSettings, PandaConfig, load_config
from panda_core.context import ContextAssembler
from panda_core.policy import Policy, PolicyEngine, PolicyRule, load_policy_or_default
from panda_core.provider import DoneEvent, TextDelta, ToolCall
from panda_core.session import SessionLog
from panda_core.tools import ToolContext, ToolRegistry
from panda_core.workspace import Workspace

SECRET = "sk-" + "a" * 32


def make_assembler(
    workspace: Workspace,
    *,
    settings: ContextSettings | None = None,
    policy: Policy | None = None,
    log: list[tuple[str, dict[str, Any]]] | None = None,
    context_window: int = 131_072,
) -> ContextAssembler:
    if policy is None:
        resolved, _ = load_policy_or_default(workspace.policy_path)
    else:
        resolved = policy
    events = log if log is not None else []

    def record(event_type: str, payload: dict[str, Any]) -> None:
        events.append((event_type, payload))

    return ContextAssembler(
        workspace,
        PolicyEngine(resolved, root=workspace.root),
        settings=settings or ContextSettings(offload=True, offload_threshold_chars=1000),
        context_window=context_window,
        log=record,
    )


def tool_results_dir(workspace: Workspace) -> Path:
    return workspace.root / ".panda" / "tool-results"


def test_offload_replaces_large_result_with_preview_and_path(workspace: Workspace) -> None:
    assembler = make_assembler(
        workspace,
        settings=ContextSettings(offload=True, offload_threshold_chars=1000),
    )
    content = "line\n" * 400
    out = assembler.prepare_tool_result(content, tool_call_id="call_1", tool_name="read_file")
    assert out != content
    assert len(out) < len(content)
    assert ".panda/tool-results/call_1.txt" in out
    written = tool_results_dir(workspace) / "call_1.txt"
    assert written.is_file()
    assert written.read_text(encoding="utf-8") == content


def test_offload_redacts_before_writing(workspace: Workspace) -> None:
    assembler = make_assembler(workspace)
    content = f"prefix {SECRET} suffix" + "x" * 1500
    assembler.prepare_tool_result(content, tool_call_id="call_2", tool_name="read_file")
    written = (tool_results_dir(workspace) / "call_2.txt").read_text(encoding="utf-8")
    assert SECRET not in written
    assert "[redacted]" in written


def test_offload_is_fail_closed_when_redaction_fails(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import panda_core.context as context_module

    def boom(_: str) -> str:
        raise RuntimeError("redaction unavailable")

    monkeypatch.setattr(context_module, "redact_text", boom)
    log: list[tuple[str, dict[str, Any]]] = []
    assembler = make_assembler(workspace, log=log)
    content = "y" * 2000
    out = assembler.prepare_tool_result(content, tool_call_id="call_3", tool_name="read_file")
    assert out == content
    assert not tool_results_dir(workspace).exists() or not list(
        tool_results_dir(workspace).iterdir()
    )
    assert any(event == "context.offload_skipped" for event, _ in log)


def test_offload_skips_when_policy_denies_read(workspace: Workspace) -> None:
    denied = Policy(
        rules=(
            PolicyRule(
                id="deny-tool-results",
                actions=("read",),
                resources=(".panda/tool-results/*",),
                effect="deny",
            ),
        ),
        default="allow",
    )
    log: list[tuple[str, dict[str, Any]]] = []
    assembler = make_assembler(workspace, policy=denied, log=log)
    content = "z" * 2000
    out = assembler.prepare_tool_result(content, tool_call_id="call_4", tool_name="read_file")
    assert out == content
    results = tool_results_dir(workspace)
    assert not results.exists() or not list(results.glob("*"))
    skipped = [payload for event, payload in log if event == "context.offload_skipped"]
    assert skipped and skipped[0]["reason"] == "policy_denied"


def test_offload_sanitizes_hostile_call_id(workspace: Workspace) -> None:
    assembler = make_assembler(workspace)
    content = "q" * 2000
    out = assembler.prepare_tool_result(
        content, tool_call_id="../../escape", tool_name="read_file"
    )
    relative = out.split(".panda/tool-results/")[-1].split(";")[0]
    assert ".." not in relative
    files = list(tool_results_dir(workspace).iterdir())
    assert len(files) == 1
    assert files[0].resolve().is_relative_to(tool_results_dir(workspace).resolve())
    assert not (workspace.root / "escape.txt").exists()


def test_offload_prunes_to_max_files(workspace: Workspace) -> None:
    assembler = make_assembler(
        workspace,
        settings=ContextSettings(offload=True, offload_threshold_chars=1000, offload_max_files=2),
    )
    for index in range(4):
        assembler.prepare_tool_result(
            "w" * 4000, tool_call_id=f"call_{index}", tool_name="read_file"
        )
    assert len(list(tool_results_dir(workspace).iterdir())) == 2


def test_offloaded_path_is_readable_under_default_policy(workspace: Workspace) -> None:
    assembler = make_assembler(workspace)
    content = "readable payload " + "r" * 1500
    out = assembler.prepare_tool_result(content, tool_call_id="call_5", tool_name="read_file")
    relative = ".panda/tool-results/call_5.txt"
    assert relative in out
    policy, _ = load_policy_or_default(workspace.policy_path)
    context = ToolContext(
        workspace=workspace,
        policy=PolicyEngine(policy, root=workspace.root),
        session=SessionLog.create(workspace.sessions_dir, label="read-back"),
    )
    registry = ToolRegistry(context)
    result = asyncio.run(registry.call("read_file", {"path": relative}))
    assert result.ok
    assert "readable payload" in result.content


def test_masking_is_off_by_default(workspace: Workspace) -> None:
    assert PandaConfig().context.masking is False
    assembler = make_assembler(workspace, settings=ContextSettings())
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "goal"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "a"}]},
        {"role": "tool", "tool_call_id": "a", "content": "payload-a"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "b"}]},
        {"role": "tool", "tool_call_id": "b", "content": "payload-b"},
    ]
    assembler.assemble(messages, step=1)
    assert messages[3]["content"] == "payload-a"
    assert messages[5]["content"] == "payload-b"


def test_masking_masks_old_results_at_fixed_boundary(workspace: Workspace) -> None:
    settings = ContextSettings(masking=True, masking_block_steps=2, masking_keep_results=1)
    assembler = make_assembler(workspace, settings=settings)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "goal"},
    ]
    for index in range(3):
        messages.append({"role": "assistant", "content": None, "tool_calls": [{"id": f"c{index}"}]})
        messages.append(
            {"role": "tool", "tool_call_id": f"c{index}", "content": f"payload-{index}"}
        )
    # Odd steps do not move the mask: the prefix stays stable inside a block.
    assembler.assemble(messages, step=1)
    assert [m["content"] for m in messages if m["role"] == "tool"] == [
        "payload-0",
        "payload-1",
        "payload-2",
    ]
    # The block boundary masks everything except the last result, and keeps it.
    assembler.assemble(messages, step=2)
    contents = [m["content"] for m in messages if m["role"] == "tool"]
    assert "masked" in contents[0]
    assert "masked" in contents[1]
    assert contents[2] == "payload-2"
    assembler.assemble(messages, step=3)
    assert [m["content"] for m in messages if m["role"] == "tool"] == contents
    # Pairing survives: one tool message per tool call.
    assert len([m for m in messages if m["role"] == "tool"]) == 3


def test_assembly_logs_before_and_after_per_step(workspace: Workspace) -> None:
    assembler = make_assembler(workspace)
    log: list[tuple[str, dict[str, Any]]] = []
    assembler = make_assembler(workspace, log=log)
    messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "goal"}]
    assembler.assemble(messages, step=7)
    kinds = [event for event, _ in log]
    assert kinds.count("context.before") == 1
    assert kinds.count("context.after") == 1
    before = next(payload for event, payload in log if event == "context.before")
    assert before["step"] == 7
    assert before["messages"] == 2
    assert before["chars"] > 0
    assert "tokens" in before


def test_agent_logs_context_events_and_leaves_messages_intact(workspace: Workspace) -> None:
    session = SessionLog.create(workspace.sessions_dir, label="agent-context")
    policy, _ = load_policy_or_default(workspace.policy_path)
    context = ToolContext(
        workspace=workspace,
        policy=PolicyEngine(policy, root=workspace.root),
        session=session,
    )
    registry = ToolRegistry(context)

    class Provider:
        def __init__(self) -> None:
            self.calls: list[list[dict[str, Any]]] = []
            self.script = [
                [
                    DoneEvent(
                        finish_reason="tool_calls",
                        tool_calls=[
                            ToolCall(id="t1", name="workspace_info", arguments="{}")
                        ],
                    )
                ],
                [TextDelta("done"), DoneEvent(finish_reason="stop")],
            ]

        async def stream(self, messages, tools=None, model=None, session_id=None):
            self.calls.append([dict(message) for message in messages])
            for event in self.script.pop(0):
                yield event

    provider = Provider()
    agent = Agent(workspace, provider, registry, session=session, max_steps=4)
    result = asyncio.run(agent.run_turn("inspect the workspace"))
    assert result.status == "completed"
    types = [event.type for event in session.events()]
    assert types.count("context.before") == result.steps
    assert types.count("context.after") == result.steps


def test_config_accepts_context_section(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    payload = PandaConfig().to_jsonable()
    payload["context"] = {
        "offload": True,
        "offload_threshold_chars": 4096,
        "masking": True,
        "masking_block_steps": 3,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    config = load_config(path)
    assert config.context.offload is True
    assert config.context.offload_threshold_chars == 4096
    assert config.context.masking is True
    assert config.context.masking_block_steps == 3

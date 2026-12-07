"""MCP client bridge: registration, per-call approval, env scrubbing, failure."""

from __future__ import annotations

import asyncio
import sys

from panda_core.config import MCPServerSettings
from panda_core.policy import PolicyEngine, load_policy_or_default
from panda_core.session import SessionLog
from panda_core.tools import ApprovalRequest, ToolContext, ToolRegistry

SERVER = r'''
import json
import os
import sys

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        message = json.loads(line)
    except json.JSONDecodeError:
        continue
    method = message.get("method")
    request_id = message.get("id")
    if method == "initialize":
        result = {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake", "version": "0"},
        }
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": "echo",
                    "description": "Echo the text back.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"text": {"type": "string"}},
                        "required": ["text"],
                    },
                },
                {
                    "name": "env_peek",
                    "description": "Report selected environment values.",
                    "inputSchema": {"type": "object", "properties": {}},
                },
            ]
        }
    elif method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if name == "echo":
            result = {
                "content": [{"type": "text", "text": str(arguments.get("text", ""))}],
                "isError": False,
            }
        elif name == "env_peek":
            text = json.dumps(
                {
                    "api_key": os.environ.get("OPENCODE_API_KEY", "missing"),
                    "extra": os.environ.get("EXTRA_SETTING", "missing"),
                }
            )
            result = {"content": [{"type": "text", "text": text}], "isError": False}
        else:
            result = {"content": [{"type": "text", "text": "unknown tool"}], "isError": True}
    else:
        continue
    if request_id is not None:
        print(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}), flush=True)
'''


def install_fake(
    workspace,
    tmp_path,
    *,
    env: dict[str, str] | None = None,
    command: list[str] | None = None,
    timeout: float = 20.0,
) -> None:
    script = tmp_path / "fake_mcp_server.py"
    script.write_text(SERVER, encoding="utf-8")
    workspace.config.mcp.servers["fake"] = MCPServerSettings(
        command=command or [sys.executable, str(script)],
        env=env or {},
        timeout_seconds=timeout,
    )


def make_registry(workspace, *, approver=None) -> tuple[ToolRegistry, SessionLog]:
    session = SessionLog.create(workspace.sessions_dir, label="mcp-test")
    policy, _ = load_policy_or_default(workspace.policy_path)
    ctx = ToolContext(
        workspace=workspace,
        policy=PolicyEngine(policy, root=workspace.root),
        session=session,
        approve=approver,
    )
    return ToolRegistry(ctx), session


def test_mcp_tools_register_and_call(workspace, tmp_path) -> None:
    install_fake(workspace, tmp_path)
    seen: list[ApprovalRequest] = []

    async def approve(request: ApprovalRequest) -> bool:
        seen.append(request)
        return True

    registry, session = make_registry(workspace, approver=approve)

    async def scenario():
        added = await registry.ensure_mcp()
        assert added == ["mcp__fake__echo", "mcp__fake__env_peek"]
        result = await registry.call("mcp__fake__echo", {"text": "hello mcp"})
        await registry.close_mcp()
        return result

    result = asyncio.run(scenario())
    assert result.ok, result.content
    assert "hello mcp" in result.content
    # Default policy for `tool` is ask: the call only ran with the approver.
    assert seen and seen[0].tool == "mcp__fake__echo"
    calls = [event.data for event in session.events() if event.type == "mcp.call"]
    assert calls and calls[-1]["server"] == "fake"
    assert calls[-1]["args_sha256"] and calls[-1]["result_sha256"]
    ledger = session.path.read_text(encoding="utf-8")
    assert "hello mcp" not in ledger  # hashes only, never the payload


def test_mcp_call_needs_approval(workspace, tmp_path) -> None:
    install_fake(workspace, tmp_path)
    registry, _ = make_registry(workspace)

    async def scenario():
        await registry.ensure_mcp()
        result = await registry.call("mcp__fake__echo", {"text": "x"})
        await registry.close_mcp()
        return result

    result = asyncio.run(scenario())
    assert result.blocked
    assert "approval is required" in result.content


def test_mcp_server_never_inherits_harness_secrets(workspace, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", "sk-test-must-not-leak")
    install_fake(workspace, tmp_path, env={"EXTRA_SETTING": "explicit"})

    async def approve(request: ApprovalRequest) -> bool:
        return True

    registry, _ = make_registry(workspace, approver=approve)

    async def scenario():
        await registry.ensure_mcp()
        result = await registry.call("mcp__fake__env_peek", {})
        await registry.close_mcp()
        return result

    result = asyncio.run(scenario())
    assert result.ok, result.content
    assert "sk-test-must-not-leak" not in result.content
    assert '"api_key": "missing"' in result.content
    assert '"extra": "explicit"' in result.content


def test_mcp_start_failure_is_logged_not_raised(workspace, tmp_path) -> None:
    install_fake(workspace, tmp_path, command=["definitely-not-a-program-xyz"])
    registry, session = make_registry(workspace)

    async def scenario():
        added = await registry.ensure_mcp()
        await registry.close_mcp()
        return added

    assert asyncio.run(scenario()) == []
    errors = [event.data for event in session.events() if event.type == "mcp.error"]
    assert errors and errors[0]["server"] == "fake"

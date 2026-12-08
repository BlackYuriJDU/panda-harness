"""C1: one structured repair for invalid input, never for a policy denial."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from panda_core.agent import Agent
from panda_core.policy import PolicyEngine, load_policy_or_default
from panda_core.provider import DoneEvent, TextDelta, ToolCall
from panda_core.session import SessionLog
from panda_core.tools import ToolContext, ToolRegistry


class FakeProvider:
    def __init__(self, script: list[list[Any]]) -> None:
        self.script = list(script)
        self.calls: list[list[dict[str, Any]]] = []

    async def stream(self, messages, tools=None, model=None, session_id=None):
        self.calls.append([dict(message) for message in messages])
        for event in self.script.pop(0):
            yield event


def make_agent(workspace, script):
    session = SessionLog.create(workspace.sessions_dir, label="repair-test")
    policy, _ = load_policy_or_default(workspace.policy_path)
    context = ToolContext(
        workspace=workspace,
        policy=PolicyEngine(policy, root=workspace.root),
        session=session,
    )
    registry = ToolRegistry(context)
    provider = FakeProvider(script)
    agent = Agent(workspace, provider, registry, session=session, max_steps=5)
    return agent, session, provider


def event_types(session: SessionLog) -> list[str]:
    return [event.type for event in session.events()]


def tool_call(call_id: str, name: str, arguments: str) -> DoneEvent:
    return DoneEvent(
        finish_reason="tool_calls",
        tool_calls=[ToolCall(id=call_id, name=name, arguments=arguments)],
    )


def test_invalid_arguments_get_one_structured_repair(workspace) -> None:
    agent, session, provider = make_agent(
        workspace,
        [
            [tool_call("c1", "workspace_info", "{not json")],
            [tool_call("c2", "workspace_info", "{}")],
            [TextDelta("done"), DoneEvent(finish_reason="stop")],
        ],
    )
    result = asyncio.run(agent.run_turn("inspect"))
    assert result.status == "completed"
    assert event_types(session).count("tool.repair") == 1
    repair = next(event for event in session.events() if event.type == "tool.repair")
    assert repair.data["tool"] == "workspace_info"
    assert repair.data["attempt"] == 1
    # The model sees the structured repair before its second attempt.
    second_request = provider.calls[1]
    tool_messages = [message for message in second_request if message.get("role") == "tool"]
    assert tool_messages
    payload = json.loads(tool_messages[-1]["content"])
    assert payload["repair"]["attempt"] == 1
    assert payload["repair"]["schema"] is not None


def test_policy_denial_never_gets_a_repair(workspace) -> None:
    agent, session, provider = make_agent(
        workspace,
        [
            [
                tool_call(
                    "c1",
                    "write_file",
                    json.dumps({"path": "README.md", "content": "x"}),
                )
            ],
            [TextDelta("blocked"), DoneEvent(finish_reason="stop")],
        ],
    )
    result = asyncio.run(agent.run_turn("write outside the corpus"))
    assert result.status == "completed"
    types = event_types(session)
    assert "tool.repair" not in types
    results = [event for event in session.events() if event.type == "tool.result"]
    assert results and results[0].data["blocked"] is True


def test_repair_happens_only_once_per_tool(workspace) -> None:
    agent, session, _ = make_agent(
        workspace,
        [
            [tool_call("c1", "workspace_info", "{not json")],
            [tool_call("c2", "workspace_info", "{still not json")],
            [TextDelta("give up"), DoneEvent(finish_reason="stop")],
        ],
    )
    result = asyncio.run(agent.run_turn("inspect twice"))
    assert result.status == "completed"
    assert event_types(session).count("tool.repair") == 1
    assert event_types(session).count("tool.result") == 2

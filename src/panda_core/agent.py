"""Autonomous turn/step loop for the Panda harness.

The agent owns the conversation and the tool loop; it does not render. Every
model-visible message and tool result is written to the hash-chained session
ledger before the next step, so a transcript can be reconstructed from
provenance alone. Approvals are explicit events, never implicit consent.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from panda_core.context import ContextAssembler
from panda_core.errors import PandaError, ProviderError
from panda_core.limits import DEFAULT_MAX_STEPS
from panda_core.provider import (
    DoneEvent,
    OpenCodeProvider,
    ProviderEvent,
    TextDelta,
    ToolCallDelta,
    Usage,
    UsageEvent,
)
from panda_core.session import SessionLog
from panda_core.tools import ApprovalRequest, ToolRegistry, ToolResult
from panda_core.workspace import Workspace

DEFAULT_SYSTEM_CHARS = 24_000
LOG_STRING_LIMIT = 8_000
LOG_LIST_LIMIT = 200

SYSTEM_PROMPT = """You are Panda, a fail-closed biomedical evidence harness.

You operate inside a research corpus and you are judged by provenance, not by
enthusiasm. Follow these rules in order:

1. Every claim carries a `study_id` and a `track` (`public`, `simulated`, `real`).
2. Every number resolves to an `evidence_id`; every claim resolves to
   `evidence_ids` and `number_ids`. If a link does not resolve, say so.
3. Evidence must resolve to `source_path:source_line`, a hash, and a license.
   Restricted or non-commercial sources are metadata-only: never copy payloads.
4. Never fabricate a citation, a number, a license, or a validation result.
5. Run the `validate` tool after changing corpus content. Its report is
   authoritative; do not reimplement or rationalize its checks. A failing check
   is a stop condition.
6. A policy block is final. Do not retry the same action through another tool.
7. Never read, print, or persist secrets. Never push, publish, or rewrite git
   history. Those require a human outside this harness.
8. This is research tooling. Do not give clinical advice or interpret results
   as medical guidance.
9. Separate observation, inference, and unknown. State what would falsify a
   claim.

Workspace root: {root}
Validator: {validator} (exists: {validator_exists})
Provider: {provider} ({base_url})
Model: {model}
Active study: {study}

Corpus rules live in the workspace instructions below. When they conflict with
your habits, the corpus wins. Cite concrete locations as `path:line`.

Workspace instructions:
{instructions}
"""


@dataclass(frozen=True)
class AgentEvent:
    kind: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class TurnResult:
    status: str
    text: str = ""
    steps: int = 0
    tool_calls: int = 0
    usage: Usage = field(default_factory=Usage)
    context_tokens: int = 0
    context_window: int = 0
    session_id: str | None = None

    @property
    def context_ratio(self) -> float:
        if not self.context_window:
            return 0.0
        return min(1.0, self.context_tokens / self.context_window)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "text": self.text,
            "steps": self.steps,
            "tool_calls": self.tool_calls,
            "usage": self.usage.to_dict(),
            "context_tokens": self.context_tokens,
            "context_window": self.context_window,
            "context_ratio": round(self.context_ratio, 4),
            "session_id": self.session_id,
        }

def _shrink(value: Any, *, limit: int = LOG_STRING_LIMIT) -> Any:
    if isinstance(value, str):
        if len(value) <= limit:
            return value
        return value[:limit] + f"\n[truncated {len(value) - limit} chars]"
    if isinstance(value, dict):
        return {str(key): _shrink(item, limit=limit) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        items = [_shrink(item, limit=limit) for item in value[:LOG_LIST_LIMIT]]
        if len(value) > LOG_LIST_LIMIT:
            items.append(f"[truncated {len(value) - LOG_LIST_LIMIT} items]")
        return items
    return value


def _usage_sum(left: Usage, right: Usage) -> Usage:
    return Usage(
        prompt_tokens=left.prompt_tokens + right.prompt_tokens,
        completion_tokens=left.completion_tokens + right.completion_tokens,
        total_tokens=left.total_tokens + right.total_tokens,
        cached_tokens=left.cached_tokens + right.cached_tokens,
        cache_write_tokens=left.cache_write_tokens + right.cache_write_tokens,
        cost_usd=(
            None
            if left.cost_usd is None and right.cost_usd is None
            else (left.cost_usd or 0.0) + (right.cost_usd or 0.0)
        ),
    )


def _messages_chars(messages: list[dict[str, Any]]) -> int:
    total = 0
    for message in messages:
        try:
            total += len(json.dumps(message, ensure_ascii=False, default=str))
        except (TypeError, ValueError):
            total += len(str(message))
    return total


def _read_instructions(workspace: Workspace, limit: int = DEFAULT_SYSTEM_CHARS) -> str:
    path: Path = workspace.instructions_path
    if not path.is_file():
        return "(no workspace instructions file)"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "(workspace instructions unreadable)"
    return text[:limit] + ("\n[truncated]" if len(text) > limit else "")


def build_system_prompt(
    workspace: Workspace,
    *,
    active_study: str | None = None,
    instructions: str | None = None,
) -> str:
    config = workspace.config
    provider = config.provider
    return SYSTEM_PROMPT.format(
        root=workspace.root.as_posix(),
        validator=config.validator,
        validator_exists=str(workspace.validator_path.is_file()).lower(),
        provider=provider.name,
        base_url=provider.base_url,
        model=config.model,
        study=active_study or "(none selected; use study_list first)",
        instructions=instructions if instructions is not None else _read_instructions(workspace),
    )


class Agent:
    def __init__(
        self,
        workspace: Workspace,
        provider: OpenCodeProvider,
        tools: ToolRegistry,
        *,
        session: SessionLog | None = None,
        model: str | None = None,
        max_steps: int = DEFAULT_MAX_STEPS,
        active_study: str | None = None,
        approver: Callable[[ApprovalRequest], Awaitable[bool]] | None = None,
        on_event: Callable[[AgentEvent], None] | None = None,
        private: bool = False,
        context_window: int | None = None,
        max_tokens: int | None = None,
        max_cost_usd: float | None = None,
    ) -> None:
        self.workspace = workspace
        self.provider = provider
        self.tools = tools
        self.session = session if session is not None else tools.ctx.session
        self.model = model or workspace.config.model
        self.max_steps = max(1, int(max_steps))
        self.max_tokens = max(0, int(max_tokens)) if max_tokens else None
        self.max_cost_usd = float(max_cost_usd) if max_cost_usd else None
        self.active_study = active_study
        self.private = private
        self._approver = approver
        self._on_event = on_event
        self.context_window = context_window or workspace.config.provider.context_window
        self.context = ContextAssembler(
            workspace,
            self.tools.ctx.policy,
            settings=workspace.config.context,
            context_window=self.context_window,
            log=self._log,
        )
        self.messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": build_system_prompt(workspace, active_study=active_study),
            }
        ]
        self.turn_index = 0
        self.last_usage = Usage()
        self.usage_total = Usage()
        self.last_context_tokens = 0
        self.last_steps = 0
        self._cancelled = False
        self._ledger_failed = False
        self._ledger_error = ""
        self._repairs: dict[str, int] = {}
        # The tool context is shared: one policy, one session, one approver.
        if self.session is not None:
            self.tools.ctx.session = self.session
        self.tools.ctx.approve = self._approve
        self.tools.ctx.active_study = active_study

    # ---- observability ----
    def _emit(self, kind: str, **data: Any) -> None:
        if self._on_event is not None:
            # A UI callback must never break a turn.
            with contextlib.suppress(Exception):
                self._on_event(AgentEvent(kind=kind, data=data))

    def _log(self, event_type: str, data: dict[str, Any] | None = None) -> None:
        if self.session is None:
            return
        try:
            if self.session.is_closed():
                return
            self.session.append(event_type, _shrink(data or {}))
        except (PandaError, OSError) as exc:
            # A turn without a verifiable ledger cannot claim success.
            self._ledger_failed = True
            self._ledger_error = f"{event_type}: {exc}"
            self._emit("log_error", event_type=event_type)

    async def _approve(self, request: ApprovalRequest) -> bool:
        record = request.to_dict()
        preview = record.pop("preview", "")
        # The diff can contain credential material from a file the read policy
        # would refuse; the ledger keeps only a digest of it.
        digest = hashlib.sha256(preview.encode("utf-8")).hexdigest() if preview else ""
        record["preview_sha256"] = digest
        record["preview_chars"] = len(preview)
        self._log("approval.request", record)
        self._emit("approval_request", **request.to_dict())
        approved = False
        if self._approver is not None:
            try:
                approved = bool(await self._approver(request))
            except Exception:  # noqa: BLE001
                approved = False
        self._log(
            "approval.decision",
            {"tool": request.tool, "action": request.action, "approved": approved},
        )
        self._emit(
            "approval_decision",
            tool=request.tool,
            action=request.action,
            approved=approved,
        )
        return approved

    @property
    def context_ratio(self) -> float:
        if not self.context_window:
            return 0.0
        return min(1.0, self.last_context_tokens / self.context_window)

    def _budget_exceeded(self) -> bool:
        """Token budget always applies; cost only when the provider reports it."""

        if self.max_tokens and self.usage_total.total_tokens >= self.max_tokens:
            return True
        if self.max_cost_usd and self.usage_total.cost_usd is not None:
            return self.usage_total.cost_usd >= self.max_cost_usd
        return False
    # ---- context ----
    def estimate_context_tokens(self) -> int:
        return max(0, _messages_chars(self.messages) // 4)

    def _trim(self) -> None:
        # Kept as a thin wrapper: `assemble` is the only place that mutates the
        # conversation, so trim, masking and offload cannot drift apart.
        self.context.trim(self.messages)
        self.last_context_tokens = self.estimate_context_tokens()

    # ---- turn ----
    async def run_turn(self, user_message: str) -> TurnResult:
        text = user_message.strip()
        if not text:
            raise ValueError("user message is empty")
        self.turn_index += 1
        turn = self.turn_index
        self._repairs = {}
        self._log(
            "turn.start",
            {
                "turn": turn,
                "model": self.model,
                "max_steps": self.max_steps,
                "active_study": self.active_study,
            },
        )
        if self.private:
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            self._log("message.user", {"sha256": digest, "chars": len(text), "private": True})
        else:
            self._log("message.user", {"content": text, "chars": len(text)})
        self._emit("turn_start", turn=turn, model=self.model)
        self.messages.append({"role": "user", "content": text})

        steps = 0
        tool_calls = 0
        texts: list[str] = []
        usage = Usage()
        status = "completed"
        try:
            await self.tools.ensure_mcp()
            while steps < self.max_steps:
                if self._ledger_failed:
                    status = "unverified"
                    break
                steps += 1
                self.context.assemble(self.messages, step=steps)
                step_parts: list[str] = []
                calls: list[Any] = []
                usage_box: list[Usage] = [Usage()]
                async for event in self.provider.stream(
                    self.messages,
                    self.tools.to_openai(),
                    model=self.model,
                    session_id=self.session_id,
                ):
                    self._handle_provider_event(event, step_parts, usage_box, calls)
                step_usage = usage_box[0]
                step_text = "".join(step_parts)
                if step_text:
                    texts.append(step_text)
                assistant: dict[str, Any] = {"role": "assistant", "content": step_text or None}
                if calls:
                    assistant["tool_calls"] = [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {"name": call.name, "arguments": call.arguments},
                            **(
                                {"provider_meta": call.metadata}
                                if getattr(call, "metadata", None)
                                else {}
                            ),
                        }
                        for call in calls
                    ]
                self.messages.append(assistant)
                self._log(
                    "message.assistant",
                    {
                        "content": step_text,
                        "chars": len(step_text),
                        "tool_calls": [call.name for call in calls],
                    },
                )
                if step_usage.total_tokens or step_usage.prompt_tokens:
                    usage = _usage_sum(usage, step_usage)
                    self.last_usage = step_usage
                    self.last_context_tokens = step_usage.prompt_tokens
                else:
                    self.last_context_tokens = self.estimate_context_tokens()
                self.usage_total = _usage_sum(self.usage_total, step_usage)
                if self._budget_exceeded():
                    status = "budget_exceeded"
                    self._log(
                        "budget.exceeded",
                        {
                            "max_tokens": self.max_tokens,
                            "max_cost_usd": self.max_cost_usd,
                            "usage": self.usage_total.to_dict(),
                        },
                    )
                    self._emit(
                        "budget_exceeded",
                        max_tokens=self.max_tokens,
                        max_cost_usd=self.max_cost_usd,
                        usage=self.usage_total.to_dict(),
                    )
                    break
                if not calls:
                    break
                for call in calls:
                    if self._ledger_failed:
                        self.messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call.id,
                                "content": "aborted: session ledger failure",
                            }
                        )
                        continue
                    tool_calls += 1
                    self._log(
                        "tool.call",
                        {"id": call.id, "name": call.name, "arguments": call.arguments},
                    )
                    if self._ledger_failed:
                        self.messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call.id,
                                "content": "aborted: session ledger failure",
                            }
                        )
                        continue
                    self._emit(
                        "tool_call",
                        id=call.id,
                        name=call.name,
                        arguments=call.arguments,
                    )
                    result = await self._execute_tool(call)
                    self._log(
                        "tool.result",
                        {
                            "id": call.id,
                            "name": call.name,
                            "ok": result.ok,
                            "blocked": getattr(result, "blocked", False),
                            "content": result.content,
                        },
                    )
                    self._emit(
                        "tool_result",
                        id=call.id,
                        name=call.name,
                        ok=result.ok,
                        blocked=getattr(result, "blocked", False),
                        content=result.content,
                    )
                    content = self.context.prepare_tool_result(
                        result.content, tool_call_id=call.id, tool_name=call.name
                    )
                    self.messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": content,
                        }
                    )
                if self._ledger_failed:
                    status = "unverified"
                    break
                if steps >= self.max_steps:
                    status = "max_steps"
        except asyncio.CancelledError:
            self._log(
                "turn.end",
                {"turn": turn, "status": "cancelled", "steps": steps, "tool_calls": tool_calls},
            )
            self._emit("turn_end", status="cancelled", steps=steps)
            raise
        except PandaError as exc:
            self._log("error", {"code": exc.code, "message": exc.message})
            self._emit("error", code=exc.code, message=exc.message)
            raise
        if self._ledger_failed:
            status = "unverified"
        self._log(
            "turn.end",
            {
                "turn": turn,
                "status": status,
                "steps": steps,
                "tool_calls": tool_calls,
                "usage": usage.to_dict(),
                "text_chars": sum(len(part) for part in texts),
            },
        )
        self.last_steps = steps
        self._emit("turn_end", status=status, steps=steps)
        return TurnResult(
            status=status,
            text="\n\n".join(texts).strip(),
            steps=steps,
            tool_calls=tool_calls,
            usage=usage,
            context_tokens=self.last_context_tokens,
            context_window=self.context_window,
            session_id=self.session.session_id if self.session else None,
        )

    def _handle_provider_event(
        self,
        event: ProviderEvent,
        step_parts: list[str],
        usage_box: list[Usage],
        calls: list[Any],
    ) -> None:
        if isinstance(event, TextDelta):
            step_parts.append(event.text)
            self._emit("text_delta", text=event.text)
        elif isinstance(event, UsageEvent):
            usage_box[0] = event.usage
            self._emit("usage", **event.usage.to_dict())
        elif isinstance(event, ToolCallDelta):
            self._emit(
                "tool_delta",
                index=event.index,
                name=event.name or "",
                arguments=event.arguments,
            )
        elif isinstance(event, DoneEvent):
            calls.extend(event.tool_calls)

    async def _execute_tool(self, call: Any) -> ToolResult:
        try:
            arguments = call.parsed_arguments()
        except ProviderError as exc:
            result = ToolResult(
                ok=False,
                content=json.dumps({"ok": False, "error": exc.message}, ensure_ascii=False),
                data={"code": "invalid_input"},
            )
        else:
            result = await self.tools.call(call.name, arguments)
        return self._repair(result, call)

    def _repair(self, result: ToolResult, call: Any) -> ToolResult:
        """Give one structured repair per tool and turn; never for policy.

        Invalid input is a model mistake the model can fix if it sees the schema.
        A policy denial is final: retrying it through another shape is exactly
        what the fail-closed contract forbids.
        """

        if result.ok or result.blocked:
            return result
        code = str(result.data.get("code") or "")
        if code != "invalid_input":
            return result
        attempts = self._repairs.get(call.name, 0)
        if attempts >= 1:
            return result
        self._repairs[call.name] = attempts + 1
        spec = next((item for item in self.tools.specs() if item.name == call.name), None)
        error = str(result.data.get("error") or result.content)[:2_000]
        structured = {
            "ok": False,
            "tool": call.name,
            "error_kind": "invalid_input",
            "error": error,
            "repair": {
                "attempt": 1,
                "max_attempts": 1,
                "instruction": (
                    "Your arguments were rejected. Call this tool once more with "
                    "valid JSON that matches the schema; do not retry a policy denial."
                ),
                "schema": spec.parameters if spec is not None else None,
            },
        }
        self._log("tool.repair", {"tool": call.name, "attempt": 1, "error": error})
        self._emit("tool_repair", tool=call.name, attempt=1)
        return ToolResult(
            ok=False,
            content=json.dumps(structured, ensure_ascii=False),
            data={"code": "invalid_input", "repair": 1},
        )

    # ---- conversation control ----
    def set_model(self, model: str) -> None:
        self.model = model
        self.messages[0] = {
            "role": "system",
            "content": build_system_prompt(self.workspace, active_study=self.active_study),
        }

    def set_active_study(self, study_id: str | None) -> None:
        self.active_study = study_id
        self.tools.ctx.active_study = study_id
        self.messages[0] = {
            "role": "system",
            "content": build_system_prompt(self.workspace, active_study=study_id),
        }

    def reset_conversation(self) -> None:
        self.messages = [self.messages[0]]
        self.last_context_tokens = 0
        self.last_usage = Usage()

    @property
    def session_id(self) -> str | None:
        return self.session.session_id if self.session else None


__all__ = [
    "DEFAULT_MAX_STEPS",
    "Agent",
    "AgentEvent",
    "SYSTEM_PROMPT",
    "TurnResult",
    "build_system_prompt",
]
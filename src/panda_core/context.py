"""Canonical context assembly: trim, offload (B3), ledger (B4) and masking (B2).

One place decides what the model sees, so trimming, offloading and masking can
never invalidate each other's work silently. The order is fixed: offload happens
when a tool result arrives, then each step masks (only at block boundaries and
only when enabled), trims, and records `context.before` / `context.after`.

Privacy is fail-closed: a tool result is written to disk only after a successful
redaction and only when the active policy allows the agent to read it back.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from panda_core.config import ContextSettings
from panda_core.policy import PolicyEngine
from panda_core.redact import redact_text
from panda_core.workspace import Workspace

TOOL_RESULTS_RELATIVE = ".panda/tool-results"
OFFLOAD_NOTE = (
    "\n[offloaded {chars} chars to {relative}; "
    "read_file that path to see the full result]"
)
MASK_PLACEHOLDER = (
    "[masked tool result ({chars} chars); re-run the tool or read the offloaded "
    "file if the detail is still needed]"
)
_SAFE_ID = re.compile(r"[^A-Za-z0-9._-]+")
# Trimming never drops the most recent messages (AGT-002).
KEEP_RECENT_MESSAGES = 6
TRIM_MARKER_PREFIX = "[contexto resumido:"

LogFn = Callable[[str, dict[str, Any]], None]


@dataclass(frozen=True)
class AssemblyReport:
    messages: int
    chars: int
    tokens: int
    trimmed: int
    masked: int


def _messages_chars(messages: list[dict[str, Any]]) -> int:
    total = 0
    for message in messages:
        try:
            total += len(json.dumps(message, ensure_ascii=False, default=str))
        except (TypeError, ValueError):
            total += len(str(message))
    return total


def _stats(messages: list[dict[str, Any]], chars_per_token: int) -> dict[str, int]:
    chars = _messages_chars(messages)
    return {
        "messages": len(messages),
        "chars": chars,
        "tokens": chars // max(1, chars_per_token),
    }


class ContextAssembler:
    def __init__(
        self,
        workspace: Workspace,
        policy: PolicyEngine,
        *,
        settings: ContextSettings,
        context_window: int,
        log: LogFn | None = None,
        chars_per_token: int = 4,
    ) -> None:
        self.workspace = workspace
        self.policy = policy
        self.settings = settings
        self.context_window = max(1, context_window)
        self._log = log
        self.chars_per_token = max(1, chars_per_token)
        self.results_dir = workspace.root / TOOL_RESULTS_RELATIVE
        self._summary: dict[str, Any] | None = None
        self._trimmed_total = 0
        self._trimmed_tools: dict[str, int] = {}

    # ---- observability ----
    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self._log is not None:
            self._log(event_type, payload)

    # ---- offload (B3) ----
    def prepare_tool_result(self, content: str, *, tool_call_id: str, tool_name: str) -> str:
        """Offload a large tool result, or return it untouched.

        A skip is never silent: the ledger records why the result stayed inline.
        """

        if not self.settings.offload:
            return content
        if len(content) <= self.settings.offload_threshold_chars:
            return content
        try:
            redacted = redact_text(content)
        except Exception:  # noqa: BLE001 - fail closed on any redaction failure
            self._offload_skipped(tool_name, tool_call_id, "redaction_failed", len(content))
            return content
        filename = self._filename(tool_call_id)
        relative = f"{TOOL_RESULTS_RELATIVE}/{filename}"
        decision = self.policy.decide("read", relative)
        if decision.effect != "allow":
            self._offload_skipped(tool_name, tool_call_id, "policy_denied", len(content))
            return content
        if not self._write(relative, redacted):
            self._offload_skipped(tool_name, tool_call_id, "write_failed", len(content))
            return content
        self._prune()
        self._emit(
            "context.offload",
            {
                "tool": tool_name,
                "tool_call_id": tool_call_id,
                "path": relative,
                "chars": len(content),
                "written_chars": len(redacted),
            },
        )
        preview = redacted[: self.settings.offload_preview_chars]
        return preview + OFFLOAD_NOTE.format(chars=len(content), relative=relative)

    def _offload_skipped(self, tool: str, call_id: str, reason: str, chars: int) -> None:
        self._emit(
            "context.offload_skipped",
            {"tool": tool, "tool_call_id": call_id, "reason": reason, "chars": chars},
        )

    def _filename(self, tool_call_id: str) -> str:
        safe = _SAFE_ID.sub("_", tool_call_id).strip("._")[:80]
        return f"{safe or 'result'}.txt"

    def _write(self, relative: str, text: str) -> bool:
        """Write inside `tool-results`, refusing symlinks and path escapes."""

        root = self.workspace.root.resolve()
        try:
            self.results_dir.mkdir(parents=True, exist_ok=True)
            if self.results_dir.is_symlink():
                return False
            directory = self.results_dir.resolve()
            if not directory.is_relative_to(root):
                return False
            target = directory / Path(relative).name
            if target.is_symlink():
                return False
            if not target.resolve().is_relative_to(directory):
                return False
            descriptor, temp_path = tempfile.mkstemp(prefix=".tmp-", dir=directory)
        except OSError:
            return False
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            with contextlib.suppress(OSError):
                os.chmod(temp_path, 0o600)
            os.replace(temp_path, target)
            return True
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(temp_path)
            return False

    def _prune(self) -> None:
        try:
            files = sorted(
                (entry for entry in self.results_dir.iterdir() if entry.is_file()),
                key=lambda entry: entry.stat().st_mtime,
            )
        except OSError:
            return
        excess = len(files) - self.settings.offload_max_files
        for entry in files[: max(0, excess)]:
            with contextlib.suppress(OSError):
                entry.unlink()

    # ---- masking (B2) ----
    def _mask(self, messages: list[dict[str, Any]], step: int) -> int:
        if step % self.settings.masking_block_steps != 0:
            # Inside a block the prefix stays byte-identical.
            return 0
        tool_indexes = [
            index for index, message in enumerate(messages) if message.get("role") == "tool"
        ]
        keep = self.settings.masking_keep_results
        candidates = tool_indexes[: max(0, len(tool_indexes) - keep)]
        masked = 0
        for index in candidates:
            message = messages[index]
            content = str(message.get("content") or "")
            if content.startswith("[masked tool result"):
                continue
            message["content"] = MASK_PLACEHOLDER.format(chars=len(content))
            masked += 1
        return masked

    # ---- trim ----
    def _budget_chars(self) -> int:
        # Conservative chars-per-token (4) with 10% headroom for tool payloads.
        return max(4_000, int(self.context_window * 4 * 0.9))

    def trim(self, messages: list[dict[str, Any]]) -> int:
        budget = self._budget_chars()
        # The first user message is the goal and the last one is the current
        # request: pin both so trimming can never drop them. The running
        # summary and the most recent messages stay too (AGT-002).
        summary = self._summary if any(m is self._summary for m in messages) else None
        if summary is None:
            self._summary = None
        goal = next((m for m in messages if m.get("role") == "user" and m is not summary), None)
        latest = next(
            (m for m in reversed(messages) if m.get("role") == "user" and m is not summary),
            None,
        )
        pinned = [m for m in (goal, latest, summary) if m is not None]
        removed: list[dict[str, Any]] = []
        # Drop the oldest messages outside the recent window first; only if that
        # is not enough does the window itself give way, so the budget holds.
        for keep_recent in (KEEP_RECENT_MESSAGES, 0):
            while _messages_chars(messages) > budget:
                index = next(
                    (
                        i
                        for i in range(1, max(1, len(messages) - keep_recent))
                        if not any(messages[i] is m for m in pinned)
                    ),
                    None,
                )
                if index is None:
                    break
                end = index + 1
                if messages[index].get("role") in {"assistant", "tool"}:
                    # A tool result goes with the assistant message that asked for it.
                    while end < len(messages) and messages[end].get("role") == "tool":
                        end += 1
                removed.extend(messages[index:end])
                del messages[index:end]
        if removed:
            self._record_trim(messages, removed, budget)
        return len(removed)

    def _record_trim(
        self, messages: list[dict[str, Any]], removed: list[dict[str, Any]], budget: int
    ) -> None:
        for message in removed:
            for call in message.get("tool_calls") or []:
                name = call.get("function", {}).get("name", "?")
                self._trimmed_tools[name] = self._trimmed_tools.get(name, 0) + 1
        self._trimmed_total += len(removed)
        tools = ", ".join(f"{n} x{c}" for n, c in sorted(self._trimmed_tools.items()))
        content = f"{TRIM_MARKER_PREFIX} {self._trimmed_total} mensagens]" + (
            f"\nferramentas usadas nas mensagens removidas: {tools}" if tools else ""
        )
        if self._summary is None:
            # One visible marker in place of everything removed so far, right
            # after the goal so the goal keeps its place at the front.
            goal = next((i for i, m in enumerate(messages) if m.get("role") == "user"), None)
            if goal is not None:
                position = goal + 1
            else:
                position = 1 if messages and messages[0].get("role") == "system" else 0
            self._summary = {"role": "user", "content": content}
            messages.insert(position, self._summary)
        else:
            self._summary["content"] = content
        self._emit(
            "context.trim",
            {
                "dropped_messages": len(removed),
                "removed": len(removed),
                "removed_total": self._trimmed_total,
                "removed_sha256": [
                    hashlib.sha256(
                        json.dumps(message, sort_keys=True, ensure_ascii=False).encode("utf-8")
                    ).hexdigest()
                    for message in removed
                ],
                "budget_chars": budget,
                "chars": _messages_chars(messages),
            },
        )

    # ---- one assembly per step ----
    def assemble(self, messages: list[dict[str, Any]], *, step: int) -> AssemblyReport:
        before = _stats(messages, self.chars_per_token)
        self._emit("context.before", {"step": step, **before})
        masked = self._mask(messages, step) if self.settings.masking else 0
        trimmed = self.trim(messages)
        after = _stats(messages, self.chars_per_token)
        self._emit(
            "context.after",
            {"step": step, **after, "masked": masked, "trimmed": trimmed},
        )
        return AssemblyReport(
            messages=after["messages"],
            chars=after["chars"],
            tokens=after["tokens"],
            trimmed=trimmed,
            masked=masked,
        )


__all__ = [
    "AssemblyReport",
    "ContextAssembler",
    "MASK_PLACEHOLDER",
    "OFFLOAD_NOTE",
    "TOOL_RESULTS_RELATIVE",
]

"""Offline bench for the Panda harness.

The bench measures the harness, not a model: a scripted provider drives the
real agent loop and a modeled prompt cache turns the messages actually sent
into usage numbers. Read the numbers as an index, not as a bill. Premises:

- one token is four characters of the serialized prompt, the same estimate the
  agent uses for context accounting;
- a provider caches the longest common prefix of consecutive requests, so a
  request that only appends pays for the new suffix while a trimmed context
  loses the part of the prefix it dropped;
- the prompt is the JSON of the messages plus the tool catalogue, with the
  workspace root and the session id replaced by placeholders, so a case
  measures the same on any machine and OS;
- completion tokens are the characters of the scripted reply over four.

duration_ms is reported but never compared: CI machines vary.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import tempfile
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from panda_core.agent import Agent, TurnResult
from panda_core.errors import PandaError
from panda_core.init import initialize_workspace
from panda_core.policy import PolicyEngine, load_policy_or_default
from panda_core.provider import DoneEvent, TextDelta, ToolCall, Usage, UsageEvent
from panda_core.session import SessionLog
from panda_core.tools import ToolContext, ToolRegistry
from panda_core.workspace import Workspace

CHARS_PER_TOKEN = 4
BASELINE_SCHEMA = "panda.bench.baseline.v1"
# A bigger number is better only here; every other gated metric is lower-is-better.
HIGHER_IS_BETTER = frozenset({"cache_read_tokens"})
NOT_COMPARED = frozenset({"case", "status"})
CONTEXT_FIXTURE = "bench-context.txt"


@dataclass(frozen=True)
class CacheUsage:
    """What one request costs against the modeled prefix cache."""

    prompt_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int


@dataclass
class PromptCacheModel:
    """Longest-common-prefix cache: a request reuses the prefix it shares with the last."""

    prefix: str = ""
    chars_per_token: int = CHARS_PER_TOKEN

    def observe(self, prompt: str) -> CacheUsage:
        common = 0
        limit = min(len(self.prefix), len(prompt))
        while common < limit and self.prefix[common] == prompt[common]:
            common += 1
        self.prefix = prompt
        prompt_tokens = len(prompt) // self.chars_per_token
        cache_read_tokens = common // self.chars_per_token
        return CacheUsage(
            prompt_tokens=prompt_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=prompt_tokens - cache_read_tokens,
        )


@dataclass(frozen=True)
class CaseMetrics:
    """One case result. Only the deterministic fields are gated."""

    case: str
    status: str
    steps: int
    tool_calls: int
    tool_failures: int
    prompt_tokens: int
    completion_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    trim_events: int
    ledger_events: int
    duration_ms: int

    def gated(self) -> dict[str, Any]:
        payload = asdict(self)
        payload.pop("duration_ms", None)
        return payload

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Regression:
    case: str
    metric: str
    baseline: Any
    current: Any

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ScriptStep:
    """One scripted model answer: text and/or tool calls."""

    text: str = ""
    tool_calls: tuple[tuple[str, dict[str, Any]], ...] = ()


@dataclass(frozen=True)
class BenchCase:
    name: str
    task: str
    steps: tuple[ScriptStep, ...]
    context_window: int | None = None
    fixture: dict[str, str] = field(default_factory=dict)


_CONTEXT_FIXTURE_TEXT = (
    "\n".join(f"line {index:03d} " + "context " * 6 for index in range(120)) + "\n"
)

BUILTIN_CASES: tuple[BenchCase, ...] = (
    BenchCase(
        name="single-turn",
        task="Answer one question without tools.",
        steps=(ScriptStep(text="One step, no tools."),),
    ),
    BenchCase(
        name="tool-loop",
        task="Record two notes with the session ledger.",
        steps=(
            ScriptStep(tool_calls=(("session_note", {"message": "bench note one"}),)),
            ScriptStep(tool_calls=(("session_note", {"message": "bench note two"}),)),
            ScriptStep(text="Both notes are recorded."),
        ),
    ),
    BenchCase(
        name="context-trim",
        task="Read the fixture until the context is trimmed.",
        steps=(
            ScriptStep(tool_calls=(("read_file", {"path": CONTEXT_FIXTURE}),)),
            ScriptStep(tool_calls=(("read_file", {"path": CONTEXT_FIXTURE}),)),
            ScriptStep(tool_calls=(("read_file", {"path": CONTEXT_FIXTURE}),)),
            ScriptStep(text="The fixture was read three times."),
        ),
        context_window=1024,
        fixture={CONTEXT_FIXTURE: _CONTEXT_FIXTURE_TEXT},
    ),
)


class ScriptedProvider:
    """Deterministic provider: replays the script and models the prompt cache."""

    def __init__(
        self,
        steps: Iterable[ScriptStep],
        cache: PromptCacheModel,
        *,
        workspace_root: Path,
        chars_per_token: int = CHARS_PER_TOKEN,
    ) -> None:
        self._steps = list(steps)
        self._cache = cache
        self._root = workspace_root
        self._chars_per_token = chars_per_token
        self._call_index = 0
        self._session_id = ""

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        session_id: str | None = None,
    ):
        self._session_id = session_id or ""
        usage = self._cache.observe(self._prompt(messages, tools))
        step = self._steps.pop(0) if self._steps else ScriptStep()
        calls = tuple(
            ToolCall(
                id=f"call_{self._call_index}_{index}",
                name=name,
                arguments=json.dumps(arguments, ensure_ascii=False, sort_keys=True),
            )
            for index, (name, arguments) in enumerate(step.tool_calls)
        )
        self._call_index += 1
        if step.text:
            yield TextDelta(step.text)
        yield DoneEvent(
            finish_reason="tool_calls" if calls else "stop",
            tool_calls=calls,
        )
        completion_chars = len(step.text) + sum(len(call.arguments) for call in calls)
        completion_tokens = completion_chars // self._chars_per_token
        yield UsageEvent(
            usage=Usage(
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=usage.prompt_tokens + completion_tokens,
                cached_tokens=usage.cache_read_tokens,
                cache_write_tokens=usage.cache_write_tokens,
            )
        )

    def _prompt(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
    ) -> str:
        payload = json.dumps(
            {"messages": messages, "tools": tools or []},
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        # Paths and ids differ per machine; the measured prompt must not.
        variants = (
            self._root.as_posix(),
            str(self._root),
            json.dumps(str(self._root))[1:-1],
        )
        for value in variants:
            payload = payload.replace(value, "<workspace>")
        if self._session_id:
            payload = payload.replace(self._session_id, "<session>")
        return payload


def run_case(workspace: Workspace, case: BenchCase) -> CaseMetrics:
    """Run one case in the given workspace and return its metrics."""

    return asyncio.run(_run_case(workspace, case))


async def _run_case(workspace: Workspace, case: BenchCase) -> CaseMetrics:
    started = time.perf_counter()
    written = _materialize_fixture(workspace, case)
    session = SessionLog.create(
        workspace.sessions_dir,
        label=f"bench:{case.name}",
        metadata={"bench": case.name},
        redact_enabled=False,
    )
    result: TurnResult | None = None
    try:
        policy, _ = load_policy_or_default(workspace.policy_path)
        context = ToolContext(
            workspace=workspace,
            policy=PolicyEngine(policy, root=workspace.root),
            session=session,
        )
        registry = ToolRegistry(context)
        provider: Any = ScriptedProvider(
            case.steps,
            PromptCacheModel(),
            workspace_root=workspace.root,
        )
        agent = Agent(
            workspace,
            provider,
            registry,
            session=session,
            max_steps=max(1, len(case.steps) + 1),
            context_window=case.context_window,
        )
        result = await agent.run_turn(case.task)
    finally:
        _remove_fixture(written)
        status = "error" if result is None else result.status
        with contextlib.suppress(PandaError, OSError):
            if not session.is_closed():
                session.close("completed" if status == "completed" else status)
    assert result is not None
    events = list(session.events())
    usage = result.usage
    return CaseMetrics(
        case=case.name,
        status=result.status,
        steps=result.steps,
        tool_calls=result.tool_calls,
        tool_failures=sum(
            1
            for event in events
            if event.type == "tool.result" and not event.data.get("ok", True)
        ),
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        cache_read_tokens=usage.cached_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        trim_events=sum(1 for event in events if event.type == "context.trim"),
        ledger_events=len(events),
        duration_ms=int((time.perf_counter() - started) * 1000),
    )


def _materialize_fixture(workspace: Workspace, case: BenchCase) -> list[Path]:
    written: list[Path] = []
    for relative, content in case.fixture.items():
        path = workspace.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        written.append(path)
    return written


def _remove_fixture(written: Iterable[Path]) -> None:
    for path in written:
        with contextlib.suppress(OSError):
            path.unlink()


def run_bench(cases: Iterable[BenchCase] | None = None) -> list[CaseMetrics]:
    """Run cases in throwaway canonical workspaces: no network, no API key, no corpus."""

    selected = tuple(BUILTIN_CASES if cases is None else cases)
    results: list[CaseMetrics] = []
    with tempfile.TemporaryDirectory(prefix="panda-bench-") as directory:
        for index, case in enumerate(selected):
            root = Path(directory) / f"case-{index}-{case.name}"
            root.mkdir()
            initialize_workspace(root, allow_missing_validator=True)
            results.append(run_case(Workspace.from_root(root), case))
    return results


def baseline_payload(results: Iterable[CaseMetrics]) -> dict[str, Any]:
    return {
        "schema": BASELINE_SCHEMA,
        "cases": {item.case: item.gated() for item in results},
    }


def load_baseline(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    return value if isinstance(value, dict) else None


def compare_baseline(
    results: Iterable[CaseMetrics],
    baseline: dict[str, Any],
    tolerance_pct: float = 0.0,
) -> list[Regression]:
    """Grade results against a stored baseline; an empty list means no regression."""

    expected = baseline.get("cases", {})
    if not isinstance(expected, dict):
        return []
    tolerance = max(0.0, float(tolerance_pct)) / 100.0
    regressions: list[Regression] = []
    for item in results:
        entry = expected.get(item.case)
        if not isinstance(entry, dict):
            continue
        current = item.gated()
        if entry.get("status") != current["status"]:
            regressions.append(
                Regression(item.case, "status", entry.get("status"), current["status"])
            )
        for metric, value in current.items():
            if metric in NOT_COMPARED or not isinstance(value, int):
                continue
            base = entry.get(metric)
            if not isinstance(base, int):
                continue
            if metric in HIGHER_IS_BETTER:
                if value < base * (1.0 - tolerance):
                    regressions.append(Regression(item.case, metric, base, value))
            elif value > base * (1.0 + tolerance):
                regressions.append(Regression(item.case, metric, base, value))
    return regressions

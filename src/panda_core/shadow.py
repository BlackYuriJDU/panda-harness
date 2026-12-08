"""R3 shadow fixture: a deterministic Python session the Rust layer must match.

The normalized projection deliberately ignores timestamps, hashes and paths: it
freezes the layer contract (does it verify, how many events, which types, in
which order). That is the first rung of shadow mode: same input, normalized
output, diff must be zero before any flip.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from panda_core.policy import PolicyEngine, default_policy
from panda_core.session import SessionLog

SHADOW_SESSION_ID = "s_shadow_000001"

# No shell/git cases here: those go through structure-aware tokens in Python,
# which is the next rung inside the policy layer. This rung freezes rule order,
# last-match-wins, hard_deny precedence and the default effect.
SHADOW_POLICY_CASES: tuple[tuple[str, str], ...] = (
    ("read", "corpus/studies/a.md"),
    ("read", "notes.txt"),
    ("read", ".env"),
    ("read", "keys/id_rsa"),
    ("read", "/home/user/.aws/credentials"),
    ("write", "corpus/studies/a.md"),
    ("write", "memory/notes.md"),
    ("write", "README.md"),
    ("write", "corpus/releases/v1.json"),
    ("write", "tests/test_x.py"),
    ("edit", "corpus/studies/a.md"),
    ("delete", "corpus/old.md"),
    ("delete", "README.md"),
    ("network", "https://example.org"),
    ("webfetch", "https://example.org"),
    ("git", "status"),
    ("git", "push origin main"),
    ("git", "push --force"),
    ("release", "build"),
    ("release", "publish"),
    ("spend", "10"),
    ("tool", "panda_validate"),
    ("tool", "other_server_tool"),
    ("question", "help"),
    ("external_read", "https://example.org"),
)

_EVENTS: tuple[tuple[str, dict[str, Any]], ...] = (
    ("turn.start", {"turn": 1, "model": "shadow", "max_steps": 4}),
    ("message.user", {"content": "shadow", "chars": 6}),
    ("context.before", {"step": 1, "messages": 2, "chars": 120, "tokens": 30}),
    ("message.assistant", {"content": "", "chars": 0, "tool_calls": ["session_note"]}),
    (
        "tool.call",
        {"id": "c1", "name": "session_note", "arguments": '{"message":"shadow"}'},
    ),
    ("note", {"tool": "session_note", "message": "shadow"}),
    (
        "tool.result",
        {"id": "c1", "name": "session_note", "ok": True, "content": '{"ok":true}'},
    ),
    (
        "context.after",
        {"step": 1, "messages": 3, "chars": 240, "tokens": 60, "masked": 0, "trimmed": 0},
    ),
    ("turn.end", {"turn": 1, "status": "completed", "steps": 1, "tool_calls": 1}),
)


def normalized(path: Path, *, anchor: Path | None = None) -> dict[str, Any]:
    """Projection shared by the Python oracle and the Rust shadow binary."""

    log = SessionLog.open(path, redact_enabled=False)
    events = list(log.events())
    report = log.verify()
    return {
        "ok": report.ok,
        "events": len(events),
        "event_types": [event.type for event in events],
    }


def build_shadow_session(root: Path) -> tuple[Path, dict[str, Any]]:
    """Write the fixture and return its path plus the normalized projection."""

    root.mkdir(parents=True, exist_ok=True)
    session = SessionLog.create(
        root,
        label="shadow",
        session_id=SHADOW_SESSION_ID,
    )
    for event_type, data in _EVENTS:
        session.append(event_type, data)
    session.close("completed")
    return session.path, normalized(session.path)


def _decision_row(
    engine: PolicyEngine, action: str, resource: str
) -> dict[str, Any]:
    decision = engine.decide(action, resource)
    return {
        "action": action,
        "resource": decision.resource,
        "effect": decision.effect,
        "rule_id": decision.rule_id,
        "allowed": decision.allowed,
    }


def build_shadow_policy(root: Path) -> dict[str, Any]:
    """Write the default policy plus a decision corpus with the Python oracle."""

    root.mkdir(parents=True, exist_ok=True)
    policy = default_policy()
    policy_path = root / "policy.json"
    policy_path.write_text(
        json.dumps(policy.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    engine = PolicyEngine(policy)
    expected = [
        _decision_row(engine, action, resource)
        for action, resource in SHADOW_POLICY_CASES
    ]
    cases = {
        "schema": "panda.shadow.policy.v1",
        "cases": [
            {"action": action, "resource": resource}
            for action, resource in SHADOW_POLICY_CASES
        ],
        "expected": expected,
    }
    cases_path = root / "cases.json"
    cases_path.write_text(
        json.dumps(cases, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return {
        "policy": str(policy_path),
        "cases": str(cases_path),
        "expected": expected,
    }


__all__ = [
    "SHADOW_POLICY_CASES",
    "SHADOW_SESSION_ID",
    "build_shadow_policy",
    "build_shadow_session",
    "normalized",
]

"""R3 shadow fixture: a deterministic Python session the Rust layer must match.

The normalized projection deliberately ignores timestamps, hashes and paths: it
freezes the layer contract (does it verify, how many events, which types, in
which order). That is the first rung of shadow mode: same input, normalized
output, diff must be zero before any flip.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from panda_core.session import SessionLog

SHADOW_SESSION_ID = "s_shadow_000001"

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


__all__ = ["SHADOW_SESSION_ID", "build_shadow_session", "normalized"]

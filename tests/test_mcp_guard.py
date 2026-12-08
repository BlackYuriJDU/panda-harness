"""Loopback-only guard for the MCP HTTP surface; no `mcp` package needed."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from panda_core.mcp_server import LoopbackOnlyMiddleware


def drive(headers: dict[str, str]) -> tuple[bool, list[dict[str, Any]]]:
    """Run one HTTP request through the guard; return (app reached, sent messages)."""

    reached: list[bool] = []

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        reached.append(True)

    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "headers": [(name.encode(), value.encode()) for name, value in headers.items()],
    }
    asyncio.run(LoopbackOnlyMiddleware(app)(scope, None, send))
    return bool(reached), sent


@pytest.mark.parametrize(
    "headers",
    [
        {"host": "127.0.0.1:8765"},
        {"host": "localhost:8765"},
        {"host": "[::1]:8765"},
        {"host": "127.0.0.1:8765", "origin": "http://localhost:5173"},
    ],
)
def test_loopback_requests_reach_the_app(headers: dict[str, str]) -> None:
    reached, sent = drive(headers)
    assert reached
    assert sent == []


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"host": "evil.example"},
        {"host": "127.0.0.1:8765", "origin": "http://evil.example"},
        {"host": "127.0.0.1:8765", "origin": "null"},
        {"host": "127.0.0.1.evil.example:8765"},
    ],
)
def test_non_loopback_requests_are_refused(headers: dict[str, str]) -> None:
    reached, sent = drive(headers)
    assert not reached
    assert sent[0]["status"] == 403
    assert b"non-loopback" in sent[-1]["body"]

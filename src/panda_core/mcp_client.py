"""Minimal stdio MCP client: JSON-RPC 2.0 over newline-delimited JSON.

Only `initialize`, `tools/list` and `tools/call` are needed to bridge external
research servers into the Panda tool registry, so this stays dependency-free
instead of pulling the full MCP SDK into the harness.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

from panda_core.errors import ConfigError, ExecutionTimeout, ProtocolError
from panda_core.version import __version__

PROTOCOL_VERSION = "2025-06-18"
MAX_MESSAGE_BYTES = 4 * 1024 * 1024
CLOSE_SECONDS = 5.0


class StdioMCPClient:
    """One MCP server process speaking JSON-RPC over stdin/stdout."""

    def __init__(
        self,
        name: str,
        command: list[str],
        *,
        env: dict[str, str] | None = None,
        timeout: float = 30.0,
    ) -> None:
        if not command:
            raise ConfigError(f"MCP server {name!r} has an empty command")
        self.name = name
        self.command = list(command)
        self.env = dict(env or {})
        self.timeout = float(timeout)
        self._process: asyncio.subprocess.Process | None = None
        self._next_id = 0
        self._tools: list[dict[str, Any]] = []

    @property
    def tools(self) -> list[dict[str, Any]]:
        return list(self._tools)

    async def start(self) -> None:
        if self._process is not None:
            return
        try:
            self._process = await asyncio.create_subprocess_exec(
                *self.command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=self.env or None,
            )
        except (OSError, ValueError) as exc:
            raise ConfigError(
                f"cannot start MCP server {self.name!r}: {exc}",
                hint="check mcp.servers.<name>.command in .panda/config.json",
            ) from exc
        await self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "panda-harness", "version": __version__},
            },
        )
        await self._notify("notifications/initialized", {})
        listed = await self._request("tools/list", {})
        tools = listed.get("tools")
        self._tools = (
            [item for item in tools if isinstance(item, dict)]
            if isinstance(tools, list)
            else []
        )

    async def call_tool(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return await self._request("tools/call", {"name": tool, "arguments": arguments})

    async def close(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        if process.stdin is not None:
            process.stdin.close()
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
        try:
            await asyncio.wait_for(process.wait(), CLOSE_SECONDS)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()

    def terminate_now(self) -> None:
        """Synchronous best-effort cleanup for interpreter exit."""

        process = self._process
        if process is not None and process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()

    # ---- JSON-RPC ----
    async def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        process = self._process
        if process is None or process.stdin is None or process.stdout is None:
            raise ConfigError(f"MCP server {self.name!r} is not running")
        self._next_id += 1
        request_id = self._next_id
        message = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        process.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        await process.stdin.drain()
        try:
            return await asyncio.wait_for(self._read_response(request_id), self.timeout)
        except TimeoutError as exc:
            await self.close()
            raise ExecutionTimeout(
                f"MCP server {self.name!r} exceeded {self.timeout:g}s on {method}",
                hint="raise mcp.servers.<name>.timeout_seconds or fix the server",
            ) from exc

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise ConfigError(f"MCP server {self.name!r} is not running")
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        process.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        await process.stdin.drain()

    async def _read_response(self, request_id: int) -> dict[str, Any]:
        process = self._process
        if process is None or process.stdout is None:
            raise ConfigError(f"MCP server {self.name!r} is not running")
        while True:
            line = await process.stdout.readline()
            if not line:
                await self.close()
                raise ProtocolError(f"MCP server {self.name!r} closed stdout")
            if len(line) > MAX_MESSAGE_BYTES:
                raise ProtocolError(f"MCP server {self.name!r} sent an oversized message")
            try:
                message = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue  # tolerate servers that log noise on stdout
            if not isinstance(message, dict) or message.get("id") != request_id:
                continue
            if "error" in message:
                error = message.get("error")
                detail = error.get("message") if isinstance(error, dict) else error
                raise ProtocolError(f"MCP error from {self.name!r}: {detail}")
            result = message.get("result")
            return result if isinstance(result, dict) else {"result": result}


__all__ = ["MAX_MESSAGE_BYTES", "PROTOCOL_VERSION", "StdioMCPClient"]

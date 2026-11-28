"""MCP client host: launches app/server.py as a subprocess and calls its tools over stdio."""
import json
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER_PATH = Path(__file__).parent / "server.py"

# Strict tool allowlists. Read tools may be called any time; the write tool only by the
# graph's execute step, and only after a human decision (the database enforces that too).
READ_TOOLS = frozenset(
    {"get_delayed_shipments", "get_low_stock", "get_carrier_performance", "get_shipment_detail", "get_weather_forecast"}
)
WRITE_TOOLS = frozenset({"execute_approved_action"})

# Environment variables the MCP server process may receive. Note: NO approver credentials.
PASSTHROUGH_ENV = ("DATABASE_URL_READONLY", "DATABASE_URL_WRITER", "TRIAGE_WEATHER_OFFLINE")


def check_allowed(name: str, write: bool = False) -> None:
    if name in WRITE_TOOLS:
        if not write:
            raise ToolCallError(f"{name}: write tools are not available to this step")
    elif name not in READ_TOOLS:
        raise ToolCallError(f"{name}: tool is not on the allowlist")


class ToolCallError(Exception):
    """A tool refused or failed (bad input, DB error, ...). The workflow records it and goes on."""


class MCPToolClient:
    def __init__(self, server_path: Path = SERVER_PATH):
        self.server_path = server_path
        self._stack: AsyncExitStack | None = None
        self.session: ClientSession | None = None
        self.calls = 0
        self.call_log: list[dict] = []

    async def __aenter__(self) -> "MCPToolClient":
        env = {k: os.environ[k] for k in PASSTHROUGH_ENV if k in os.environ}
        params = StdioServerParameters(
            command=sys.executable, args=[str(self.server_path)], env=env or None
        )
        self._stack = AsyncExitStack()
        try:
            read, write = await self._stack.enter_async_context(stdio_client(params))
            self.session = await self._stack.enter_async_context(ClientSession(read, write))
            await self.session.initialize()
        except BaseException:
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(self, *exc) -> None:
        if self._stack:
            await self._stack.aclose()

    async def list_tool_names(self) -> list[str]:
        return [t.name for t in (await self.session.list_tools()).tools]

    async def read_resource(self, uri: str) -> str:
        res = await self.session.read_resource(uri)
        return "".join(getattr(c, "text", "") for c in res.contents)

    async def call(self, name: str, args: dict | None = None, *, write: bool = False) -> Any:
        check_allowed(name, write)
        self.calls += 1
        self.call_log.append({"tool": name, "args": args or {}, "write": name in WRITE_TOOLS})
        result = await self.session.call_tool(name, args or {})
        texts = [c.text for c in result.content if getattr(c, "type", "") == "text"]
        if result.isError:
            raise ToolCallError(f"{name}: {' '.join(texts)[:300]}")
        structured = getattr(result, "structuredContent", None)
        if structured is not None:
            if isinstance(structured, dict) and set(structured) == {"result"}:
                return structured["result"]
            return structured
        if len(texts) == 1:
            return json.loads(texts[0])
        return [json.loads(t) for t in texts]

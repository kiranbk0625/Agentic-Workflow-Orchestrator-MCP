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


class ToolCallError(Exception):
    """A tool refused or failed (bad input, DB error, ...). The workflow records it and goes on."""


class MCPToolClient:
    def __init__(self, server_path: Path = SERVER_PATH):
        self.server_path = server_path
        self._stack: AsyncExitStack | None = None
        self.session: ClientSession | None = None
        self.calls = 0

    async def __aenter__(self) -> "MCPToolClient":
        env = {k: v for k, v in os.environ.items() if k.startswith("DATABASE_URL_READONLY")}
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

    async def call(self, name: str, args: dict | None = None) -> Any:
        self.calls += 1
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

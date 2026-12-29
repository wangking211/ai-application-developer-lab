"""Async lifecycle manager for configured MCP stdio client sessions.

Only operator-registered server configurations may be started. Tool schemas and
results are treated as untrusted data. This module never executes model-provided
commands or automatically invokes discovered tools.
"""
import asyncio
import os
from dataclasses import dataclass
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from lab_app.mcp.registry import MCPRegistry

@dataclass
class MCPConnection:
    name: str
    session: object
    tools: list[dict]
    _stdio_context: object
    _session_context: object

class MCPClientPool:
    def __init__(self, registry: MCPRegistry, *, allowed_roots: tuple[str, ...] = ()):
        self.registry = registry
        self.allowed_roots = tuple(str(Path(root).resolve()) for root in allowed_roots)
        self._connections: dict[str, MCPConnection] = {}
        self._locks: dict[str, asyncio.Lock] = {}
    def _validate_cwd(self, cwd: str | None) -> str | None:
        if cwd is None:
            return None
        resolved = str(Path(cwd).resolve())
        if not self.allowed_roots or not any(resolved == root or resolved.startswith(root + os.sep) for root in self.allowed_roots):
            raise PermissionError("MCP working directory is outside configured roots")
        return resolved
    async def connect(self, name: str) -> list[dict]:
        lock = self._locks.setdefault(name, asyncio.Lock())
        async with lock:
            if name in self._connections:
                return list(self._connections[name].tools)
            config = self.registry.get(name)
            cwd = self._validate_cwd(config.cwd)
            env = {key: os.environ[key] for key in config.env_keys if key in os.environ}
            params = StdioServerParameters(command=config.command, args=list(config.args), cwd=cwd, env=env or None)
            stdio_context = stdio_client(params)
            read_stream, write_stream = await stdio_context.__aenter__()
            session_context = ClientSession(read_stream, write_stream)
            session_entered = False
            try:
                session = await session_context.__aenter__()
                session_entered = True
                await session.initialize()
                response = await session.list_tools()
                tools = [{"name": tool.name, "description": tool.description or "",
                          "input_schema": tool.inputSchema} for tool in response.tools]
                self._connections[name] = MCPConnection(name, session, tools, stdio_context, session_context)
                return list(tools)
            except BaseException:
                try:
                    if session_entered:
                        await session_context.__aexit__(None, None, None)
                finally:
                    await stdio_context.__aexit__(None, None, None)
                raise
    async def list_tools(self, name: str) -> list[dict]:
        if name not in self._connections:
            await self.connect(name)
        return list(self._connections[name].tools)
    async def call_tool(self, server_name: str, tool_name: str, arguments: dict, *, approved: bool = False):
        """Call only after explicit application policy approval; no auto tool selection."""
        if not approved:
            raise PermissionError("tool invocation requires explicit policy approval")
        if server_name not in self._connections:
            await self.connect(server_name)
        connection = self._connections[server_name]
        if tool_name not in {tool["name"] for tool in connection.tools}:
            raise PermissionError("tool is not advertised by this MCP server")
        if not isinstance(arguments, dict):
            raise ValueError("tool arguments must be an object")
        return await connection.session.call_tool(tool_name, arguments)
    async def close(self, name: str) -> None:
        connection = self._connections.pop(name, None)
        if connection is None:
            return
        try:
            await connection._session_context.__aexit__(None, None, None)
        finally:
            await connection._stdio_context.__aexit__(None, None, None)
    async def close_all(self) -> None:
        for name in reversed(list(self._connections)):
            await self.close(name)

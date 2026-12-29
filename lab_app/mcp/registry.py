"""Validated registry for explicitly configured MCP stdio servers.

Server definitions are trusted operator configuration, never model-generated input.
"""
from dataclasses import dataclass
import re

_NAME = re.compile(r"^[a-z][a-z0-9_-]{1,47}$")
_ALLOWED_COMMANDS = {"python", "python3", "node", "npx"}

@dataclass(frozen=True)
class MCPServerConfig:
    name: str
    command: str
    args: tuple[str, ...] = ()
    cwd: str | None = None
    env_keys: tuple[str, ...] = ()
    enabled: bool = True

class MCPRegistry:
    def __init__(self):
        self._servers: dict[str, MCPServerConfig] = {}
    def register(self, config: MCPServerConfig) -> None:
        if not _NAME.fullmatch(config.name):
            raise ValueError("invalid MCP server name")
        if config.name in self._servers:
            raise ValueError("MCP server name must be unique")
        if config.command not in _ALLOWED_COMMANDS:
            raise ValueError("MCP command is not allowlisted")
        if any(not isinstance(arg, str) or "\x00" in arg for arg in config.args):
            raise ValueError("MCP args must be safe strings")
        if config.cwd is not None and (not config.cwd or "\x00" in config.cwd):
            raise ValueError("invalid working directory")
        if any(not key.replace("_", "").isalnum() for key in config.env_keys):
            raise ValueError("invalid environment key name")
        self._servers[config.name] = config
    def get(self, name: str) -> MCPServerConfig:
        config = self._servers.get(name)
        if config is None or not config.enabled:
            raise KeyError("MCP server not found or disabled")
        return config
    def list_servers(self) -> list[dict]:
        return [{"name": c.name, "command": c.command, "enabled": c.enabled,
                 "args": list(c.args)} for c in sorted(self._servers.values(), key=lambda x: x.name)]

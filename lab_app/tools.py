"""Server-side allowlisted tool registry; never expose arbitrary shell or eval."""
from dataclasses import dataclass
from typing import Callable

@dataclass(frozen=True)
class ToolSpec:
    name: str
    handler: Callable
    requires_approval: bool = False

class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, ToolSpec] = {}
    def register(self, spec: ToolSpec) -> None:
        if not spec.name or spec.name in self._tools:
            raise ValueError("tool name must be unique and non-empty")
        self._tools[spec.name] = spec
    def invoke(self, name: str, args: dict, *, approved: bool = False):
        spec = self._tools.get(name)
        if spec is None:
            raise PermissionError("tool is not allowlisted")
        if spec.requires_approval and not approved:
            raise PermissionError("human approval required")
        return spec.handler(**args)
    def names(self) -> list[str]:
        return sorted(self._tools)

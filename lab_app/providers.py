"""Provider abstraction and deterministic mock implementation."""
from typing import Protocol

class ModelProvider(Protocol):
    def generate(self, prompt: str, *, system: str = "") -> str: ...

class MockProvider:
    """Deterministic provider used in lessons and automated tests."""
    def generate(self, prompt: str, *, system: str = "") -> str:
        if not prompt.strip():
            raise ValueError("prompt must not be empty")
        prefix = f"[{system.strip()}] " if system.strip() else ""
        return prefix + "Mock response: " + prompt.strip()[:500]

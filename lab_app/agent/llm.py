"""LLM provider adapters for LAB-004D. No API key is required for MockChatModel."""
from dataclasses import dataclass
import json
import os
from typing import Protocol

@dataclass(frozen=True)
class ChatMessage:
    role: str
    content: str

class ChatModel(Protocol):
    def complete(self, messages: list[ChatMessage], *, temperature: float = 0.2) -> str: ...

class MockChatModel:
    """Deterministic offline model used by tests and first-run lessons."""
    def complete(self, messages: list[ChatMessage], *, temperature: float = 0.2) -> str:
        last=messages[-1].content if messages else ""
        return json.dumps({"response":f"[MOCK] 已收到任务：{last}","evidence":[],"limitations":["模拟模型输出，不代表真实推理"]},ensure_ascii=False)

class OpenAICompatibleChatModel:
    """Minimal OpenAI-compatible Chat Completions adapter using stdlib urllib."""
    def __init__(self, *, base_url: str | None=None, api_key: str | None=None, model: str | None=None, timeout: int=30):
        self.base_url=(base_url or os.getenv("AI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.api_key=api_key or os.getenv("AI_API_KEY")
        self.model=model or os.getenv("AI_MODEL")
        self.timeout=timeout
        if not self.api_key or not self.model: raise ValueError("AI_API_KEY and AI_MODEL are required")
    def complete(self, messages: list[ChatMessage], *, temperature: float=0.2) -> str:
        from urllib.request import Request, urlopen
        from urllib.error import HTTPError, URLError
        payload={"model":self.model,"messages":[m.__dict__ for m in messages],"temperature":temperature}
        req=Request(self.base_url+"/chat/completions",data=json.dumps(payload).encode(),
            headers={"Authorization":"Bearer "+self.api_key,"Content-Type":"application/json"},method="POST")
        try:
            with urlopen(req,timeout=self.timeout) as response: data=json.loads(response.read().decode())
        except (HTTPError,URLError,TimeoutError) as exc:
            raise RuntimeError("LLM provider request failed") from exc
        try: return data["choices"][0]["message"]["content"]
        except (KeyError,IndexError,TypeError) as exc: raise RuntimeError("LLM provider returned an unexpected response") from exc

def build_chat_model(mode: str="mock") -> ChatModel:
    if mode=="mock": return MockChatModel()
    if mode=="openai-compatible": return OpenAICompatibleChatModel()
    raise ValueError("unsupported model mode")

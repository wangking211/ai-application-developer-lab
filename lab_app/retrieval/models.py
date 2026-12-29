"""Shared retrieval data structures."""
from dataclasses import dataclass, field

@dataclass(frozen=True)
class KnowledgeDocument:
    id: str
    tenant_id: str
    text: str
    source: str = "unknown"
    version: str = "1"
    access_level: str = "tenant"
    allowed_roles: tuple[str, ...] = field(default_factory=tuple)

@dataclass(frozen=True)
class RetrievalContext:
    tenant_id: str
    user_id: str
    roles: tuple[str, ...] = field(default_factory=tuple)

@dataclass(frozen=True)
class RetrievalHit:
    document_id: str
    text: str
    score: float
    source: str
    version: str
    retrieval_method: str

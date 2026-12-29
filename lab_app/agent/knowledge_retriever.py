"""Tenant- and role-aware retrieval adapter for Agent knowledge context."""
from dataclasses import dataclass
from lab_app.retrieval.models import RetrievalContext

@dataclass
class AgentKnowledgeRetriever:
    embedder: object
    store: object

    @staticmethod
    def _allowed(document, actor: RetrievalContext) -> bool:
        if document.tenant_id != actor.tenant_id:
            return False
        if document.status != "active":
            return False
        if document.access_level == "private":
            return document.owner_id == actor.user_id
        if document.access_level == "role":
            return bool(set(document.allowed_roles).intersection(actor.roles))
        return document.access_level in {"tenant", "public"}

    def search(self, query: str, actor: RetrievalContext, *, limit: int = 5) -> list[dict]:
        if not query.strip():
            raise ValueError("query is required")
        if not actor.tenant_id or not actor.user_id:
            raise PermissionError("trusted retrieval context is required")
        if limit < 1 or limit > 20:
            raise ValueError("limit must be between 1 and 20")
        vector = self.embedder.embed([query])[0]
        # Over-fetch before ACL filtering so inaccessible top hits do not crowd out
        # permitted evidence. The store remains an adapter; ACL is enforced here.
        candidates = self.store.query(vector, limit=max(limit * 10, 50))
        results = []
        for document, score in candidates:
            if not self._allowed(document, actor):
                continue
            results.append({
                "text": document.text,
                "source": document.source,
                "document_id": document.id,
                "version": document.version,
                "score": round(float(score), 6),
                "tenant_id": document.tenant_id,
            })
            if len(results) >= limit:
                break
        return results

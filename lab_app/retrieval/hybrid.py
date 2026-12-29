"""Hybrid ranking with tenant, role and owner-level access filtering."""
from collections import Counter
import re
from lab_app.retrieval.models import KnowledgeDocument, RetrievalContext, RetrievalHit
from lab_app.retrieval.embeddings import EmbeddingProvider
from lab_app.retrieval.vector_store import VectorStore

def _terms(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]", text.lower())

def _lexical_score(query: str, text: str) -> float:
    q=Counter(_terms(query)); d=Counter(_terms(text))
    if not q: return 0.0
    return sum(min(n,d[t]) for t,n in q.items())/sum(q.values())

class HybridRetriever:
    def __init__(self, embedder: EmbeddingProvider, store: VectorStore, dense_weight: float=0.65):
        if not 0.0<=dense_weight<=1.0: raise ValueError("dense_weight must be between 0 and 1")
        self.embedder=embedder; self.store=store; self.dense_weight=dense_weight
    def index(self, documents: list[KnowledgeDocument]) -> None:
        active=[d for d in documents if d.status == "active"]
        if active: self.store.upsert(active,self.embedder.embed([d.text for d in active]))
    @staticmethod
    def _authorized(doc: KnowledgeDocument, ctx: RetrievalContext) -> bool:
        if doc.status != "active" or doc.tenant_id != ctx.tenant_id: return False
        if doc.access_level == "tenant": return True
        if doc.access_level == "role": return bool(set(doc.allowed_roles).intersection(ctx.roles))
        if doc.access_level == "private": return doc.owner_id is not None and doc.owner_id == ctx.user_id
        return False
    def search(self, query: str, ctx: RetrievalContext, top_k: int=5) -> list[RetrievalHit]:
        if not query.strip(): raise ValueError("query must not be empty")
        if top_k<1: raise ValueError("top_k must be >= 1")
        qvec=self.embedder.embed([query])[0]
        candidates=self.store.query(qvec,limit=max(top_k*8,30))
        allowed=[(d,s) for d,s in candidates if self._authorized(d,ctx)]
        scored=[]
        for doc,dense in allowed:
            lexical=_lexical_score(query,doc.text)
            score=self.dense_weight*dense+(1-self.dense_weight)*lexical
            scored.append(RetrievalHit(doc.id,doc.text,score,doc.source,doc.version,"hybrid"))
        return sorted(scored,key=lambda h:h.score,reverse=True)[:top_k]

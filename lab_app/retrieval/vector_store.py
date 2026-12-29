"""Vector store protocol and optional ChromaDB adapter.

Chroma is an optional local teaching dependency. Tenant and role filters are applied
by the retrieval service before returning any document text to the caller.
"""
from typing import Protocol
from lab_app.retrieval.models import KnowledgeDocument

class VectorStore(Protocol):
    def upsert(self, documents: list[KnowledgeDocument], vectors: list[list[float]]) -> None: ...
    def query(self, vector: list[float], limit: int = 10) -> list[tuple[KnowledgeDocument, float]]: ...

class InMemoryVectorStore:
    """Small cosine-similarity store for tests and classroom demos."""
    def __init__(self): self._items: dict[str, tuple[KnowledgeDocument,list[float]]]={}
    def upsert(self, documents, vectors):
        if len(documents)!=len(vectors): raise ValueError("documents/vectors length mismatch")
        for doc,vec in zip(documents,vectors): self._items[doc.id]=(doc,vec)
    def query(self, vector, limit=10):
        if limit<1: raise ValueError("limit must be >= 1")
        import math
        scored=[]
        for doc,vec in self._items.values():
            denom=(math.sqrt(sum(x*x for x in vector))*math.sqrt(sum(x*x for x in vec))) or 1.0
            score=sum(a*b for a,b in zip(vector,vec))/denom
            scored.append((doc,score))
        return sorted(scored,key=lambda x:x[1],reverse=True)[:limit]

class ChromaVectorStore:
    """Persistent Chroma adapter. Requires `pip install chromadb`."""
    def __init__(self, path: str = ".chroma", collection: str = "course_knowledge"):
        try: import chromadb
        except ImportError as exc: raise RuntimeError("Install optional dependency: pip install chromadb") from exc
        self.client=chromadb.PersistentClient(path=path)
        self.collection=self.client.get_or_create_collection(collection, metadata={"hnsw:space":"cosine"})
        self._metadata: dict[str,KnowledgeDocument]={}
    def upsert(self, documents, vectors):
        if len(documents)!=len(vectors): raise ValueError("documents/vectors length mismatch")
        for doc in documents: self._metadata[doc.id]=doc
        self.collection.upsert(ids=[d.id for d in documents],embeddings=vectors,
            documents=[d.text for d in documents],metadatas=[{"tenant_id":d.tenant_id,"source":d.source,"version":d.version} for d in documents])
    def query(self, vector, limit=10):
        result=self.collection.query(query_embeddings=[vector],n_results=limit,include=["distances"])
        hits=[]
        for doc_id,distance in zip(result["ids"][0],result["distances"][0]):
            doc=self._metadata.get(doc_id)
            if doc is not None: hits.append((doc,1.0-float(distance)))
        return hits

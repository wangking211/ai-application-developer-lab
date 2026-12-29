"""Orchestrate ingestion, embedding, indexing and document replacement/deletion."""
from pathlib import Path
from lab_app.retrieval.ingestion import ingest_file
from lab_app.retrieval.embeddings import EmbeddingProvider
from lab_app.retrieval.vector_store import VectorStore

class KnowledgePipeline:
    def __init__(self, embedder: EmbeddingProvider, store: VectorStore):
        self.embedder=embedder; self.store=store
    def ingest(self, path: str | Path, *, tenant_id: str, document_id: str, version: str="1", **metadata):
        chunks=ingest_file(path,tenant_id=tenant_id,document_id=document_id,version=version,**metadata)
        vectors=self.embedder.embed([chunk.text for chunk in chunks])
        self.store.upsert(chunks,vectors)
        return {"document_id":document_id,"version":version,"chunk_count":len(chunks),"content_hash":chunks[0].content_hash}
    def delete(self, document_id: str, version: str, chunk_count: int) -> int:
        ids=[f"{document_id}:v{version}:c{i:04d}" for i in range(chunk_count)]
        delete=getattr(self.store,"delete",None)
        set_status=getattr(self.store,"set_status",None)
        if callable(delete): return delete(ids)
        if callable(set_status): return set_status(ids,"deleted")
        raise NotImplementedError("configured vector store does not support deletion")

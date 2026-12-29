import tempfile
import unittest
from pathlib import Path
from lab_app.retrieval.models import KnowledgeDocument, RetrievalContext
from lab_app.retrieval.embeddings import HashEmbedding
from lab_app.retrieval.sqlite_store import SQLiteVectorStore
from lab_app.retrieval.hybrid import HybridRetriever
from lab_app.retrieval.pipeline import KnowledgePipeline

class SQLitePipelineTests(unittest.TestCase):
    def test_store_persists_across_instances_and_restores_acl_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=str(Path(tmp)/"knowledge.db")
            store=SQLiteVectorStore(db); doc=KnowledgeDocument("d1","tenant-a","RAG content",source="lesson.md",access_level="role",allowed_roles=("teacher",),owner_id="u1")
            store.upsert([doc],HashEmbedding().embed([doc.text]))
            restored=SQLiteVectorStore(db).query(HashEmbedding().embed(["RAG"])[0],5)[0][0]
            self.assertEqual(restored.allowed_roles,("teacher",)); self.assertEqual(restored.owner_id,"u1")
    def test_retriever_enforces_tenant_after_persistent_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=SQLiteVectorStore(str(Path(tmp)/"db.sqlite")); embedder=HashEmbedding()
            store.upsert([KnowledgeDocument("a","tenant-a","RAG retrieval"),KnowledgeDocument("b","tenant-b","RAG retrieval")],embedder.embed(["RAG retrieval","RAG retrieval"]))
            retriever=HybridRetriever(embedder,store)
            hits=retriever.search("RAG",RetrievalContext("tenant-a","u1"),10)
            self.assertEqual([h.document_id for h in hits],["a"])
    def test_pipeline_ingest_and_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"lesson.txt"; p.write_text("RAG knowledge retrieval. "*20,encoding="utf-8")
            store=SQLiteVectorStore(str(Path(tmp)/"db.sqlite")); pipe=KnowledgePipeline(HashEmbedding(),store)
            result=pipe.ingest(p,tenant_id="t1",document_id="lesson",chunk_size=60,overlap=10)
            self.assertGreater(result["chunk_count"],0)
            deleted=pipe.delete("lesson","1",result["chunk_count"])
            self.assertEqual(deleted,result["chunk_count"])
            self.assertEqual(store.query(HashEmbedding().embed(["RAG"])[0],10),[])

if __name__ == "__main__": unittest.main()

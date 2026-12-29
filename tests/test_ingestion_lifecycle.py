import tempfile
import unittest
from pathlib import Path
from lab_app.retrieval.ingestion import ingest_file, extract_text
from lab_app.retrieval.lifecycle import KnowledgeRegistry
from lab_app.retrieval.models import KnowledgeDocument, RetrievalContext
from lab_app.retrieval.embeddings import HashEmbedding
from lab_app.retrieval.vector_store import InMemoryVectorStore
from lab_app.retrieval.hybrid import HybridRetriever

class IngestionLifecycleTests(unittest.TestCase):
    def test_markdown_ingestion_chunks_and_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"lesson.md"; p.write_text("RAG knowledge base\n"*30,encoding="utf-8")
            chunks=ingest_file(p,tenant_id="t1",document_id="lesson-1",chunk_size=50,overlap=5)
            self.assertGreater(len(chunks),1)
            self.assertTrue(all(c.content_hash==chunks[0].content_hash for c in chunks))
            self.assertTrue(all(c.tenant_id=="t1" for c in chunks))
    def test_unsupported_and_empty_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"bad.csv"; p.write_text("x",encoding="utf-8")
            with self.assertRaises(ValueError): extract_text(p)
            p=Path(tmp)/"empty.txt"; p.write_text("  ",encoding="utf-8")
            with self.assertRaises(ValueError): ingest_file(p,tenant_id="t1",document_id="empty")
    def test_publish_supersedes_old_version(self):
        registry=KnowledgeRegistry()
        v1=[KnowledgeDocument("book:v1:c0000","t1","old content",version="1")]
        v2=[KnowledgeDocument("book:v2:c0000","t1","new content",version="2")]
        registry.publish("book","1",v1); registry.publish("book","2",v2)
        self.assertEqual([x.text for x in registry.active_chunks("t1")],["new content"])
        self.assertEqual(registry.records["book:v1:c0000"].status,"superseded")
    def test_delete_tombstones_chunks(self):
        registry=KnowledgeRegistry(); chunks=[KnowledgeDocument("d:v1:c0000","t1","text")]
        registry.publish("d","1",chunks)
        self.assertEqual(registry.delete("t1","d"),1)
        self.assertEqual(registry.active_chunks("t1"),[])
    def test_private_acl_uses_owner_id_not_document_id(self):
        retriever=HybridRetriever(HashEmbedding(),InMemoryVectorStore())
        retriever.index([KnowledgeDocument("private-doc:v1:c0","t1","private course notes",access_level="private",owner_id="alice")])
        self.assertEqual(retriever.search("private",RetrievalContext("t1","bob")),[])
        self.assertEqual(len(retriever.search("private",RetrievalContext("t1","alice"))),1)

if __name__ == "__main__": unittest.main()

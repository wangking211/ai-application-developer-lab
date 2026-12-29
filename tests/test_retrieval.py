import unittest
from lab_app.retrieval.models import KnowledgeDocument, RetrievalContext
from lab_app.retrieval.embeddings import HashEmbedding
from lab_app.retrieval.vector_store import InMemoryVectorStore
from lab_app.retrieval.hybrid import HybridRetriever

class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.retriever=HybridRetriever(HashEmbedding(),InMemoryVectorStore())
        self.retriever.index([
            KnowledgeDocument("d1","tenant-a","RAG 检索增强生成课程内容",source="course.pdf"),
            KnowledgeDocument("d2","tenant-b","RAG enterprise knowledge",source="other.pdf"),
            KnowledgeDocument("d3","tenant-a","Agent tool permission policy",access_level="role",allowed_roles=("teacher",)),
        ])
    def test_tenant_isolation(self):
        hits=self.retriever.search("RAG",RetrievalContext("tenant-a","u1"),top_k=10)
        self.assertTrue(all(h.document_id!="d2" for h in hits))
    def test_role_access(self):
        student=self.retriever.search("Agent",RetrievalContext("tenant-a","u1",("student",)),top_k=10)
        teacher=self.retriever.search("Agent",RetrievalContext("tenant-a","u2",("teacher",)),top_k=10)
        self.assertNotIn("d3",[h.document_id for h in student])
        self.assertIn("d3",[h.document_id for h in teacher])
    def test_empty_query_rejected(self):
        with self.assertRaises(ValueError): self.retriever.search(" ",RetrievalContext("tenant-a","u1"))
    def test_empty_index(self):
        empty=HybridRetriever(HashEmbedding(),InMemoryVectorStore())
        self.assertEqual(empty.search("query",RetrievalContext("tenant-a","u1")),[])

if __name__ == "__main__": unittest.main()

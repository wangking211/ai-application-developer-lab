import unittest
from lab_app.agent.knowledge_retriever import AgentKnowledgeRetriever
from lab_app.retrieval.embeddings import HashEmbedding
from lab_app.retrieval.models import KnowledgeDocument, RetrievalContext
from lab_app.retrieval.vector_store import InMemoryVectorStore

class KnowledgeRetrieverTests(unittest.TestCase):
    def setUp(self):
        self.embedder = HashEmbedding()
        self.store = InMemoryVectorStore()
        docs = [
            KnowledgeDocument("d1","tenant-a","RAG retrieval grounding and evidence","guide.md"),
            KnowledgeDocument("d2","tenant-b","RAG secret from another tenant","secret.md"),
            KnowledgeDocument("d3","tenant-a","RAG private owner note","private.md",access_level="private",owner_id="u2"),
            KnowledgeDocument("d4","tenant-a","RAG role restricted note","role.md",access_level="role",allowed_roles=("teacher",)),
            KnowledgeDocument("d5","tenant-a","RAG archived material","old.md",status="superseded"),
        ]
        self.store.upsert(docs,self.embedder.embed([d.text for d in docs]))
        self.retriever=AgentKnowledgeRetriever(self.embedder,self.store)

    def test_tenant_and_acl_filtering(self):
        hits=self.retriever.search("RAG evidence",RetrievalContext("tenant-a","u1",("student",)),limit=10)
        ids={hit["document_id"] for hit in hits}
        self.assertIn("d1",ids)
        self.assertNotIn("d2",ids)
        self.assertNotIn("d3",ids)
        self.assertNotIn("d4",ids)
        self.assertNotIn("d5",ids)

    def test_owner_can_read_private_document(self):
        hits=self.retriever.search("RAG private",RetrievalContext("tenant-a","u2"),limit=10)
        self.assertIn("d3",{hit["document_id"] for hit in hits})

    def test_allowed_role_can_read_role_document(self):
        hits=self.retriever.search("RAG role",RetrievalContext("tenant-a","u1",("teacher",)),limit=10)
        self.assertIn("d4",{hit["document_id"] for hit in hits})

    def test_requires_trusted_context_and_valid_limit(self):
        with self.assertRaises(PermissionError):
            self.retriever.search("RAG",RetrievalContext("","u1"))
        with self.assertRaises(ValueError):
            self.retriever.search("RAG",RetrievalContext("tenant-a","u1"),limit=0)

if __name__ == "__main__":
    unittest.main()

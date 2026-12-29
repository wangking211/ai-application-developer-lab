import unittest
from lab_app.retrieval.evaluation import evaluate_retrieval
from lab_app.retrieval.models import KnowledgeDocument, RetrievalContext, RetrievalHit
from lab_app.retrieval.embeddings import HashEmbedding
from lab_app.retrieval.vector_store import InMemoryVectorStore
from lab_app.retrieval.hybrid import HybridRetriever

class EvaluationTests(unittest.TestCase):
    def test_recall_and_mrr(self):
        embedder=HashEmbedding(); store=InMemoryVectorStore()
        docs=[KnowledgeDocument("doc-a","t1","RAG retrieval augmented generation"),KnowledgeDocument("doc-b","t1","agent tool execution")]
        store.upsert(docs,embedder.embed([d.text for d in docs]))
        retriever=HybridRetriever(embedder,store)
        result=evaluate_retrieval(retriever,[{"query_id":"q1","tenant_id":"t1","user_id":"u1","query":"RAG retrieval","relevant_document_ids":["doc-a"]}],top_k=2)
        self.assertEqual(result["case_count"],1)
        self.assertEqual(result["recall_at_k"],1.0)
        self.assertGreater(result["mrr"],0.0)
    def test_empty_dataset(self):
        class NeverCalled: pass
        result=evaluate_retrieval(NeverCalled(),[])
        self.assertEqual(result["recall_at_k"],0.0)
        self.assertEqual(result["mrr"],0.0)

if __name__ == "__main__": unittest.main()

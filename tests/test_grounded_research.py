import json
import unittest
from lab_app.agent.grounded_research import run_grounded_research
from lab_app.agent.knowledge_retriever import AgentKnowledgeRetriever
from lab_app.retrieval.embeddings import HashEmbedding
from lab_app.retrieval.models import KnowledgeDocument, RetrievalContext
from lab_app.retrieval.vector_store import InMemoryVectorStore

class SequenceModel:
    def __init__(self): self.calls=0
    def complete(self,messages,temperature=0.2):
        self.calls += 1
        if self.calls == 1:
            return json.dumps({"tasks":[
                {"id":"research","role":"researcher","instruction":"提取证据","depends_on":[]},
                {"id":"analysis","role":"analyst","instruction":"分析","depends_on":["research"]},
                {"id":"review","role":"reviewer","instruction":"审核","depends_on":["analysis"]},
                {"id":"report","role":"writer","instruction":"报告","depends_on":["research","analysis","review"]}
            ]})
        return json.dumps({"summary":"基于检索资料形成的分析","facts":[],"assumptions":[]})

class GroundedResearchTests(unittest.TestCase):
    def setUp(self):
        self.embedder=HashEmbedding()
        self.store=InMemoryVectorStore()
        docs=[
            KnowledgeDocument("kb-1","tenant-a","RAG improves knowledge retrieval with grounded source citations.","rag-guide.md"),
            KnowledgeDocument("kb-2","tenant-b","RAG confidential other tenant material","private.md"),
        ]
        self.store.upsert(docs,self.embedder.embed([d.text for d in docs]))
        self.retriever=AgentKnowledgeRetriever(self.embedder,self.store)

    def test_rag_evidence_flows_to_agent_team(self):
        result=run_grounded_research(SequenceModel(),"RAG knowledge retrieval",self.retriever,
            RetrievalContext("tenant-a","user-a"),limit=5)
        self.assertEqual(result["status"],"succeeded")
        self.assertGreater(result["evidence_count"],0)
        self.assertTrue(all(e["document_id"]=="kb-1" for e in result["evidence"]))
        self.assertFalse(result["tool_execution_enabled"])

    def test_no_cross_tenant_evidence(self):
        result=run_grounded_research(SequenceModel(),"RAG confidential",self.retriever,
            RetrievalContext("tenant-a","user-a"),limit=5)
        self.assertNotIn("kb-2",{e["document_id"] for e in result["evidence"]})

if __name__ == "__main__":
    unittest.main()

import unittest
from common.token_cost import estimate_tokens, estimate_cost
from common.chunking import split_text
from common.retrieval import search
from common.agent import run_agent
from common.metrics import recall_at_k, reciprocal_rank

class LabTests(unittest.TestCase):
    def test_token_estimate_empty(self): self.assertEqual(estimate_tokens(""), 0)
    def test_cost(self): self.assertAlmostEqual(estimate_cost(100, 50, .01, .02), 2.0)
    def test_chunk_overlap(self): self.assertEqual(split_text("abcdefghij", 6, 2), ["abcdef", "efghij"])
    def test_search(self): self.assertEqual(search("RAG", [{"id": "1", "text": "RAG retrieval"}])[0]["id"], "1")
    def test_agent_blocks_unknown_tool(self):
        result = run_agent("x", {}, [("shell", {})])
        self.assertEqual(result.status, "blocked")
    def test_recall(self): self.assertEqual(recall_at_k(["a", "b"], {"b", "c"}, 2), .5)
    def test_mrr(self): self.assertEqual(reciprocal_rank(["x", "b"], {"b"}), .5)

if __name__ == "__main__": unittest.main()

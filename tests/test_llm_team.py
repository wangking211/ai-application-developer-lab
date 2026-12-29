import unittest
from lab_app.agent.llm_team import run_llm_research

class SequenceModel:
    def __init__(self):
        self.calls = 0
    def complete(self, messages, temperature=0.2):
        import json
        self.calls += 1
        if self.calls == 1:
            return json.dumps({"tasks": [
                {"id":"research","role":"researcher","instruction":"研究问题","depends_on":[]},
                {"id":"analysis","role":"analyst","instruction":"分析机会","depends_on":["research"]},
                {"id":"review","role":"reviewer","instruction":"审核结论","depends_on":["analysis"]},
                {"id":"report","role":"writer","instruction":"撰写报告","depends_on":["research","analysis","review"]}
            ]})
        return json.dumps({"agent_output": "sample", "facts": [], "assumptions": [],
                           "open_questions": ["需要外部证据验证"]})

class LLMTeamTests(unittest.TestCase):
    def test_end_to_end_team(self):
        result = run_llm_research(SequenceModel(), "教育机构如何应用 AI？",
                                  knowledge_context=[{"text":"示例资料","source":"demo.md"}])
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(set(result["outputs"]), {"research","analysis","review","report"})
        self.assertFalse(result["tool_execution_enabled"])
        self.assertEqual(len(result["traces"]), 4)
    def test_empty_request_rejected(self):
        with self.assertRaises(ValueError):
            run_llm_research(SequenceModel(), " ")

if __name__ == "__main__":
    unittest.main()

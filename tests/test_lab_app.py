import unittest
from lab_app.providers import MockProvider
from lab_app.rag import answer_with_evidence
from lab_app.tools import ToolRegistry, ToolSpec
from lab_app.service import AssistantService

class LabAppTests(unittest.TestCase):
    def test_mock_provider_rejects_empty(self):
        with self.assertRaises(ValueError): MockProvider().generate(" ")
    def test_rag_returns_citation(self):
        result = answer_with_evidence("RAG", [{"id":"d1","text":"RAG uses retrieval"}], MockProvider())
        self.assertTrue(result["grounded"])
        self.assertEqual(result["citations"], ["d1"])
    def test_rag_refuses_without_evidence(self):
        result = answer_with_evidence("unknown", [{"id":"d1","text":"unrelated"}], MockProvider())
        self.assertFalse(result["grounded"])
        self.assertEqual(result["citations"], [])
    def test_tool_allowlist(self):
        registry = ToolRegistry()
        with self.assertRaises(PermissionError): registry.invoke("shell", {})
    def test_tool_requires_approval(self):
        registry = ToolRegistry()
        registry.register(ToolSpec("publish", lambda: "ok", requires_approval=True))
        with self.assertRaises(PermissionError): registry.invoke("publish", {})
        self.assertEqual(registry.invoke("publish", {}, approved=True), "ok")
    def test_service_chat(self):
        result = AssistantService().chat("hello")
        self.assertIn("Mock response", result["answer"])

if __name__ == "__main__": unittest.main()

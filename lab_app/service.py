"""Application service that composes provider, RAG and policy-controlled tools."""
from lab_app.providers import MockProvider
from lab_app.rag import answer_with_evidence
from lab_app.tools import ToolRegistry, ToolSpec

class AssistantService:
    def __init__(self, provider=None, documents=None):
        self.provider = provider or MockProvider()
        self.documents = documents or []
        self.tools = ToolRegistry()
        self.tools.register(ToolSpec("lookup_demo_course", self._lookup_demo_course))
        self.tools.register(ToolSpec("request_demo_enrollment", self._request_demo_enrollment, requires_approval=True))
    @staticmethod
    def _lookup_demo_course(course_id: str) -> dict:
        return {"course_id": course_id, "title": "AI 应用开发基础（模拟数据）"}
    @staticmethod
    def _request_demo_enrollment(course_id: str) -> dict:
        return {"status": "submitted_demo_request", "course_id": course_id}
    def chat(self, question: str) -> dict:
        if not question.strip():
            raise ValueError("question must not be empty")
        if self.documents:
            return answer_with_evidence(question, self.documents, self.provider)
        return {"answer": self.provider.generate(question), "citations": [], "grounded": False}

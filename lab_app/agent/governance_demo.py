"""LAB-004H: one governed entry point, three tool types, no real side effects."""
import argparse
import json
from lab_app.agent.demo_tools import lookup_course, draft_course_announcement
from lab_app.agent.knowledge_retriever import AgentKnowledgeRetriever
from lab_app.agent.tool_adapters import register_knowledge_tool, register_mcp_tool
from lab_app.agent.tool_router import ActorContext, ToolDefinition, ToolRouter
from lab_app.retrieval.embeddings import HashEmbedding
from lab_app.retrieval.models import KnowledgeDocument
from lab_app.retrieval.vector_store import InMemoryVectorStore


def build_router(*, enable_mcp=False):
    router = ToolRouter(max_calls_per_actor=10)
    router.register(ToolDefinition("lookup_course", "Read local course catalog",
                                   lookup_course, {"course_id": str}))
    router.register(ToolDefinition(
        "draft_announcement", "Create reviewable draft (not publish)",
        draft_course_announcement, {"course_id": str, "message": str},
        required_roles=("teacher",), risk_level="high"))
    embedder, store = HashEmbedding(), InMemoryVectorStore()
    documents = [
        KnowledgeDocument("d1", "school-a", "RAG evidence and references", "guide.md"),
        KnowledgeDocument("d2", "school-b", "RAG confidential note", "private.md"),
    ]
    store.upsert(documents, embedder.embed([doc.text for doc in documents]))
    register_knowledge_tool(router, AgentKnowledgeRetriever(embedder, store))
    if enable_mcp:
        from lab_app.mcp.pool import MCPClientPool
        from lab_app.mcp.registry import MCPRegistry, MCPServerConfig
        registry = MCPRegistry()
        registry.register(MCPServerConfig(
            "course-server", "python", ("-m", "lab_app.mcp.server")))
        register_mcp_tool(router, name="mcp_course_detail",
                          server_name="course-server", remote_tool="get_course_detail",
                          parameters={"course_id": str}, pool_factory=lambda: MCPClientPool(registry),
                          allowed_tenants=("school-a",), risk_level="low")
    return router


def run_demo(*, enable_mcp=False):
    router = build_router(enable_mcp=enable_mcp)
    teacher = ActorContext("teacher-01", "school-a", ("teacher",))
    reviewer = ActorContext("reviewer-01", "school-a", ("approver",))
    local = router.submit("lookup_course", {"course_id": "AI101"}, teacher)
    evidence = router.submit("knowledge_search", {"query": "RAG", "limit": 5}, teacher)
    args = {"course_id": "AI101", "message": "本周开始 RAG 实验"}
    pending = router.submit("draft_announcement", args, teacher, idempotency_key="draft-01")
    decision = router.decide(pending["approval_id"], reviewer, approved=True)
    replay = router.submit("draft_announcement", args, teacher, idempotency_key="draft-01")
    result = {"local": local, "knowledge": evidence, "pending": pending,
              "decided": decision, "replay": replay,
              "trace": router.trace(pending["execution_id"], teacher)}
    if enable_mcp:
        result["mcp"] = router.submit("mcp_course_detail", {"course_id": "AI101"}, teacher)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mcp", action="store_true", help="start the optional local stdio MCP server")
    options = parser.parse_args()
    result = run_demo(enable_mcp=options.mcp)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if options.mcp and result["mcp"]["status"] != "succeeded":
        raise SystemExit(1)

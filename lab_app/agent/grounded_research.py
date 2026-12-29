"""RAG-grounded LLM multi-agent research workflow (LAB-004F)."""
from lab_app.agent.llm_team import run_llm_research
from lab_app.retrieval.models import RetrievalContext

def run_grounded_research(model, user_request: str, retriever, actor: RetrievalContext,
                          *, limit: int = 5) -> dict:
    """Retrieve ACL-filtered evidence first, then pass only those chunks to agents."""
    evidence = retriever.search(user_request, actor, limit=limit)
    result = run_llm_research(
        model, user_request, tenant_id=actor.tenant_id,
        knowledge_context=evidence,
    )
    result["evidence"] = [
        {"document_id": item["document_id"], "source": item["source"],
         "version": item["version"], "score": item["score"]}
        for item in evidence
    ]
    result["evidence_count"] = len(evidence)
    result["evidence_policy"] = "仅将当前租户且通过访问级别过滤的检索片段传递给 Agent。"
    result["tool_execution_enabled"] = False
    return result

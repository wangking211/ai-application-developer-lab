"""Small deterministic retrieval evaluation helpers for classroom use."""
from collections.abc import Callable
from lab_app.retrieval.models import RetrievalContext

def evaluate_retrieval(retriever, cases: list[dict], top_k: int = 5) -> dict:
    if top_k < 1: raise ValueError("top_k must be >= 1")
    recalls=[]; reciprocal_ranks=[]; details=[]
    for case in cases:
        expected=set(case.get("relevant_document_ids",[]))
        context=RetrievalContext(case["tenant_id"],case["user_id"],tuple(case.get("roles",[])))
        hits=retriever.search(case["query"],context,top_k=top_k)
        returned=[h.document_id for h in hits]
        relevant_positions=[i+1 for i,doc_id in enumerate(returned) if doc_id in expected]
        recalls.append(1.0 if expected.intersection(returned) else 0.0)
        reciprocal_ranks.append(1.0/min(relevant_positions) if relevant_positions else 0.0)
        details.append({"query_id":case.get("query_id"),"returned_ids":returned,"relevant_ids":sorted(expected),"hit":bool(relevant_positions),"reciprocal_rank":reciprocal_ranks[-1]})
    count=len(cases)
    return {"case_count":count,"top_k":top_k,"recall_at_k":sum(recalls)/count if count else 0.0,
            "mrr":sum(reciprocal_ranks)/count if count else 0.0,"details":details}

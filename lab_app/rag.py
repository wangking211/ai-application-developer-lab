"""Small evidence-first RAG teaching pipeline using local keyword retrieval."""
from common.retrieval import search

def answer_with_evidence(question: str, documents: list[dict], provider, top_k: int = 3) -> dict:
    hits = search(question, documents, top_k=top_k)
    if not hits:
        return {"answer": "当前资料中没有找到足够证据，暂不回答。", "citations": [], "grounded": False}
    evidence = "\n".join(f"[{d.get('id', 'unknown')}] {d.get('text', '')}" for d in hits)
    prompt = "仅根据以下证据回答；证据不足时明确说明。\n问题：" + question + "\n证据：\n" + evidence
    answer = provider.generate(prompt, system="Evidence-grounded assistant")
    return {"answer": answer, "citations": [d.get("id") for d in hits], "grounded": True}

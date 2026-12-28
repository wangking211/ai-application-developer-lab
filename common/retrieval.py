"""无需外部向量库的关键词检索教学替身。不是语义检索。"""
import re
from collections import Counter

def terms(text: str) -> list[str]:
    # Chinese is tokenized character-by-character for a dependency-free teaching baseline.
    return re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]", text.lower())

def search(query: str, documents: list[dict], top_k: int = 3) -> list[dict]:
    if top_k < 1:
        raise ValueError("top_k must be >= 1")
    q = Counter(terms(query))
    scored = []
    for doc in documents:
        d = Counter(terms(doc.get("text", "")))
        score = sum(min(count, d[token]) for token, count in q.items())
        if score:
            scored.append({**doc, "score": score})
    return sorted(scored, key=lambda x: (-x["score"], x.get("id", "")))[:top_k]

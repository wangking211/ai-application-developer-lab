"""Embedding adapters. HashEmbedding is deterministic for tests, not semantic.

For semantic embeddings install sentence-transformers and use SentenceTransformerEmbedding.
"""
from typing import Protocol
import hashlib
import math

class EmbeddingProvider(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...

class HashEmbedding:
    """Dependency-free deterministic baseline; explicitly not a semantic model."""
    def __init__(self, dimensions: int = 128):
        if dimensions < 8:
            raise ValueError("dimensions must be >= 8")
        self.dimensions = dimensions
    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors=[]
        for text in texts:
            values=[0.0]*self.dimensions
            tokens=text.lower().split()
            for token in tokens:
                digest=hashlib.sha256(token.encode("utf-8")).digest()
                index=int.from_bytes(digest[:4],"big")%self.dimensions
                values[index]+=1.0
            norm=math.sqrt(sum(v*v for v in values)) or 1.0
            vectors.append([v/norm for v in values])
        return vectors

class SentenceTransformerEmbedding:
    """Optional real local embedding model adapter."""
    def __init__(self, model_name: str = "sentence-transformers/all-MiniLM-L6-v2"):
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise RuntimeError("Install optional dependency: pip install sentence-transformers") from exc
        self.model=SentenceTransformer(model_name)
    def embed(self, texts: list[str]) -> list[list[float]]:
        return self.model.encode(texts, normalize_embeddings=True).tolist()

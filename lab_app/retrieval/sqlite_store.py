"""Persistent SQLite vector store for reproducible classroom labs.

This local teaching adapter persists vectors and ACL metadata. It is not a
production-scale ANN index. Document IDs must be globally unique in this DB.
"""
import json
import math
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from lab_app.retrieval.models import KnowledgeDocument

class SQLiteVectorStore:
    def __init__(self, database_path: str = "knowledge_lab.sqlite3"):
        if database_path == ":memory:":
            raise ValueError("use a file-backed SQLite path; each operation opens a connection")
        self.database_path=str(database_path)
        Path(self.database_path).parent.mkdir(parents=True,exist_ok=True)
        with self._connect() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS knowledge_vectors (
                document_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, vector_json TEXT NOT NULL,
                document_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active')""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_tenant_status ON knowledge_vectors(tenant_id,status)")
    @contextmanager
    def _connect(self):
        conn=sqlite3.connect(self.database_path,timeout=10)
        conn.row_factory=sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    @staticmethod
    def _serialize(doc: KnowledgeDocument) -> str:
        return json.dumps({**doc.__dict__,"allowed_roles":list(doc.allowed_roles)},ensure_ascii=False)
    @staticmethod
    def _deserialize(raw: str) -> KnowledgeDocument:
        data=json.loads(raw); data["allowed_roles"]=tuple(data.get("allowed_roles",()))
        return KnowledgeDocument(**data)
    def upsert(self, documents, vectors):
        if len(documents)!=len(vectors): raise ValueError("documents/vectors length mismatch")
        rows=[]
        for doc,vec in zip(documents,vectors):
            if not vec: raise ValueError("embedding vector must not be empty")
            rows.append((doc.id,doc.tenant_id,json.dumps(vec),self._serialize(doc),doc.status))
        with self._connect() as conn:
            conn.executemany("""INSERT INTO knowledge_vectors(document_id,tenant_id,vector_json,document_json,status)
                VALUES(?,?,?,?,?) ON CONFLICT(document_id) DO UPDATE SET tenant_id=excluded.tenant_id,
                vector_json=excluded.vector_json,document_json=excluded.document_json,status=excluded.status""",rows)
    def delete(self, document_ids: list[str]) -> int:
        if not document_ids: return 0
        with self._connect() as conn:
            before=conn.total_changes
            conn.executemany("DELETE FROM knowledge_vectors WHERE document_id=?",[(x,) for x in document_ids])
            return conn.total_changes-before
    def set_status(self, document_ids: list[str], status: str) -> int:
        if status not in {"active","superseded","deleted"}: raise ValueError("invalid status")
        if not document_ids: return 0
        with self._connect() as conn:
            before=conn.total_changes
            conn.executemany("UPDATE knowledge_vectors SET status=? WHERE document_id=?",[(status,x) for x in document_ids])
            return conn.total_changes-before
    def query(self, vector, limit=10):
        if limit<1: raise ValueError("limit must be >= 1")
        scored=[]
        with self._connect() as conn:
            rows=conn.execute("SELECT document_json,vector_json FROM knowledge_vectors WHERE status='active'").fetchall()
        for row in rows:
            doc=self._deserialize(row["document_json"]); stored=json.loads(row["vector_json"])
            if len(stored)!=len(vector): continue
            denom=(math.sqrt(sum(x*x for x in vector))*math.sqrt(sum(x*x for x in stored))) or 1.0
            score=sum(a*b for a,b in zip(vector,stored))/denom
            scored.append((doc,score))
        return sorted(scored,key=lambda x:x[1],reverse=True)[:limit]

"""In-memory document lifecycle registry for teaching versioning and tombstones."""
from dataclasses import dataclass, field
from lab_app.retrieval.models import KnowledgeDocument

@dataclass
class KnowledgeRegistry:
    records: dict[str, KnowledgeDocument] = field(default_factory=dict)
    active_versions: dict[tuple[str,str], str] = field(default_factory=dict)

    def publish(self, document_id: str, version: str, chunks: list[KnowledgeDocument]) -> None:
        if not chunks: raise ValueError("cannot publish an empty document")
        if any(c.version != version for c in chunks): raise ValueError("chunk version mismatch")
        if any(not c.id.startswith(f"{document_id}:v{version}:") for c in chunks): raise ValueError("chunk id does not match document/version")
        tenant=chunks[0].tenant_id
        if any(c.tenant_id != tenant for c in chunks): raise ValueError("chunks must belong to one tenant")
        key=(tenant,document_id)
        old=self.active_versions.get(key)
        if old:
            for chunk_id,record in list(self.records.items()):
                if chunk_id.startswith(f"{document_id}:v{old}:") and record.tenant_id==tenant:
                    self.records[chunk_id]=KnowledgeDocument(**{**record.__dict__,"status":"superseded"})
        for chunk in chunks: self.records[chunk.id]=chunk
        self.active_versions[key]=version

    def delete(self, tenant_id: str, document_id: str) -> int:
        key=(tenant_id,document_id); count=0
        for chunk_id,record in list(self.records.items()):
            if record.tenant_id==tenant_id and chunk_id.startswith(f"{document_id}:v"):
                self.records[chunk_id]=KnowledgeDocument(**{**record.__dict__,"status":"deleted"}); count+=1
        self.active_versions.pop(key,None)
        return count

    def active_chunks(self, tenant_id: str) -> list[KnowledgeDocument]:
        return [r for r in self.records.values() if r.tenant_id==tenant_id and r.status=="active"]

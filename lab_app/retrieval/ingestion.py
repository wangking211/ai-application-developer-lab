"""Minimal document ingestion pipeline for TXT, Markdown, PDF and DOCX.

PDF/DOCX parsers are optional. Parsers extract text only; OCR, tables, layout,
malware scanning and document-level ACL discovery are intentionally out of scope.
"""
from pathlib import Path
import hashlib
from lab_app.retrieval.models import KnowledgeDocument
from common.chunking import split_text

SUPPORTED={".txt", ".md", ".markdown", ".pdf", ".docx"}

def extract_text(path: str | Path) -> str:
    file=Path(path); suffix=file.suffix.lower()
    if suffix not in SUPPORTED: raise ValueError(f"unsupported file type: {suffix}")
    if suffix in {".txt", ".md", ".markdown"}: return file.read_text(encoding="utf-8")
    if suffix == ".pdf":
        try: from pypdf import PdfReader
        except ImportError as exc: raise RuntimeError("Install optional dependency: pip install pypdf") from exc
        return "\n".join(page.extract_text() or "" for page in PdfReader(str(file)).pages)
    try: from docx import Document
    except ImportError as exc: raise RuntimeError("Install optional dependency: pip install python-docx") from exc
    doc=Document(str(file))
    parts=[p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows: parts.append(" | ".join(cell.text for cell in row.cells))
    return "\n".join(parts)

def ingest_file(path: str | Path, *, tenant_id: str, document_id: str, source: str | None=None,
                version: str="1", access_level: str="tenant", allowed_roles: tuple[str,...]=(),
                owner_id: str | None=None, chunk_size: int=500, overlap: int=80) -> list[KnowledgeDocument]:
    file=Path(path); raw=extract_text(file); normalized="\n".join(line.rstrip() for line in raw.replace("\x00","").splitlines()).strip()
    if not normalized: raise ValueError("document contains no extractable text")
    digest=hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    chunks=split_text(normalized,chunk_size=chunk_size,overlap=overlap)
    return [KnowledgeDocument(id=f"{document_id}:v{version}:c{i:04d}",tenant_id=tenant_id,text=chunk,
        source=source or file.name,version=version,access_level=access_level,allowed_roles=allowed_roles,
        owner_id=owner_id,content_hash=digest,status="active") for i,chunk in enumerate(chunks)]

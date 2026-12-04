"""RAG ingestion: Azure Blob (via document-service) -> extract -> chunk with overlap -> embed -> Qdrant.

* Source of truth is the Blob container `bank-policies`; bytes are fetched through
  document-service's internal API, which reads them from Blob Storage.
* Metadata per chunk: document name, blob path, page, chunk id, chunk index, upload date,
  content hash, chunk size/overlap.
* Re-ingestion is idempotent: chunk ids are deterministic (uuid5 of path+hash+params+index);
  unchanged blobs (same SHA-256) are skipped; changed blobs have their old points deleted
  before the new ones are upserted; deleted blobs are removed from the index.
"""
import hashlib
import io
import logging
import os
import re
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import tiktoken
from docx import Document as DocxDocument
from pypdf import PdfReader
from qdrant_client import QdrantClient, models
from sqlalchemy import and_, delete, select

from bankcommon.http import ServiceClient

from . import store
from .config import settings
from .llm import Usage, embed

log = logging.getLogger("ai.ingestion")

NAMESPACE = uuid.UUID("6f1c9a52-6c55-4b9e-9a4e-0b6a0c7d2e11")
_lock = threading.Lock()
_enc = None
qdrant = QdrantClient(url=settings.qdrant_url, timeout=30)
docs_client = ServiceClient("document-service", settings.document_service_url)


def encoder():
    global _enc
    if _enc is None:
        _enc = tiktoken.get_encoding(settings.tokenizer)
    return _enc


def count_tokens(text: str) -> int:
    return len(encoder().encode(text or ""))


# ------------------------------------------------------------------ extraction
def extract_pages(name: str, data: bytes) -> list[tuple[int, str]]:
    ext = name.lower().rsplit(".", 1)[-1]
    if ext == "pdf":
        reader = PdfReader(io.BytesIO(data))
        return [(i + 1, (p.extract_text() or "").strip()) for i, p in enumerate(reader.pages)]
    if ext == "docx":
        doc = DocxDocument(io.BytesIO(data))
        pages, current, page_no = [], [], 1
        for para in doc.paragraphs:
            xml = para._p.xml
            breaks = xml.count('w:type="page"') + xml.count("lastRenderedPageBreak")
            if para.text.strip():
                current.append(para.text.strip())
            if breaks:
                pages.append((page_no, "\n".join(current)))
                current, page_no = [], page_no + breaks
        for table in doc.tables:
            for row in table.rows:
                current.append(" | ".join(c.text.strip() for c in row.cells))
        if current:
            pages.append((page_no, "\n".join(current)))
        return pages
    if ext == "txt":
        text = data.decode("utf-8", errors="replace")
        return [(i + 1, p.strip()) for i, p in enumerate(text.split("\f"))]
    raise ValueError(f"unsupported file type: {name}")


# ------------------------------------------------------------------ chunking
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(])")


def _units(page_text: str) -> list[str]:
    """Paragraphs, further split into sentences when a paragraph is long."""
    units = []
    for para in re.split(r"\n\s*\n|\n(?=[A-Z0-9][^\n]{0,80}\n)", page_text):
        para = re.sub(r"[ \t]+", " ", para).strip()
        if not para:
            continue
        if count_tokens(para) > 120:
            units.extend(s.strip() for s in _SENT_SPLIT.split(para) if s.strip())
        else:
            units.append(para)
    return units


def chunk_units(units: list[tuple[int, str]], size: int, overlap: int) -> list[tuple[int, int, str]]:
    """Pack (page, unit) pairs into chunks of <= `size` tokens, carrying ~`overlap` tokens of trailing
    units into the next chunk. Chunks may span a page break; (first_page, last_page) is recorded so
    citations stay precise. Returns [(page_start, page_end, text)]."""
    enc = encoder()
    chunks: list[tuple[int, int, str]] = []
    current: list[tuple[int, str]] = []
    cur_tokens = 0

    def emit(items):
        chunks.append((items[0][0], items[-1][0], "\n".join(u for _, u in items)))

    for page, unit in units:
        ut = len(enc.encode(unit))
        if ut > size:  # pathological long sentence: hard split on token windows
            if current:
                emit(current)
                current, cur_tokens = [], 0
            ids = enc.encode(unit)
            for s in range(0, len(ids), max(1, size - overlap)):
                chunks.append((page, page, enc.decode(ids[s:s + size])))
            continue
        if cur_tokens + ut > size and current:
            emit(current)
            carry, carry_tokens = [], 0
            for prev in reversed(current):  # trailing units become the overlap
                pt = len(enc.encode(prev[1]))
                if carry_tokens + pt > overlap:
                    break
                carry.insert(0, prev)
                carry_tokens += pt
            current, cur_tokens = carry, carry_tokens
        current.append((page, unit))
        cur_tokens += ut
    if current:
        emit(current)
    return [c for c in chunks if c[2].strip()]


def chunk_page(page_text: str, size: int, overlap: int) -> list[str]:
    return [text for _, _, text in chunk_units([(1, u) for u in _units(page_text)], size, overlap)]


@dataclass
class Chunk:
    id: str
    text: str
    payload: dict


def build_chunks(name: str, blob_path: str, sha: str, upload_date: str, data: bytes,
                 size: int, overlap: int) -> tuple[list[Chunk], int]:
    pages = extract_pages(name, data)
    title = name.rsplit(".", 1)[0].replace("-", " ").replace("_", " ").title()
    units = [(page_no, u) for page_no, text in pages for u in _units(text)]
    chunks: list[Chunk] = []
    for idx, (p_start, p_end, piece) in enumerate(chunk_units(units, size, overlap)):
        cid = str(uuid.uuid5(NAMESPACE, f"{blob_path}|{sha}|{size}|{overlap}|{idx}"))
        chunks.append(Chunk(cid, piece, {
            "document_name": name, "document_title": title, "blob_path": blob_path, "page": p_start,
            "page_end": p_end, "chunk_id": cid, "chunk_index": idx, "upload_date": upload_date, "sha256": sha,
            "chunk_size": size, "chunk_overlap": overlap, "token_count": count_tokens(piece), "text": piece}))
    return chunks, len(pages)


# ------------------------------------------------------------------ vector store
def ensure_collection(name: str) -> None:
    if not qdrant.collection_exists(name):
        qdrant.create_collection(name, vectors_config=models.VectorParams(
            size=settings.embedding_dimensions, distance=models.Distance.COSINE))
        for field in ("blob_path", "document_name"):
            qdrant.create_payload_index(name, field_name=field, field_schema=models.PayloadSchemaType.KEYWORD)
        log.info("collection_created", extra={"collection": name, "dimensions": settings.embedding_dimensions})


def _delete_document_points(collection: str, blob_path: str) -> int:
    flt = models.Filter(must=[models.FieldCondition(key="blob_path", match=models.MatchValue(value=blob_path))])
    before = qdrant.count(collection, count_filter=flt, exact=True).count
    if before:
        qdrant.delete(collection, points_selector=models.FilterSelector(filter=flt), wait=True)
    return before


def vector_stats(collection: str | None = None) -> dict:
    collection = collection or settings.collection
    if not qdrant.collection_exists(collection):
        return {"collection": collection, "exists": False, "points_count": 0, "documents": []}
    info = qdrant.get_collection(collection)
    with store.engine.connect() as conn:
        docs = [dict(r) for r in conn.execute(select(store.ingested_documents)
                                              .where(store.ingested_documents.c.collection == collection)
                                              .order_by(store.ingested_documents.c.document_name)).mappings().all()]
    for d in docs:
        d["points_in_qdrant"] = qdrant.count(collection, count_filter=models.Filter(must=[models.FieldCondition(
            key="blob_path", match=models.MatchValue(value=d["blob_path"]))]), exact=True).count
    return {"collection": collection, "exists": True, "status": str(info.status),
            "points_count": qdrant.count(collection, exact=True).count,
            "vector_size": settings.embedding_dimensions, "distance": "Cosine", "documents": docs}


def list_chunks(document: str | None, collection: str | None = None, limit: int = 20) -> list[dict]:
    collection = collection or settings.collection
    flt = None
    if document:
        flt = models.Filter(must=[models.FieldCondition(key="document_name", match=models.MatchValue(value=document))])
    points, _ = qdrant.scroll(collection, scroll_filter=flt, limit=limit, with_payload=True, with_vectors=False)
    out = []
    for p in points:
        pl = dict(p.payload)
        pl["text_preview"] = pl.pop("text", "")[:240]
        out.append(pl)
    return sorted(out, key=lambda x: (x["document_name"], x["chunk_index"]))


# ------------------------------------------------------------------ orchestration
def ingest(document: str | None = None, force: bool = False, chunk_size: int | None = None,
           chunk_overlap: int | None = None, collection: str | None = None, trigger: str = "manual") -> dict:
    size = chunk_size or settings.chunk_size_tokens
    overlap = settings.chunk_overlap_tokens if chunk_overlap is None else chunk_overlap
    if overlap >= size:
        raise ValueError("chunk_overlap must be smaller than chunk_size")
    collection = collection or settings.collection
    usage = Usage()
    run_id, started = str(uuid.uuid4()), datetime.now(timezone.utc)
    report = {"run_id": run_id, "collection": collection, "chunk_size": size, "chunk_overlap": overlap,
              "processed": [], "skipped_unchanged": [], "removed": [], "errors": [],
              "chunks_upserted": 0, "chunks_deleted": 0}
    with _lock:
        ensure_collection(collection)
        listing = docs_client.get("/internal/documents").json()["documents"]
        if document:
            listing = [d for d in listing if d["name"] == document]
            if not listing:
                raise FileNotFoundError(f"{document} is not in the blob container")
        with store.engine.connect() as conn:
            known = {r["blob_path"]: r for r in conn.execute(select(store.ingested_documents).where(
                store.ingested_documents.c.collection == collection)).mappings().all()}
        log.info("ingestion_started", extra={"run_id": run_id, "trigger": trigger, "collection": collection,
                                             "blobs": len(listing), "chunk_size": size, "chunk_overlap": overlap})
        for meta in listing:
            name, blob_path = meta["name"], meta["blob_path"]
            try:
                resp = docs_client.get(f"/internal/documents/{name}/content")
                data = resp.content
                sha = hashlib.sha256(data).hexdigest()
                prev = known.get(blob_path)
                if (prev and prev["sha256"] == sha and prev["chunk_size"] == size and prev["chunk_overlap"] == overlap
                        and not force):
                    report["skipped_unchanged"].append(name)
                    log.info("blob_unchanged_skipped", extra={"blob": blob_path, "sha256": sha[:12]})
                    continue
                upload_date = meta.get("upload_date") or meta.get("last_modified") or started.isoformat()
                chunks, pages = build_chunks(name, blob_path, sha, upload_date, data, size, overlap)
                if not chunks:
                    report["errors"].append({"document": name, "error": "no extractable text"})
                    continue
                vectors = embed([f"{c.payload['document_title']}\n{c.text}" for c in chunks], usage,
                                purpose="ingestion")
                deleted = _delete_document_points(collection, blob_path)
                qdrant.upsert(collection, wait=True, points=[
                    models.PointStruct(id=c.id, vector=v, payload=c.payload) for c, v in zip(chunks, vectors)])
                with store.engine.begin() as conn:
                    conn.execute(delete(store.ingested_documents).where(and_(
                        store.ingested_documents.c.collection == collection,
                        store.ingested_documents.c.blob_path == blob_path)))
                    conn.execute(store.ingested_documents.insert().values(
                        collection=collection, blob_path=blob_path, document_name=name, sha256=sha,
                        etag=meta.get("etag"), chunk_count=len(chunks), pages=pages, chunk_size=size,
                        chunk_overlap=overlap, upload_date=upload_date, ingested_at=datetime.now(timezone.utc)))
                report["chunks_upserted"] += len(chunks)
                report["chunks_deleted"] += deleted
                report["processed"].append({"document": name, "pages": pages, "chunks": len(chunks),
                                            "replaced_chunks": deleted, "sha256": sha[:12]})
                log.info("blob_ingested", extra={"blob": blob_path, "pages": pages, "chunks": len(chunks),
                                                 "replaced_chunks": deleted, "sha256": sha[:12]})
            except Exception as exc:  # noqa: BLE001
                log.exception("blob_ingestion_failed", extra={"blob": blob_path})
                report["errors"].append({"document": name, "error": str(exc)[:300]})
        if not document:  # full sync: drop documents that no longer exist in Blob Storage
            present = {m["blob_path"] for m in listing}
            for blob_path in set(known) - present:
                removed = _delete_document_points(collection, blob_path)
                with store.engine.begin() as conn:
                    conn.execute(delete(store.ingested_documents).where(and_(
                        store.ingested_documents.c.collection == collection,
                        store.ingested_documents.c.blob_path == blob_path)))
                report["removed"].append(blob_path)
                report["chunks_deleted"] += removed
                log.info("blob_removed_from_index", extra={"blob": blob_path, "chunks": removed})
        report["embedding_usage"] = usage.as_dict()
        report["points_in_collection"] = qdrant.count(collection, exact=True).count
        with store.engine.begin() as conn:
            conn.execute(store.ingestion_runs.insert().values(
                id=run_id, started_at=started, finished_at=datetime.now(timezone.utc), trigger=trigger,
                collection=collection, parameters={"chunk_size": size, "chunk_overlap": overlap, "force": force,
                                                   "document": document}, report=report))
        log.info("ingestion_finished", extra={"run_id": run_id, "processed": len(report["processed"]),
                                              "skipped": len(report["skipped_unchanged"]),
                                              "chunks_upserted": report["chunks_upserted"],
                                              "points_in_collection": report["points_in_collection"],
                                              "embedding_tokens": usage.embedding_tokens})
    return report


def remove_document(name: str, collection: str | None = None) -> int:
    collection = collection or settings.collection
    blob_path = f"{settings_container()}/{name}"
    with _lock:
        removed = _delete_document_points(collection, blob_path) if qdrant.collection_exists(collection) else 0
        with store.engine.begin() as conn:
            conn.execute(delete(store.ingested_documents).where(and_(
                store.ingested_documents.c.collection == collection,
                store.ingested_documents.c.blob_path == blob_path)))
    log.info("blob_removed_from_index", extra={"blob": blob_path, "chunks": removed})
    return removed


def settings_container() -> str:
    return os.getenv("AZURE_BLOB_CONTAINER") or os.getenv("AZURE_STORAGE_CONTAINER") or "bank-policies"


def recent_runs(limit: int = 10) -> list[dict]:
    with store.engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(store.ingestion_runs)
                                              .order_by(store.ingestion_runs.c.started_at.desc())
                                              .limit(limit)).mappings().all()]

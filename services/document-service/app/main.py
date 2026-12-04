"""document-service: upload, list and fetch bank policy documents (ADMIN only).

Data store: Azure Blob Storage container `bank-policies` (no local database).
After an upload/delete it publishes `document.uploaded` / `document.deleted` so
ai-assistant-service re-ingests automatically. Ingestion reads the bytes back
through /internal/documents/... - i.e. from Blob Storage, never from local disk.
"""
import hashlib
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from azure.core.exceptions import AzureError, ResourceExistsError, ResourceNotFoundError
from azure.storage.blob import BlobServiceClient, ContentSettings
from fastapi import Depends, File, Response, UploadFile

from bankcommon.app import create_service
from bankcommon.errors import APIError
from bankcommon.events import publish_direct
from bankcommon.security import Identity, require_admin

log = logging.getLogger("document-service")

CONTAINER = os.getenv("AZURE_BLOB_CONTAINER") or os.getenv("AZURE_STORAGE_CONTAINER") or "bank-policies"
MAX_BYTES = int(os.getenv("MAX_UPLOAD_MB", "10")) * 1024 * 1024
ALLOWED = {".pdf": "application/pdf", ".txt": "text/plain; charset=utf-8",
           ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}

_service: BlobServiceClient | None = None


def blob_service() -> BlobServiceClient:
    global _service
    if _service is None:
        conn_str = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
        if not conn_str:
            raise APIError(503, "BLOB_NOT_CONFIGURED", "AZURE_STORAGE_CONNECTION_STRING is not set")
        _service = BlobServiceClient.from_connection_string(conn_str, connection_timeout=10, read_timeout=30)
    return _service


def container():
    return blob_service().get_container_client(CONTAINER)


def blob_ok() -> bool:
    try:
        return container().exists()
    except Exception:  # noqa: BLE001
        return False


@asynccontextmanager
async def lifespan(_app):
    try:
        container().create_container()
        log.info("blob_container_created", extra={"container": CONTAINER})
    except ResourceExistsError:
        log.info("blob_container_ready", extra={"container": CONTAINER})
    except Exception as exc:  # noqa: BLE001
        log.error("blob_container_unavailable", extra={"error": str(exc)[:300]})
    yield


app = create_service("document-service", checks={"azure_blob": blob_ok}, lifespan=lifespan)


def _safe_name(filename: str) -> str:
    base = os.path.basename(filename or "").strip().lower()
    base = re.sub(r"[^a-z0-9._-]+", "-", base).strip("-.")
    ext = os.path.splitext(base)[1]
    if ext not in ALLOWED:
        raise APIError(415, "UNSUPPORTED_TYPE", f"Only {', '.join(sorted(ALLOWED))} files are accepted")
    if len(base) < 5:
        raise APIError(400, "BAD_FILENAME", "File name is too short")
    return base


def _describe(props) -> dict:
    meta = props.metadata or {}
    return {"name": props.name, "blob_path": f"{CONTAINER}/{props.name}", "size_bytes": props.size,
            "content_type": props.content_settings.content_type if props.content_settings else None,
            "etag": (props.etag or "").strip('"'), "last_modified": props.last_modified.isoformat() if props.last_modified else None,
            "sha256": meta.get("sha256"), "uploaded_by": meta.get("uploaded_by"),
            "upload_date": meta.get("upload_date"), "title": meta.get("title")}


def _list() -> list[dict]:
    try:
        return [_describe(b) for b in container().list_blobs(include=["metadata"])]
    except AzureError as exc:
        raise APIError(502, "BLOB_ERROR", f"Azure Blob Storage error: {exc.__class__.__name__}")


@app.post("/documents", status_code=201, tags=["documents"])
async def upload(file: UploadFile = File(...), admin: Identity = Depends(require_admin)):
    name = _safe_name(file.filename)
    data = await file.read()
    if not data:
        raise APIError(400, "EMPTY_FILE", "Uploaded file is empty")
    if len(data) > MAX_BYTES:
        raise APIError(413, "FILE_TOO_LARGE", f"Maximum upload size is {MAX_BYTES // (1024 * 1024)} MB")
    sha = hashlib.sha256(data).hexdigest()
    now = datetime.now(timezone.utc).isoformat()
    try:
        blob = container().get_blob_client(name)
        blob.upload_blob(data, overwrite=True,
                         content_settings=ContentSettings(content_type=ALLOWED[os.path.splitext(name)[1]]),
                         metadata={"sha256": sha, "uploaded_by": admin.user_id, "upload_date": now,
                                   "title": os.path.splitext(name)[0].replace("-", " ").title()})
        props = blob.get_blob_properties()
    except AzureError as exc:
        log.error("blob_upload_failed", extra={"blob": name, "error": str(exc)[:300]})
        raise APIError(502, "BLOB_ERROR", "Upload to Azure Blob Storage failed")
    info = _describe(props)
    event = publish_direct("document.uploaded", {"name": name, "blob_path": info["blob_path"], "sha256": sha,
                                                 "etag": info["etag"], "uploaded_by": admin.user_id})
    log.info("document_uploaded", extra={"blob": name, "size_bytes": len(data), "sha256": sha[:12]})
    return {**info, "ingestion": "event_published" if event else "trigger_manually: POST /api/ai/admin/ingest"}


@app.get("/documents", tags=["documents"])
def list_documents(_: Identity = Depends(require_admin)):
    docs = _list()
    return {"container": CONTAINER, "count": len(docs), "documents": docs}


@app.get("/documents/{name}", tags=["documents"])
def download(name: str, _: Identity = Depends(require_admin)):
    return _download(name)


@app.delete("/documents/{name}", tags=["documents"])
def delete(name: str, admin: Identity = Depends(require_admin)):
    try:
        container().delete_blob(name)
    except ResourceNotFoundError:
        raise APIError(404, "DOCUMENT_NOT_FOUND", f"{name} not found")
    publish_direct("document.deleted", {"name": name, "blob_path": f"{CONTAINER}/{name}", "deleted_by": admin.user_id})
    return {"deleted": name}


def _download(name: str) -> Response:
    try:
        blob = container().get_blob_client(name)
        props = blob.get_blob_properties()
        data = blob.download_blob().readall()
    except ResourceNotFoundError:
        raise APIError(404, "DOCUMENT_NOT_FOUND", f"{name} not found")
    except AzureError:
        raise APIError(502, "BLOB_ERROR", "Azure Blob Storage read failed")
    info = _describe(props)
    return Response(content=data, media_type=info["content_type"] or "application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "ETag": info["etag"],
                             "X-Blob-Path": info["blob_path"], "X-Upload-Date": info["upload_date"] or "",
                             "X-Content-SHA256": info["sha256"] or ""})


# ---- internal: used by ai-assistant-service ingestion (service-to-service, token protected)
@app.get("/internal/documents", tags=["internal"])
def internal_list():
    return {"container": CONTAINER, "documents": _list()}


@app.get("/internal/documents/{name}/content", tags=["internal"])
def internal_content(name: str):
    return _download(name)

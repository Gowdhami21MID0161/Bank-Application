"""Uploads the bank policy documents through document-service (-> Azure Blob container bank-policies).

Idempotent: a file whose SHA-256 matches the blob already in the container is skipped.
Each upload publishes `document.uploaded`; ai-assistant-service then ingests it from Blob.

  python scripts/seed_documents.py --dir sample-docs             (from the host)
  docker compose run --rm seed-documents                          (inside the compose network)
"""
import argparse
import hashlib
import os
import pathlib
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from bankclient import ApiError, Gateway  # noqa: E402

ALLOWED = {".pdf", ".docx", ".txt"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="sample-docs")
    ap.add_argument("--file", help="upload one specific file")
    ap.add_argument("--wait-ingest", action="store_true", help="wait until chunks appear in the vector DB")
    args = ap.parse_args()

    gw = Gateway()
    gw.wait_healthy()
    gw.login(os.environ["ADMIN_EMAIL"], os.environ["ADMIN_PASSWORD"])
    try:
        existing = {d["name"]: d.get("sha256") for d in gw.get("/api/documents")["documents"]}
    except ApiError as exc:
        print(f"[seed] document-service / Azure Blob not reachable: {exc}")
        sys.exit(1)

    files = [pathlib.Path(args.file)] if args.file else sorted(
        p for p in pathlib.Path(args.dir).iterdir() if p.is_file() and p.suffix.lower() in ALLOWED)
    uploaded, shas = [], {}
    for f in files:
        sha = hashlib.sha256(f.read_bytes()).hexdigest()
        shas[f.name] = sha
        if existing.get(f.name) == sha:
            print(f"[seed] unchanged, skipped: {f.name}")
            continue
        info = gw.upload("/api/documents", str(f))
        uploaded.append(f.name)
        print(f"[seed] uploaded {info['blob_path']} ({info['size_bytes']} bytes) ingestion={info['ingestion']}")

    if args.wait_ingest and uploaded:
        for _ in range(40):
            stats = gw.get("/api/ai/admin/vector-stats")
            done = {d["document_name"] for d in stats["documents"] if d["sha256"] == shas.get(d["document_name"])}
            if set(uploaded) <= done:
                break
            time.sleep(3)
    stats = gw.get("/api/ai/admin/vector-stats")
    print(f"[seed] vector collection '{stats['collection']}' has {stats['points_count']} chunks from "
          f"{len(stats['documents'])} documents")


if __name__ == "__main__":
    main()

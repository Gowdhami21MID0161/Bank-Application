# 04 — RAG pipeline and vector database

Azure Blob Storage is the **only** document store. Qdrant (local container) is the vector database.

## Ingestion pipeline

| Step | Implementation |
|---|---|
| 1. Upload ≥ 5 documents to Blob container `bank-policies` through document-service | `POST /api/documents` (ADMIN). The `seed-documents` container uploads `sample-docs/`: savings-account-terms.pdf, fees-and-charges-schedule.pdf, loan-eligibility-policy.docx, card-dispute-procedure.txt, privacy-policy.pdf. Blob metadata: sha256, upload_date, uploaded_by |
| 2. Read each blob, extract text, chunk with overlap, record metadata | ai-assistant-service reads bytes via document-service (`/internal/documents/{name}/content`, which downloads from Blob). PDF → pypdf per page; DOCX → python-docx with page breaks; TXT → form-feed pages. Text is split into paragraph/sentence units and packed into **300-token chunks with 50-token overlap** (tiktoken). Metadata per chunk: `document_name, blob_path, page, page_end, chunk_id, chunk_index, upload_date, sha256, chunk_size, chunk_overlap, token_count` |
| 3. Embed and store | Azure OpenAI `text-embedding-3-small` (1536-d), batches of 16 → Qdrant collection `bank_policies`, cosine distance, payload indexes on `blob_path`, `document_name` |
| 4. Re-ingestion without duplicates | Triggered automatically by the `document.uploaded` event, manually by `POST /api/ai/admin/ingest`, and as a full sync at start-up. Unchanged blob (same SHA-256 and chunk settings) → skipped. Changed blob → its old points are deleted, new ones upserted. Chunk ids are deterministic `uuid5(blob_path, sha256, size, overlap, index)`, so a forced re-run overwrites instead of duplicating. Blobs removed from the container are removed from the index |

Ingestion logs (`docker compose logs ai-assistant-service | findstr ingest`) show `ingestion_started`,
`blob_ingested` (pages, chunks, replaced_chunks), `blob_unchanged_skipped`, `ingestion_finished`
(points_in_collection, embedding_tokens). Every run is also stored in `ingestion_runs` and visible via
`GET /api/ai/admin/ingestion-runs`.

## Query pipeline

| Step | Implementation |
|---|---|
| 5. Embed question, retrieve top-k | Masked question embedded; Qdrant `query_points(limit=top_k=4)` |
| 6. Build prompt from template | `policy_qa/v3` with `[S1] document: … | page: …` blocks, best first, within a 3,000-token context budget |
| 7. Generate + cite | JSON answer with `sources` (document + page), validated, citations checked against supplied chunks; response lists `sources` with similarity score |
| 8. Threshold | If **no chunk scores ≥ 0.35** the model is **not called** and the user gets "I could not find this in the bank's documents". A second line of defence: if the model says `found:false` or cites nothing valid, the same not-found answer is returned |

## Evidence checklist (D6)

| Evidence | How to produce it |
|---|---|
| Blob container screenshot | Azure portal → Storage account → Containers → `bank-policies` (or `az storage blob list -c bank-policies --account-name <acct> -o table`) — save to `docs/evidence/blob-container.png` |
| Ingestion logs | `docker compose logs ai-assistant-service > docs/evidence/ingestion-logs.txt` (filter for `ingestion_`/`blob_`) |
| Vector DB collection with chunk count | UI Admin tab, `GET /api/ai/admin/vector-stats`, or Qdrant dashboard <http://localhost:6333/dashboard> — screenshot to `docs/evidence/qdrant-collection.png` |
| 10 test questions with cited answers + 2 not-found | `python eval/run_experiments.py --rag-evidence` → `docs/evidence/rag-test-qa.md` |
| Demo: new document answered with citation | Upload `sample-docs/demo/fixed-deposit-policy.txt`, ask "What is the penalty for premature withdrawal of a fixed deposit?" |

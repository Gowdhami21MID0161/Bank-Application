# Submission checklist (Appendix E)

Status as of 2026-12-04. **Done** = implemented and verified locally. **You** = needs your Azure subscription or your
own action before submission. The local verification used a clean copy of the repository (no `.env`, no volumes),
`docker compose up -d --build`, with the Azure services replaced by local stand-ins *outside the repository*
(the Azurite Blob emulator and a stub Azure OpenAI endpoint). The repository itself talks only to Azure OpenAI and
Azure Blob Storage.

| # | Appendix E item | Status | Evidence / where |
|---|---|---|---|
| 1 | Repository link with commit history | **You** | Not a Git repository yet. Run `git init`, commit in logical steps, push. `.gitignore` already excludes `.env`, `eval/results/` raw runs are fine to commit |
| 2 | README tested on a clean clone | **Done** (local stand-ins) | Clean copy → `.env` from `.env.example` → `docker compose up -d --build`: all containers healthy in ~60 s, seed uploaded 5 documents → 16 chunks. Repeat once with your real Azure values |
| 3 | All microservices start | **Done** | 8 services + 6 Postgres + RabbitMQ + Qdrant; gateway `/health` reports 8/8 UP |
| 4 | Core banking acceptance checks B1–B7 pass | **Done** | `docker compose --profile tools run --rm smoke-tests` → all B1–B7 checks PASS, plus Appendix A shapes (`requestId`, `/accounts/{id}/statement?from=&to=`) |
| 5 | At least 5 documents in Azure Blob (`bank-policies`) | **You** (code done) | `seed-documents` uploads the 5 files in `sample-docs/` to the container on first start. Confirm in the Azure portal and run `python scripts/export_evidence.py` → `docs/evidence/blob-container.json` |
| 6 | Re-ingestion creates no duplicates | **Done** | SHA-256 per blob + deterministic chunk IDs; smoke check "re-ingesting an unchanged blob creates no duplicates" PASS; `POST /api/ai/ingest` returns `skipped_unchanged` |
| 7 | Cited answers and a "not found" answer shown | **You** (code done) | Cited answer verified locally. The "not found" path needs real embeddings: run `python eval/run_experiments.py --rag-evidence` with Azure → `docs/evidence/rag-test-qa.md` |
| 8 | Token usage logged | **Done** | Every AI response returns `usage`; audit rows store prompt/completion/embedding tokens and cost; `GET /api/ai/admin/usage` gives cost per 1,000 questions |
| 9 | PII masking and injection blocking shown | **Done** | Smoke checks + 79 unit tests (`docs/evidence/guardrail-tests.md`), including every Appendix D sample question |
| 10 | Audit log sample | **You** (code done) | After the demo run `python scripts/export_evidence.py` → `docs/evidence/audit-log-sample.json` (masked text only) |
| 11 | Experiment log E1–E5 with final configuration | **You** (code done) | `python eval/run_experiments.py` with Azure: E6 threshold calibration + E1–E5 → `eval/results/experiment-log.csv`, `eval/final-config.json`, results block in `docs/05-experiments.md`. Pipeline verified end to end locally |
| 12 | No secrets in the repository | **Done** | `.env` git-ignored; `.env.example` has placeholders only; secret scan of the tree clean. Re-check with `git status` before the first commit |
| 13 | Architecture document | **Done** | [architecture.md](architecture.md) |
| 14 | Governance note | **Done** | [06-governance.md](06-governance.md) |
| 15 | Postman collection | **Done** | `postman/bank-genai.postman_collection.json` (69 requests incl. folder "10b. Appendix D sample questions") + environment + `postman/openapi/*.json` |

## Appendix A–D coverage

| Appendix | Coverage |
|---|---|
| A — suggested endpoints | All present through the gateway; mapping table in [README §6](../README.md). Added: `POST /ai/ingest`, `POST /ai/explain-transactions`, `GET /accounts/{id}/statement?from=&to=`, `requestId` body field |
| B — `.env` template | Our names are kept, and the template names are accepted as aliases (`AZURE_STORAGE_CONTAINER`, `TOP_K`, `TEMPERATURE`, `MAX_OUTPUT_TOKENS`, `CHUNK_SIZE`, `CHUNK_OVERLAP`). Starting values vs final values, with the experiment that justifies each, in [05-experiments.md](05-experiments.md#recommended-configuration) and the comment block in `.env.example` |
| C — system prompt outline | Role, tone (incl. "no jargon without explanation"), allowed scope, grounding rule, refusal behaviour (no transactions, no investment advice, no prompt disclosure), output contract: `prompts/policy_qa/v3.yaml` (3.1.0) |
| D — sample evaluation questions | All 9 in `eval/eval-set.json` v1.1.0 (24 items) and in the unit tests; the Postman folder "10b" runs them through `/api/ai/chat` |

## Before you submit (in order)

1. Fill `.env` with your Azure OpenAI and Blob values (`AZURE_OPENAI_*`, `AZURE_STORAGE_CONNECTION_STRING`).
2. `docker compose down -v` then `docker compose up -d --build`; wait for `seed-documents` to exit 0.
3. `docker compose --profile tools run --rm smoke-tests` → expect all checks to pass (writes `docs/evidence/smoke-test-results.md`).
4. `python eval/run_experiments.py` then `python eval/run_experiments.py --rag-evidence`.
5. If `eval/final-config.json` selects different values, copy them into `.env` / `.env.example` and note it in 05.
6. Walk through [demo-script.md](demo-script.md) once, then `python scripts/export_evidence.py`.
7. `git init`, review `git status` (no `.env`), commit, push.

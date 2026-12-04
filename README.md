# Bank GenAI Capstone — AI-enabled retail bank on microservices

A retail-bank prototype built as **8 Python/FastAPI microservices** with a customer-facing **AI Assistant**
powered by **Azure OpenAI** (chat + embeddings) and a **RAG pipeline over policy documents held in Azure Blob
Storage**, deployed locally with **one `docker compose` command**.

*Meridian Trust Bank is fictional. All documents and figures are training data.*

| | |
|---|---|
| Services | api-gateway, auth, customer, account, transaction, notification, document, ai-assistant |
| Data stores | 6 × PostgreSQL (one per service that needs one, **no shared DB**), Qdrant (vectors), Azure Blob (documents) |
| Messaging | RabbitMQ topic exchange `bank.events` + transactional outbox |
| AI | Azure OpenAI only: `gpt-4o-mini` chat deployment, `text-embedding-3-small` embedding deployment |
| UI | Web UI served by the gateway at <http://localhost:8080>, Postman collection in `postman/` |

```mermaid
flowchart LR
  C[Web UI / Postman] --> GW[api-gateway :8080<br/>JWT check, rate limit, correlation ID]
  GW -->|validate token| AUTH[auth-service] --> ADB[(authdb)]
  GW --> CUS[customer-service] --> CDB[(customerdb)]
  GW --> ACC[account-service] --> AcDB[(accountdb)]
  GW --> TRX[transaction-service] --> TDB[(transactiondb + outbox)]
  GW --> DOC[document-service] --> BLOB[(Azure Blob<br/>bank-policies)]
  GW --> AI[ai-assistant-service]
  ACC -->|REST| CUS
  TRX -->|REST, idempotent| ACC
  TRX -. transfer.completed .-> MQ{{RabbitMQ}}
  AUTH -. user.login .-> MQ
  DOC -. document.uploaded .-> MQ
  MQ -.-> NOT[notification-service] --> NDB[(notificationdb)]
  MQ -.-> AI
  AI --> Q[(Qdrant)]
  AI --> AIDB[(aidb: audit, escalations)]
  AI --> AOAI[[Azure OpenAI]]
  AI -->|read blobs| DOC
  AI -->|tool calls as the user| ACC & TRX
```

Full design: [docs/architecture.md](docs/architecture.md).

---

## 1. Prerequisites

* Docker Desktop (or Docker Engine) with Compose v2 — 8 GB RAM free is comfortable (16 containers).
* An Azure subscription with access to **Azure OpenAI**.
* Python 3.10+ on the host is **optional** (only to run the scripts outside Docker; everything also runs in containers).

## 2. Create the Azure resources (one time)

### 2.1 Azure OpenAI — one chat and one embedding deployment

Portal: *Create a resource → Azure OpenAI* → open **Azure AI Foundry** → *Deployments → Deploy model*:

| Deployment name (= env var value) | Model | Notes |
|---|---|---|
| `gpt-4o-mini` | gpt-4o-mini | `AZURE_OPENAI_CHAT_DEPLOYMENT`; keep the default content filter **on** |
| `text-embedding-3-small` | text-embedding-3-small | `AZURE_OPENAI_EMBEDDING_DEPLOYMENT` (1536 dims) |

or with the Azure CLI:

```powershell
az group create -n rg-bank-genai -l eastus
az cognitiveservices account create -n <aoai-name> -g rg-bank-genai -l eastus --kind OpenAI --sku S0 --custom-domain <aoai-name>
az cognitiveservices account deployment create -n <aoai-name> -g rg-bank-genai --deployment-name gpt-4o-mini --model-name gpt-4o-mini --model-version "2024-07-18" --model-format OpenAI --sku-name GlobalStandard --sku-capacity 50
az cognitiveservices account deployment create -n <aoai-name> -g rg-bank-genai --deployment-name text-embedding-3-small --model-name text-embedding-3-small --model-version "1" --model-format OpenAI --sku-name Standard --sku-capacity 50
az cognitiveservices account show -n <aoai-name> -g rg-bank-genai --query properties.endpoint -o tsv
az cognitiveservices account keys list -n <aoai-name> -g rg-bank-genai --query key1 -o tsv
```

(Model versions/SKUs available differ by region — pick what your region offers and put the deployment
names you chose in `.env`.)

### 2.2 Azure Blob Storage — container `bank-policies`

```powershell
az storage account create -n <storageaccount> -g rg-bank-genai -l eastus --sku Standard_LRS --kind StorageV2 --allow-blob-public-access false
az storage container create -n bank-policies --account-name <storageaccount> --auth-mode login
az storage account show-connection-string -n <storageaccount> -g rg-bank-genai -o tsv
```

(document-service also creates the container on start-up if it does not exist.)

## 3. Configure

```powershell
Copy-Item .env.example .env
```

Fill in `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY`, the two deployment names,
`AZURE_STORAGE_CONNECTION_STRING`, and generate `JWT_SECRET`, `INTERNAL_SERVICE_TOKEN` and `ADMIN_PASSWORD`:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

`.env` is git-ignored — **never commit it**. All other values in `.env.example` are the final, experiment-backed
configuration and can stay as they are.

## 4. Start the whole system — one command

```powershell
docker compose up -d --build
```

Compose starts RabbitMQ, Qdrant and six PostgreSQL databases first, then the services in dependency order
(health-checked), then the gateway. A one-shot `seed-documents` container uploads the five policy documents
in `sample-docs/` through document-service into Blob Storage; each upload publishes `document.uploaded` and
ai-assistant-service ingests it (read from Blob → chunk → embed → Qdrant).

```powershell
docker compose ps                                  # all services "healthy"; seed-documents "exited (0)"
curl.exe http://localhost:8080/health              # aggregated health of every service
docker compose logs seed-documents                 # upload + chunk count
```

| URL | What |
|---|---|
| <http://localhost:8080> | **Customer site**: dashboard, profile & KYC, accounts, deposit/withdraw, transfer (with payee check), transaction history + CSV/PDF statement, AI assistant, notifications (bell with unread count) |
| <http://localhost:8080/admin> | **Admin console** (sign in with `ADMIN_EMAIL` / `ADMIN_PASSWORD`): overview, KYC review and approval, knowledge base (upload / re-ingest / delete policy documents in Azure Blob), customers, AI audit log, token cost, escalations, service health |
| <http://localhost:15672> | RabbitMQ management (user/password from `.env`) |
| <http://localhost:6333/dashboard> | Qdrant dashboard (collection `bank_policies`) |

The ADMIN user is seeded from `ADMIN_EMAIL` / `ADMIN_PASSWORD`. Customers register themselves.

Stop: `docker compose down` · Reset all data: `docker compose down -v`

## 5. Run the tests

| What | Command |
|---|---|
| End-to-end smoke test (= the demo script: B1–B7, events, RAG, tools, guardrails, audit) | `docker compose --profile tools run --rm smoke-tests` |
| AI unit tests (guardrails, PII masking, 429/timeout/content-filter retries, JSON validation, chunking) | `docker compose exec ai-assistant-service python -m pytest -q tests` |
| Experiments E1–E6 + recommended configuration | `python eval/run_experiments.py` (host, reads `.env`) |
| RAG evidence (10 cited answers, not-found, attacks) | `python eval/run_experiments.py --rag-evidence` |

The smoke test writes `docs/evidence/smoke-test-results.md`. The experiment runner writes
`eval/results/experiment-log.csv`, `eval/final-config.json` and regenerates the results section of
`docs/05-experiments.md`.

## 6. API (through the gateway, `http://localhost:8080`)

Every route except register/login needs `Authorization: Bearer <JWT>`. Errors are JSON
`{"error": {"code", "message", "details", "correlation_id"}}`. Full list: the Postman collection and
`postman/openapi/*.json`.

| Appendix A endpoint | Implemented as | Notes |
|---|---|---|
| `POST /auth/register`, `POST /auth/login` | `/api/auth/register`, `/api/auth/login` | bcrypt passwords, JWT (HS256) with role CUSTOMER/ADMIN |
| `GET/PUT /customers/me` | `/api/customers/me` (+ `POST /api/customers`, ADMIN `GET /api/customers/{id}`) | profile; changing name or date of birth resets KYC |
| `POST /accounts`, `GET /accounts/{id}` | `/api/accounts`, `/api/accounts/{id-or-number}`, `/api/accounts/{id}/balance` | 12-digit account number, starts at 0.00 |
| `POST /transactions/deposit`, `/withdraw` | `/api/transactions/deposit`, `/api/transactions/withdraw` | INSUFFICIENT_FUNDS → 422 |
| `POST /transactions/transfer` (`requestId`) | `/api/transactions/transfer` | `request_id` **or** `requestId` **or** `Idempotency-Key` header; replay → same result, no double debit |
| `GET /accounts/{id}/statement?from=&to=` | `/api/accounts/{id}/statement?from=&to=` (also `/api/transactions/statement?account_id=`) | newest first, running balance |
| `GET /notifications` | `/api/notifications`, `/api/notifications/unread-count`, `POST /api/notifications/{id}/read`, `POST /api/notifications/read-all` | written by the RabbitMQ consumer; read state drives the bell badge |
| — (payee check) | `GET /api/accounts/{number}/payee` | confirms the destination exists and shows the holder's masked name before a transfer |
| — (KYC) | `POST /api/kyc/me` (form: `id_type`, `id_number`, `document`), `GET /api/kyc/me`; ADMIN `GET /api/kyc/submissions`, `GET /api/kyc/submissions/{id}/document`, `POST /api/kyc/submissions/{id}/decision` | AI document check (pattern + checksum, keywords, ID/name/DOB matching); **approve only when every check passed** |
| `POST /documents` (ADMIN) | `/api/documents` (+ list, download, delete) | stored in Azure Blob `bank-policies` |
| `POST /ai/ingest` (ADMIN) | `/api/ai/ingest` (same handler as `/api/ai/admin/ingest`) | Blob → chunk → embed → Qdrant; unchanged blobs skipped |
| `POST /ai/chat` | `/api/ai/chat` | policy Q&A (RAG, cited) or transaction explanation; all guardrails |
| `POST /ai/explain-transactions` | `/api/ai/explain-transactions` `{"account_id", "limit"}` | function calling, caller's own accounts only |
| — (governance) | `/api/ai/admin/audit`, `/usage`, `/escalations`, `/vector-stats`, `/chunks`, `/config`, `/api/ai/prompts` | ADMIN only, masked text only |

## 7. Repository map

```
docker-compose.yml   .env.example   README.md
services/<8 services>/   Dockerfile, requirements.txt, app/   (ai-assistant-service also has tests/)
shared/bankcommon/       microservice chassis: JSON logging, correlation IDs, errors, HTTP client, outbox, events
prompts/                 versioned prompt templates (policy_qa v1-v3, transaction_explain v1, model_only, eval_judge)
sample-docs/             5 bank policy documents (PDF/DOCX/TXT) + demo/fixed-deposit-policy.txt for the live demo
eval/                    evaluation set (JSON + CSV), experiment runner, results, final-config.json
scripts/                 seed_documents.py, smoke_test.py, generate_sample_docs.py (stdlib-only clients)
postman/                 Postman collection + environment covering every core and AI endpoint
docs/                    architecture, 01-use-cases ... 06-governance, demo script, evidence/
```

## 8. Documentation

| Deliverable | File |
|---|---|
| D2 Architecture | [docs/architecture.md](docs/architecture.md) |
| 5.1 Use cases | [docs/01-use-cases.md](docs/01-use-cases.md) |
| 5.2 LLM fundamentals + cost | [docs/02-llm-fundamentals.md](docs/02-llm-fundamentals.md) |
| 5.3 Prompt engineering | [docs/03-prompt-engineering.md](docs/03-prompt-engineering.md), [prompts/](prompts/README.md) |
| 5.4 RAG | [docs/04-rag.md](docs/04-rag.md) |
| 5.5 Experiments | [docs/05-experiments.md](docs/05-experiments.md), [eval/](eval/) |
| 5.6 Governance | [docs/06-governance.md](docs/06-governance.md) |
| D3 API collection | [postman/](postman/) (Postman collection + per-service OpenAPI specs in `postman/openapi/`) |
| D9 Demo | [docs/demo-script.md](docs/demo-script.md) |
| Submission checklist (Appendix E) | [docs/submission-checklist.md](docs/submission-checklist.md) |

## 9. Troubleshooting

| Symptom | Fix |
|---|---|
| `document-service` unhealthy, `azure_blob: down` | Check `AZURE_STORAGE_CONNECTION_STRING`; the storage firewall must allow your IP |
| AI answers `AI_UNAVAILABLE` (503) | Check endpoint/key/deployment names; `docker compose logs ai-assistant-service` shows `llm_retry` / auth errors |
| Collection has 0 chunks | `docker compose run --rm seed-documents`, or Admin → *Run ingestion* in the UI |
| Port 8080 in use | Set `GATEWAY_PORT=8090` in `.env` |
| Changed the embedding model | Set `AZURE_OPENAI_EMBEDDING_DIMENSIONS`, then `docker compose down -v` (vector size is fixed per collection) |

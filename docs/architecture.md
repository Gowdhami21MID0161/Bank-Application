# Architecture — AI-enabled Bank Application on Microservices

Version 1.0 · 04 December 2026 · Deliverable D2

## 1. Context and goals

A mid-sized retail bank is replacing its monolith with microservices and adding a customer-facing AI
Assistant that (a) answers product, fee and policy questions **only from approved documents** and (b) explains
the signed-in customer's **own** transactions in plain language — safely, without leaking personal data or
giving unsupported answers.

Architectural drivers, in priority order:

1. **Correct service boundaries** — each service owns its data; no shared database; synchronous REST with
   timeouts for queries, asynchronous events for side-effects.
2. **Money safety** — atomic transfers, idempotent retries, a customer only ever sees their own data.
3. **Grounded, governed GenAI** — Azure OpenAI only, documents only from Azure Blob Storage, guardrails before
   and after every model call, full audit trail without PII.
4. **Operability** — one-command local deployment, health checks, structured JSON logs with correlation IDs.

## 2. Service view

```mermaid
flowchart TB
  subgraph Client
    UI[Web UI - served by gateway]
    PM[Postman]
  end
  UI & PM --> GW

  subgraph Edge
    GW[api-gateway<br/>routing - JWT validation via auth-service<br/>per-user rate limit - correlation ID<br/>blocks /internal/*]
  end

  subgraph Core banking
    AUTH[auth-service] --- ADB[(authdb<br/>users, outbox)]
    CUS[customer-service] --- CDB[(customerdb<br/>customers)]
    ACC[account-service] --- AcDB[(accountdb<br/>accounts, ledger_entries,<br/>idempotency_keys)]
    TRX[transaction-service] --- TDB[(transactiondb<br/>transactions, requests, outbox)]
    NOT[notification-service] --- NDB[(notificationdb<br/>notifications)]
  end

  subgraph GenAI
    DOC[document-service] --- BLOB[(Azure Blob Storage<br/>container bank-policies)]
    AI[ai-assistant-service] --- Q[(Qdrant<br/>bank_policies)]
    AI --- AIDB[(aidb<br/>ai_audit_log, ai_escalations,<br/>ingested_documents, ingestion_runs)]
    AI --- AOAI[[Azure OpenAI<br/>gpt-4o-mini + text-embedding-3-small]]
  end

  GW --> AUTH & CUS & ACC & TRX & NOT & DOC & AI
  ACC -- REST: profile/KYC check --> CUS
  TRX -- REST: postings, transfers --> ACC
  AI -- REST: list + read blobs --> DOC
  AI -- REST as the caller: accounts, recent txns --> ACC & TRX
  MQ{{RabbitMQ<br/>topic exchange bank.events}}
  AUTH -. user.login / user.registered .-> MQ
  TRX -. transfer.completed / transaction.* .-> MQ
  DOC -. document.uploaded / document.deleted .-> MQ
  MQ -. queue notification-service.events .-> NOT
  MQ -. queue ai-assistant-service.documents .-> AI
```

| Service | Responsibility | Owns | Talks to |
|---|---|---|---|
| **api-gateway** | Single entry point; routes `/api/<prefix>/…`; validates every bearer token with auth-service (15 s cache keyed by token hash); per-user and per-IP rate limit; adds `X-Correlation-ID`, `X-User-Id/Role/Email` and the internal service token; strips client-supplied identity headers; hides `/internal/*`; aggregated `/health`; serves the customer UI (`/`) and the admin console (`/admin`) | nothing | all services |
| **auth-service** | Register, login (bcrypt), JWT issue (HS256, 60 min, `sub`, `role`, `jti`) and validation; roles CUSTOMER/ADMIN; seeds the ADMIN user | `authdb` | RabbitMQ (outbox) |
| **customer-service** | Customer profile (view/update), KYC submissions (document stored in its own DB, ID number kept masked), KYC status PENDING/SUBMITTED/VERIFIED/REJECTED; ADMIN review — **approve only when every automated check passed**; outbox events `kyc.submitted/approved/rejected` | `customerdb` | ai-assistant-service (`/internal/kyc/assess`), RabbitMQ (outbox) |
| **account-service** | Open SAVINGS/CURRENT accounts (12-digit number, balance 0.00), list, balance, payee check (masked holder name); **the only writer of balances** (ledger + idempotency keys) | `accountdb` | customer-service |
| **transaction-service** | Deposit, withdraw, transfer, statement (date filter, newest first, running balance); idempotent requests; outbox events | `transactiondb` | account-service, RabbitMQ |
| **notification-service** | Consumes events (`transfer.completed`, `transaction.*`, `user.*`, `kyc.*`) and records in-app notifications (idempotent per event × recipient) with read state → unread badge, mark read / read all | `notificationdb` | RabbitMQ |
| **document-service** | ADMIN-only upload/list/fetch/delete of policy documents; SHA-256 + upload metadata on each blob | Azure Blob `bank-policies` | RabbitMQ |
| **ai-assistant-service** | `/ai/chat`, guardrails, RAG ingestion + query, function calling, prompt templates, audit log, escalations, usage/cost, experiment endpoints; **KYC document check** (rules decide: ID pattern + Verhoeff checksum, document-type keywords, ID/name/DOB on the document; Azure OpenAI only explains the result, from masked check results) | Qdrant + `aidb` | Azure OpenAI, document/account/transaction services |

**Why each service owns its database** — independent deployability and schema evolution, failure isolation and
least privilege: the transaction-service DB credentials cannot read password hashes in `authdb`. If two services
shared a database they would couple through tables: a schema change in one breaks the other, one service could
bypass another's invariants (e.g. update a balance without a ledger entry), and they could no longer be scaled,
backed up or secured independently. Cross-service data is obtained through APIs or events, never joins.

**Chassis library** — `shared/bankcommon` holds only cross-cutting plumbing (JSON logging, correlation IDs,
structured errors, HTTP client with timeouts, identity headers, outbox relay, event consumer). Each service
installs it at build time; it contains no business logic and no other service's models, so each service is
still an independent codebase, image and container.

## 3. Data ownership

| Data | Owner (system of record) | Others get it via |
|---|---|---|
| Credentials, roles | auth-service `users` | JWT claims (validated by gateway) |
| Profile, KYC | customer-service `customers` | `GET /internal/customers/by-user/{id}` (account-service) |
| Accounts, **balances**, ledger | account-service | REST (owner-checked) |
| Transaction history, running balance | transaction-service | REST statement/recent (owner-checked via account-service) |
| Notifications | notification-service | REST (own only) |
| Policy documents (bytes + metadata) | document-service → Azure Blob | `/internal/documents` (ai-assistant ingestion) |
| Chunks + vectors | ai-assistant-service → Qdrant | admin vector-stats/chunks endpoints |
| AI audit, escalations, ingestion state | ai-assistant-service `aidb` | admin endpoints |

## 4. Core flows

### 4.1 Request path, identity and correlation

```mermaid
sequenceDiagram
  participant C as Client
  participant G as api-gateway
  participant A as auth-service
  participant S as target service
  C->>G: GET /api/accounts/{n} (Bearer JWT, optional X-Correlation-ID)
  G->>G: create correlation ID if missing; per-user rate limit
  G->>A: POST /auth/validate {token} (cached 15 s by SHA-256 of token)
  A-->>G: {user_id, role, email}
  G->>S: GET /accounts/{n} + X-User-Id/Role, X-Internal-Token, X-Correlation-ID
  S->>S: ownership check (403 if not owner and not ADMIN)
  S-->>G: 200 JSON or {"error":{code,message,correlation_id}}
  G-->>C: response + X-Correlation-ID
```

Every service logs one JSON line per request with `service`, `correlation_id`, `user_id`, path, status and
duration; the same ID is put on outbound REST calls and on every RabbitMQ message, so
`docker compose logs | findstr <correlation-id>` reconstructs a request across all services — including the
asynchronous notification and the ingestion triggered by an upload.

### 4.2 Transfer — atomic, idempotent, event-driven (B4, B6)

```mermaid
sequenceDiagram
  participant C as Client
  participant T as transaction-service
  participant AC as account-service
  participant DB as transactiondb
  participant MQ as RabbitMQ
  participant N as notification-service
  C->>T: POST /transactions/transfer {from,to,amount,request_id}
  T->>DB: requests[user:request_id]? COMPLETED -> return stored response (replay)
  T->>DB: reserve key (IN_PROGRESS)
  T->>AC: POST /internal/transfers (idempotency_key=user:request_id, timeout 5 s)
  AC->>AC: one DB transaction: lock both rows (sorted), check owner + funds,<br/>debit, credit, 2 ledger entries, store result under the key
  AC-->>T: balances after
  T->>DB: one transaction: TRANSFER_OUT + TRANSFER_IN rows, outbox event, request COMPLETED
  T-->>C: 201 {transfer_id, notification:"queued"}
  Note over T,MQ: outbox relay (background) publishes with confirms
  T--)MQ: transfer.completed
  MQ--)N: durable queue -> notification rows for sender and receiver
```

* **Atomicity**: both balances live in one service and change in one ACID transaction with row locks taken in a
  deterministic order (no deadlocks). There is no distributed transaction to coordinate.
* **Idempotency** at two layers: transaction-service returns the stored response for a repeated `request_id`;
  account-service stores the result under the same key, so even a crash between "money moved" and "response
  stored" followed by a client retry cannot debit twice. Same key + different payload → `409`.
* **Notification-service down?** The transfer still succeeds. The event is in the outbox (and then in a durable
  queue); it is delivered when the consumer returns. Handlers are idempotent (`UNIQUE(event_id, user_id)`), and a
  poison message is retried once and then dead-lettered to `notification-service.events.dlq`.

### 4.3 Statement (B5) and isolation (B7)

The statement returns transactions newest-first with the `balance_after` captured atomically at posting time
(running balance), filtered by `from_date`/`to_date`. Ownership is always decided by the service that owns the
account (account-service); transaction-service forwards the caller identity, so a foreign account yields `403`.

## 5. AI flow

### 5.1 Ingestion (Blob → vectors)

```mermaid
sequenceDiagram
  participant Admin
  participant D as document-service
  participant B as Azure Blob (bank-policies)
  participant MQ as RabbitMQ
  participant AI as ai-assistant-service
  participant O as Azure OpenAI (embeddings)
  participant Q as Qdrant
  Admin->>D: POST /api/documents (PDF/DOCX/TXT, ADMIN only)
  D->>B: upload_blob(overwrite) + metadata {sha256, upload_date, uploaded_by}
  D--)MQ: document.uploaded
  MQ--)AI: consume (or POST /api/ai/admin/ingest)
  AI->>D: GET /internal/documents/{name}/content (bytes read from Blob)
  AI->>AI: unchanged SHA-256? skip. Extract pages, split into paragraph/sentence units,<br/>pack into 300-token chunks with 50-token overlap
  AI->>O: embeddings (batches of 16), tokens logged
  AI->>Q: delete old points of this blob, upsert deterministic uuid5 ids + metadata
  AI->>AI: ingested_documents + ingestion_runs rows
```

Chunk metadata: `document_name, blob_path, page, page_end, chunk_id, chunk_index, upload_date, sha256,
chunk_size, chunk_overlap, token_count, text`. Re-ingestion never duplicates: ids are deterministic and changed
documents have their previous points removed first; blobs deleted from the container are removed from the index
on the next full sync.

### 5.2 `/ai/chat`

```mermaid
flowchart TD
  IN[question] --> RL{per-user rate limit<br/>10/min, 200/day} -->|ok| SZ{size <= 300 tokens<br/>and 1500 chars}
  RL -->|exceeded| R429[429 + audit]
  SZ -->|too big| R413[413 with the limit + audit]
  SZ --> PII[mask card / Aadhaar / PAN / phone / email]
  PII --> INJ{prompt injection?} -->|yes| BLK[refuse + audit BLOCKED_INJECTION]
  INJ --> HUM{asks for a human?} -->|yes| ESC[escalation ref ESC-xxxx + audit]
  HUM --> ACT{action or advice?} -->|yes| REF[refuse + audit]
  ACT --> INT{intent}
  INT -->|out of scope| OOS[refuse + audit]
  INT -->|policy_qa| EMB[embed question] --> RET[Qdrant top-k=4] --> TH{any chunk >= 0.35?}
  TH -->|no| NF[NOT FOUND - model not called]
  TH -->|yes| GEN[policy_qa v3 prompt, JSON mode, T=0] --> VAL{valid JSON schema?<br/>1 corrective retry}
  VAL --> GR{cites a supplied doc+page?}
  GR -->|no| NF2[no source = no answer]
  GR -->|yes| CONF{confidence < 0.5?} -->|yes| ESC2[answer + escalation]
  CONF --> OUT
  INT -->|transaction_explain| TOOLS[transaction_explain v1 + tools] --> TC[model calls get_recent_transactions]
  TC --> OWN{account owned by caller?<br/>account-service with caller identity}
  OWN -->|no| DEN[ACCESS_DENIED to model]
  OWN -->|yes| DATA[transaction-service, counterparties masked] --> TOOLS
  TOOLS --> OUT[output guardrails: PII + foreign account masking, disclaimer]
  OUT --> AUD[audit row: tokens, template version, sources, outcome]
```

Azure OpenAI calls use the deployment, endpoint and key from environment variables, a 30 s timeout, and our own
retry policy (3 retries, exponential back-off with jitter, honours `Retry-After`) for 429, timeouts, connection
errors and 5xx. Content-filter rejections (HTTP 400 `content_filter`, or `finish_reason=content_filter`) are not
retried; the user gets a polite refusal and the audit row records the filter stage and categories.

## 6. Cross-cutting concerns

| Concern | Implementation |
|---|---|
| Errors | One JSON shape everywhere: `{"error": {"code", "message", "correlation_id", "details"}}`; downstream 4xx codes are propagated unchanged, timeouts → 504, unavailable → 503 |
| Timeouts | REST between services 5 s (connect 2 s); gateway 15 s, 90 s for AI/document routes; Azure OpenAI 30 s |
| Health | `/health` on every service with dependency checks (DB, Blob, Qdrant, broker consumer); Compose health checks drive start-up order; gateway `/health` aggregates |
| Security | JWT validated centrally; internal token on every service call; services not published to the host; containers run as non-root; secrets only in `.env` |
| Logging | JSON to stdout; tokens, cost and guardrail outcome on every AI call; no raw questions logged (masked only) |

## 7. Deployment view

One `docker-compose.yml` starts 16 containers + a one-shot seeder: RabbitMQ, Qdrant, six PostgreSQL instances,
eight services. Order: databases/broker healthy → customer → account → transaction; auth/notification after their
DB and broker; ai-assistant after aidb, Qdrant, broker, account and transaction; gateway last; then
`seed-documents`. Only the gateway (8080) is published; RabbitMQ UI and Qdrant dashboard are bound to 127.0.0.1
for the demo.

### Moving to a managed environment

| Area | Compose (now) | Managed (e.g. AKS or Azure Container Apps) |
|---|---|---|
| Secrets | `.env` file | Azure Key Vault + managed identity; no keys at all for Azure OpenAI/Blob (Entra ID RBAC) |
| Databases | 6 Postgres containers | Azure Database for PostgreSQL Flexible Server per service (or per-service DB + role on one server with separate credentials) |
| Broker | RabbitMQ container | Azure Service Bus topics/subscriptions (outbox unchanged) |
| Vector DB | Qdrant container | Qdrant cluster or Azure AI Search |
| Gateway | FastAPI gateway | Azure API Management / ingress with WAF; keep JWT validation and rate limiting there |
| Scaling | single replica | HPA/KEDA on CPU and queue length; rate limiter and token cache move to Redis |
| Monitoring | JSON logs | OpenTelemetry traces (correlation ID → trace ID), Azure Monitor/App Insights dashboards, alerts on 5xx, `llm_retry`, `BLOCKED_INJECTION` spikes and cost per day |
| Delivery | `docker compose up` | CI builds and scans images, Helm/Bicep, blue-green per service |

## 8. KYC verification flow

```mermaid
sequenceDiagram
  participant C as Customer (UI)
  participant G as api-gateway
  participant CS as customer-service
  participant AI as ai-assistant-service
  participant AOAI as Azure OpenAI
  participant N as notification-service
  participant A as ADMIN (/admin)
  C->>G: POST /api/kyc/me (id_type, id_number, document)
  G->>CS: forwarded with X-User-Id
  CS->>AI: POST /internal/kyc/assess (profile name + DOB, document)
  AI->>AI: rules: ID format/checksum, keywords, ID/name/DOB on document -> APPROVE / REVIEW / REJECT
  AI->>AOAI: check names + pass/fail only (no ID number, no document) -> 3-sentence explanation
  AI-->>CS: recommendation, checks, summary (audit row KYC_*)
  CS->>CS: store submission (ID masked), status SUBMITTED, outbox kyc.submitted
  CS-->>N: kyc.submitted (RabbitMQ)
  A->>G: POST /api/kyc/submissions/{id}/decision
  G->>CS: APPROVE allowed only if recommendation = APPROVE (else 409 KYC_CHECKS_NOT_PASSED); REJECT needs a note
  CS-->>N: kyc.approved / kyc.rejected -> customer notification (bell badge)
```

The model can never approve anything: the decision rule is code in customer-service, and the human ADMIN makes
the final call. A customer who changes their name or date of birth after KYC is reset to PENDING.


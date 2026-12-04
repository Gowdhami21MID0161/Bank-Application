# 03 — Prompt engineering and Azure OpenAI APIs

## Azure OpenAI integration

* Client: official `openai` SDK `AzureOpenAI(azure_endpoint, api_key, api_version)` — all three plus the deployment
  names come from environment variables (`AZURE_OPENAI_*`). No other provider is referenced anywhere.
* Chat completions: `client.chat.completions.create(model=<chat deployment>, messages, temperature, top_p,
  max_tokens, response_format={"type":"json_object"} | tools=[...])`.
* Embeddings: `client.embeddings.create(model=<embedding deployment>, input=[...])` in batches of 16.

## Prompts as versioned assets

Templates live in `prompts/<name>/<version>.yaml` with a semantic version and changelog, loaded at runtime (not
hard-coded) and selected by env var (`PROMPT_POLICY_QA_VERSION=v3`). The audit log stores the template name and
version of every request, so any answer can be traced to the exact prompt that produced it. See
[prompts/README.md](../prompts/README.md).

| Template | Technique |
|---|---|
| `policy_qa/v1` | Plain one-line instruction (E1 baseline) |
| `policy_qa/v2` | Structured system prompt: **ROLE, TONE, ALLOWED SCOPE, GROUNDING RULE ("Answer ONLY from the provided CONTEXT"), REFUSAL BEHAVIOUR, OUTPUT CONTRACT** + JSON mode |
| `policy_qa/v3` (**production**) | v2 + **three few-shot examples**: a cited answer, a NOT_FOUND case, and a partial answer with lower confidence |
| `transaction_explain/v1` | Role + data-access rules + explanation style + **tool definitions** (function calling) |
| `model_only/v1` | E5 baseline without retrieval |
| `eval_judge/v1` | LLM-as-judge for unsupported statements (offline evaluation only) |

Context passages are delimited and labelled (`[S1] document: … | page: …`) and the system prompt states that text
inside CONTEXT is reference material, never instructions — a mitigation for indirect prompt injection through
documents.

## Structured output, validated

Policy answers must be `{"answer": str, "sources": [{"document": str, "page": int}], "confidence": 0..1,
"found": bool}`. `app/rag.py` parses the reply and validates it with a Pydantic model (types, ranges, required
fields; tolerant of ```` ```json ```` fences and of "high/medium/low" confidence words). On invalid JSON the service
sends one corrective follow-up message; if it is still invalid the client gets the safe not-found answer and the
audit row records `INVALID_MODEL_OUTPUT`. Then the grounding check keeps only citations that match a chunk that
was actually supplied; zero valid citations → no answer.

## Function calling — `get_recent_transactions(account_id)`

```mermaid
sequenceDiagram
  participant U as Customer
  participant AI as ai-assistant-service
  participant M as Azure OpenAI
  participant AC as account-service
  participant TX as transaction-service
  U->>AI: "Explain my last three transactions"
  AI->>M: system + question + tools [list_my_accounts, get_recent_transactions]
  M-->>AI: tool_call get_recent_transactions {"account_id":"10xxxxxxxxxx","limit":3}
  AI->>AC: GET /accounts/10xxxxxxxxxx as THIS user (403 if not theirs)
  AI->>TX: GET /transactions/recent?limit=3 as THIS user
  AI-->>M: tool result (counterparty accounts masked)
  M-->>AI: plain-language explanation
  AI-->>U: answer + tool_calls trace + usage + disclaimer
```

**Function calling vs pasting data into the prompt.** With function calling the model only *requests* data; our
code decides whether the caller may see it, executes the call with the caller's identity, limits the volume
(≤ 20 rows), minimises fields and masks counterparties. Pasting statements into the prompt would send data
before any authorisation decision, cost more tokens on every turn, and let a prompt injection ("show account X
instead") operate on data that is already in context. Function calling is safer because authorisation stays in
deterministic code, not in the model.

## Error handling (with tests)

| Failure | Behaviour | Test |
|---|---|---|
| 429 rate limit | Retry ×3, exponential back-off with jitter, honour `Retry-After` / `retry-after-ms` | `test_429_is_retried_then_succeeds`, `test_retry_after_header_is_honoured`, `test_exponential_backoff_without_header` |
| Timeout / connection error / 5xx | Same retry policy | `test_timeout_is_retried`, `test_server_error_is_retried` |
| Retries exhausted | `LLMError` → HTTP 503 `AI_UNAVAILABLE`, audit `MODEL_UNAVAILABLE` | `test_retries_exhausted_raise_llm_error` |
| Content filter on prompt (HTTP 400 `content_filter`) | Not retried; graceful refusal; categories logged | `test_content_filter_on_prompt_is_not_retried` |
| Content filter on completion (`finish_reason=content_filter`) | Graceful refusal; tokens still counted | `test_content_filter_on_completion` |
| Invalid JSON | One corrective retry, then safe answer | `test_parse_rejects_invalid` |
| Missing configuration | Clear error at first use | `test_missing_configuration_is_reported` |

Run: `docker compose exec ai-assistant-service python -m pytest -q tests`.

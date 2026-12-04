# 02 — LLM fundamentals in this system

## Tokens, context window, hallucination and grounding (half-page note)

**Tokens.** An LLM reads and writes *tokens* — sub-word pieces (`o200k_base` for gpt-4o-mini; roughly 4
characters or ¾ of an English word each). Everything is counted in tokens: the system prompt, few-shot
examples, retrieved context, the question and the answer. Price and latency scale with tokens, so we count them
before the call (tiktoken, to enforce limits) and read the authoritative counts after the call from the API
`usage` field (`prompt_tokens`, `completion_tokens`, `total_tokens`).

**Context window.** The maximum tokens a model can attend to in one request (prompt + completion; 128k for
gpt-4o-mini). A large window is not a reason to fill it: cost grows linearly, latency grows, and relevant facts in
the middle of a long context are used less reliably. We therefore cap retrieved context at
`MAX_CONTEXT_TOKENS=3000` (best chunks first), cap the answer with `max_tokens`, and cap the question at 300 tokens.

**Hallucination.** The model generates the most probable continuation, not a verified fact. Asked "what is the
ATM fee?" without context it will produce a plausible number from training data — for *some* bank. Fluency is
not accuracy, and the model does not know what it does not know.

**Why grounding is mandatory in a bank.** A plausible but wrong fee, time limit or eligibility rule is a
mis-selling or consumer-protection issue, not just a bad answer. So answers must come from the bank's approved,
current documents and be traceable: we retrieve the relevant passages (RAG), instruct the model to answer only
from them, force a JSON answer with citations, verify that every citation points at a chunk we actually supplied,
refuse when nothing relevant is retrieved (no model call), and return "not found" rather than a guess. Experiment
E5 measures the difference (unsupported statements with vs without RAG).

## How the code applies this

| Requirement | Implementation | Where |
|---|---|---|
| Count and log prompt / completion / total tokens for every call | Read from `response.usage` on every chat and embedding call; logged as `llm_call` / `embedding_call` JSON lines; summed per request and returned in the API response (`usage`) and stored in the audit row | `app/llm.py`, `app/main.py` |
| Maximum input size | **300 tokens and 1,500 characters**; larger questions are **rejected** with HTTP 413 stating the limit (truncating a question could silently change its meaning — e.g. cut "…not" — so rejection is safer). Retrieved context capped at 3,000 tokens; per-chunk 300 tokens | `MAX_INPUT_TOKENS`, `MAX_INPUT_CHARS`, `MAX_CONTEXT_TOKENS` |
| Configurable temperature, top_p, max_tokens | Per task, from environment variables | `POLICY_*`, `TXN_*` in `.env` |
| Cost per 1,000 questions | Computed live from the audit log: `GET /api/ai/admin/usage` (per intent and blended) | `app/store.py:usage_summary` |

### Parameter choices

| Task | temperature | top_p | max_tokens | Why |
|---|---|---|---|---|
| Policy Q&A (RAG) | **0.0** | 1.0 | 500 | Factual, must be repeatable for the same question and policy (E2 measures consistency). Only one of temperature/top_p is tuned at a time — top_p stays 1.0. 500 tokens is ~4× the longest expected JSON answer, so answers are never cut mid-JSON. |
| Transaction explanation (tools) | **0.3** | 1.0 | 600 | Slight variation gives more natural phrasing; facts still come only from the tool result. 600 tokens fits a table-like list of up to 10 transactions plus a summary. |
| Eval judge | 0.0 | 1.0 | 300 | Deterministic grading. |

## Cost estimate per 1,000 questions

Prices used (USD per 1M tokens, **verify on the Azure OpenAI pricing page for your region and deployment
type**, then set `PRICE_*` in `.env`): gpt-4o-mini input 0.15, output 0.60; text-embedding-3-small 0.02.

Policy-Q&A prompt sizes were measured on the real templates and ingested chunks with the production tokenizer
(tiktoken `o200k_base`, chunks of 300 tokens, top-k 4). Completion sizes and the transaction-explanation row are
**pre-run estimates** — replace them with the measured averages from `GET /api/ai/admin/usage` after your first
Azure run:

| Request type | Prompt tokens | Completion tokens | Embedding tokens | Cost / question | **Cost / 1,000** |
|---|---|---|---|---|---|
| Policy Q&A, template v3 (system + 3 few-shot + 4 chunks + question) | ~1,800 | ~70 | ~15 | $0.000313 | **≈ $0.31** |
| Policy Q&A, template v1 (no rules, no few-shot) | ~1,010 | ~70 | ~15 | $0.000194 | ≈ $0.19 |
| Transaction explanation (2 calls: tool request + answer) | ~1,650 | ~180 | 0 | $0.000356 | **≈ $0.36** |
| Not found (threshold) / blocked by guardrail | 0 | 0 | 0–15 | ≈ $0 | ≈ $0.00 |

The **measured** numbers come from the token logs after a run: `GET /api/ai/admin/usage` returns average prompt,
completion and embedding tokens per intent and `cost_per_1000_questions_usd`, and the experiment log records the
cost of every configuration. Arithmetic check: each extra 300-token chunk adds ≈ 300 × $0.15 / 1M ≈ $0.045 per
1,000 questions, so cost grows almost linearly with top-k.

**How the token logs changed design decisions**

1. Few-shot examples cost ~400 prompt tokens per call (+$0.06 per 1,000, measured above). They are kept only if
   E1 shows a gain in accuracy or format compliance that justifies the cost; each example is kept to one or two
   short sentences to limit that cost.
2. Each extra chunk adds ~300 prompt tokens. Top-k 8 therefore costs roughly 1.6× top-k 4 per question; the
   default is top-k 4 and E4 decides whether a larger k buys any accuracy on our corpus (decision rule in 05).
3. Guardrails and the similarity threshold run **before** the model: blocked, out-of-scope and not-found requests
   cost nothing — visible in the usage report as zero-token rows.
4. Transaction explanation sends data only through a tool call for the requested account and limit (default 5),
   instead of pasting whole statements into the prompt.

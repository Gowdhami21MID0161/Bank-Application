"""ai-assistant-service: /ai/chat, RAG pipeline, prompt management, guardrails, audit log.

Data stores (its own): Qdrant vector collection + PostgreSQL `aidb` (audit, escalations, ingestion state).
Model provider: Azure OpenAI only (chat + embedding deployments).
"""
import json
import logging
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from bankcommon.app import create_service
from bankcommon.context import correlation_id_var
from bankcommon.db import db_healthy
from bankcommon.errors import APIError
from bankcommon.events import EventConsumer
from bankcommon.security import Identity, current_identity, require_admin

from . import guardrails, ingestion, kyc, prompts, store
from .config import DISCLAIMER, NOT_FOUND_MESSAGE, GenParams, settings
from .llm import ContentFilteredError, LLMError, Usage, chat
from .rag import answer_policy
from .tools import explain_transactions

log = logging.getLogger("ai-assistant-service")


# ------------------------------------------------------------------ events: auto re-ingestion
def on_document_event(event: dict) -> None:
    payload = event.get("payload", {})
    if event.get("event_type") == "document.uploaded":
        ingestion.ingest(document=payload["name"], trigger="event:document.uploaded")
    elif event.get("event_type") == "document.deleted":
        ingestion.remove_document(payload["name"])


consumer = EventConsumer("ai-assistant-service.documents", ["document.uploaded", "document.deleted"], on_document_event)


def _startup_sync():
    for attempt in range(10):
        try:
            report = ingestion.ingest(trigger="startup_sync")
            log.info("startup_sync_done", extra={"processed": len(report["processed"]),
                                                 "skipped": len(report["skipped_unchanged"])})
            return
        except Exception as exc:  # noqa: BLE001
            log.warning("startup_sync_retry", extra={"attempt": attempt + 1, "error": str(exc)[:200]})
            time.sleep(15)


@asynccontextmanager
async def lifespan(_app):
    store.init()
    try:
        ingestion.ensure_collection(settings.collection)
    except Exception as exc:  # noqa: BLE001
        log.warning("qdrant_not_ready", extra={"error": str(exc)[:200]})
    consumer.start()
    if settings.auto_ingest_on_startup:
        threading.Thread(target=_startup_sync, daemon=True, name="startup-sync").start()
    yield


def _qdrant_ok() -> bool:
    try:
        ingestion.qdrant.get_collections()
        return True
    except Exception:  # noqa: BLE001
        return False


app = create_service("ai-assistant-service", checks={"database": lambda: db_healthy(store.engine),
                                                     "vector_db": _qdrant_ok}, lifespan=lifespan)


# ------------------------------------------------------------------ per-user rate limit
class RateLimiter:
    def __init__(self, per_minute: int, per_day: int):
        self.per_minute, self.per_day = per_minute, per_day
        self.minute: dict[str, deque] = defaultdict(deque)
        self.day: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()

    def check(self, user_id: str) -> int | None:
        now = time.time()
        with self.lock:
            for window, span, limit in ((self.minute[user_id], 60, self.per_minute),
                                        (self.day[user_id], 86400, self.per_day)):
                while window and now - window[0] > span:
                    window.popleft()
                if len(window) >= limit:
                    return int(span - (now - window[0])) + 1
            self.minute[user_id].append(now)
            self.day[user_id].append(now)
        return None


limiter = RateLimiter(settings.ai_rate_limit_per_minute, settings.ai_rate_limit_per_day)


# ------------------------------------------------------------------ /ai/chat
class ChatRequest(BaseModel):
    message: str = Field(min_length=1, description="The customer's question")
    mode: Literal["auto", "policy", "transactions"] = "auto"
    account_id: str | None = Field(default=None, description="Optional account number for transaction questions")


def _base_response(kind: str, answer: str, **extra) -> dict:
    return {"type": kind, "answer": answer, "disclaimer": DISCLAIMER,
            "correlation_id": correlation_id_var.get(), **extra}


def _audit(ident: Identity, *, intent: str, outcome: str, masked_question: str, usage: Usage | None = None,
           template=None, sources=None, details=None, response: str = "", tool_calls=None, params=None,
           confidence=None, escalated=False, started: float) -> None:
    u = usage or Usage()
    store.write_audit(
        user_id=ident.user_id, correlation_id=correlation_id_var.get(), intent=intent,
        prompt_template=template.name if template else None,
        prompt_template_version=f"{template.version} ({template.semver})" if template else None,
        model_deployment=settings.chat_deployment if u.calls else None,
        embedding_deployment=settings.embedding_deployment if u.embedding_tokens else None,
        prompt_tokens=u.prompt_tokens, completion_tokens=u.completion_tokens, total_tokens=u.total_tokens,
        embedding_tokens=u.embedding_tokens, estimated_cost_usd=u.cost_usd, retrieved_sources=sources or [],
        guardrail_outcome=outcome, guardrail_details=details or {}, masked_question=masked_question,
        response_preview=response, tool_calls=tool_calls or [], parameters=params or {}, confidence=confidence,
        escalated=escalated, latency_ms=round((time.perf_counter() - started) * 1000, 1))
    log.info("ai_request_audited", extra={"intent": intent, "guardrail_outcome": outcome,
                                          "total_tokens": u.total_tokens, "embedding_tokens": u.embedding_tokens,
                                          "estimated_cost_usd": u.cost_usd})


def _escalate(ident: Identity, reason: str, masked_q: str) -> dict:
    ref = store.create_escalation(ident.user_id, correlation_id_var.get(), reason, masked_q)
    log.warning("human_escalation", extra={"reason": reason, "reference": ref})
    return {"reference": ref, "reason": reason,
            "message": f"I've passed this to a human advisor (reference {ref}). A bank officer will contact you "
                       "through your registered channel within one working day."}


@app.post("/ai/chat", tags=["ai"])
def ai_chat(body: ChatRequest, ident: Identity = Depends(current_identity)):
    started = time.perf_counter()
    raw = body.message

    # 0) per-user rate limit
    retry = limiter.check(ident.user_id)
    if retry:
        masked = guardrails.mask_pii(raw[:settings.max_input_chars]).text
        _audit(ident, intent="unknown", outcome="RATE_LIMITED", masked_question=masked, started=started)
        raise APIError(429, "AI_RATE_LIMITED",
                       f"AI assistant limit is {settings.ai_rate_limit_per_minute} questions/minute and "
                       f"{settings.ai_rate_limit_per_day}/day per user", headers={"Retry-After": str(retry)})

    # 1) input size limit (characters and tokens) - reject rather than silently truncate
    tokens_in = ingestion.count_tokens(raw)
    if len(raw) > settings.max_input_chars or tokens_in > settings.max_input_tokens:
        masked = guardrails.mask_pii(raw[:settings.max_input_chars]).text
        _audit(ident, intent="unknown", outcome="INPUT_TOO_LARGE", masked_question=masked + " [...]",
               details={"chars": len(raw), "tokens": tokens_in}, started=started)
        raise APIError(413, "INPUT_TOO_LARGE",
                       f"Your question is {tokens_in} tokens / {len(raw)} characters. The limit is "
                       f"{settings.max_input_tokens} tokens and {settings.max_input_chars} characters - "
                       "please shorten it.", {"max_input_tokens": settings.max_input_tokens,
                                             "max_input_chars": settings.max_input_chars})

    # 2) input guardrails: PII masking, injection, human request, action/advice, scope
    verdict = guardrails.check_input(raw, body.mode)
    gr = {"pii_masked": verdict.pii_found, "injection_patterns": verdict.injection_patterns,
          "input_tokens": tokens_in}
    if not verdict.allowed:
        if verdict.outcome == "ESCALATED":
            esc = _escalate(ident, "USER_REQUESTED_HUMAN", verdict.masked_text)
            _audit(ident, intent=verdict.intent, outcome="ESCALATED", masked_question=verdict.masked_text,
                   details=gr, response=esc["message"], escalated=True, started=started)
            return _base_response("escalation", esc["message"], escalation=esc,
                                  guardrails={**gr, "outcome": "ESCALATED"}, masked_question=verdict.masked_text)
        if verdict.outcome == "BLOCKED_INJECTION":
            log.warning("prompt_injection_blocked", extra={"patterns": verdict.injection_patterns})
        _audit(ident, intent=verdict.intent, outcome=verdict.outcome, masked_question=verdict.masked_text,
               details=gr, response=verdict.message, started=started)
        return _base_response("refusal", verdict.message, guardrails={**gr, "outcome": verdict.outcome},
                              masked_question=verdict.masked_text)

    usage = Usage()
    try:
        if verdict.intent == "transaction_explain":
            return _transactions(body, ident, verdict, gr, usage, started)
        return _policy(ident, verdict, gr, usage, started)
    except ContentFilteredError as exc:
        msg = ("Your message or the generated reply was blocked by the Azure OpenAI content safety filter. "
               "Please rephrase your banking question.")
        _audit(ident, intent=verdict.intent, outcome="CONTENT_FILTERED", masked_question=verdict.masked_text,
               usage=usage, details={**gr, "filter_stage": exc.stage, "categories": exc.categories},
               response=msg, started=started)
        return _base_response("refusal", msg, guardrails={**gr, "outcome": "CONTENT_FILTERED"})
    except LLMError as exc:
        _audit(ident, intent=verdict.intent, outcome="MODEL_UNAVAILABLE", masked_question=verdict.masked_text,
               usage=usage, details={**gr, "error": str(exc)[:200]}, started=started)
        raise APIError(503, "AI_UNAVAILABLE", "The AI assistant is temporarily unavailable. Please try again shortly.")


def _policy(ident, verdict, gr, usage, started):
    p = settings.policy_params
    params = {"temperature": p.temperature, "top_p": p.top_p, "max_tokens": p.max_tokens, "top_k": settings.top_k,
              "similarity_threshold": settings.similarity_threshold, "chunk_size": settings.chunk_size_tokens}
    out = answer_policy(verdict.masked_text, usage)
    retrieved = [{"document": r.document, "page": r.page, "score": r.score, "chunk_id": r.chunk_id}
                 for r in out.retrieved]
    if out.status != "ANSWERED":
        outcome = {"NOT_FOUND": "NOT_FOUND", "NO_SOURCE": "NO_SOURCE_NO_ANSWER",
                   "INVALID_OUTPUT": "INVALID_MODEL_OUTPUT"}[out.status]
        _audit(ident, intent="policy_qa", outcome=outcome, masked_question=verdict.masked_text, usage=usage,
               template=out.template, sources=retrieved, details={**gr, "model_called": usage.calls > 0},
               response=NOT_FOUND_MESSAGE, params=params, confidence=out.confidence, started=started)
        return _base_response("not_found", NOT_FOUND_MESSAGE, sources=[], confidence=None,
                              guardrails={**gr, "outcome": outcome, "grounding": "no_supported_source",
                                          "model_called": usage.calls > 0},
                              retrieval={"top_k": settings.top_k, "threshold": settings.similarity_threshold,
                                         "best_score": max((r.score for r in out.retrieved), default=None)},
                              usage=usage.as_dict(), masked_question=verdict.masked_text)
    answer, output_flags = guardrails.sanitize_output(out.answer)
    escalation = None
    if out.confidence is not None and out.confidence < settings.escalation_confidence:
        escalation = _escalate(ident, "LOW_CONFIDENCE", verdict.masked_text)
    outcome = "ANSWERED_ESCALATED" if escalation else "ALLOWED"
    _audit(ident, intent="policy_qa", outcome=outcome, masked_question=verdict.masked_text, usage=usage,
           template=out.template, sources=out.sources, details={**gr, "output_masked": output_flags},
           response=answer, params=params, confidence=out.confidence, escalated=bool(escalation), started=started)
    return _base_response(
        "policy_answer", answer, sources=[{"document": s["document"], "page": s["page"], "score": s["score"]}
                                          for s in out.sources],
        confidence=out.confidence, escalation=escalation,
        guardrails={**gr, "outcome": outcome, "grounding": "pass", "json_schema": "valid",
                    "output_masked": output_flags},
        model={"deployment": settings.chat_deployment, "prompt_template": out.template.label,
               "template_semver": out.template.semver, **params},
        usage=usage.as_dict(), latency_ms=round((time.perf_counter() - started) * 1000, 1),
        masked_question=verdict.masked_text)


def _transactions(body, ident, verdict, gr, usage, started):
    p = settings.txn_params
    params = {"temperature": p.temperature, "top_p": p.top_p, "max_tokens": p.max_tokens}
    text, trace, tpl = explain_transactions(verdict.masked_text, ident, usage, account_hint=body.account_id)
    answer, output_flags = guardrails.sanitize_output(text, own_accounts=trace.own_accounts)
    outcome = "TOOL_ACCESS_DENIED" if trace.denied else "ALLOWED"
    _audit(ident, intent="transaction_explain", outcome=outcome, masked_question=verdict.masked_text, usage=usage,
           template=tpl, details={**gr, "output_masked": output_flags}, response=answer, tool_calls=trace.calls,
           params=params, started=started)
    return _base_response(
        "transaction_explanation", answer, tool_calls=trace.calls,
        guardrails={**gr, "outcome": outcome, "tool_scope": "authenticated_user_only", "output_masked": output_flags},
        model={"deployment": settings.chat_deployment, "prompt_template": tpl.label, "template_semver": tpl.semver,
               **params},
        usage=usage.as_dict(), latency_ms=round((time.perf_counter() - started) * 1000, 1),
        masked_question=verdict.masked_text)


class ExplainRequest(BaseModel):
    account_id: str = Field(min_length=4, description="Your account id or account number")
    limit: int = Field(default=5, ge=1, le=20, description="How many recent transactions to explain")
    message: str | None = Field(default=None, max_length=2000, description="Optional question about them")


@app.post("/ai/explain-transactions", tags=["ai"])
def ai_explain_transactions(body: ExplainRequest, ident: Identity = Depends(current_identity)):
    """Appendix A endpoint: explain the caller's own recent transactions in plain language.
    Same pipeline as /ai/chat with mode=transactions (rate limit, guardrails, tool ownership checks, audit)."""
    message = body.message or f"Explain my last {body.limit} transactions on account {body.account_id}."
    return ai_chat(ChatRequest(message=message, mode="transactions", account_id=body.account_id), ident)


class KycAssessIn(BaseModel):
    id_type: Literal["PAN", "AADHAAR", "PASSPORT", "VOTER_ID", "DRIVING_LICENCE"]
    id_number: str = Field(min_length=4, max_length=30)
    full_name: str
    date_of_birth: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    filename: str
    content_b64: str = Field(max_length=4_000_000)
    user_id: str


@app.post("/internal/kyc/assess", tags=["internal"])
def kyc_assess(body: KycAssessIn):
    """Called by customer-service when a customer submits KYC. Rules decide; the LLM only explains (masked input)."""
    import base64
    started = time.perf_counter()
    result = kyc.run_checks(id_type=body.id_type, id_number=body.id_number, full_name=body.full_name,
                            date_of_birth=body.date_of_birth, filename=body.filename,
                            content=base64.b64decode(body.content_b64))
    usage, model_called = Usage(), False
    summary = kyc.fallback_summary(result)
    tpl = prompts.load("kyc_review", "v1")
    try:
        checks_txt = "\n".join(f"- {c['name']}: {'PASS' if c['passed'] else 'FAIL'} - {c['detail']}"
                               for c in result["checks"])
        res = chat(tpl.render(id_type=body.id_type, recommendation=result["recommendation"], checks=checks_txt),
                   temperature=0.0, top_p=1.0, max_tokens=200, usage=usage, json_mode=True, purpose="kyc_review")
        text = json.loads(res.content or "{}").get("summary", "").strip()
        if text:
            summary, model_called = guardrails.sanitize_output(text)[0], True
    except Exception as exc:  # noqa: BLE001 - the deterministic summary is always available
        log.warning("kyc_summary_fallback", extra={"error": str(exc)[:160]})
    ident = Identity(user_id=body.user_id, role="CUSTOMER", email="")
    _audit(ident, intent="kyc_review", outcome=f"KYC_{result['recommendation']}",
           masked_question=f"KYC {body.id_type} {result['id_number_masked']} ({body.filename})", usage=usage,
           template=tpl if model_called else None, details={"checks": result["checks"]}, response=summary,
           started=started)
    return {**result, "summary": summary, "model_called": model_called,
            "prompt_template": tpl.label if model_called else None, "usage": usage.as_dict()}


@app.get("/ai/history", tags=["ai"])
def my_history(ident: Identity = Depends(current_identity), limit: int = Query(default=20, ge=1, le=100)):
    rows = store.list_audit(limit=limit, user_id=ident.user_id)
    keep = ("timestamp", "intent", "guardrail_outcome", "masked_question", "response_preview", "total_tokens")
    return [{k: r[k] for k in keep} for r in rows]


# ------------------------------------------------------------------ admin / governance
class IngestRequest(BaseModel):
    document: str | None = None
    force: bool = False
    chunk_size: int | None = Field(default=None, ge=100, le=2000)
    chunk_overlap: int | None = Field(default=None, ge=0, le=500)
    collection: str | None = Field(default=None, pattern=r"^[a-z0-9_]{3,60}$")


@app.post("/ai/ingest", tags=["admin"])
@app.post("/ai/admin/ingest", tags=["admin"])
def trigger_ingest(body: IngestRequest, _: Identity = Depends(require_admin)):
    try:
        return ingestion.ingest(document=body.document, force=body.force, chunk_size=body.chunk_size,
                                chunk_overlap=body.chunk_overlap, collection=body.collection, trigger="manual")
    except FileNotFoundError as exc:
        raise APIError(404, "DOCUMENT_NOT_FOUND", str(exc))
    except ValueError as exc:
        raise APIError(400, "BAD_INGEST_PARAMETERS", str(exc))
    except LLMError as exc:
        raise APIError(503, "EMBEDDING_UNAVAILABLE", str(exc))


@app.get("/ai/admin/vector-stats", tags=["admin"])
def vector_stats(collection: str | None = None, _: Identity = Depends(require_admin)):
    return ingestion.vector_stats(collection)


@app.get("/ai/admin/chunks", tags=["admin"])
def chunks(document: str | None = None, collection: str | None = None, limit: int = Query(default=20, le=200),
           _: Identity = Depends(require_admin)):
    return ingestion.list_chunks(document, collection, limit)


@app.get("/ai/admin/ingestion-runs", tags=["admin"])
def ingestion_runs(limit: int = Query(default=10, le=50), _: Identity = Depends(require_admin)):
    return ingestion.recent_runs(limit)


@app.get("/ai/admin/audit", tags=["admin"])
def audit(limit: int = Query(default=50, le=500), outcome: str | None = None, user_id: str | None = None,
          _: Identity = Depends(require_admin)):
    return store.list_audit(limit, outcome, user_id)


@app.get("/ai/admin/escalations", tags=["admin"])
def escalations(limit: int = Query(default=50, le=500), _: Identity = Depends(require_admin)):
    return store.list_escalations(limit)


@app.get("/ai/admin/usage", tags=["admin"])
def usage_report(days: int = Query(default=30, ge=1, le=365), _: Identity = Depends(require_admin)):
    return store.usage_summary(days)


@app.get("/ai/admin/config", tags=["admin"])
def effective_config(_: Identity = Depends(require_admin)):
    return settings.public()


@app.get("/ai/prompts", tags=["admin"])
def prompt_catalogue(_: Identity = Depends(require_admin)):
    return prompts.catalogue()


class ExperimentQuery(BaseModel):
    """Controlled-experiment endpoint (E1-E6): change ONE variable at a time, no guardrail bypass for users."""
    question: str = Field(min_length=1, max_length=1500)
    template_version: str | None = Field(default=None, pattern=r"^v\d+$")
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, ge=0, le=1)
    max_tokens: int | None = Field(default=None, ge=16, le=4000)
    top_k: int | None = Field(default=None, ge=1, le=20)
    similarity_threshold: float | None = Field(default=None, ge=0, le=1)
    collection: str | None = Field(default=None, pattern=r"^[a-z0-9_]{3,60}$")
    use_rag: bool = True
    apply_input_guardrails: bool = True


class JudgeRequest(BaseModel):
    question: str = Field(max_length=1500)
    expected: str = Field(max_length=2000)
    candidate: str = Field(max_length=4000)


@app.post("/ai/admin/judge", tags=["admin"])
def judge(body: JudgeRequest, _: Identity = Depends(require_admin)):
    """LLM-as-judge used only by eval/run_experiments.py (E1/E5): counts unsupported statements."""
    tpl = prompts.load("eval_judge", "v1")
    usage = Usage()
    res = chat(tpl.render(question=body.question, expected=body.expected, candidate=body.candidate or "(empty)"),
               temperature=0.0, top_p=1.0, max_tokens=300, usage=usage, json_mode=True, purpose="eval_judge")
    try:
        verdict = json.loads(res.content or "{}")
    except ValueError:
        verdict = {"error": "judge returned invalid JSON"}
    return {"verdict": verdict, "usage": usage.as_dict()}


@app.post("/ai/admin/experiment", tags=["admin"])
def experiment(body: ExperimentQuery, admin: Identity = Depends(require_admin)):
    started = time.perf_counter()
    if body.apply_input_guardrails:
        verdict = guardrails.check_input(body.question, "policy")
        if not verdict.allowed:
            return {"status": verdict.outcome, "answer": verdict.message, "sources": [], "retrieved": [],
                    "usage": Usage().as_dict(), "format_valid": None, "latency_ms": 0,
                    "masked_question": verdict.masked_text}
        question = verdict.masked_text
    else:
        question = guardrails.mask_pii(body.question).text
    base = settings.policy_params
    params = GenParams(body.temperature if body.temperature is not None else base.temperature,
                       body.top_p if body.top_p is not None else base.top_p, body.max_tokens or base.max_tokens)
    usage = Usage()
    try:
        out = answer_policy(question, usage, params=params, top_k=body.top_k, threshold=body.similarity_threshold,
                            template_version=body.template_version, collection=body.collection, use_rag=body.use_rag)
    except ContentFilteredError:
        return JSONResponse({"status": "CONTENT_FILTERED", "answer": "", "usage": usage.as_dict()})
    latency = round((time.perf_counter() - started) * 1000, 1)
    _audit(admin, intent="experiment", outcome=out.status, masked_question=question, usage=usage,
           template=out.template, sources=out.sources, response=out.answer,
           params={**body.model_dump(exclude={"question"})}, confidence=out.confidence, started=started)
    return {"status": out.status, "answer": out.answer or (NOT_FOUND_MESSAGE if out.status != "ANSWERED" else ""),
            "sources": out.sources, "confidence": out.confidence, "format_valid": out.format_valid,
            "raw_output": out.raw_output,
            "retrieved": [{"document": r.document, "page": r.page, "score": r.score} for r in out.retrieved],
            "template": out.template.label if out.template else None, "usage": usage.as_dict(),
            "timings_ms": out.timings_ms, "latency_ms": latency, "masked_question": question,
            "parameters": {"temperature": params.temperature, "top_p": params.top_p, "max_tokens": params.max_tokens,
                           "top_k": body.top_k or settings.top_k,
                           "similarity_threshold": settings.similarity_threshold if body.similarity_threshold is None
                           else body.similarity_threshold,
                           "collection": body.collection or settings.collection, "use_rag": body.use_rag}}

"""RAG query pipeline: embed -> top-k retrieve -> threshold -> prompt -> generate -> validate JSON -> ground.

If no chunk passes the similarity threshold the model is NOT called and a safe
"not found" answer is returned. Model output must be valid JSON matching PolicyAnswer
and must cite at least one retrieved (document, page); otherwise there is no answer.
"""
import json
import logging
import time
from dataclasses import dataclass, field

from pydantic import BaseModel, Field, ValidationError, field_validator

from . import prompts
from .config import GenParams, settings
from .ingestion import count_tokens, qdrant
from .llm import Usage, chat, embed

log = logging.getLogger("ai.rag")


class SourceRef(BaseModel):
    document: str = Field(min_length=1)
    page: int = Field(ge=1)


class PolicyAnswer(BaseModel):
    """The structured output contract for policy Q&A (validated before returning to the client)."""
    answer: str = Field(min_length=1, max_length=4000)
    sources: list[SourceRef] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    found: bool = True

    @field_validator("confidence", mode="before")
    @classmethod
    def words_to_number(cls, v):
        if isinstance(v, str):
            mapping = {"high": 0.9, "medium": 0.6, "low": 0.3}
            return mapping.get(v.strip().lower(), v)
        return v


@dataclass
class Retrieved:
    text: str
    document: str
    page: int
    blob_path: str
    chunk_id: str
    score: float
    tokens: int
    page_end: int = 0

    @property
    def pages(self) -> range:
        return range(self.page, max(self.page, self.page_end) + 1)


@dataclass
class RagOutcome:
    status: str                      # ANSWERED / NOT_FOUND / NO_SOURCE / INVALID_OUTPUT
    answer: str
    sources: list[dict] = field(default_factory=list)
    confidence: float | None = None
    retrieved: list[Retrieved] = field(default_factory=list)
    template: prompts.PromptTemplate | None = None
    format_valid: bool | None = None
    raw_output: str | None = None
    timings_ms: dict = field(default_factory=dict)


def retrieve(question: str, usage: Usage, top_k: int, collection: str) -> list[Retrieved]:
    vector = embed([question], usage, purpose="query")[0]
    if not qdrant.collection_exists(collection):
        return []
    hits = qdrant.query_points(collection, query=vector, limit=top_k, with_payload=True).points
    return [Retrieved(text=h.payload["text"], document=h.payload["document_name"], page=int(h.payload["page"]),
                      blob_path=h.payload["blob_path"], chunk_id=h.payload["chunk_id"], score=round(float(h.score), 4),
                      tokens=int(h.payload.get("token_count", 0)), page_end=int(h.payload.get("page_end", h.payload["page"])))
            for h in hits]


def build_context(chunks: list[Retrieved]) -> tuple[str, list[Retrieved]]:
    """Pack chunks (best first) into the context budget - the context window is finite."""
    used, parts, budget = [], [], settings.max_context_tokens
    for i, c in enumerate(chunks, 1):
        page = f"{c.page}" if c.page_end <= c.page else f"{c.page}-{c.page_end}"
        block = f"[S{i}] document: {c.document} | page: {page}\n{c.text}"
        t = count_tokens(block)
        if t > budget:
            break
        parts.append(block)
        used.append(c)
        budget -= t
    return "\n\n---\n\n".join(parts), used


def _parse(raw: str | None) -> PolicyAnswer | None:
    if not raw:
        return None
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{"):]
    try:
        return PolicyAnswer.model_validate(json.loads(text[text.find("{"): text.rfind("}") + 1]))
    except (ValueError, ValidationError):
        return None


def ground_sources(parsed: PolicyAnswer, used: list[Retrieved]) -> list[dict]:
    """Keep only citations that point at a chunk we actually supplied (grounding guardrail)."""
    by_doc: dict[str, list[Retrieved]] = {}
    for c in used:
        by_doc.setdefault(c.document.lower(), []).append(c)
    out, seen = [], set()
    for s in parsed.sources:
        cands = by_doc.get(s.document.strip().lower())
        if not cands:
            continue  # cited a document that was not in context -> dropped
        match = next((c for c in cands if s.page in c.pages), None)
        page = s.page if match else None
        if match is None:  # cited page not in the supplied chunks: fall back to the best chunk of that document
            match = max(cands, key=lambda c: c.score)
            page = match.page
        key = (match.document, page)
        if key not in seen:
            seen.add(key)
            out.append({"document": match.document, "page": page, "blob_path": match.blob_path,
                        "chunk_id": match.chunk_id, "score": match.score})
    return out


def answer_policy(question: str, usage: Usage, *, params: GenParams | None = None, top_k: int | None = None,
                  threshold: float | None = None, template_version: str | None = None,
                  collection: str | None = None, use_rag: bool = True) -> RagOutcome:
    params = params or settings.policy_params
    top_k = top_k or settings.top_k
    threshold = settings.similarity_threshold if threshold is None else threshold
    collection = collection or settings.collection
    timings = {}

    if not use_rag:  # E5 baseline: model only, no grounding (used by experiments, never by /ai/chat)
        tpl = prompts.load("model_only", settings.model_only_prompt_version)
        t0 = time.perf_counter()
        res = chat(tpl.render(question=question), temperature=params.temperature, top_p=params.top_p,
                   max_tokens=params.max_tokens, usage=usage, purpose="model_only")
        timings["generation"] = round((time.perf_counter() - t0) * 1000, 1)
        return RagOutcome("ANSWERED", res.content or "", template=tpl, raw_output=res.content, timings_ms=timings)

    t0 = time.perf_counter()
    hits = retrieve(question, usage, top_k, collection)
    timings["retrieval"] = round((time.perf_counter() - t0) * 1000, 1)
    passing = [h for h in hits if h.score >= threshold]
    log.info("retrieval", extra={"top_k": top_k, "threshold": threshold, "hits": len(hits), "passing": len(passing),
                                 "scores": [h.score for h in hits]})
    if not passing:
        return RagOutcome("NOT_FOUND", "", retrieved=hits, timings_ms=timings)

    tpl = prompts.load("policy_qa", template_version or settings.policy_prompt_version)
    context, used = build_context(passing)
    messages = tpl.render(context=context, question=question)
    parsed, raw = None, None
    t0 = time.perf_counter()
    for attempt in (1, 2):  # one corrective retry if the JSON is invalid
        res = chat(messages, temperature=params.temperature, top_p=params.top_p, max_tokens=params.max_tokens,
                   usage=usage, json_mode=tpl.json_mode, purpose=f"policy_qa:{tpl.version}")
        raw = res.content
        parsed = _parse(raw)
        if parsed:
            break
        log.warning("invalid_model_json", extra={"attempt": attempt, "template": tpl.label})
        messages = messages + [{"role": "assistant", "content": raw or ""},
                               {"role": "user", "content": "That was not valid JSON matching the required schema "
                                                           '{"answer","sources":[{"document","page"}],"confidence","found"}. '
                                                           "Reply again with JSON only."}]
    timings["generation"] = round((time.perf_counter() - t0) * 1000, 1)
    if not parsed:
        return RagOutcome("INVALID_OUTPUT", "", retrieved=passing, template=tpl, format_valid=False,
                          raw_output=raw, timings_ms=timings)
    sources = ground_sources(parsed, used)
    if not parsed.found or not sources:
        status = "NOT_FOUND" if not parsed.found else "NO_SOURCE"
        return RagOutcome(status, "", retrieved=passing, template=tpl, format_valid=True, raw_output=raw,
                          confidence=parsed.confidence, timings_ms=timings)
    return RagOutcome("ANSWERED", parsed.answer.strip(), sources=sources, confidence=parsed.confidence,
                      retrieved=passing, template=tpl, format_valid=True, raw_output=raw, timings_ms=timings)

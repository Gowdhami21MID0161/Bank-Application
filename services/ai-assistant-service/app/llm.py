"""Azure OpenAI gateway: chat completions + embeddings with robust error handling.

* Endpoint, key, API version and deployment names come from environment variables.
* Every call logs prompt / completion / total tokens read from the API `usage` field.
* 429 (rate limit), timeouts, connection errors and 5xx are retried with exponential
  back-off + jitter, honouring Retry-After / retry-after-ms headers.
* Azure content-filter responses (HTTP 400 code=content_filter, or finish_reason
  "content_filter") raise ContentFilteredError, which callers turn into a graceful reply.
"""
import json
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any

import openai
from openai import AzureOpenAI

from .config import settings

log = logging.getLogger("ai.llm")


class LLMError(Exception):
    """Model unavailable after retries (mapped to HTTP 503)."""


class LLMNotConfigured(LLMError):
    pass


class ContentFilteredError(Exception):
    def __init__(self, stage: str, categories: dict | None = None):
        super().__init__(f"content filtered at {stage}")
        self.stage = stage
        self.categories = categories or {}


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    embedding_tokens: int = 0
    calls: int = 0

    def add_chat(self, u) -> None:
        if u is None:
            return
        self.prompt_tokens += u.prompt_tokens or 0
        self.completion_tokens += u.completion_tokens or 0
        self.total_tokens += u.total_tokens or 0
        self.calls += 1

    def add_embedding(self, tokens: int) -> None:
        self.embedding_tokens += tokens

    @property
    def cost_usd(self) -> float:
        return round(self.prompt_tokens / 1e6 * settings.price_chat_input_per_1m
                     + self.completion_tokens / 1e6 * settings.price_chat_output_per_1m
                     + self.embedding_tokens / 1e6 * settings.price_embedding_per_1m, 8)

    def as_dict(self) -> dict:
        return {"prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens,
                "total_tokens": self.total_tokens, "embedding_tokens": self.embedding_tokens,
                "llm_calls": self.calls, "estimated_cost_usd": self.cost_usd}


@dataclass
class ChatResult:
    content: str | None
    tool_calls: list[Any] = field(default_factory=list)
    finish_reason: str | None = None
    latency_ms: float = 0
    raw_message: Any = None


_client: AzureOpenAI | None = None


def get_client() -> AzureOpenAI:
    global _client
    if _client is None:
        if not settings.azure_endpoint or not settings.azure_api_key:
            raise LLMNotConfigured("AZURE_OPENAI_ENDPOINT / AZURE_OPENAI_API_KEY are not set")
        _client = AzureOpenAI(azure_endpoint=settings.azure_endpoint, api_key=settings.azure_api_key,
                              api_version=settings.azure_api_version, timeout=settings.llm_timeout_seconds,
                              max_retries=0)  # we own the retry policy below
    return _client


def _retry_after(exc: Exception) -> float | None:
    resp = getattr(exc, "response", None)
    if resp is None:
        return None
    headers = resp.headers or {}
    try:
        if "retry-after-ms" in headers:
            return float(headers["retry-after-ms"]) / 1000
        if "retry-after" in headers:
            return float(headers["retry-after"])
    except ValueError:
        return None
    return None


def _is_content_filter(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    body = getattr(exc, "body", None)
    text = json.dumps(body) if isinstance(body, (dict, list)) else str(body or "")
    return code == "content_filter" or "content_filter" in text or "ResponsibleAIPolicyViolation" in text


def _filter_categories(exc: Exception) -> dict:
    body = getattr(exc, "body", None) or {}
    try:
        result = body.get("innererror", {}).get("content_filter_result", {})
        return {k: v.get("severity") for k, v in result.items() if isinstance(v, dict) and v.get("filtered")}
    except AttributeError:
        return {}


RETRYABLE = (openai.RateLimitError, openai.APITimeoutError, openai.APIConnectionError, openai.InternalServerError)


def with_retries(fn, *, purpose: str, sleep=time.sleep):
    """Run fn() with exponential back-off. Exposed for unit tests (sleep is injectable)."""
    attempt = 0
    while True:
        try:
            return fn()
        except openai.BadRequestError as exc:
            if _is_content_filter(exc):
                log.warning("content_filter_triggered", extra={"purpose": purpose, "stage": "prompt",
                                                               "categories": _filter_categories(exc)})
                raise ContentFilteredError("prompt", _filter_categories(exc)) from exc
            log.error("llm_bad_request", extra={"purpose": purpose, "error": str(exc)[:300]})
            raise LLMError(f"Azure OpenAI rejected the request: {getattr(exc, 'code', 'bad_request')}") from exc
        except RETRYABLE as exc:
            attempt += 1
            kind = {openai.RateLimitError: "rate_limited_429", openai.APITimeoutError: "timeout",
                    openai.APIConnectionError: "connection_error"}.get(type(exc), "server_error_5xx")
            if attempt > settings.llm_max_retries:
                log.error("llm_retries_exhausted", extra={"purpose": purpose, "kind": kind, "attempts": attempt})
                raise LLMError(f"Azure OpenAI unavailable after {attempt} attempts ({kind})") from exc
            delay = _retry_after(exc)
            if delay is None:
                delay = settings.llm_backoff_base_seconds * (2 ** (attempt - 1))
            delay = min(delay, settings.llm_backoff_max_seconds) + random.uniform(0, 0.25)
            log.warning("llm_retry", extra={"purpose": purpose, "kind": kind, "attempt": attempt,
                                            "sleep_seconds": round(delay, 2)})
            sleep(delay)
        except openai.AuthenticationError as exc:
            raise LLMError("Azure OpenAI authentication failed - check AZURE_OPENAI_API_KEY") from exc
        except openai.NotFoundError as exc:
            raise LLMError("Azure OpenAI deployment not found - check deployment names / API version") from exc


_TOKEN_PARAM = "max_completion_tokens"


def chat(messages: list[dict], *, temperature: float, top_p: float, max_tokens: int, usage: Usage,
         json_mode: bool = False, tools: list[dict] | None = None, purpose: str = "chat") -> ChatResult:
    client = get_client()
    # Newer Azure OpenAI models (gpt-5.x, o-series) reject `max_tokens` and require `max_completion_tokens`;
    # older ones (gpt-4o family on older API versions) may only know `max_tokens`. Use the new name and fall back once.
    global _TOKEN_PARAM
    kwargs: dict = {"model": settings.chat_deployment, "messages": messages, "temperature": temperature,
                    "top_p": top_p, _TOKEN_PARAM: max_tokens}
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"
    start = time.perf_counter()
    try:
        resp = with_retries(lambda: client.chat.completions.create(**kwargs), purpose=purpose)
    except LLMError as exc:
        other = "max_tokens" if _TOKEN_PARAM == "max_completion_tokens" else "max_completion_tokens"
        if _TOKEN_PARAM not in str(exc.__cause__ or ""):
            raise
        log.warning("llm_token_param_switched", extra={"from": _TOKEN_PARAM, "to": other})
        kwargs[other] = kwargs.pop(_TOKEN_PARAM)
        _TOKEN_PARAM = other
        resp = with_retries(lambda: client.chat.completions.create(**kwargs), purpose=purpose)
    latency = round((time.perf_counter() - start) * 1000, 1)
    usage.add_chat(resp.usage)
    choice = resp.choices[0]
    log.info("llm_call", extra={
        "purpose": purpose, "deployment": settings.chat_deployment, "latency_ms": latency,
        "prompt_tokens": getattr(resp.usage, "prompt_tokens", None),
        "completion_tokens": getattr(resp.usage, "completion_tokens", None),
        "total_tokens": getattr(resp.usage, "total_tokens", None), "finish_reason": choice.finish_reason,
        "temperature": temperature, "top_p": top_p, "max_tokens": max_tokens})
    if choice.finish_reason == "content_filter":
        log.warning("content_filter_triggered", extra={"purpose": purpose, "stage": "completion"})
        raise ContentFilteredError("completion")
    return ChatResult(content=choice.message.content, tool_calls=list(choice.message.tool_calls or []),
                      finish_reason=choice.finish_reason, latency_ms=latency, raw_message=choice.message)


def embed(texts: list[str], usage: Usage, purpose: str = "embedding") -> list[list[float]]:
    client = get_client()
    vectors: list[list[float]] = []
    for i in range(0, len(texts), settings.embed_batch_size):
        batch = texts[i:i + settings.embed_batch_size]
        kwargs = {"model": settings.embedding_deployment, "input": batch}
        start = time.perf_counter()
        resp = with_retries(lambda: client.embeddings.create(**kwargs), purpose=purpose)
        tokens = getattr(resp.usage, "total_tokens", 0) or getattr(resp.usage, "prompt_tokens", 0)
        usage.add_embedding(tokens)
        log.info("embedding_call", extra={"purpose": purpose, "deployment": settings.embedding_deployment,
                                          "inputs": len(batch), "embedding_tokens": tokens,
                                          "latency_ms": round((time.perf_counter() - start) * 1000, 1)})
        vectors.extend(d.embedding for d in sorted(resp.data, key=lambda d: d.index))
    return vectors

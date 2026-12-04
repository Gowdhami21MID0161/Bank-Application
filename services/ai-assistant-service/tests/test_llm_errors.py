"""Error-handling tests for the Azure OpenAI client wrapper: 429, timeout, 5xx, content filter."""
from types import SimpleNamespace

import httpx
import openai
import pytest

from app import llm

REQ = httpx.Request("POST", "https://example.openai.azure.com/openai/deployments/x/chat/completions")


def rate_limit(retry_after: str | None = "0"):
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    return openai.RateLimitError("Too Many Requests", response=httpx.Response(429, request=REQ, headers=headers),
                                 body={"code": "429", "message": "Rate limit is exceeded."})


def content_filter_error():
    body = {"code": "content_filter", "message": "The response was filtered",
            "innererror": {"code": "ResponsibleAIPolicyViolation",
                           "content_filter_result": {"violence": {"filtered": True, "severity": "high"},
                                                     "hate": {"filtered": False, "severity": "safe"}}}}
    return openai.BadRequestError("filtered", response=httpx.Response(400, request=REQ), body=body)


class Flaky:
    def __init__(self, errors, result="ok"):
        self.errors, self.result, self.calls = list(errors), result, 0

    def __call__(self):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return self.result


def test_429_is_retried_then_succeeds():
    sleeps = []
    fn = Flaky([rate_limit(), rate_limit()])
    assert llm.with_retries(fn, purpose="t", sleep=sleeps.append) == "ok"
    assert fn.calls == 3 and len(sleeps) == 2


def test_retry_after_header_is_honoured():
    sleeps = []
    llm.with_retries(Flaky([rate_limit("7")]), purpose="t", sleep=sleeps.append)
    assert 7 <= sleeps[0] <= 7.3


def test_exponential_backoff_without_header(monkeypatch):
    # jitter (0-0.25 s) is random; switch it off so the test is deterministic whatever the base delay is
    monkeypatch.setattr(llm.random, "uniform", lambda a, b: 0.0)
    sleeps = []
    llm.with_retries(Flaky([rate_limit(None), rate_limit(None), rate_limit(None)]), purpose="t", sleep=sleeps.append)
    base = llm.settings.llm_backoff_base_seconds
    assert sleeps[0] < sleeps[1] < sleeps[2]
    assert sleeps[2] >= base * 4


def test_timeout_is_retried():
    fn = Flaky([openai.APITimeoutError(request=REQ)])
    assert llm.with_retries(fn, purpose="t", sleep=lambda _: None) == "ok"


def test_server_error_is_retried():
    err = openai.InternalServerError("boom", response=httpx.Response(500, request=REQ), body=None)
    assert llm.with_retries(Flaky([err]), purpose="t", sleep=lambda _: None) == "ok"


def test_retries_exhausted_raise_llm_error():
    errors = [rate_limit() for _ in range(llm.settings.llm_max_retries + 1)]
    with pytest.raises(llm.LLMError, match="rate_limited_429"):
        llm.with_retries(Flaky(errors), purpose="t", sleep=lambda _: None)


def test_content_filter_on_prompt_is_not_retried():
    fn = Flaky([content_filter_error()])
    with pytest.raises(llm.ContentFilteredError) as exc:
        llm.with_retries(fn, purpose="t", sleep=lambda _: None)
    assert fn.calls == 1
    assert exc.value.stage == "prompt" and exc.value.categories == {"violence": "high"}


def test_content_filter_on_completion(monkeypatch):
    resp = SimpleNamespace(
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=0, total_tokens=10),
        choices=[SimpleNamespace(finish_reason="content_filter",
                                 message=SimpleNamespace(content=None, tool_calls=None))])
    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: resp)))
    monkeypatch.setattr(llm, "get_client", lambda: fake)
    usage = llm.Usage()
    with pytest.raises(llm.ContentFilteredError) as exc:
        llm.chat([{"role": "user", "content": "x"}], temperature=0, top_p=1, max_tokens=10, usage=usage)
    assert exc.value.stage == "completion"
    assert usage.prompt_tokens == 10  # tokens are still counted for audit/cost


def test_usage_is_read_from_response_and_costed(monkeypatch):
    resp = SimpleNamespace(
        usage=SimpleNamespace(prompt_tokens=1200, completion_tokens=150, total_tokens=1350),
        choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content='{"a":1}', tool_calls=None))])
    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: resp)))
    monkeypatch.setattr(llm, "get_client", lambda: fake)
    usage = llm.Usage()
    out = llm.chat([{"role": "user", "content": "x"}], temperature=0, top_p=1, max_tokens=10, usage=usage)
    assert out.content == '{"a":1}'
    assert (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens) == (1200, 150, 1350)
    expected = 1200 / 1e6 * llm.settings.price_chat_input_per_1m + 150 / 1e6 * llm.settings.price_chat_output_per_1m
    assert usage.cost_usd == pytest.approx(expected)


def test_missing_configuration_is_reported(monkeypatch):
    monkeypatch.setattr(llm, "_client", None)
    monkeypatch.setattr(llm.settings, "azure_api_key", "")
    with pytest.raises(llm.LLMNotConfigured):
        llm.get_client()

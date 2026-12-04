"""Synchronous REST calls between services: timeouts, correlation propagation, clear errors.

A downstream 4xx is re-raised with the same status and error code, so a 403 from
account-service reaches the client as a 403. Timeouts become 504, connection
failures 503, and unexpected 5xx become 502 - never a hang or a stack trace.
"""
import logging
import os
import time

import httpx

from .context import CORRELATION_HEADER, INTERNAL_TOKEN_HEADER, correlation_id_var
from .errors import APIError

log = logging.getLogger("http.client")

DEFAULT_TIMEOUT = httpx.Timeout(float(os.getenv("HTTP_CLIENT_TIMEOUT_SECONDS", "5")), connect=2.0)


class ServiceClient:
    def __init__(self, name: str, base_url: str, timeout: httpx.Timeout = DEFAULT_TIMEOUT):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout)

    def _headers(self, extra: dict | None) -> dict:
        headers = {CORRELATION_HEADER: correlation_id_var.get(),
                   INTERNAL_TOKEN_HEADER: os.getenv("INTERNAL_SERVICE_TOKEN", "")}
        if extra:
            headers.update(extra)
        return headers

    def request(self, method: str, path: str, *, headers: dict | None = None, **kwargs) -> httpx.Response:
        start = time.perf_counter()
        try:
            resp = self._client.request(method, path, headers=self._headers(headers), **kwargs)
        except httpx.TimeoutException:
            log.warning("downstream_timeout", extra={"target": self.name, "path": path})
            raise APIError(504, "UPSTREAM_TIMEOUT", f"{self.name} did not respond in time")
        except httpx.HTTPError as exc:
            log.warning("downstream_unavailable", extra={"target": self.name, "path": path, "error": str(exc)})
            raise APIError(503, "UPSTREAM_UNAVAILABLE", f"{self.name} is unavailable")
        log.debug("downstream_call", extra={"target": self.name, "path": path, "status": resp.status_code,
                                            "duration_ms": round((time.perf_counter() - start) * 1000, 1)})
        if resp.status_code >= 400:
            try:
                err = resp.json().get("error", {})
            except ValueError:
                err = {}
            if resp.status_code >= 500:
                raise APIError(502, "UPSTREAM_ERROR", f"{self.name} failed: {err.get('message', resp.status_code)}")
            raise APIError(resp.status_code, err.get("code", "UPSTREAM_REJECTED"),
                           err.get("message", f"{self.name} rejected the request"), err.get("details"))
        return resp

    def get(self, path: str, **kw) -> httpx.Response:
        return self.request("GET", path, **kw)

    def post(self, path: str, **kw) -> httpx.Response:
        return self.request("POST", path, **kw)

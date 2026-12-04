"""Correlation-ID propagation, access logging and service-to-service trust."""
import hmac
import logging
import os
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from .context import (CORRELATION_HEADER, INTERNAL_TOKEN_HEADER, USER_ID_HEADER, correlation_id_var,
                      new_correlation_id, user_id_var)
from .errors import error_body

log = logging.getLogger("http")

PUBLIC_PATHS = {"/health", "/docs", "/openapi.json", "/redoc"}


class CorrelationMiddleware(BaseHTTPMiddleware):
    """Reads or creates X-Correlation-ID, binds it to the logging context and echoes it back."""

    async def dispatch(self, request: Request, call_next):
        cid = request.headers.get(CORRELATION_HEADER) or new_correlation_id()
        cid_token = correlation_id_var.set(cid)
        uid_token = user_id_var.set(request.headers.get(USER_ID_HEADER, "-"))
        start = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            elapsed = round((time.perf_counter() - start) * 1000, 1)
        response.headers[CORRELATION_HEADER] = cid
        if request.url.path != "/health":
            log.info("request", extra={"method": request.method, "path": request.url.path,
                                       "status": response.status_code, "duration_ms": elapsed})
        correlation_id_var.reset(cid_token)
        user_id_var.reset(uid_token)
        return response


class InternalTokenMiddleware(BaseHTTPMiddleware):
    """Only the api-gateway (and peer services) know INTERNAL_SERVICE_TOKEN.

    Services are not published to the host, but this is defence in depth: a request
    that bypasses the gateway cannot forge X-User-Id headers.
    """

    def __init__(self, app, token: str):
        super().__init__(app)
        self.token = token

    async def dispatch(self, request: Request, call_next):
        if request.url.path in PUBLIC_PATHS:
            return await call_next(request)
        supplied = request.headers.get(INTERNAL_TOKEN_HEADER, "")
        if not self.token or not hmac.compare_digest(supplied, self.token):
            return JSONResponse(error_body("UNTRUSTED_CALLER", "Requests must come through the api-gateway"),
                                status_code=401)
        return await call_next(request)


def install_middleware(app: FastAPI, require_internal_token: bool = True) -> None:
    # Starlette runs the last-added middleware first: correlation must wrap everything.
    if require_internal_token:
        app.add_middleware(InternalTokenMiddleware, token=os.getenv("INTERNAL_SERVICE_TOKEN", ""))
    app.add_middleware(CorrelationMiddleware)

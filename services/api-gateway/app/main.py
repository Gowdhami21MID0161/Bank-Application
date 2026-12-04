"""api-gateway: the single entry point.

 * Routing:      /api/<prefix>/... -> owning service
 * Token check:  every protected route is validated with auth-service (/auth/validate);
                 results are cached for a few seconds (hash of token, never the token itself)
 * Rate limit:   per user (or per IP for anonymous routes), sliding 60-second window
 * Identity:     forwards X-User-Id / X-User-Role / X-User-Email + X-Internal-Token
 * Correlation:  creates X-Correlation-ID if the client did not send one
 * Hardening:    /internal/* is never reachable from outside; client-supplied identity headers are dropped
 * Also serves the customer web UI at /, the admin console at /admin and an aggregated /health.
"""
import asyncio
import hashlib
import logging
import os
import re
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager

import httpx
from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from bankcommon.app import create_service
from bankcommon.context import (CORRELATION_HEADER, INTERNAL_TOKEN_HEADER, USER_EMAIL_HEADER, USER_ID_HEADER,
                                USER_ROLE_HEADER, correlation_id_var)
from bankcommon.errors import error_body

log = logging.getLogger("api-gateway")

ROUTES = {
    "auth": os.getenv("AUTH_SERVICE_URL", "http://auth-service:8000"),
    "customers": os.getenv("CUSTOMER_SERVICE_URL", "http://customer-service:8000"),
    "kyc": os.getenv("CUSTOMER_SERVICE_URL", "http://customer-service:8000"),   # KYC lives in customer-service
    "accounts": os.getenv("ACCOUNT_SERVICE_URL", "http://account-service:8000"),
    "transactions": os.getenv("TRANSACTION_SERVICE_URL", "http://transaction-service:8000"),
    "notifications": os.getenv("NOTIFICATION_SERVICE_URL", "http://notification-service:8000"),
    "documents": os.getenv("DOCUMENT_SERVICE_URL", "http://document-service:8000"),
    "ai": os.getenv("AI_SERVICE_URL", "http://ai-assistant-service:8000"),
}
HEALTH_TARGETS = {
    "auth-service": ROUTES["auth"], "customer-service": ROUTES["customers"], "account-service": ROUTES["accounts"],
    "transaction-service": ROUTES["transactions"], "notification-service": ROUTES["notifications"],
    "document-service": ROUTES["documents"], "ai-assistant-service": ROUTES["ai"],
}
PUBLIC = {("POST", "/auth/register"), ("POST", "/auth/login")}
SLOW_PREFIXES = {"ai": 90.0, "documents": 60.0, "kyc": 90.0}  # LLM calls, ingestion, KYC document checks

RATE_LIMIT = int(os.getenv("GATEWAY_RATE_LIMIT_PER_MINUTE", "120"))
AUTH_RATE_LIMIT = int(os.getenv("GATEWAY_AUTH_RATE_LIMIT_PER_MINUTE", "20"))
TOKEN_CACHE_SECONDS = 15
INTERNAL_TOKEN = os.getenv("INTERNAL_SERVICE_TOKEN", "")
STRIP_REQUEST = {"host", "content-length", USER_ID_HEADER.lower(), USER_ROLE_HEADER.lower(),
                 USER_EMAIL_HEADER.lower(), INTERNAL_TOKEN_HEADER.lower(), "connection"}
STRIP_RESPONSE = {"content-length", "transfer-encoding", "connection", "content-encoding"}

client: httpx.AsyncClient | None = None
_token_cache: dict[str, tuple[float, dict]] = {}
_windows: dict[str, deque] = defaultdict(deque)
_lock = asyncio.Lock()


@asynccontextmanager
async def lifespan(_app):
    global client
    client = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=3.0))
    yield
    await client.aclose()


app = create_service("api-gateway", require_internal_token=False, lifespan=lifespan)
# replace the default /health with an aggregated one
app.router.routes = [r for r in app.router.routes if getattr(r, "path", None) != "/health"]

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
app.mount("/ui", StaticFiles(directory=STATIC_DIR, html=True), name="ui")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/admin", include_in_schema=False)
def admin_console():
    """ADMIN dashboard (same login; every admin API call is still checked for role=ADMIN by the services)."""
    return FileResponse(os.path.join(STATIC_DIR, "admin.html"))


@app.get("/health")
async def health():
    async def probe(name, base):
        try:
            r = await client.get(f"{base}/health", timeout=3.0)
            body = r.json()
            return name, {"status": body.get("status", "UP" if r.status_code == 200 else "DOWN"),
                          "checks": body.get("checks", {})}
        except Exception:  # noqa: BLE001
            return name, {"status": "DOWN"}

    results = dict(await asyncio.gather(*(probe(n, b) for n, b in HEALTH_TARGETS.items())))
    overall = "UP" if all(v["status"] == "UP" for v in results.values()) else "DEGRADED"
    return JSONResponse({"service": "api-gateway", "status": overall, "services": results},
                        status_code=200)


def _err(status: int, code: str, message: str, headers: dict | None = None) -> JSONResponse:
    resp = JSONResponse(error_body(code, message), status_code=status, headers=headers)
    resp.headers[CORRELATION_HEADER] = correlation_id_var.get()
    return resp


async def _rate_limited(key: str, limit: int) -> int | None:
    now = time.monotonic()
    async with _lock:
        window = _windows[key]
        while window and now - window[0] > 60:
            window.popleft()
        if len(window) >= limit:
            return int(60 - (now - window[0])) + 1
        window.append(now)
    return None


async def _validate(token: str) -> dict | None:
    digest = hashlib.sha256(token.encode()).hexdigest()
    cached = _token_cache.get(digest)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    r = await client.post(f"{ROUTES['auth']}/auth/validate", json={"token": token}, timeout=3.0,
                          headers={CORRELATION_HEADER: correlation_id_var.get(), INTERNAL_TOKEN_HEADER: INTERNAL_TOKEN})
    if r.status_code != 200:
        return None
    claims = r.json()
    ttl = min(TOKEN_CACHE_SECONDS, max(0, claims["exp"] - time.time()))
    _token_cache[digest] = (time.monotonic() + ttl, claims)
    if len(_token_cache) > 10000:
        _token_cache.clear()
    return claims


@app.api_route("/api/{prefix}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@app.api_route("/api/{prefix}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy(prefix: str, request: Request, path: str = ""):
    base = ROUTES.get(prefix)
    # statements are owned by transaction-service: /api/accounts/{id}/statement is routed there
    if prefix == "accounts" and re.fullmatch(r"[^/]+/statement/?", path):
        base = ROUTES["transactions"]
    if not base:
        return _err(404, "ROUTE_NOT_FOUND", f"No service handles /api/{prefix}")
    downstream_path = f"/{prefix}" + (f"/{path}" if path else "")
    if "internal" in downstream_path.lower().split("/") or (prefix == "auth" and path.strip("/") == "validate"):
        return _err(404, "ROUTE_NOT_FOUND", "Not found")

    client_ip = request.client.host if request.client else "unknown"
    headers = {k: v for k, v in request.headers.items() if k.lower() not in STRIP_REQUEST}
    headers[CORRELATION_HEADER] = correlation_id_var.get()
    headers[INTERNAL_TOKEN_HEADER] = INTERNAL_TOKEN

    if (request.method, downstream_path) in PUBLIC:
        retry = await _rate_limited(f"anon:{client_ip}", AUTH_RATE_LIMIT)
        if retry:
            return _err(429, "RATE_LIMITED", "Too many authentication attempts", {"Retry-After": str(retry)})
    else:
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            return _err(401, "UNAUTHORIZED", "Missing bearer token")
        try:
            claims = await _validate(auth[7:].strip())
        except httpx.HTTPError:
            return _err(503, "AUTH_UNAVAILABLE", "Authentication service unavailable")
        if not claims:
            return _err(401, "INVALID_TOKEN", "Token is invalid or expired")
        retry = await _rate_limited(f"user:{claims['user_id']}", RATE_LIMIT)
        if retry:
            return _err(429, "RATE_LIMITED", f"Rate limit of {RATE_LIMIT} requests/minute exceeded",
                        {"Retry-After": str(retry)})
        headers[USER_ID_HEADER] = claims["user_id"]
        headers[USER_ROLE_HEADER] = claims["role"]
        headers[USER_EMAIL_HEADER] = claims.get("email", "")
        headers.pop("authorization", None)

    timeout = SLOW_PREFIXES.get(prefix, 15.0)
    try:
        upstream = await client.request(request.method, f"{base}{downstream_path}", params=request.query_params,
                                        content=await request.body(), headers=headers, timeout=timeout)
    except httpx.TimeoutException:
        return _err(504, "UPSTREAM_TIMEOUT", f"{prefix} service timed out")
    except httpx.HTTPError:
        return _err(503, "UPSTREAM_UNAVAILABLE", f"{prefix} service is unavailable")
    out_headers = {k: v for k, v in upstream.headers.items() if k.lower() not in STRIP_RESPONSE}
    out_headers[CORRELATION_HEADER] = correlation_id_var.get()
    return Response(content=upstream.content, status_code=upstream.status_code, headers=out_headers)

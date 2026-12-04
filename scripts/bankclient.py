"""Tiny dependency-free client for the api-gateway (stdlib only, so scripts run anywhere)."""
import json
import mimetypes
import os
import time
import urllib.error
import urllib.request
import uuid


class ApiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {body}")
        self.status, self.body = status, body


class Gateway:
    def __init__(self, base_url: str | None = None, token: str | None = None):
        self.base = (base_url or os.getenv("GATEWAY_URL", "http://localhost:8080")).rstrip("/")
        self.token = token

    def _req(self, method, path, body=None, headers=None, raw=None, content_type=None, timeout=120):
        hdrs = {"Accept": "application/json", "X-Correlation-ID": f"script-{uuid.uuid4().hex[:12]}"}
        if self.token:
            hdrs["Authorization"] = f"Bearer {self.token}"
        data = None
        if raw is not None:
            data, hdrs["Content-Type"] = raw, content_type
        elif body is not None:
            data, hdrs["Content-Type"] = json.dumps(body).encode(), "application/json"
        hdrs.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=hdrs)
        start = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = resp.read()
                status, resp_headers = resp.status, dict(resp.headers)
        except urllib.error.HTTPError as exc:
            payload, status, resp_headers = exc.read(), exc.code, dict(exc.headers)
        elapsed = round((time.perf_counter() - start) * 1000, 1)
        try:
            parsed = json.loads(payload) if payload else None
        except ValueError:
            parsed = payload
        return status, parsed, {**resp_headers, "_elapsed_ms": elapsed}

    def call(self, method, path, body=None, expect=(200, 201), **kw):
        status, parsed, headers = self._req(method, path, body, **kw)
        if expect and status not in expect:
            raise ApiError(status, parsed)
        return parsed

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.call("POST", path, body, **kw)

    def upload(self, path, file_path):
        boundary = uuid.uuid4().hex
        name = os.path.basename(file_path)
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        with open(file_path, "rb") as fh:
            content = fh.read()
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
                f"Content-Type: {ctype}\r\n\r\n").encode() + content + f"\r\n--{boundary}--\r\n".encode()
        return self.call("POST", path, raw=body, content_type=f"multipart/form-data; boundary={boundary}")

    def login(self, email, password):
        res = self.post("/api/auth/login", {"email": email, "password": password})
        self.token = res["access_token"]
        return res

    def wait_healthy(self, timeout=300):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                status, body, _ = self._req("GET", "/health", timeout=5)
                if status == 200 and body and body.get("status") in ("UP", "DEGRADED"):
                    return body
            except (urllib.error.URLError, OSError):
                pass
            time.sleep(3)
        raise TimeoutError("gateway did not become healthy")

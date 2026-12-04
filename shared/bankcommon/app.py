"""Service factory: every service gets the same middleware, error format and /health."""
from typing import Callable

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from .errors import install_error_handlers
from .logging_setup import setup_logging
from .middleware import install_middleware


def create_service(name: str, version: str = "1.0.0", *, checks: dict[str, Callable[[], bool]] | None = None,
                   require_internal_token: bool = True, lifespan=None) -> FastAPI:
    setup_logging(name)
    app = FastAPI(title=name, version=version, lifespan=lifespan)
    install_error_handlers(app)
    install_middleware(app, require_internal_token=require_internal_token)
    app.state.health_checks = dict(checks or {})

    @app.get("/health", tags=["ops"])
    def health():
        results = {}
        for check_name, fn in app.state.health_checks.items():
            try:
                results[check_name] = "up" if fn() else "down"
            except Exception:  # noqa: BLE001
                results[check_name] = "down"
        ok = all(v == "up" for v in results.values())
        return JSONResponse({"service": name, "version": version, "status": "UP" if ok else "DEGRADED",
                             "checks": results}, status_code=200 if ok else 503)

    return app

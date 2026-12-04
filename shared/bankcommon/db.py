"""Database helper: each service creates an engine for ITS OWN database only."""
import logging
import time

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

log = logging.getLogger("db")


def make_engine(url: str, retries: int = 30) -> Engine:
    engine = create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=10, future=True)
    for attempt in range(1, retries + 1):
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return engine
        except Exception as exc:  # noqa: BLE001
            log.warning("db_not_ready", extra={"attempt": attempt, "error": str(exc)[:200]})
            time.sleep(2)
    raise RuntimeError("database not reachable")


def db_healthy(engine: Engine) -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False

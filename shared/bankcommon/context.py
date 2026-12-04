import uuid
from contextvars import ContextVar

correlation_id_var: ContextVar[str] = ContextVar("correlation_id", default="-")
user_id_var: ContextVar[str] = ContextVar("user_id", default="-")

CORRELATION_HEADER = "X-Correlation-ID"
USER_ID_HEADER = "X-User-Id"
USER_ROLE_HEADER = "X-User-Role"
USER_EMAIL_HEADER = "X-User-Email"
INTERNAL_TOKEN_HEADER = "X-Internal-Token"


def new_correlation_id() -> str:
    return str(uuid.uuid4())


def get_correlation_id() -> str:
    cid = correlation_id_var.get()
    return cid if cid and cid != "-" else new_correlation_id()

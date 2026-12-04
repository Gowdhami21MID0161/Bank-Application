"""Caller identity, as established by the api-gateway after JWT validation."""
from dataclasses import dataclass

from fastapi import Request

from .context import USER_EMAIL_HEADER, USER_ID_HEADER, USER_ROLE_HEADER
from .errors import APIError

ROLE_CUSTOMER = "CUSTOMER"
ROLE_ADMIN = "ADMIN"


@dataclass(frozen=True)
class Identity:
    user_id: str
    role: str
    email: str = ""

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN

    def headers(self) -> dict:
        return {USER_ID_HEADER: self.user_id, USER_ROLE_HEADER: self.role, USER_EMAIL_HEADER: self.email}


def current_identity(request: Request) -> Identity:
    user_id = request.headers.get(USER_ID_HEADER)
    role = request.headers.get(USER_ROLE_HEADER)
    if not user_id or not role:
        raise APIError(401, "UNAUTHORIZED", "Authentication required")
    return Identity(user_id=user_id, role=role, email=request.headers.get(USER_EMAIL_HEADER, ""))


def require_admin(request: Request) -> Identity:
    ident = current_identity(request)
    if not ident.is_admin:
        raise APIError(403, "FORBIDDEN", "This operation requires the ADMIN role")
    return ident

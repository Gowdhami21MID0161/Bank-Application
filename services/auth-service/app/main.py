"""auth-service: registration, login, JWT issue/validation, roles (CUSTOMER, ADMIN).

Data store: its own PostgreSQL database `authdb` (table `users`).
Events: publishes `user.login` (via outbox) consumed by notification-service.
"""
import hashlib
import logging
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, Request
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import Column, DateTime, MetaData, String, Table, select
from sqlalchemy.exc import IntegrityError

from bankcommon.app import create_service
from bankcommon.db import db_healthy, make_engine
from bankcommon.errors import APIError
from bankcommon.events import OutboxRelay, add_to_outbox, outbox_table
from bankcommon.security import ROLE_ADMIN, ROLE_CUSTOMER, Identity, current_identity

log = logging.getLogger("auth-service")

JWT_SECRET = os.environ["JWT_SECRET"]
JWT_ALG = "HS256"
JWT_TTL_MIN = int(os.getenv("JWT_TTL_MINUTES", "60"))
JWT_ISSUER = "bank-auth-service"

metadata = MetaData()
users = Table(
    "users", metadata,
    Column("id", String(36), primary_key=True),
    Column("email", String(255), unique=True, nullable=False, index=True),
    Column("password_hash", String(255), nullable=False),
    Column("full_name", String(200), nullable=False),
    Column("role", String(20), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("last_login_at", DateTime(timezone=True)),
)
outbox = outbox_table(metadata)
engine = make_engine(os.environ["DATABASE_URL"])


def _hash(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(rounds=12)).decode()


def _verify(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except ValueError:
        return False


def _seed_admin():
    """Keep the ADMIN account in step with ADMIN_EMAIL / ADMIN_PASSWORD from the environment (.env).

    - creates it if missing;
    - if the password in .env changed, the stored hash is updated on the next start;
    - if the admin email changed, earlier seeded admin accounts are locked (random password) so only
      the account named in .env can sign in.
    """
    email, password = os.getenv("ADMIN_EMAIL"), os.getenv("ADMIN_PASSWORD")
    if not email or not password:
        log.warning("admin_seed_skipped", extra={"reason": "ADMIN_EMAIL/ADMIN_PASSWORD not set"})
        return
    email = email.strip().lower()
    with engine.begin() as conn:
        row = conn.execute(select(users.c.id, users.c.password_hash, users.c.role)
                           .where(users.c.email == email)).first()
        if not row:
            conn.execute(users.insert().values(id=str(uuid.uuid4()), email=email, password_hash=_hash(password),
                                               full_name="Bank Administrator", role=ROLE_ADMIN,
                                               created_at=datetime.now(timezone.utc)))
            log.info("admin_seeded", extra={"admin_email": email})
        elif row.role != ROLE_ADMIN or not _verify(password, row.password_hash):
            conn.execute(users.update().where(users.c.id == row.id)
                         .values(password_hash=_hash(password), role=ROLE_ADMIN))
            log.info("admin_credentials_updated", extra={"admin_email": email})
        stale = conn.execute(users.update()
                             .where(users.c.role == ROLE_ADMIN, users.c.email != email,
                                    users.c.full_name == "Bank Administrator")
                             .values(password_hash=_hash(uuid.uuid4().hex)))
        if stale.rowcount:
            log.info("old_admin_accounts_locked", extra={"count": stale.rowcount})


@asynccontextmanager
async def lifespan(_app):
    metadata.create_all(engine)
    _seed_admin()
    OutboxRelay(engine, outbox).start()
    yield


app = create_service("auth-service", checks={"database": lambda: db_healthy(engine)}, lifespan=lifespan)


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=2, max_length=200)

    @field_validator("password")
    @classmethod
    def strong(cls, v: str) -> str:
        if not any(c.isdigit() for c in v) or not any(c.isalpha() for c in v):
            raise ValueError("password must contain letters and digits")
        return v


class LoginRequest(BaseModel):
    # Plain string on purpose: login only looks the value up, so the ADMIN username from .env may be
    # any identifier (e.g. without a domain). Registration still requires a valid email.
    email: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class ValidateRequest(BaseModel):
    token: str


def _issue_token(user) -> dict:
    now = datetime.now(timezone.utc)
    claims = {"sub": user["id"], "email": user["email"], "role": user["role"], "iss": JWT_ISSUER,
              "iat": now, "exp": now + timedelta(minutes=JWT_TTL_MIN), "jti": str(uuid.uuid4())}
    return {"access_token": jwt.encode(claims, JWT_SECRET, algorithm=JWT_ALG), "token_type": "Bearer",
            "expires_in": JWT_TTL_MIN * 60, "user": {"id": user["id"], "email": user["email"], "role": user["role"],
                                                       "full_name": user["full_name"]}}


@app.post("/auth/register", status_code=201, tags=["auth"])
def register(body: RegisterRequest):
    user = {"id": str(uuid.uuid4()), "email": body.email.lower(), "password_hash": _hash(body.password),
            "full_name": body.full_name.strip(), "role": ROLE_CUSTOMER, "created_at": datetime.now(timezone.utc)}
    try:
        with engine.begin() as conn:
            conn.execute(users.insert().values(**user))
            add_to_outbox(conn, outbox, "user.registered", {"user_id": user["id"], "full_name": user["full_name"]})
    except IntegrityError:
        raise APIError(409, "EMAIL_ALREADY_REGISTERED", "An account with this email already exists")
    log.info("user_registered", extra={"new_user_id": user["id"]})
    return {"id": user["id"], "email": user["email"], "full_name": user["full_name"], "role": user["role"]}


@app.post("/auth/login", tags=["auth"])
def login(body: LoginRequest, request: Request):
    with engine.begin() as conn:
        user = conn.execute(select(users).where(users.c.email == body.email.strip().lower())).mappings().first()
        if not user or not _verify(body.password, user["password_hash"]):
            log.warning("login_failed", extra={"email_hash": hashlib.sha256(body.email.strip().lower().encode()).hexdigest()[:12]})
            raise APIError(401, "INVALID_CREDENTIALS", "Email or password is incorrect")
        now = datetime.now(timezone.utc)
        conn.execute(users.update().where(users.c.id == user["id"]).values(last_login_at=now))
        add_to_outbox(conn, outbox, "user.login", {"user_id": user["id"], "role": user["role"],
                                                   "at": now.isoformat(),
                                                   "user_agent": request.headers.get("user-agent", "")[:120]})
    log.info("login_succeeded", extra={"login_user_id": user["id"]})
    return _issue_token(user)


@app.post("/auth/validate", tags=["internal"])
def validate(body: ValidateRequest):
    """Called by the api-gateway for every protected request."""
    try:
        claims = jwt.decode(body.token, JWT_SECRET, algorithms=[JWT_ALG], issuer=JWT_ISSUER,
                            options={"require": ["exp", "sub", "role"]})
    except jwt.ExpiredSignatureError:
        raise APIError(401, "TOKEN_EXPIRED", "Token has expired")
    except jwt.InvalidTokenError:
        raise APIError(401, "INVALID_TOKEN", "Token is invalid")
    return {"valid": True, "user_id": claims["sub"], "role": claims["role"], "email": claims.get("email", ""),
            "exp": claims["exp"]}


@app.get("/auth/me", tags=["auth"])
def me(ident: Identity = Depends(current_identity)):
    with engine.connect() as conn:
        user = conn.execute(select(users.c.id, users.c.email, users.c.full_name, users.c.role, users.c.created_at,
                                   users.c.last_login_at).where(users.c.id == ident.user_id)).mappings().first()
    if not user:
        raise APIError(404, "USER_NOT_FOUND", "User not found")
    return dict(user)

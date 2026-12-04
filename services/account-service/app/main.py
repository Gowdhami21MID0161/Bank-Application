"""account-service: open account, view balance, list accounts. Owner of all balances.

Data store: its own PostgreSQL database `accountdb` (tables `accounts`, `ledger_entries`,
`idempotency_keys`). Balance changes happen ONLY here, inside one local ACID
transaction with row locks, which is what makes transfers atomic. transaction-service
calls the /internal endpoints with an idempotency key, so a retried request can
never debit twice.
"""
import logging
import os
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from fastapi import Depends
from pydantic import BaseModel, Field
from sqlalchemy import JSON, Column, DateTime, ForeignKey, MetaData, Numeric, String, Table, or_, select
from sqlalchemy.exc import IntegrityError

from bankcommon.app import create_service
from bankcommon.db import db_healthy, make_engine
from bankcommon.errors import APIError
from bankcommon.http import ServiceClient
from bankcommon.security import Identity, current_identity

log = logging.getLogger("account-service")

metadata = MetaData()
accounts = Table(
    "accounts", metadata,
    Column("id", String(36), primary_key=True),
    Column("account_number", String(12), unique=True, nullable=False, index=True),
    Column("user_id", String(36), nullable=False, index=True),
    Column("customer_id", String(36), nullable=False),
    Column("account_type", String(10), nullable=False),
    Column("currency", String(3), nullable=False, default="INR"),
    Column("balance", Numeric(18, 2), nullable=False, default=0),
    Column("status", String(10), nullable=False, default="ACTIVE"),
    Column("nickname", String(60)),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
ledger = Table(
    "ledger_entries", metadata,
    Column("id", String(36), primary_key=True),
    Column("account_id", String(36), ForeignKey("accounts.id"), nullable=False, index=True),
    Column("idempotency_key", String(120), nullable=False, index=True),
    Column("direction", String(6), nullable=False),  # CREDIT / DEBIT
    Column("amount", Numeric(18, 2), nullable=False),
    Column("balance_after", Numeric(18, 2), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
idem = Table(
    "idempotency_keys", metadata,
    Column("key", String(120), primary_key=True),
    Column("operation", String(20), nullable=False),
    Column("request_fingerprint", String(200), nullable=False),
    Column("result", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

engine = make_engine(os.environ["DATABASE_URL"])
customer_client = ServiceClient("customer-service", os.getenv("CUSTOMER_SERVICE_URL", "http://customer-service:8000"))


@asynccontextmanager
async def lifespan(_app):
    metadata.create_all(engine)
    yield


app = create_service("account-service", checks={"database": lambda: db_healthy(engine)}, lifespan=lifespan)

Money = Field(gt=Decimal("0"), le=Decimal("10000000"), max_digits=18, decimal_places=2)


class OpenAccount(BaseModel):
    account_type: Literal["SAVINGS", "CURRENT"]
    nickname: str | None = Field(default=None, max_length=60)


class PostingIn(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=120)
    direction: Literal["CREDIT", "DEBIT"]
    amount: Decimal = Money
    user_id: str


class TransferIn(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=120)
    from_account: str
    to_account: str
    amount: Decimal = Money
    user_id: str


def _public(row) -> dict:
    d = dict(row)
    d["balance"] = str(d["balance"])
    return d


def _ref_clause(ref: str):
    return or_(accounts.c.id == ref, accounts.c.account_number == ref)


def _load(conn, ref: str, for_update: bool = False):
    q = select(accounts).where(_ref_clause(ref))
    if for_update:
        q = q.with_for_update()
    row = conn.execute(q).mappings().first()
    if not row:
        raise APIError(404, "ACCOUNT_NOT_FOUND", f"Account {ref} not found")
    return row


def _assert_owner(row, ident: Identity):
    if row["user_id"] != ident.user_id and not ident.is_admin:
        log.warning("cross_customer_access_denied", extra={"account_id": row["id"], "caller": ident.user_id})
        raise APIError(403, "FORBIDDEN", "You can only access your own accounts")


def _new_account_number(account_type: str) -> str:
    prefix = "10" if account_type == "SAVINGS" else "11"  # never 2-9: cannot look like an Aadhaar number
    return prefix + "".join(secrets.choice("0123456789") for _ in range(10))


# ---------------------------------------------------------------- public API
@app.post("/accounts", status_code=201, tags=["accounts"])
def open_account(body: OpenAccount, ident: Identity = Depends(current_identity)):
    profile = customer_client.get(f"/internal/customers/by-user/{ident.user_id}").json()  # REST, with timeout
    if profile["kyc_status"] == "REJECTED":
        raise APIError(422, "KYC_REJECTED", "KYC was rejected; an account cannot be opened")
    now = datetime.now(timezone.utc)
    for _ in range(5):
        row = {"id": str(uuid.uuid4()), "account_number": _new_account_number(body.account_type),
               "user_id": ident.user_id, "customer_id": profile["customer_id"], "account_type": body.account_type,
               "currency": "INR", "balance": Decimal("0.00"), "status": "ACTIVE", "nickname": body.nickname,
               "created_at": now, "updated_at": now}
        try:
            with engine.begin() as conn:
                conn.execute(accounts.insert().values(**row))
            log.info("account_opened", extra={"account_id": row["id"], "account_type": body.account_type})
            return _public(row)
        except IntegrityError:
            continue
    raise APIError(500, "ACCOUNT_NUMBER_COLLISION", "Could not allocate an account number")


@app.get("/accounts", tags=["accounts"])
def list_accounts(ident: Identity = Depends(current_identity)):
    with engine.connect() as conn:
        rows = conn.execute(select(accounts).where(accounts.c.user_id == ident.user_id)
                            .order_by(accounts.c.created_at)).mappings().all()
    return [_public(r) for r in rows]


@app.get("/accounts/{ref}", tags=["accounts"])
def get_account(ref: str, ident: Identity = Depends(current_identity)):
    with engine.connect() as conn:
        row = _load(conn, ref)
    _assert_owner(row, ident)
    return _public(row)


def _mask_name(name: str) -> str:
    return " ".join(w[0] + "*" * max(1, len(w) - 1) for w in name.split() if w)


@app.get("/accounts/{account_number}/payee", tags=["accounts"])
def payee_check(account_number: str, ident: Identity = Depends(current_identity)):
    """Confirm-payee before a transfer: does the destination exist, and whose is it (name masked)?
    Returns no balance or other details of someone else's account."""
    if not (account_number.isdigit() and len(account_number) == 12):
        raise APIError(422, "INVALID_ACCOUNT_NUMBER", "An account number has exactly 12 digits")
    with engine.connect() as conn:
        row = conn.execute(select(accounts).where(accounts.c.account_number == account_number)).mappings().first()
    if not row:
        raise APIError(404, "ACCOUNT_NOT_FOUND",
                       f"No account {account_number} exists at Meridian Trust Bank. Check the number with the payee.")
    try:
        holder = customer_client.get(f"/internal/customers/by-user/{row['user_id']}").json()["full_name"]
    except APIError:
        holder = ""
    return {"account_number": row["account_number"], "account_type": row["account_type"], "status": row["status"],
            "holder_name_masked": _mask_name(holder) if holder else "(name unavailable)",
            "is_own_account": row["user_id"] == ident.user_id}


@app.get("/accounts/{ref}/balance", tags=["accounts"])
def get_balance(ref: str, ident: Identity = Depends(current_identity)):
    acc = get_account(ref, ident)
    return {"account_id": acc["id"], "account_number": acc["account_number"], "balance": acc["balance"],
            "currency": acc["currency"], "as_of": datetime.now(timezone.utc).isoformat()}


# ---------------------------------------------------------------- internal API (transaction-service only)
def _replay(conn, key: str, fingerprint: str):
    prev = conn.execute(select(idem).where(idem.c.key == key)).mappings().first()
    if prev is None:
        return None
    if prev["request_fingerprint"] != fingerprint:
        raise APIError(409, "IDEMPOTENCY_KEY_REUSED", "This request ID was already used with different details")
    return {**prev["result"], "replayed": True}


def _entry(conn, account_id: str, key: str, direction: str, amount: Decimal, balance_after: Decimal, now):
    conn.execute(ledger.insert().values(id=str(uuid.uuid4()), account_id=account_id, idempotency_key=key,
                                        direction=direction, amount=amount, balance_after=balance_after,
                                        created_at=now))


@app.post("/internal/accounts/{ref}/postings", tags=["internal"])
def post_entry(ref: str, body: PostingIn):
    """Deposit (CREDIT) or withdrawal (DEBIT) - atomic and idempotent."""
    fingerprint = f"{ref}|{body.direction}|{body.amount}|{body.user_id}"
    try:
        with engine.begin() as conn:
            acc = _load(conn, ref, for_update=True)  # row lock serialises concurrent postings
            replay = _replay(conn, body.idempotency_key, fingerprint)
            if replay:
                return replay
            if acc["user_id"] != body.user_id:
                raise APIError(403, "FORBIDDEN", "You can only deposit to or withdraw from your own accounts")
            if acc["status"] != "ACTIVE":
                raise APIError(422, "ACCOUNT_INACTIVE", "Account is not active")
            balance = Decimal(acc["balance"])
            if body.direction == "DEBIT" and body.amount > balance:
                raise APIError(422, "INSUFFICIENT_FUNDS",
                               f"Insufficient funds: available balance is INR {balance:.2f}, "
                               f"requested INR {body.amount:.2f}",
                               {"available_balance": str(balance), "requested": str(body.amount)})
            new_balance = balance + body.amount if body.direction == "CREDIT" else balance - body.amount
            now = datetime.now(timezone.utc)
            conn.execute(accounts.update().where(accounts.c.id == acc["id"]).values(balance=new_balance, updated_at=now))
            _entry(conn, acc["id"], body.idempotency_key, body.direction, body.amount, new_balance, now)
            result = {"account_id": acc["id"], "account_number": acc["account_number"], "direction": body.direction,
                      "amount": str(body.amount), "balance_after": str(new_balance), "posted_at": now.isoformat()}
            conn.execute(idem.insert().values(key=body.idempotency_key, operation="POSTING",
                                              request_fingerprint=fingerprint, result=result, created_at=now))
    except IntegrityError:  # a concurrent duplicate committed first
        with engine.connect() as conn:
            replay = _replay(conn, body.idempotency_key, fingerprint)
        if replay:
            return replay
        raise
    log.info("posting_applied", extra={"account_id": result["account_id"], "direction": body.direction})
    return {**result, "replayed": False}


@app.post("/internal/transfers", tags=["internal"])
def transfer(body: TransferIn):
    """Debit + credit in ONE database transaction: both balances change or neither does."""
    fingerprint = f"{body.from_account}|{body.to_account}|{body.amount}|{body.user_id}"
    try:
        with engine.begin() as conn:
            src_peek, dst_peek = _load(conn, body.from_account), _load(conn, body.to_account)
            if src_peek["id"] == dst_peek["id"]:
                raise APIError(422, "SAME_ACCOUNT", "Source and destination accounts must differ")
            # lock both rows in a deterministic order to avoid deadlocks
            locked = {}
            for acc_id in sorted([src_peek["id"], dst_peek["id"]]):
                locked[acc_id] = _load(conn, acc_id, for_update=True)
            src, dst = locked[src_peek["id"]], locked[dst_peek["id"]]
            replay = _replay(conn, body.idempotency_key, fingerprint)
            if replay:
                log.info("transfer_replayed", extra={"idempotency_key": body.idempotency_key})
                return replay
            if src["user_id"] != body.user_id:
                raise APIError(403, "FORBIDDEN", "You can only transfer from your own accounts")
            if src["status"] != "ACTIVE" or dst["status"] != "ACTIVE":
                raise APIError(422, "ACCOUNT_INACTIVE", "Both accounts must be active")
            src_bal, dst_bal = Decimal(src["balance"]), Decimal(dst["balance"])
            if body.amount > src_bal:
                raise APIError(422, "INSUFFICIENT_FUNDS",
                               f"Insufficient funds: available balance is INR {src_bal:.2f}, "
                               f"requested INR {body.amount:.2f}",
                               {"available_balance": str(src_bal), "requested": str(body.amount)})
            now = datetime.now(timezone.utc)
            new_src, new_dst = src_bal - body.amount, dst_bal + body.amount
            conn.execute(accounts.update().where(accounts.c.id == src["id"]).values(balance=new_src, updated_at=now))
            conn.execute(accounts.update().where(accounts.c.id == dst["id"]).values(balance=new_dst, updated_at=now))
            _entry(conn, src["id"], body.idempotency_key, "DEBIT", body.amount, new_src, now)
            _entry(conn, dst["id"], body.idempotency_key, "CREDIT", body.amount, new_dst, now)
            result = {"transfer_id": str(uuid.uuid4()), "amount": str(body.amount), "posted_at": now.isoformat(),
                      "from": {"account_id": src["id"], "account_number": src["account_number"],
                               "user_id": src["user_id"], "balance_after": str(new_src)},
                      "to": {"account_id": dst["id"], "account_number": dst["account_number"],
                             "user_id": dst["user_id"], "balance_after": str(new_dst)}}
            conn.execute(idem.insert().values(key=body.idempotency_key, operation="TRANSFER",
                                              request_fingerprint=fingerprint, result=result, created_at=now))
    except IntegrityError:
        with engine.connect() as conn:
            replay = _replay(conn, body.idempotency_key, fingerprint)
        if replay:
            return replay
        raise
    log.info("transfer_applied", extra={"transfer_id": result["transfer_id"]})
    return {**result, "replayed": False}

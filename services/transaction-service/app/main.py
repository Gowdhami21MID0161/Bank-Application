"""transaction-service: deposit, withdraw, transfer, statement. Idempotent transfers.

Data store: its own PostgreSQL database `transactiondb` (tables `transactions`,
`requests`, `outbox`).

Transfer flow (B4 + B6):
 1. Client sends a request_id (body field or Idempotency-Key header).
 2. If (user, request_id) already COMPLETED -> return the stored response (no double debit).
 3. Call account-service /internal/transfers with idempotency key user:request_id. account-service
    debits + credits in one ACID transaction and is itself idempotent on that key, so even a crash
    between steps 3 and 4 followed by a retry cannot double-debit.
 4. In ONE local transaction: record both transaction rows, write `transfer.completed` to the
    outbox, mark the request COMPLETED. The API returns immediately; the outbox relay publishes
    to RabbitMQ asynchronously and notification-service consumes it.
"""
import hashlib
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from fastapi import Depends, Header, Query
from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from sqlalchemy import JSON, Column, DateTime, MetaData, Numeric, String, Table, and_, select
from sqlalchemy.exc import IntegrityError

from bankcommon.app import create_service
from bankcommon.db import db_healthy, make_engine
from bankcommon.errors import APIError
from bankcommon.events import OutboxRelay, add_to_outbox, outbox_table
from bankcommon.http import ServiceClient
from bankcommon.security import Identity, current_identity

log = logging.getLogger("transaction-service")

metadata = MetaData()
transactions = Table(
    "transactions", metadata,
    Column("id", String(36), primary_key=True),
    Column("request_id", String(120), nullable=False, index=True),
    Column("user_id", String(36), nullable=False, index=True),
    Column("account_id", String(36), nullable=False, index=True),
    Column("account_number", String(12), nullable=False),
    Column("txn_type", String(14), nullable=False),  # DEPOSIT / WITHDRAWAL / TRANSFER_OUT / TRANSFER_IN
    Column("amount", Numeric(18, 2), nullable=False),
    Column("balance_after", Numeric(18, 2), nullable=False),
    Column("counterparty_account", String(12)),
    Column("transfer_id", String(36)),
    Column("description", String(140)),
    Column("correlation_id", String(64)),
    Column("created_at", DateTime(timezone=True), nullable=False, index=True),
)
requests_tbl = Table(
    "requests", metadata,
    Column("idempotency_key", String(160), primary_key=True),  # user_id:request_id
    Column("operation", String(12), nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("status", String(12), nullable=False),  # IN_PROGRESS / COMPLETED
    Column("response", JSON),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
outbox = outbox_table(metadata)
engine = make_engine(os.environ["DATABASE_URL"])
accounts_client = ServiceClient("account-service", os.getenv("ACCOUNT_SERVICE_URL", "http://account-service:8000"))
relay = OutboxRelay(engine, outbox)


@asynccontextmanager
async def lifespan(_app):
    metadata.create_all(engine)
    relay.start()
    yield


app = create_service("transaction-service", checks={"database": lambda: db_healthy(engine)}, lifespan=lifespan)

Money = Field(gt=Decimal("0"), le=Decimal("1000000"), max_digits=18, decimal_places=2)


class CashIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    account_id: str = Field(description="Account id or account number")
    amount: Decimal = Money
    description: str | None = Field(default=None, max_length=140)
    request_id: str | None = Field(default=None, min_length=4, max_length=100,
                                   validation_alias=AliasChoices("request_id", "requestId"))


class TransferIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    from_account: str
    to_account: str = Field(description="Destination account number (may belong to another customer)")
    amount: Decimal = Money
    description: str | None = Field(default=None, max_length=140)
    request_id: str | None = Field(default=None, min_length=4, max_length=100,
                                   validation_alias=AliasChoices("request_id", "requestId"),
                                   description="Client-generated idempotency key; or send Idempotency-Key header")


def _fp(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _begin_request(key: str, operation: str, fingerprint: str):
    """Returns a stored response for a completed duplicate, otherwise reserves the key."""
    with engine.begin() as conn:
        row = conn.execute(select(requests_tbl).where(requests_tbl.c.idempotency_key == key)).mappings().first()
        if row:
            if row["fingerprint"] != fingerprint:
                raise APIError(409, "IDEMPOTENCY_KEY_REUSED", "This request_id was already used with different details")
            if row["status"] == "COMPLETED":
                return {**row["response"], "idempotent_replay": True}
            return None  # IN_PROGRESS from a crashed attempt: safe to continue, downstream is idempotent
        try:
            conn.execute(requests_tbl.insert().values(idempotency_key=key, operation=operation, fingerprint=fingerprint,
                                                      status="IN_PROGRESS", created_at=datetime.now(timezone.utc)))
        except IntegrityError:
            raise APIError(409, "REQUEST_IN_PROGRESS", "An identical request is being processed; retry shortly")
    return None


def _abort_request(key: str):
    with engine.begin() as conn:
        conn.execute(requests_tbl.delete().where(and_(requests_tbl.c.idempotency_key == key,
                                                      requests_tbl.c.status == "IN_PROGRESS")))


def _txn_row(**kw) -> dict:
    from bankcommon.context import correlation_id_var
    return {"id": str(uuid.uuid4()), "correlation_id": correlation_id_var.get(),
            "created_at": datetime.now(timezone.utc), **kw}


def _cash(op: str, body: CashIn, ident: Identity, idem_header: str | None):
    request_id = body.request_id or idem_header or str(uuid.uuid4())
    key = f"{ident.user_id}:{request_id}"
    stored = _begin_request(key, op, _fp(op, body.account_id, body.amount))
    if stored:
        return stored
    try:
        res = accounts_client.post(f"/internal/accounts/{body.account_id}/postings", json={
            "idempotency_key": key, "direction": "CREDIT" if op == "DEPOSIT" else "DEBIT",
            "amount": str(body.amount), "user_id": ident.user_id}).json()
    except APIError as exc:
        if exc.status_code < 500:
            _abort_request(key)
        raise
    row = _txn_row(request_id=request_id, user_id=ident.user_id, account_id=res["account_id"],
                   account_number=res["account_number"], txn_type="DEPOSIT" if op == "DEPOSIT" else "WITHDRAWAL",
                   amount=Decimal(res["amount"]), balance_after=Decimal(res["balance_after"]),
                   description=body.description or op.title())
    response = {"transaction_id": row["id"], "request_id": request_id, "type": row["txn_type"],
                "account_number": res["account_number"], "amount": res["amount"],
                "balance_after": res["balance_after"], "created_at": row["created_at"].isoformat()}
    with engine.begin() as conn:
        conn.execute(transactions.insert().values(**row))
        add_to_outbox(conn, outbox, f"transaction.{op.lower()}", {
            "user_id": ident.user_id, "account_number": res["account_number"], "amount": res["amount"],
            "balance_after": res["balance_after"], "transaction_id": row["id"]})
        conn.execute(requests_tbl.update().where(requests_tbl.c.idempotency_key == key)
                     .values(status="COMPLETED", response=response))
    log.info("cash_transaction_recorded", extra={"txn_type": row["txn_type"], "transaction_id": row["id"]})
    return response


@app.post("/transactions/deposit", status_code=201, tags=["transactions"])
def deposit(body: CashIn, ident: Identity = Depends(current_identity),
            idempotency_key: str | None = Header(default=None)):
    return _cash("DEPOSIT", body, ident, idempotency_key)


@app.post("/transactions/withdraw", status_code=201, tags=["transactions"])
def withdraw(body: CashIn, ident: Identity = Depends(current_identity),
             idempotency_key: str | None = Header(default=None)):
    return _cash("WITHDRAWAL", body, ident, idempotency_key)


@app.post("/transactions/transfer", status_code=201, tags=["transactions"])
def transfer(body: TransferIn, ident: Identity = Depends(current_identity),
             idempotency_key: str | None = Header(default=None)):
    request_id = body.request_id or idempotency_key
    if not request_id:
        raise APIError(400, "REQUEST_ID_REQUIRED",
                       "Transfers must carry a request_id (body) or Idempotency-Key header so retries are safe")
    key = f"{ident.user_id}:{request_id}"
    stored = _begin_request(key, "TRANSFER", _fp("TRANSFER", body.from_account, body.to_account, body.amount))
    if stored:
        log.info("transfer_idempotent_replay", extra={"request_id": request_id})
        return stored
    try:
        res = accounts_client.post("/internal/transfers", json={
            "idempotency_key": key, "from_account": body.from_account, "to_account": body.to_account,
            "amount": str(body.amount), "user_id": ident.user_id}).json()
    except APIError as exc:
        if exc.status_code < 500:
            _abort_request(key)  # business rejection: let the client retry with the same id later
        raise
    src, dst = res["from"], res["to"]
    desc = body.description or "Fund transfer"
    out_row = _txn_row(request_id=request_id, user_id=src["user_id"], account_id=src["account_id"],
                       account_number=src["account_number"], txn_type="TRANSFER_OUT", amount=Decimal(res["amount"]),
                       balance_after=Decimal(src["balance_after"]), counterparty_account=dst["account_number"],
                       transfer_id=res["transfer_id"], description=desc)
    in_row = _txn_row(request_id=request_id, user_id=dst["user_id"], account_id=dst["account_id"],
                      account_number=dst["account_number"], txn_type="TRANSFER_IN", amount=Decimal(res["amount"]),
                      balance_after=Decimal(dst["balance_after"]), counterparty_account=src["account_number"],
                      transfer_id=res["transfer_id"], description=desc)
    response = {"transfer_id": res["transfer_id"], "request_id": request_id, "status": "COMPLETED",
                "amount": res["amount"], "from_account": src["account_number"], "to_account": dst["account_number"],
                "from_balance_after": src["balance_after"], "created_at": out_row["created_at"].isoformat(),
                "notification": "queued"}
    with engine.begin() as conn:
        conn.execute(transactions.insert(), [out_row, in_row])
        event = add_to_outbox(conn, outbox, "transfer.completed", {
            "transfer_id": res["transfer_id"], "amount": res["amount"], "currency": "INR",
            "from_user_id": src["user_id"], "from_account": src["account_number"],
            "to_user_id": dst["user_id"], "to_account": dst["account_number"], "description": desc})
        conn.execute(requests_tbl.update().where(requests_tbl.c.idempotency_key == key)
                     .values(status="COMPLETED", response={**response, "event_id": event["event_id"]}))
    log.info("transfer_completed", extra={"transfer_id": res["transfer_id"], "event_id": event["event_id"]})
    return {**response, "event_id": event["event_id"], "idempotent_replay": False}


def _owned_account(account_ref: str, ident: Identity) -> dict:
    # ownership is decided by the service that owns account data (403 propagates unchanged)
    return accounts_client.get(f"/accounts/{account_ref}", headers=ident.headers()).json()


def _serialize(r) -> dict:
    return {"transaction_id": r["id"], "date": r["created_at"].isoformat(), "type": r["txn_type"],
            "description": r["description"], "amount": str(r["amount"]),
            "signed_amount": str(r["amount"] if r["txn_type"] in ("DEPOSIT", "TRANSFER_IN") else -r["amount"]),
            "running_balance": str(r["balance_after"]), "counterparty_account": r["counterparty_account"],
            "transfer_id": r["transfer_id"]}


def _statement(account_id: str, ident: Identity, from_date: date | None, to_date: date | None, limit: int,
               tz_offset: int = 0) -> dict:
    """from/to are calendar days in the customer's local time; tz_offset = minutes east of UTC
    (IST = 330). Without it the days are UTC days."""
    if from_date and to_date and from_date > to_date:
        raise APIError(400, "INVALID_DATE_RANGE", "The From date must be on or before the To date")
    acc = _owned_account(account_id, ident)
    tz = timezone(timedelta(minutes=tz_offset))
    q = select(transactions).where(transactions.c.account_id == acc["id"])
    if from_date:
        q = q.where(transactions.c.created_at >= datetime.combine(from_date, time.min, tzinfo=tz))
    if to_date:
        q = q.where(transactions.c.created_at < datetime.combine(to_date + timedelta(days=1), time.min, tzinfo=tz))
    q = q.order_by(transactions.c.created_at.desc(), transactions.c.id.desc()).limit(limit)
    with engine.connect() as conn:
        rows = conn.execute(q).mappings().all()
    return {"account_id": acc["id"], "account_number": acc["account_number"], "current_balance": acc["balance"],
            "from": from_date, "to": to_date, "order": "newest_first", "count": len(rows),
            "transactions": [_serialize(r) for r in rows]}


@app.get("/accounts/{account_id}/statement", tags=["transactions"])
def account_statement(account_id: str, ident: Identity = Depends(current_identity),
                      from_: date | None = Query(default=None, alias="from", description="YYYY-MM-DD inclusive"),
                      to: date | None = Query(default=None, description="YYYY-MM-DD inclusive"),
                      limit: int = Query(default=100, ge=1, le=500),
                      tz_offset: int = Query(default=0, ge=-840, le=840,
                                             description="customer's UTC offset in minutes (IST = 330)")):
    """Appendix A path: GET /accounts/{id}/statement?from=&to= (routed here by the api-gateway)."""
    return _statement(account_id, ident, from_, to, limit, tz_offset)


@app.get("/transactions/statement", tags=["transactions"])
def statement(account_id: str, ident: Identity = Depends(current_identity),
              from_date: date | None = Query(default=None, description="YYYY-MM-DD inclusive"),
              to_date: date | None = Query(default=None, description="YYYY-MM-DD inclusive"),
              from_: date | None = Query(default=None, alias="from", description="alias of from_date"),
              to: date | None = Query(default=None, description="alias of to_date"),
              limit: int = Query(default=100, ge=1, le=500),
              tz_offset: int = Query(default=0, ge=-840, le=840,
                                     description="customer's UTC offset in minutes (IST = 330)")):
    return _statement(account_id, ident, from_date or from_, to_date or to, limit, tz_offset)


@app.get("/transactions/recent", tags=["transactions"])
def recent(account_id: str, ident: Identity = Depends(current_identity), limit: int = Query(default=5, ge=1, le=20)):
    """Used by ai-assistant-service's get_recent_transactions tool (caller identity is forwarded)."""
    return _statement(account_id, ident, None, None, limit)

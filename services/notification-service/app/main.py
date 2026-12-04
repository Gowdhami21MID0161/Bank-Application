"""notification-service: consumes domain events and records notifications.

Data store: its own PostgreSQL database `notificationdb` (table `notifications`).
Consumes from RabbitMQ queue `notification-service.events` bound to:
  transfer.completed, user.login, user.registered, transaction.*, kyc.*
Handlers are idempotent (unique (event_id, user_id)), so redelivery never duplicates.
Each notification has a read state (read_at) -> unread badge count in the UI.
"""
import logging
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import Depends, Query
from sqlalchemy import JSON, Column, DateTime, MetaData, String, Table, UniqueConstraint, func, select, text
from sqlalchemy.exc import IntegrityError

from bankcommon.app import create_service
from bankcommon.context import correlation_id_var
from bankcommon.db import db_healthy, make_engine
from bankcommon.errors import APIError
from bankcommon.events import EventConsumer
from bankcommon.security import Identity, current_identity

log = logging.getLogger("notification-service")

metadata = MetaData()
notifications = Table(
    "notifications", metadata,
    Column("id", String(36), primary_key=True),
    Column("event_id", String(36), nullable=False),
    Column("event_type", String(64), nullable=False),
    Column("user_id", String(36), nullable=False, index=True),
    Column("channel", String(10), nullable=False),
    Column("title", String(120), nullable=False),
    Column("message", String(500), nullable=False),
    Column("status", String(12), nullable=False),
    Column("correlation_id", String(64)),
    Column("payload", JSON),
    Column("event_time", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("read_at", DateTime(timezone=True)),
    UniqueConstraint("event_id", "user_id", name="uq_event_user"),
)
engine = make_engine(os.environ["DATABASE_URL"])


def _mask(acct: str | None) -> str:
    return f"XXXXXXXX{acct[-4:]}" if acct else "-"


def _render(event: dict) -> list[dict]:
    p, et = event.get("payload", {}), event.get("event_type")
    if et == "transfer.completed":
        return [
            {"user_id": p["from_user_id"], "title": "Transfer sent",
             "message": f"INR {p['amount']} sent from {_mask(p['from_account'])} to {_mask(p['to_account'])}. "
                        f"Ref {p['transfer_id'][:8]}."},
            {"user_id": p["to_user_id"], "title": "Money received",
             "message": f"INR {p['amount']} received in {_mask(p['to_account'])} from {_mask(p['from_account'])}. "
                        f"Ref {p['transfer_id'][:8]}."},
        ]
    if et == "user.login":
        return [{"user_id": p["user_id"], "title": "New login",
                 "message": f"A new login to your account was recorded at {p.get('at', '')[:19]} UTC. "
                            "If this was not you, contact the bank."}]
    if et == "user.registered":
        return [{"user_id": p["user_id"], "title": "Welcome",
                 "message": "Your online banking registration is complete."}]
    if et in ("transaction.deposit", "transaction.withdrawal"):
        verb = "credited to" if et.endswith("deposit") else "debited from"
        return [{"user_id": p["user_id"], "title": "Account " + ("credited" if verb.startswith("cred") else "debited"),
                 "message": f"INR {p['amount']} {verb} {_mask(p['account_number'])}. "
                            f"Available balance INR {p['balance_after']}."}]
    if et == "kyc.submitted":
        return [{"user_id": p["user_id"], "title": "KYC submitted",
                 "message": f"Your {p.get('id_type', 'KYC')} document was received and is waiting for review by the bank."}]
    if et == "kyc.approved":
        return [{"user_id": p["user_id"], "title": "KYC approved",
                 "message": "Your KYC is verified. Thank you - no further action is needed."}]
    if et == "kyc.rejected":
        note = f" Reason: {p['note']}" if p.get("note") else ""
        return [{"user_id": p["user_id"], "title": "KYC needs attention",
                 "message": "Your KYC could not be approved. Please submit a clear, matching document." + note}]
    return []


def handle(event: dict) -> None:
    items = _render(event)
    now = datetime.now(timezone.utc)
    for item in items:
        # one transaction per recipient -> a duplicate for one does not block the other
        try:
            with engine.begin() as conn:
                conn.execute(notifications.insert().values(
                    id=str(uuid.uuid4()), event_id=event["event_id"], event_type=event["event_type"],
                    user_id=item["user_id"], channel="IN_APP", title=item["title"], message=item["message"],
                    status="RECORDED", correlation_id=event.get("correlation_id"), payload=event.get("payload"),
                    event_time=event.get("occurred_at"), created_at=now))
            log.info("notification_recorded", extra={"event_type": event["event_type"], "event_id": event["event_id"],
                                                     "recipient": item["user_id"]})
        except IntegrityError:
            log.info("duplicate_event_ignored", extra={"event_id": event["event_id"]})


consumer = EventConsumer("notification-service.events",
                         ["transfer.completed", "user.login", "user.registered", "transaction.*", "kyc.*"], handle)


@asynccontextmanager
async def lifespan(_app):
    metadata.create_all(engine)
    with engine.begin() as conn:  # additive migration for databases created before read tracking existed
        conn.execute(text("ALTER TABLE notifications ADD COLUMN IF NOT EXISTS read_at TIMESTAMPTZ"))
    consumer.start()
    yield


app = create_service("notification-service",
                     checks={"database": lambda: db_healthy(engine), "broker_consumer": lambda: consumer.connected},
                     lifespan=lifespan)


def _out(row) -> dict:
    d = dict(row)
    d["is_read"] = d["read_at"] is not None
    return d


@app.get("/notifications", tags=["notifications"])
def my_notifications(ident: Identity = Depends(current_identity), event_type: str | None = None,
                     unread_only: bool = False, limit: int = Query(default=50, ge=1, le=200)):
    q = select(notifications).where(notifications.c.user_id == ident.user_id)
    if event_type:
        q = q.where(notifications.c.event_type == event_type)
    if unread_only:
        q = q.where(notifications.c.read_at.is_(None))
    with engine.connect() as conn:
        rows = conn.execute(q.order_by(notifications.c.created_at.desc()).limit(limit)).mappings().all()
    return [_out(r) for r in rows]


@app.get("/notifications/unread-count", tags=["notifications"])
def unread_count(ident: Identity = Depends(current_identity)):
    """Badge number on the bell icon."""
    with engine.connect() as conn:
        n = conn.execute(select(func.count()).select_from(notifications).where(
            notifications.c.user_id == ident.user_id, notifications.c.read_at.is_(None))).scalar_one()
    return {"unread": n}


@app.post("/notifications/read-all", tags=["notifications"])
def mark_all_read(ident: Identity = Depends(current_identity)):
    with engine.begin() as conn:
        res = conn.execute(notifications.update().where(
            notifications.c.user_id == ident.user_id, notifications.c.read_at.is_(None))
            .values(read_at=datetime.now(timezone.utc)))
    return {"marked_read": res.rowcount, "unread": 0}


@app.post("/notifications/{notification_id}/read", tags=["notifications"])
def mark_read(notification_id: str, ident: Identity = Depends(current_identity)):
    with engine.begin() as conn:
        row = conn.execute(select(notifications).where(notifications.c.id == notification_id)).mappings().first()
        if not row:
            raise APIError(404, "NOTIFICATION_NOT_FOUND", "Notification not found")
        if row["user_id"] != ident.user_id:
            raise APIError(403, "FORBIDDEN", "You can only update your own notifications")
        if row["read_at"] is None:
            conn.execute(notifications.update().where(notifications.c.id == notification_id)
                         .values(read_at=datetime.now(timezone.utc)))
    return unread_count(ident)


@app.get("/notifications/admin", tags=["admin"])
def all_notifications(ident: Identity = Depends(current_identity), user_id: str | None = None,
                      limit: int = Query(default=100, ge=1, le=500)):
    if not ident.is_admin:
        raise APIError(403, "FORBIDDEN", "ADMIN role required")
    q = select(notifications)
    if user_id:
        q = q.where(notifications.c.user_id == user_id)
    with engine.connect() as conn:
        rows = conn.execute(q.order_by(notifications.c.created_at.desc()).limit(limit)).mappings().all()
        stats = conn.execute(select(notifications.c.event_type, func.count()).group_by(notifications.c.event_type)).all()
    return {"counts": {k: v for k, v in stats}, "items": [_out(r) for r in rows]}

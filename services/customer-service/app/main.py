"""customer-service: customer profile and KYC.

Data store: its own PostgreSQL database `customerdb` (tables `customers`, `kyc_submissions`, `outbox`).

KYC flow
  1. Customer submits ID type + ID number + document (PDF / DOCX / TXT / JPG / PNG, max 2 MB).
  2. customer-service asks ai-assistant-service (/internal/kyc/assess) to run the document checks:
     ID pattern/checksum, document-type keywords, ID number / name / date of birth on the document.
     Rules decide APPROVE / REVIEW / REJECT; Azure OpenAI only writes the explanation for the reviewer.
  3. Customer status -> SUBMITTED; ADMIN reviews in the admin console.
  4. ADMIN can APPROVE only when every automated check passed; otherwise only REJECT (customer resubmits).
  Events (outbox -> RabbitMQ): kyc.submitted, kyc.approved, kyc.rejected -> notification-service.
The full ID number is never stored: only the masked value (last 4 digits) and the check results.
"""
import base64
import logging
import os
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from typing import Literal

import httpx
from fastapi import Depends, File, Form, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import JSON, Column, Date, DateTime, Integer, LargeBinary, MetaData, String, Table, Text, select
from sqlalchemy.exc import IntegrityError

from bankcommon.app import create_service
from bankcommon.db import db_healthy, make_engine
from bankcommon.errors import APIError
from bankcommon.events import OutboxRelay, add_to_outbox, outbox_table
from bankcommon.http import ServiceClient
from bankcommon.security import Identity, current_identity, require_admin

log = logging.getLogger("customer-service")

metadata = MetaData()
customers = Table(
    "customers", metadata,
    Column("id", String(36), primary_key=True),
    Column("user_id", String(36), unique=True, nullable=False, index=True),
    Column("full_name", String(200), nullable=False),
    Column("email", String(255), nullable=False),
    Column("phone", String(20), nullable=False),
    Column("date_of_birth", Date, nullable=False),
    Column("address", String(500), nullable=False),
    Column("kyc_status", String(20), nullable=False),   # PENDING / SUBMITTED / VERIFIED / REJECTED
    Column("kyc_updated_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
kyc_submissions = Table(
    "kyc_submissions", metadata,
    Column("id", String(36), primary_key=True),
    Column("customer_id", String(36), nullable=False, index=True),
    Column("user_id", String(36), nullable=False, index=True),
    Column("id_type", String(20), nullable=False),
    Column("id_number_masked", String(30), nullable=False),
    Column("document_name", String(200), nullable=False),
    Column("content_type", String(100), nullable=False),
    Column("size_bytes", Integer, nullable=False),
    Column("document", LargeBinary, nullable=False),
    Column("status", String(12), nullable=False),            # SUBMITTED / APPROVED / REJECTED / SUPERSEDED
    Column("ai_recommendation", String(10), nullable=False),  # APPROVE / REVIEW / REJECT
    Column("ai_checks", JSON, nullable=False),
    Column("ai_summary", Text, nullable=False),
    Column("ai_model_called", String(5), nullable=False),
    Column("reviewer_id", String(36)),
    Column("review_note", String(500)),
    Column("submitted_at", DateTime(timezone=True), nullable=False),
    Column("reviewed_at", DateTime(timezone=True)),
)
outbox = outbox_table(metadata)
engine = make_engine(os.environ["DATABASE_URL"])
ai_client = ServiceClient("ai-assistant-service", os.getenv("AI_SERVICE_URL", "http://ai-assistant-service:8000"),
                          timeout=httpx.Timeout(60.0, connect=3.0))

ID_TYPES = Literal["PAN", "AADHAAR", "PASSPORT", "VOTER_ID", "DRIVING_LICENCE"]
ALLOWED_EXT = {"pdf": "application/pdf", "txt": "text/plain", "png": "image/png", "jpg": "image/jpeg",
               "jpeg": "image/jpeg",
               "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
MAX_DOC_BYTES = 2 * 1024 * 1024


@asynccontextmanager
async def lifespan(_app):
    metadata.create_all(engine)
    OutboxRelay(engine, outbox).start()
    yield


app = create_service("customer-service", checks={"database": lambda: db_healthy(engine)}, lifespan=lifespan)


def _check_age(v: date) -> date:
    today = date.today()
    age = today.year - v.year - ((today.month, today.day) < (v.month, v.day))
    if age < 18 or age > 120:
        raise ValueError("customer must be 18 or older")
    return v


class ProfileIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=200)
    phone: str = Field(pattern=r"^\+?[0-9]{10,15}$")
    date_of_birth: date
    address: str = Field(min_length=5, max_length=500)

    @field_validator("date_of_birth")
    @classmethod
    def adult(cls, v: date) -> date:
        return _check_age(v)


class ProfileUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=200)
    phone: str | None = Field(default=None, pattern=r"^\+?[0-9]{10,15}$")
    date_of_birth: date | None = None
    address: str | None = Field(default=None, min_length=5, max_length=500)

    @field_validator("date_of_birth")
    @classmethod
    def adult(cls, v: date | None) -> date | None:
        return _check_age(v) if v else v


class KycUpdate(BaseModel):
    kyc_status: Literal["PENDING", "VERIFIED", "REJECTED"]


class KycDecision(BaseModel):
    decision: Literal["APPROVE", "REJECT"]
    note: str | None = Field(default=None, max_length=500)


def _out(row) -> dict:
    d = dict(row)
    phone = d.pop("phone")
    d["phone_masked"] = "XXXXXX" + phone[-4:]
    d["phone_last4"] = phone[-4:]
    return d


def _sub_out(row, admin: bool = False) -> dict:
    d = {k: v for k, v in dict(row).items() if k != "document"}
    d["ai_model_called"] = d["ai_model_called"] == "true"
    d["can_approve"] = d["status"] == "SUBMITTED" and d["ai_recommendation"] == "APPROVE"
    if not admin:  # the customer sees which checks failed, not the internal reviewer fields
        d.pop("reviewer_id", None)
    return d


def _by_user(user_id: str):
    with engine.connect() as conn:
        return conn.execute(select(customers).where(customers.c.user_id == user_id)).mappings().first()


def _latest_submission(conn, customer_id: str):
    return conn.execute(select(kyc_submissions).where(kyc_submissions.c.customer_id == customer_id)
                        .order_by(kyc_submissions.c.submitted_at.desc()).limit(1)).mappings().first()


# ---------------------------------------------------------------- profile
@app.post("/customers", status_code=201, tags=["customers"])
def create_profile(body: ProfileIn, ident: Identity = Depends(current_identity)):
    now = datetime.now(timezone.utc)
    row = {"id": str(uuid.uuid4()), "user_id": ident.user_id, "full_name": body.full_name, "email": ident.email,
           "phone": body.phone, "date_of_birth": body.date_of_birth, "address": body.address,
           "kyc_status": "PENDING", "created_at": now, "updated_at": now}
    try:
        with engine.begin() as conn:
            conn.execute(customers.insert().values(**row))
    except IntegrityError:
        raise APIError(409, "PROFILE_EXISTS", "A customer profile already exists for this user")
    log.info("customer_created", extra={"customer_id": row["id"]})
    return _out(row)


@app.get("/customers/me", tags=["customers"])
def my_profile(ident: Identity = Depends(current_identity)):
    row = _by_user(ident.user_id)
    if not row:
        raise APIError(404, "PROFILE_NOT_FOUND", "No customer profile yet. Create one with POST /api/customers")
    return _out(row)


@app.put("/customers/me", tags=["customers"])
def update_profile(body: ProfileUpdate, ident: Identity = Depends(current_identity)):
    """Update personal details. Changing name or date of birth after KYC resets KYC to PENDING
    (the verified document no longer matches the profile)."""
    current = _by_user(ident.user_id)
    if not current:
        raise APIError(404, "PROFILE_NOT_FOUND", "No customer profile yet")
    changes = {k: v for k, v in body.model_dump().items() if v is not None and v != current[k]}
    if not changes:
        raise APIError(400, "NO_CHANGES", "Nothing to update")
    now = datetime.now(timezone.utc)
    kyc_reset = current["kyc_status"] in ("VERIFIED", "SUBMITTED") and bool({"full_name", "date_of_birth"} & set(changes))
    if kyc_reset:
        changes.update(kyc_status="PENDING", kyc_updated_at=now)
    with engine.begin() as conn:
        conn.execute(customers.update().where(customers.c.user_id == ident.user_id).values(**changes, updated_at=now))
    log.info("profile_updated", extra={"fields": sorted(k for k in changes if not k.startswith("kyc")),
                                       "kyc_reset": kyc_reset})
    return {**_out(_by_user(ident.user_id)), "kyc_reset": kyc_reset}


@app.get("/customers", tags=["admin"])
def list_customers(_: Identity = Depends(require_admin), kyc_status: str | None = Query(default=None)):
    q = select(customers).order_by(customers.c.created_at.desc())
    if kyc_status:
        q = q.where(customers.c.kyc_status == kyc_status)
    with engine.connect() as conn:
        return [_out(r) for r in conn.execute(q).mappings().all()]


@app.get("/customers/{customer_id}", tags=["customers"])
def get_customer(customer_id: str, ident: Identity = Depends(current_identity)):
    with engine.connect() as conn:
        row = conn.execute(select(customers).where(customers.c.id == customer_id)).mappings().first()
    if not row:
        raise APIError(404, "CUSTOMER_NOT_FOUND", "Customer not found")
    if row["user_id"] != ident.user_id and not ident.is_admin:
        raise APIError(403, "FORBIDDEN", "You can only access your own customer profile")
    return _out(row)


@app.patch("/customers/{customer_id}/kyc", tags=["admin"])
def set_kyc(customer_id: str, body: KycUpdate, admin: Identity = Depends(require_admin)):
    """Legacy direct status change. VERIFIED is only allowed when the latest submission passed every check."""
    with engine.begin() as conn:
        if body.kyc_status == "VERIFIED":
            sub = _latest_submission(conn, customer_id)
            if not sub or sub["ai_recommendation"] != "APPROVE":
                raise APIError(409, "KYC_CHECKS_NOT_PASSED",
                               "KYC can be verified only after a submitted document passes every automated check")
        res = conn.execute(customers.update().where(customers.c.id == customer_id).values(
            kyc_status=body.kyc_status, kyc_updated_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc)))
    if res.rowcount == 0:
        raise APIError(404, "CUSTOMER_NOT_FOUND", "Customer not found")
    log.info("kyc_updated", extra={"customer_id": customer_id, "kyc_status": body.kyc_status, "by": admin.user_id})
    with engine.connect() as conn:
        return _out(conn.execute(select(customers).where(customers.c.id == customer_id)).mappings().first())


# ---------------------------------------------------------------- KYC (customer)
@app.post("/kyc/me", status_code=201, tags=["kyc"])
async def submit_kyc(id_type: ID_TYPES = Form(...), id_number: str = Form(..., min_length=4, max_length=30),
                     document: UploadFile = File(...), ident: Identity = Depends(current_identity)):
    profile = _by_user(ident.user_id)
    if not profile:
        raise APIError(404, "PROFILE_NOT_FOUND", "Create your customer profile before submitting KYC")
    if profile["kyc_status"] == "VERIFIED":
        raise APIError(409, "KYC_ALREADY_VERIFIED", "Your KYC is already verified")
    name = os.path.basename(document.filename or "")
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    if ext not in ALLOWED_EXT:
        raise APIError(415, "UNSUPPORTED_DOCUMENT", "Upload a PDF, DOCX, TXT, JPG or PNG file")
    data = await document.read()
    if not data:
        raise APIError(400, "EMPTY_DOCUMENT", "The uploaded file is empty")
    if len(data) > MAX_DOC_BYTES:
        raise APIError(413, "DOCUMENT_TOO_LARGE", "The document must be 2 MB or smaller")

    try:
        assessment = ai_client.post("/internal/kyc/assess", json={
            "id_type": id_type, "id_number": id_number, "full_name": profile["full_name"],
            "date_of_birth": profile["date_of_birth"].isoformat(), "filename": name,
            "content_b64": base64.b64encode(data).decode(), "user_id": ident.user_id}).json()
    except APIError as exc:  # the AI check is decision support - fall back to manual review
        log.warning("kyc_ai_check_unavailable", extra={"error": exc.message[:120]})
        digits = "".join(ch for ch in id_number if ch.isalnum())
        assessment = {"recommendation": "REVIEW", "id_number_masked": "X" * max(0, len(digits) - 4) + digits[-4:],
                      "checks": [{"name": "automated_checks", "passed": None, "mandatory": True,
                                  "detail": "automated document check unavailable - manual review required"}],
                      "summary": "Automated checks could not run. Review the document manually; approval stays "
                                 "blocked until the checks run successfully (resubmit).", "model_called": False}
    now = datetime.now(timezone.utc)
    sub = {"id": str(uuid.uuid4()), "customer_id": profile["id"], "user_id": ident.user_id, "id_type": id_type,
           "id_number_masked": assessment["id_number_masked"], "document_name": name,
           "content_type": ALLOWED_EXT[ext], "size_bytes": len(data), "document": data, "status": "SUBMITTED",
           "ai_recommendation": assessment["recommendation"], "ai_checks": assessment["checks"],
           "ai_summary": assessment["summary"], "ai_model_called": str(bool(assessment.get("model_called"))).lower(),
           "submitted_at": now}
    with engine.begin() as conn:
        # a resubmission replaces any earlier submission still waiting for review
        conn.execute(kyc_submissions.update().where(kyc_submissions.c.customer_id == profile["id"],
                                                    kyc_submissions.c.status == "SUBMITTED")
                     .values(status="SUPERSEDED", review_note="Replaced by a newer submission", reviewed_at=now))
        conn.execute(kyc_submissions.insert().values(**sub))
        conn.execute(customers.update().where(customers.c.id == profile["id"])
                     .values(kyc_status="SUBMITTED", kyc_updated_at=now, updated_at=now))
        add_to_outbox(conn, outbox, "kyc.submitted", {"user_id": ident.user_id, "customer_id": profile["id"],
                                                      "submission_id": sub["id"], "id_type": id_type,
                                                      "ai_recommendation": sub["ai_recommendation"]})
    log.info("kyc_submitted", extra={"submission_id": sub["id"], "id_type": id_type,
                                     "ai_recommendation": sub["ai_recommendation"]})
    return _sub_out(sub)


@app.get("/kyc/me", tags=["kyc"])
def my_kyc(ident: Identity = Depends(current_identity)):
    profile = _by_user(ident.user_id)
    if not profile:
        raise APIError(404, "PROFILE_NOT_FOUND", "No customer profile yet")
    with engine.connect() as conn:
        sub = _latest_submission(conn, profile["id"])
    return {"kyc_status": profile["kyc_status"], "kyc_updated_at": profile["kyc_updated_at"],
            "latest_submission": _sub_out(sub) if sub else None}


# ---------------------------------------------------------------- KYC (admin review)
@app.get("/kyc/submissions", tags=["kyc-admin"])
def list_submissions(_: Identity = Depends(require_admin), status: str | None = None,
                     limit: int = Query(default=100, ge=1, le=500)):
    q = (select(kyc_submissions, customers.c.full_name, customers.c.email, customers.c.date_of_birth)
         .join(customers, customers.c.id == kyc_submissions.c.customer_id))
    if status:
        q = q.where(kyc_submissions.c.status == status)
    with engine.connect() as conn:
        rows = conn.execute(q.order_by(kyc_submissions.c.submitted_at.desc()).limit(limit)).mappings().all()
    return [_sub_out(r, admin=True) for r in rows]


@app.get("/kyc/submissions/{submission_id}/document", tags=["kyc-admin"])
def submission_document(submission_id: str, _: Identity = Depends(require_admin)):
    with engine.connect() as conn:
        row = conn.execute(select(kyc_submissions).where(kyc_submissions.c.id == submission_id)).mappings().first()
    if not row:
        raise APIError(404, "SUBMISSION_NOT_FOUND", "KYC submission not found")
    return Response(row["document"], media_type=row["content_type"],
                    headers={"Content-Disposition": f'inline; filename="{row["document_name"]}"',
                             "Cache-Control": "no-store"})


@app.post("/kyc/submissions/{submission_id}/decision", tags=["kyc-admin"])
def decide(submission_id: str, body: KycDecision, admin: Identity = Depends(require_admin)):
    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        sub = conn.execute(select(kyc_submissions).where(kyc_submissions.c.id == submission_id)
                           .with_for_update()).mappings().first()
        if not sub:
            raise APIError(404, "SUBMISSION_NOT_FOUND", "KYC submission not found")
        if sub["status"] != "SUBMITTED":
            raise APIError(409, "ALREADY_DECIDED", f"This submission was already {sub['status'].lower()}")
        if body.decision == "APPROVE" and sub["ai_recommendation"] != "APPROVE":
            failed = [c["name"] for c in sub["ai_checks"] if not c.get("passed")]
            raise APIError(409, "KYC_CHECKS_NOT_PASSED",
                           "KYC can be approved only when the document matches the profile and every automated "
                           f"check passed. Failed or unchecked: {', '.join(failed) or 'none'}. Reject and ask the "
                           "customer to resubmit.", {"failed_checks": failed})
        if body.decision == "REJECT" and not (body.note and len(body.note.strip()) >= 5):
            raise APIError(422, "NOTE_REQUIRED", "Give the customer a reason when rejecting (at least 5 characters)")
        status = "APPROVED" if body.decision == "APPROVE" else "REJECTED"
        conn.execute(kyc_submissions.update().where(kyc_submissions.c.id == submission_id).values(
            status=status, reviewer_id=admin.user_id, review_note=body.note, reviewed_at=now))
        conn.execute(customers.update().where(customers.c.id == sub["customer_id"]).values(
            kyc_status="VERIFIED" if status == "APPROVED" else "REJECTED", kyc_updated_at=now, updated_at=now))
        add_to_outbox(conn, outbox, "kyc.approved" if status == "APPROVED" else "kyc.rejected",
                      {"user_id": sub["user_id"], "customer_id": sub["customer_id"], "submission_id": submission_id,
                       "note": body.note or ""})
    log.info("kyc_decided", extra={"submission_id": submission_id, "decision": status, "by": admin.user_id})
    with engine.connect() as conn:
        row = conn.execute(select(kyc_submissions).where(kyc_submissions.c.id == submission_id)).mappings().first()
    return _sub_out(row, admin=True)


@app.get("/internal/customers/by-user/{user_id}", tags=["internal"])
def internal_by_user(user_id: str):
    """Used by account-service before opening an account and for the payee name check."""
    row = _by_user(user_id)
    if not row:
        raise APIError(404, "PROFILE_NOT_FOUND", "Create a customer profile before opening an account")
    return {"customer_id": row["id"], "user_id": row["user_id"], "full_name": row["full_name"],
            "kyc_status": row["kyc_status"]}

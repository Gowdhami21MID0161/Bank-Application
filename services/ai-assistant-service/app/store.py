"""ai-assistant-service's own relational store (PostgreSQL `aidb`): audit log, escalations,
ingestion state. Nothing here ever contains unmasked PII - only masked text is written."""
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import (JSON, Boolean, Column, DateTime, Float, Integer, MetaData, String, Table, Text, func, select)

from bankcommon.db import make_engine

from .config import settings

metadata = MetaData()

audit_log = Table(
    "ai_audit_log", metadata,
    Column("id", String(36), primary_key=True),
    Column("timestamp", DateTime(timezone=True), nullable=False, index=True),
    Column("user_id", String(36), nullable=False, index=True),
    Column("correlation_id", String(64), index=True),
    Column("intent", String(32)),
    Column("prompt_template", String(64)),
    Column("prompt_template_version", String(32)),
    Column("model_deployment", String(64)),
    Column("embedding_deployment", String(64)),
    Column("prompt_tokens", Integer, default=0),
    Column("completion_tokens", Integer, default=0),
    Column("total_tokens", Integer, default=0),
    Column("embedding_tokens", Integer, default=0),
    Column("estimated_cost_usd", Float, default=0),
    Column("retrieved_sources", JSON),
    Column("guardrail_outcome", String(32), nullable=False, index=True),
    Column("guardrail_details", JSON),
    Column("masked_question", Text),
    Column("response_preview", Text),
    Column("tool_calls", JSON),
    Column("parameters", JSON),
    Column("confidence", Float),
    Column("escalated", Boolean, default=False),
    Column("latency_ms", Float),
)

escalations = Table(
    "ai_escalations", metadata,
    Column("id", String(36), primary_key=True),
    Column("reference", String(16), unique=True, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("user_id", String(36), nullable=False, index=True),
    Column("correlation_id", String(64)),
    Column("reason", String(32), nullable=False),
    Column("masked_question", Text),
    Column("status", String(12), nullable=False, default="OPEN"),
)

ingested_documents = Table(
    "ingested_documents", metadata,
    Column("collection", String(64), primary_key=True),
    Column("blob_path", String(300), primary_key=True),
    Column("document_name", String(200), nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("etag", String(80)),
    Column("chunk_count", Integer, nullable=False),
    Column("pages", Integer),
    Column("chunk_size", Integer),
    Column("chunk_overlap", Integer),
    Column("upload_date", String(40)),
    Column("ingested_at", DateTime(timezone=True), nullable=False),
)

ingestion_runs = Table(
    "ingestion_runs", metadata,
    Column("id", String(36), primary_key=True),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True)),
    Column("trigger", String(32)),
    Column("collection", String(64)),
    Column("parameters", JSON),
    Column("report", JSON),
)

engine = make_engine(settings.database_url)


def init() -> None:
    metadata.create_all(engine)


def write_audit(**row) -> str:
    row.setdefault("id", str(uuid.uuid4()))
    row.setdefault("timestamp", datetime.now(timezone.utc))
    for text_field in ("masked_question", "response_preview"):
        if row.get(text_field):
            row[text_field] = row[text_field][:1500]
    with engine.begin() as conn:
        conn.execute(audit_log.insert().values(**row))
    return row["id"]


def create_escalation(user_id: str, correlation_id: str, reason: str, masked_question: str) -> str:
    ref = "ESC-" + uuid.uuid4().hex[:8].upper()
    with engine.begin() as conn:
        conn.execute(escalations.insert().values(id=str(uuid.uuid4()), reference=ref, created_at=datetime.now(timezone.utc),
                                                 user_id=user_id, correlation_id=correlation_id, reason=reason,
                                                 masked_question=masked_question[:1500], status="OPEN"))
    return ref


def list_audit(limit: int = 50, outcome: str | None = None, user_id: str | None = None) -> list[dict]:
    q = select(audit_log).order_by(audit_log.c.timestamp.desc()).limit(limit)
    if outcome:
        q = q.where(audit_log.c.guardrail_outcome == outcome)
    if user_id:
        q = q.where(audit_log.c.user_id == user_id)
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(q).mappings().all()]


def list_escalations(limit: int = 50) -> list[dict]:
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(escalations).order_by(escalations.c.created_at.desc())
                                              .limit(limit)).mappings().all()]


def usage_summary(days: int = 30) -> dict:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    cols = [audit_log.c.intent, func.count().label("requests"),
            func.coalesce(func.sum(audit_log.c.prompt_tokens), 0).label("prompt_tokens"),
            func.coalesce(func.sum(audit_log.c.completion_tokens), 0).label("completion_tokens"),
            func.coalesce(func.sum(audit_log.c.total_tokens), 0).label("total_tokens"),
            func.coalesce(func.sum(audit_log.c.embedding_tokens), 0).label("embedding_tokens"),
            func.coalesce(func.sum(audit_log.c.estimated_cost_usd), 0).label("cost_usd"),
            func.avg(audit_log.c.latency_ms).label("avg_latency_ms")]
    with engine.connect() as conn:
        by_intent = [dict(r) for r in conn.execute(select(*cols).where(audit_log.c.timestamp >= since)
                                                   .group_by(audit_log.c.intent)).mappings().all()]
        outcomes = dict(conn.execute(select(audit_log.c.guardrail_outcome, func.count())
                                     .where(audit_log.c.timestamp >= since)
                                     .group_by(audit_log.c.guardrail_outcome)).all())
    for row in by_intent:
        n = row["requests"] or 1
        row["avg_prompt_tokens"] = round(row["prompt_tokens"] / n, 1)
        row["avg_completion_tokens"] = round(row["completion_tokens"] / n, 1)
        row["avg_embedding_tokens"] = round(row["embedding_tokens"] / n, 1)
        row["cost_per_1000_questions_usd"] = round(float(row["cost_usd"]) / n * 1000, 4)
        row["cost_usd"] = round(float(row["cost_usd"]), 6)
        row["avg_latency_ms"] = round(float(row["avg_latency_ms"] or 0), 1)
    answered = [r for r in by_intent if r["intent"] in ("policy_qa", "transaction_explain")]
    total_req = sum(r["requests"] for r in by_intent) or 1
    total_cost = sum(float(r["cost_usd"]) for r in by_intent)
    return {
        "window_days": days,
        "pricing_usd_per_1m_tokens": {"chat_input": settings.price_chat_input_per_1m,
                                      "chat_output": settings.price_chat_output_per_1m,
                                      "embedding": settings.price_embedding_per_1m,
                                      "deployment": settings.chat_deployment},
        "by_intent": by_intent,
        "guardrail_outcomes": outcomes,
        "blended_cost_per_1000_questions_usd": round(total_cost / total_req * 1000, 4),
        "answered_cost_per_1000_questions_usd": {r["intent"]: r["cost_per_1000_questions_usd"] for r in answered},
        "note": "Blended cost includes blocked/not-found requests, which cost little or nothing because "
                "guardrails and the similarity threshold stop them before the chat model is called.",
    }

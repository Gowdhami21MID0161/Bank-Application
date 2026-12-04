"""Domain events over RabbitMQ (topic exchange `bank.events`).

Publishing uses the *transactional outbox* pattern: a service writes the event to
its own `outbox` table in the same DB transaction as the business change, and a
background thread relays unpublished rows to RabbitMQ with publisher confirms.
So a transfer never waits for the broker or for notification-service, and no
event is lost if the broker is down - it is delivered when the broker returns.

Consumers use durable queues, manual acks after commit and idempotent handlers
(keyed by event_id), giving at-least-once delivery with exactly-once effect.
"""
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Callable

import pika
from sqlalchemy import JSON, Column, DateTime, Integer, MetaData, String, Table, select, update
from sqlalchemy.engine import Connection, Engine

from .context import correlation_id_var

log = logging.getLogger("events")

EXCHANGE = "bank.events"


def rabbit_params() -> pika.URLParameters:
    params = pika.URLParameters(os.getenv("RABBITMQ_URL", "amqp://guest:guest@rabbitmq:5672/%2F"))
    params.heartbeat = 30
    params.blocked_connection_timeout = 10
    params.connection_attempts = 1
    return params


def make_event(event_type: str, payload: dict) -> dict:
    return {
        "event_id": str(uuid.uuid4()),
        "event_type": event_type,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "correlation_id": correlation_id_var.get(),
        "payload": payload,
    }


def outbox_table(metadata: MetaData) -> Table:
    return Table(
        "outbox", metadata,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("event_id", String(36), unique=True, nullable=False),
        Column("event_type", String(64), nullable=False),
        Column("body", JSON, nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Column("published_at", DateTime(timezone=True), nullable=True),
        Column("attempts", Integer, nullable=False, default=0),
    )


def add_to_outbox(conn: Connection, table: Table, event_type: str, payload: dict) -> dict:
    event = make_event(event_type, payload)
    conn.execute(table.insert().values(event_id=event["event_id"], event_type=event_type, body=event,
                                       created_at=datetime.now(timezone.utc), attempts=0))
    return event


class OutboxRelay(threading.Thread):
    """Background relay: outbox rows -> RabbitMQ (publisher confirms)."""

    def __init__(self, engine: Engine, table: Table, interval: float = 1.0):
        super().__init__(daemon=True, name="outbox-relay")
        self.engine, self.table, self.interval = engine, table, interval
        self._conn = None
        self._channel = None
        self.connected = False

    def _ensure_channel(self):
        if self._channel is None or self._channel.is_closed:
            self._conn = pika.BlockingConnection(rabbit_params())
            self._channel = self._conn.channel()
            self._channel.exchange_declare(EXCHANGE, exchange_type="topic", durable=True)
            self._channel.confirm_delivery()
            self.connected = True
            log.info("outbox_relay_connected")
        return self._channel

    def run(self):
        while True:
            try:
                if self._conn is not None and self._conn.is_open:
                    self._conn.process_data_events(time_limit=0)  # service heartbeats while idle
                self._drain()
            except Exception as exc:  # noqa: BLE001
                self.connected = False
                self._channel = None
                log.warning("outbox_relay_error", extra={"error": str(exc)[:200]})
                time.sleep(3)
            time.sleep(self.interval)

    def _drain(self):
        with self.engine.begin() as conn:
            rows = conn.execute(
                select(self.table).where(self.table.c.published_at.is_(None)).order_by(self.table.c.id).limit(50)
            ).mappings().all()
        if not rows:
            return
        channel = self._ensure_channel()
        for row in rows:
            body = row["body"]
            channel.basic_publish(
                exchange=EXCHANGE, routing_key=row["event_type"], body=json.dumps(body).encode(),
                properties=pika.BasicProperties(content_type="application/json", delivery_mode=2,
                                                message_id=row["event_id"],
                                                correlation_id=body.get("correlation_id"),
                                                type=row["event_type"]),
                mandatory=False,
            )
            with self.engine.begin() as conn:
                conn.execute(update(self.table).where(self.table.c.id == row["id"])
                             .values(published_at=datetime.now(timezone.utc), attempts=row["attempts"] + 1))
            log.info("event_published", extra={"event_type": row["event_type"], "event_id": row["event_id"],
                                               "event_correlation_id": body.get("correlation_id")})


def publish_direct(event_type: str, payload: dict) -> dict | None:
    """Best-effort publish for services without their own database (document-service)."""
    event = make_event(event_type, payload)
    try:
        conn = pika.BlockingConnection(rabbit_params())
        ch = conn.channel()
        ch.exchange_declare(EXCHANGE, exchange_type="topic", durable=True)
        ch.confirm_delivery()
        ch.basic_publish(EXCHANGE, event_type, json.dumps(event).encode(),
                         pika.BasicProperties(content_type="application/json", delivery_mode=2,
                                              message_id=event["event_id"], correlation_id=event["correlation_id"]))
        conn.close()
        log.info("event_published", extra={"event_type": event_type, "event_id": event["event_id"]})
        return event
    except Exception as exc:  # noqa: BLE001
        log.warning("event_publish_failed", extra={"event_type": event_type, "error": str(exc)[:200]})
        return None


class EventConsumer(threading.Thread):
    """Durable-queue consumer with reconnect, manual ack and a dead-letter queue."""

    def __init__(self, queue: str, routing_keys: list[str], handler: Callable[[dict], None]):
        super().__init__(daemon=True, name=f"consumer-{queue}")
        self.queue, self.routing_keys, self.handler = queue, routing_keys, handler
        self.connected = False

    def run(self):
        while True:
            try:
                conn = pika.BlockingConnection(rabbit_params())
                ch = conn.channel()
                ch.exchange_declare(EXCHANGE, exchange_type="topic", durable=True)
                ch.exchange_declare("bank.dlx", exchange_type="fanout", durable=True)
                ch.queue_declare(f"{self.queue}.dlq", durable=True)
                ch.queue_bind(f"{self.queue}.dlq", "bank.dlx")
                ch.queue_declare(self.queue, durable=True, arguments={"x-dead-letter-exchange": "bank.dlx"})
                for key in self.routing_keys:
                    ch.queue_bind(self.queue, EXCHANGE, routing_key=key)
                ch.basic_qos(prefetch_count=10)
                ch.basic_consume(self.queue, self._on_message)
                self.connected = True
                log.info("consumer_started", extra={"queue": self.queue, "routing_keys": self.routing_keys})
                ch.start_consuming()
            except Exception as exc:  # noqa: BLE001
                self.connected = False
                log.warning("consumer_reconnecting", extra={"queue": self.queue, "error": str(exc)[:200]})
                time.sleep(3)

    def _on_message(self, ch, method, properties, body):
        try:
            event = json.loads(body)
        except ValueError:
            ch.basic_nack(method.delivery_tag, requeue=False)
            return
        token = correlation_id_var.set(event.get("correlation_id") or "-")
        try:
            self.handler(event)
            ch.basic_ack(method.delivery_tag)
            log.info("event_consumed", extra={"event_type": event.get("event_type"), "event_id": event.get("event_id")})
        except Exception:  # noqa: BLE001
            log.exception("event_handler_failed", extra={"event_type": event.get("event_type")})
            # retry once by requeue, then dead-letter
            ch.basic_nack(method.delivery_tag, requeue=not method.redelivered)
        finally:
            correlation_id_var.reset(token)

"""LAB-005H-02: durable webhook retry queue with bounded attempts and leases.

This is a single-worker-process coordination primitive. Multi-replica deployments
must use PostgreSQL row locks or a dedicated queue (SQS/RabbitMQ/Redis Streams).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import threading
import uuid


def _utcnow():
    return datetime.now(timezone.utc)


def _iso(value):
    return value.isoformat()


class GitHubWebhookQueue:
    def __init__(self, state_store, *, max_attempts: int = 8,
                 lease_seconds: int = 60, max_backoff_seconds: int = 900):
        if not 1 <= max_attempts <= 20:
            raise ValueError("max_attempts must be between 1 and 20")
        if not 5 <= lease_seconds <= 600:
            raise ValueError("lease_seconds must be between 5 and 600")
        self.state_store = state_store
        self.max_attempts = max_attempts
        self.lease_seconds = lease_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self._lock = threading.RLock()

    def claim_next(self, *, tenant_id: str, worker_id: str) -> dict | None:
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id is required")
        # PostgreSQL-backed stores provide an atomic SKIP LOCKED claim
        # and fenced completion. Keep the in-memory/SQLite path for local
        # development and single-process tests only.
        claim = getattr(self.state_store, "claim_webhook_event", None)
        if callable(claim):
            return claim(
                tenant_id=tenant_id, worker_id=worker_id,
                lease_seconds=self.lease_seconds, max_attempts=self.max_attempts)
        now = _utcnow()
        with self._lock:
            rows = self.state_store.list(
                tenant_id=tenant_id, namespace="github_webhook_events", limit=1000)
            for row in reversed(rows):
                event = row["payload"]
                status = event.get("status")
                available = event.get("available_at")
                lease_until = event.get("lease_until")
                due = not available or datetime.fromisoformat(available) <= now
                lease_expired = not lease_until or datetime.fromisoformat(lease_until) <= now
                if status not in {"queued", "retry"} and not (
                    status == "processing" and lease_expired
                ):
                    continue
                if not due:
                    continue
                if int(event.get("attempts", 0)) >= self.max_attempts:
                    event["status"] = "dead_letter"
                    self.state_store.put(
                        tenant_id=tenant_id, namespace="github_webhook_events",
                        record_id=row["record_id"], payload=event,
                        idempotency_key=event["delivery_id"])
                    continue
                event["status"] = "processing"
                event["attempts"] = int(event.get("attempts", 0)) + 1
                event["worker_id"] = worker_id
                event["lease_until"] = _iso(now + timedelta(seconds=self.lease_seconds))
                self.state_store.put(
                    tenant_id=tenant_id, namespace="github_webhook_events",
                    record_id=row["record_id"], payload=event,
                    idempotency_key=event["delivery_id"])
                return event
        return None

    def acknowledge(self, *, tenant_id: str, delivery_id: str, worker_id: str) -> dict:
        return self._finish(
            tenant_id=tenant_id, delivery_id=delivery_id,
            worker_id=worker_id, status="processed", error=None)

    def retry(self, *, tenant_id: str, delivery_id: str, worker_id: str,
              error: str) -> dict:
        if not isinstance(error, str):
            raise ValueError("error must be text")
        return self._finish(
            tenant_id=tenant_id, delivery_id=delivery_id,
            worker_id=worker_id, status="retry", error=error[:1000])

    def _finish(self, *, tenant_id, delivery_id, worker_id, status, error):
        finish = getattr(self.state_store, "finish_webhook_event", None)
        if callable(finish):
            return finish(
                tenant_id=tenant_id, delivery_id=delivery_id,
                worker_id=worker_id, status=status, error=error,
                max_attempts=self.max_attempts,
                max_backoff_seconds=self.max_backoff_seconds)
        with self._lock:
            event = self.state_store.get(
                tenant_id=tenant_id, namespace="github_webhook_events",
                record_id=delivery_id)
            if event.get("status") != "processing" or event.get("worker_id") != worker_id:
                raise PermissionError("event lease is not owned by this worker")
            event["status"] = status
            event["last_error"] = error
            event["lease_until"] = None
            if status == "retry":
                delay = min(2 ** max(0, event["attempts"] - 1), self.max_backoff_seconds)
                event["available_at"] = _iso(_utcnow() + timedelta(seconds=delay))
                if event["attempts"] >= self.max_attempts:
                    event["status"] = "dead_letter"
            self.state_store.put(
                tenant_id=tenant_id, namespace="github_webhook_events",
                record_id=delivery_id, payload=event,
                idempotency_key=delivery_id)
            return event


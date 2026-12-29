"""LAB-005H-02: bounded dispatcher for verified GitHub webhook events.

Business handlers are injected by trusted application code. Payload fields never
grant permissions; tenant identity comes only from the verified ingress mapping.
"""
from __future__ import annotations

import threading


class GitHubWebhookDispatcher:
    def __init__(self, queue, handlers: dict[str, callable]):
        if not isinstance(handlers, dict):
            raise ValueError("handlers must be an event-to-handler mapping")
        if any(not isinstance(k, str) or not callable(v) for k, v in handlers.items()):
            raise ValueError("each webhook handler must be callable and keyed by event name")
        self.queue = queue
        self.handlers = dict(handlers)
        self._lock = threading.RLock()

    def process_one(self, *, tenant_id: str, worker_id: str) -> dict | None:
        event = self.queue.claim_next(tenant_id=tenant_id, worker_id=worker_id)
        if event is None:
            return None
        handler = self.handlers.get(event.get("event_name"))
        if handler is None:
            result = self.queue.retry(
                tenant_id=tenant_id, delivery_id=event["delivery_id"],
                worker_id=worker_id,
                error=f"No handler registered for event {event.get('event_name')}")
            return {"delivery_id": event["delivery_id"], "status": result["status"]}
        try:
            # Handlers receive a copy so they cannot mutate the durable queue record.
            outcome = handler(dict(event))
            if outcome is False:
                raise RuntimeError("webhook handler reported an unsuccessful outcome")
            result = self.queue.acknowledge(
                tenant_id=tenant_id, delivery_id=event["delivery_id"],
                worker_id=worker_id)
            return {"delivery_id": event["delivery_id"], "status": result["status"],
                    "handler_result": outcome}
        except Exception as exc:
            result = self.queue.retry(
                tenant_id=tenant_id, delivery_id=event["delivery_id"],
                worker_id=worker_id,
                error=f"{type(exc).__name__}: {exc}")
            return {"delivery_id": event["delivery_id"], "status": result["status"]}

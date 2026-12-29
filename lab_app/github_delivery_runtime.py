"""Composable GitHub delivery runtime for a trusted FastAPI application.

This module wires the existing ingress, durable queue, dispatcher and event
handlers. It deliberately does not read secrets from request data or environment
variables: trusted deployment bootstrap must inject them explicitly.
"""
from __future__ import annotations

import asyncio
import logging
import uuid

from fastapi import APIRouter, Depends

from lab_app.agent.github_webhook import GitHubWebhookIngress
from lab_app.agent.github_webhook_dispatcher import GitHubWebhookDispatcher
from lab_app.agent.github_webhook_queue import GitHubWebhookQueue
from lab_app.agent.postgres_state_store import PostgresGitHubWebhookQueue
from lab_app.github_webhook_api import create_github_webhook_router

logger = logging.getLogger(__name__)


class GitHubDeliveryRuntime:
    def __init__(self, *, state_store, webhook_secret: str, tenant_resolver,
                 tenant_ids_provider, handlers: dict, poll_interval_seconds: float = 1.0,
                 worker_id: str | None = None):
        if not callable(tenant_ids_provider):
            raise ValueError("tenant_ids_provider must be callable")
        if not 0.1 <= poll_interval_seconds <= 60:
            raise ValueError("poll_interval_seconds must be between 0.1 and 60")
        self.ingress = GitHubWebhookIngress(
            webhook_secret=webhook_secret, state_store=state_store,
            tenant_resolver=tenant_resolver)
        # PostgreSQL queue claims use FOR UPDATE SKIP LOCKED; SQLite remains the
        # local single-process teaching backend.
        if callable(getattr(state_store, "claim_webhook_event", None)):
            self.queue = PostgresGitHubWebhookQueue(state_store)
        else:
            self.queue = GitHubWebhookQueue(state_store)
        self.dispatcher = GitHubWebhookDispatcher(self.queue, handlers)
        self.tenant_ids_provider = tenant_ids_provider
        self.poll_interval_seconds = poll_interval_seconds
        self.worker_id = worker_id or f"github-webhook-{uuid.uuid4().hex[:12]}"
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None

    def metrics_snapshot(self) -> dict:
        """Return tenant-scoped queue metrics; expose only behind admin auth."""
        tenant_ids = self.tenant_ids_provider()
        if not isinstance(tenant_ids, (list, tuple, set)):
            raise ValueError("tenant_ids_provider must return a collection")
        snapshots = {}
        for tenant_id in tenant_ids:
            if not isinstance(tenant_id, str) or not tenant_id.strip():
                continue
            if callable(getattr(self.queue.state_store, "webhook_queue_metrics", None)):
                metrics = self.queue.state_store.webhook_queue_metrics(tenant_id=tenant_id)
            else:
                rows = self.queue.state_store.list(
                    tenant_id=tenant_id, namespace="github_webhook_events", limit=1000)
                counts = {"queued": 0, "retry": 0, "processing": 0,
                          "dead_letter": 0, "processed": 0}
                for row in rows:
                    status = row["payload"].get("status")
                    if status in counts:
                        counts[status] += 1
                metrics = counts
            snapshots[tenant_id] = metrics
        return {"worker_id": self.worker_id,
                "worker_running": self._task is not None and not self._task.done(),
                "tenants": snapshots}

    async def start(self):
        if self._task is not None and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(
            self._run_worker(), name=f"{self.worker_id}-dispatcher")

    async def stop(self):
        self._stop.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=10)
            except asyncio.TimeoutError:
                self._task.cancel()
                try:
                    await self._task
                except asyncio.CancelledError:
                    pass
            finally:
                self._task = None

    async def _run_worker(self):
        while not self._stop.is_set():
            processed = False
            try:
                tenant_ids = self.tenant_ids_provider()
                if not isinstance(tenant_ids, (list, tuple, set)):
                    raise ValueError("tenant_ids_provider must return a collection")
                for tenant_id in tenant_ids:
                    if self._stop.is_set():
                        break
                    if not isinstance(tenant_id, str) or not tenant_id.strip():
                        continue
                    result = await asyncio.to_thread(
                        self.dispatcher.process_one,
                        tenant_id=tenant_id, worker_id=self.worker_id)
                    if result is not None:
                        processed = True
            except asyncio.CancelledError:
                raise
            except Exception:
                # Do not log payloads, credentials, request headers or exception
                # strings from untrusted handlers.
                logger.exception("GitHub webhook worker iteration failed")
            if not processed:
                try:
                    await asyncio.wait_for(
                        self._stop.wait(), timeout=self.poll_interval_seconds)
                except asyncio.TimeoutError:
                    pass


def install_github_delivery_runtime(app, *, state_store, webhook_secret: str,
                                    tenant_resolver, tenant_ids_provider,
                                    handlers: dict,
                                    poll_interval_seconds: float = 1.0,
                                    worker_id: str | None = None,
                                    admin_authorizer=None):
    """Mount POST /webhooks/github and manage the background dispatcher."""
    runtime = GitHubDeliveryRuntime(
        state_store=state_store, webhook_secret=webhook_secret,
        tenant_resolver=tenant_resolver,
        tenant_ids_provider=tenant_ids_provider, handlers=handlers,
        poll_interval_seconds=poll_interval_seconds, worker_id=worker_id)
    app.include_router(create_github_webhook_router(runtime.ingress))
    # Metrics are intentionally absent unless the host supplies an explicit
    # authentication/authorization dependency. Never expose tenant queue state
    # on the public webhook ingress.
    if admin_authorizer is not None:
        if not callable(admin_authorizer):
            raise ValueError("admin_authorizer must be callable")
        admin_router = APIRouter()

        @admin_router.get("/admin/github-delivery/metrics")
        def github_delivery_metrics(_principal=Depends(admin_authorizer)):
            return runtime.metrics_snapshot()

        app.include_router(admin_router)
    app.state.github_delivery_runtime = runtime
    # Register on the router's lifecycle hooks for compatibility with current
    # FastAPI versions where the legacy app.add_event_handler API may be absent.
    startup_handlers = getattr(getattr(app, "router", None), "on_startup", None)
    shutdown_handlers = getattr(getattr(app, "router", None), "on_shutdown", None)
    if not isinstance(startup_handlers, list) or not isinstance(shutdown_handlers, list):
        raise TypeError("FastAPI application does not expose lifecycle hook registries")
    startup_handlers.append(runtime.start)
    shutdown_handlers.append(runtime.stop)
    return runtime

"""Composable GitHub delivery runtime for a trusted FastAPI application.

This module wires the existing ingress, durable queue, dispatcher and event
handlers. It deliberately does not read secrets from request data or environment
variables: trusted deployment bootstrap must inject them explicitly.
"""
from __future__ import annotations

import asyncio
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from lab_app.agent.github_webhook import GitHubWebhookIngress
from lab_app.agent.github_webhook_dispatcher import GitHubWebhookDispatcher
from lab_app.agent.github_webhook_queue import GitHubWebhookQueue
from lab_app.agent.postgres_state_store import PostgresGitHubWebhookQueue
from lab_app.github_webhook_api import create_github_webhook_router

logger = logging.getLogger(__name__)


class DeadLetterReplayRequest(BaseModel):
    reason: str = Field(min_length=8, max_length=1000)


def _require_tenant_access(principal, tenant_id: str):
    """Fail-closed tenant authorization for administrative tenant routes."""
    if not isinstance(principal, dict):
        raise HTTPException(status_code=403, detail="authenticated principal is required")
    if principal.get("is_platform_admin") is True:
        return
    allowed = principal.get("tenant_ids")
    if not isinstance(allowed, (list, tuple, set)):
        allowed = [principal.get("tenant_id")]
    if tenant_id not in allowed:
        raise HTTPException(status_code=403, detail="principal is not authorized for this tenant")


class GitHubDeliveryRuntime:
    def __init__(self, *, state_store, webhook_secret: str, tenant_resolver,
                 tenant_ids_provider, handlers: dict, poll_interval_seconds: float = 1.0,
                 worker_id: str | None = None, heartbeat_interval_seconds: float = 10.0,
                 lease_seconds: int = 60, alert_handler=None,
                 alert_cooldown_seconds: int = 300):
        if not callable(tenant_ids_provider):
            raise ValueError("tenant_ids_provider must be callable")
        if not 0.1 <= poll_interval_seconds <= 60:
            raise ValueError("poll_interval_seconds must be between 0.1 and 60")
        if not 1 <= heartbeat_interval_seconds <= 60:
            raise ValueError("heartbeat_interval_seconds must be between 1 and 60")
        if not 5 <= lease_seconds <= 3600 or lease_seconds <= heartbeat_interval_seconds * 2:
            raise ValueError("lease_seconds must be greater than twice the heartbeat interval")
        if alert_handler is not None and not callable(alert_handler):
            raise ValueError("alert_handler must be callable")
        if not 30 <= alert_cooldown_seconds <= 86400:
            raise ValueError("alert_cooldown_seconds must be between 30 and 86400")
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
        self.instance_id = uuid.uuid4().hex
        worker_name = worker_id or "github-webhook"
        if not isinstance(worker_name, str) or not worker_name.strip():
            raise ValueError("worker_id must be a non-empty string")
        # A configured worker name may be shared by replicas. The effective
        # owner ID must be unique per runtime instance to prevent lease/heartbeat
        # collisions between replicas.
        self.worker_id = f"{worker_name[:108]}-{self.instance_id[:12]}"
        self.heartbeat_interval_seconds = heartbeat_interval_seconds
        self.lease_seconds = lease_seconds
        self.alert_handler = alert_handler
        self.alert_cooldown_seconds = alert_cooldown_seconds
        self._last_alert_at: dict[str, float] = {}
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._heartbeat_task: asyncio.Task | None = None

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
        if callable(getattr(self.queue.state_store, "heartbeat_worker", None)):
            self.queue.state_store.heartbeat_worker(
                worker_id=self.worker_id, instance_id=self.instance_id,
                status="running", metadata={"backend": "postgresql"})
        self._task = asyncio.create_task(
            self._run_worker(), name=f"{self.worker_id}-dispatcher")
        self._heartbeat_task = asyncio.create_task(
            self._run_heartbeat(), name=f"{self.worker_id}-heartbeat")

    async def stop(self):
        self._stop.set()
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            try:
                await self._heartbeat_task
            except asyncio.CancelledError:
                pass
            finally:
                self._heartbeat_task = None
        if callable(getattr(self.queue.state_store, "heartbeat_worker", None)):
            self.queue.state_store.heartbeat_worker(
                worker_id=self.worker_id, instance_id=self.instance_id,
                status="stopping", metadata={"backend": "postgresql"})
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
                if callable(getattr(self.queue.state_store, "heartbeat_worker", None)):
                    self.queue.state_store.heartbeat_worker(
                        worker_id=self.worker_id, instance_id=self.instance_id,
                        status="stopped", metadata={"backend": "postgresql"})

    async def _run_heartbeat(self):
        store = self.queue.state_store
        while not self._stop.is_set():
            try:
                if callable(getattr(store, "heartbeat_worker", None)):
                    await asyncio.to_thread(
                        store.heartbeat_worker,
                        worker_id=self.worker_id, instance_id=self.instance_id,
                        status="running", metadata={"backend": "postgresql"})
                if callable(getattr(store, "renew_worker_leases", None)):
                    await asyncio.to_thread(
                        store.renew_worker_leases,
                        worker_id=self.worker_id, lease_seconds=self.lease_seconds)
                await self._emit_threshold_alerts()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("GitHub delivery heartbeat failed")
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.heartbeat_interval_seconds)
            except asyncio.TimeoutError:
                pass

    async def _emit_threshold_alerts(self):
        if self.alert_handler is None:
            return
        now = asyncio.get_running_loop().time()
        for tenant_id, metrics in self.metrics_snapshot()["tenants"].items():
            alerts = []
            if metrics.get("dead_letter", 0) > 0:
                alerts.append(("dead_letter_present", metrics["dead_letter"]))
            if metrics.get("queued", 0) + metrics.get("retry", 0) >= 100:
                alerts.append(("queue_backlog_high", metrics["queued"] + metrics["retry"]))
            for alert_type, value in alerts:
                key = f"{tenant_id}:{alert_type}"
                if now - self._last_alert_at.get(key, 0) < self.alert_cooldown_seconds:
                    continue
                payload = {"tenant_id": tenant_id, "alert_type": alert_type,
                           "value": value, "worker_id": self.worker_id}
                try:
                    await asyncio.to_thread(self.alert_handler, payload)
                    self._last_alert_at[key] = now
                except Exception:
                    logger.exception("GitHub delivery alert handler failed")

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
                                    admin_authorizer=None,
                                    replay_authorizer=None,
                                    heartbeat_interval_seconds: float = 10.0,
                                    lease_seconds: int = 60,
                                    alert_handler=None):
    """Mount POST /webhooks/github and manage the background dispatcher."""
    runtime = GitHubDeliveryRuntime(
        state_store=state_store, webhook_secret=webhook_secret,
        tenant_resolver=tenant_resolver,
        tenant_ids_provider=tenant_ids_provider, handlers=handlers,
        poll_interval_seconds=poll_interval_seconds, worker_id=worker_id,
        heartbeat_interval_seconds=heartbeat_interval_seconds,
        lease_seconds=lease_seconds, alert_handler=alert_handler)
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

        @admin_router.get("/admin/github-delivery/metrics/prometheus",
                          response_class=PlainTextResponse)
        def github_delivery_prometheus_metrics(_principal=Depends(admin_authorizer)):
            store = runtime.queue.state_store
            if not callable(getattr(store, "prometheus_metrics", None)):
                return PlainTextResponse("", status_code=501)
            return PlainTextResponse(store.prometheus_metrics(),
                                     media_type="text/plain; version=0.0.4")

        @admin_router.get("/admin/github-delivery/workers")
        def github_delivery_workers(_principal=Depends(admin_authorizer)):
            store = runtime.queue.state_store
            if not callable(getattr(store, "list_worker_heartbeats", None)):
                return {"workers": [], "supported": False}
            return {"workers": store.list_worker_heartbeats(), "supported": True}

        @admin_router.get("/admin/github-delivery/dead-letters/{tenant_id}")
        def github_delivery_dead_letters(tenant_id: str, limit: int = 100,
                                         _principal=Depends(admin_authorizer)):
            _require_tenant_access(_principal, tenant_id)
            store = runtime.queue.state_store
            if not callable(getattr(store, "list_dead_letter_events", None)):
                return {"events": [], "supported": False}
            return {"events": store.list_dead_letter_events(
                tenant_id=tenant_id, limit=limit), "supported": True}

        @admin_router.get("/admin/github-delivery/audit/{tenant_id}")
        def github_delivery_audit(tenant_id: str, limit: int = 100,
                                  _principal=Depends(admin_authorizer)):
            _require_tenant_access(_principal, tenant_id)
            store = runtime.queue.state_store
            if not callable(getattr(store, "list_delivery_audit", None)):
                return {"events": [], "supported": False}
            return {"events": store.list_delivery_audit(
                tenant_id=tenant_id, limit=limit), "supported": True}

        app.include_router(admin_router)

    if replay_authorizer is not None:
        if not callable(replay_authorizer):
            raise ValueError("replay_authorizer must be callable")
        replay_router = APIRouter()

        @replay_router.post("/admin/github-delivery/dead-letters/{tenant_id}/{delivery_id}/replay")
        def replay_github_delivery_event(tenant_id: str, delivery_id: str,
                                         request: DeadLetterReplayRequest,
                                         principal=Depends(replay_authorizer)):
            store = runtime.queue.state_store
            if not callable(getattr(store, "replay_dead_letter_event", None)):
                raise RuntimeError("audited dead-letter replay is not supported by this backend")
            _require_tenant_access(principal, tenant_id)
            principal_id = (principal.get("sub") or principal.get("user_id")
                            if isinstance(principal, dict) else None)
            if not isinstance(principal_id, str) or not principal_id.strip():
                raise PermissionError("replay approver identity is required")
            return store.replay_dead_letter_event(
                tenant_id=tenant_id, delivery_id=delivery_id,
                approved_by=principal_id, reason=request.reason)

        app.include_router(replay_router)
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

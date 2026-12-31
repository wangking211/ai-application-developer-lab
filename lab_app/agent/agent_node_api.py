"""LAB-005I-01C: authenticated HTTPS API for Agent Nodes.

The host application must provide its trusted admin_authorizer. Node identity,
tenant, and instance are derived from the registry; request bodies never select
a tenant or node identity.
"""
from __future__ import annotations

import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool

from .postgres_agent_task_queue import NodeCapacityError, ReservationConflictError


class EnrollmentRequest(BaseModel):
    enrollment_code: str = Field(min_length=20, max_length=256)
    instance_id: str = Field(min_length=1, max_length=256)
    os_arch: str | None = Field(default=None, max_length=120)
    metadata: dict = Field(default_factory=dict)


class AdminEnrollmentRequest(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=256)
    display_name: str = Field(min_length=1, max_length=120)
    ttl_seconds: int = Field(default=600, ge=60, le=3600)
    max_concurrency: int = Field(default=2, ge=1, le=32)


class InstanceRequest(BaseModel):
    instance_id: str = Field(min_length=1, max_length=256)


class AdminMaintenanceRequest(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=256)
    instance_id: str = Field(min_length=1, max_length=256)


class AdminResumeRequest(AdminMaintenanceRequest):
    maintenance_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class AdminExpiredTaskResolutionRequest(AdminResumeRequest):
    model_config = ConfigDict(extra="forbid")
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    reservation_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    fencing_token: int = Field(strict=True, ge=1, lt=2**63)
    expected_status: Literal["claimed", "running", "cancel_requested"]
    expected_lease_until: AwareDatetime
    evidence_ref: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
    confirm_service_disabled_and_stopped: StrictBool
    confirm_all_execution_processes_quiesced: StrictBool
    confirm_side_effects_reviewed: StrictBool


class HeartbeatRequest(BaseModel):
    instance_id: str = Field(min_length=1, max_length=256)
    agent_version: str | None = Field(default=None, max_length=100)
    metadata: dict = Field(default_factory=dict)


class RuntimeReportRequest(BaseModel):
    instance_id: str = Field(min_length=1, max_length=256)
    runtime_id: str = Field(min_length=1, max_length=120)
    version: str = Field(min_length=1, max_length=100)
    capabilities: list[str] = Field(default_factory=list, max_length=100)


class ClaimRequest(BaseModel):
    execution_protocol: int = Field(strict=True, ge=1, le=3)
    instance_id: str = Field(min_length=1, max_length=256)
    runtime_id: str = Field(min_length=1, max_length=120)
    wait_seconds: int = Field(default=0, ge=0, le=20)


class WorkspaceAssignRequest(BaseModel):
    execution_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    instance_id: str = Field(min_length=1, max_length=256)
    fencing_token: int = Field(ge=1)
    workspace_id: str = Field(min_length=1, max_length=256)


class TaskLeaseRequest(BaseModel):
    execution_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    instance_id: str = Field(min_length=1, max_length=256)
    fencing_token: int = Field(ge=1)
    lease_seconds: int = Field(default=60, ge=5, le=3600)


class TaskEventRequest(BaseModel):
    instance_id: str = Field(min_length=1, max_length=256)
    fencing_token: int = Field(ge=1)
    execution_id: str = Field(min_length=1, max_length=256)
    sequence: int = Field(ge=0)
    event_type: str = Field(min_length=1, max_length=100)
    payload: dict = Field(default_factory=dict)


class TaskCompleteRequest(BaseModel):
    execution_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    instance_id: str = Field(min_length=1, max_length=256)
    fencing_token: int = Field(ge=1)
    result: dict = Field(default_factory=dict)
    change_package: dict | None = None


class TaskFailRequest(BaseModel):
    execution_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    instance_id: str = Field(min_length=1, max_length=256)
    fencing_token: int = Field(ge=1)
    error_code: str = Field(min_length=1, max_length=100)
    error: str = Field(default="", max_length=2000)
    retry_delay_seconds: int | None = Field(default=None, ge=0, le=86400)


def _http_error(exc: Exception):
    if isinstance(exc, NodeCapacityError):
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    if isinstance(exc, ReservationConflictError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, PermissionError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, KeyError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    raise exc


def _principal_actor(principal: Any) -> str:
    if not isinstance(principal, dict):
        raise HTTPException(status_code=403, detail="trusted admin principal required")
    actor = principal.get("sub") or principal.get("user_id")
    if not isinstance(actor, str) or not actor.strip():
        raise HTTPException(status_code=403, detail="admin actor identity required")
    return actor.strip()


def install_agent_node_api(app: FastAPI, *, registry, task_queue,
                           admin_authorizer=None, prefix: str = "/api") -> None:
    """Mount Node API and optional tenant-scoped admin enrollment endpoint."""
    router = APIRouter(prefix=prefix)
    bearer = HTTPBearer(auto_error=False)

    def authenticated_node(
        node_id: str = Header(..., alias="X-Agent-Node-ID"),
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    ):
        if credentials is None or credentials.scheme.lower() != "bearer":
            raise HTTPException(status_code=401, detail="Agent Node bearer credential required")
        try:
            node = registry.authenticate_node(
                node_id=node_id, node_secret=credentials.credentials)
            node["_authenticated_secret"] = credentials.credentials
            return node
        except Exception as exc:
            _http_error(exc)

    def check_instance(node: dict, instance_id: str):
        if node.get("instance_id") != instance_id:
            raise HTTPException(status_code=403, detail="stale Agent Node instance")

    def lease_owner(node: dict, instance_id: str) -> str:
        check_instance(node, instance_id)
        return f'{node["node_id"]}:{instance_id}'

    def require_admin_scope(principal: Any, tenant_id: str) -> str:
        actor = _principal_actor(principal)
        allowed = principal.get("tenant_ids")
        if not isinstance(allowed, (list, tuple, set)):
            allowed = [principal.get("tenant_id")]
        if principal.get("is_platform_admin") is not True and tenant_id not in allowed:
            raise HTTPException(status_code=403, detail="tenant administration access denied")
        return actor

    def drain_status(raw: dict, tenant_id: str) -> dict:
        # Use a single MVCC snapshot, including ledger state, rather than
        # combining a potentially stale registry read with a later task count.
        snapshot = task_queue.inspect_node_reconciliation(
            tenant_id=tenant_id, node_id=raw["node_id"], instance_id=raw["instance_id"], limit=1)
        return {key: snapshot[key] for key in (
            "node_id", "instance_id", "maintenance_id", "maintenance_active",
            "reserved_slots", "active_tasks", "held_reservations", "drained")}

    @router.post("/agent-nodes/enroll")
    def enroll(request: EnrollmentRequest):
        try:
            return registry.consume_enrollment(
                enrollment_code=request.enrollment_code,
                instance_id=request.instance_id,
                os_arch=request.os_arch, metadata=request.metadata)
        except Exception as exc:
            _http_error(exc)

    if admin_authorizer is not None:
        @router.post("/admin/agent-nodes/enrollments")
        def create_enrollment(request: AdminEnrollmentRequest,
                              principal=Depends(admin_authorizer)):
            actor = _principal_actor(principal)
            is_platform_admin = principal.get("is_platform_admin") is True
            allowed = principal.get("tenant_ids")
            if not isinstance(allowed, (list, tuple, set)):
                allowed = [principal.get("tenant_id")]
            if not is_platform_admin and request.tenant_id not in allowed:
                raise HTTPException(status_code=403, detail="tenant enrollment access denied")
            try:
                return registry.create_enrollment(
                    tenant_id=request.tenant_id, display_name=request.display_name,
                    created_by=actor, ttl_seconds=request.ttl_seconds,
                    max_concurrency=request.max_concurrency)
            except Exception as exc:
                _http_error(exc)

        @router.post("/admin/agent-nodes/{node_id}/maintenance")
        def begin_maintenance(node_id: str, request: AdminMaintenanceRequest,
                              principal=Depends(admin_authorizer)):
            actor = require_admin_scope(principal, request.tenant_id)
            try:
                raw = registry.begin_maintenance(
                    tenant_id=request.tenant_id, node_id=node_id,
                    instance_id=request.instance_id, requested_by=actor)
                return drain_status(raw, request.tenant_id)
            except Exception as exc:
                _http_error(exc)

        @router.get("/admin/agent-nodes/{node_id}/maintenance")
        def admin_maintenance_status(node_id: str,
                                     tenant_id: str = Query(..., min_length=1, max_length=256),
                                     instance_id: str = Query(..., min_length=1, max_length=256),
                                     principal=Depends(admin_authorizer)):
            require_admin_scope(principal, tenant_id)
            try:
                raw = registry.maintenance_status(
                    tenant_id=tenant_id, node_id=node_id, instance_id=instance_id)
                return drain_status(raw, tenant_id)
            except Exception as exc:
                _http_error(exc)

        @router.get("/admin/agent-nodes/{node_id}/maintenance/reconciliation")
        def inspect_reconciliation(node_id: str,
                                   tenant_id: str = Query(..., min_length=1, max_length=256),
                                   instance_id: str = Query(..., min_length=1, max_length=256),
                                   maintenance_id: str = Query(..., pattern=r"^[a-f0-9]{32}$"),
                                   limit: int = Query(100, ge=1, le=200),
                                   principal=Depends(admin_authorizer)):
            require_admin_scope(principal, tenant_id)
            try:
                report = task_queue.inspect_node_reconciliation(
                    tenant_id=tenant_id, node_id=node_id, instance_id=instance_id, limit=limit)
                if report["maintenance_id"] != maintenance_id:
                    raise HTTPException(status_code=409, detail="maintenance generation changed")
                return report
            except HTTPException:
                raise
            except Exception as exc:
                _http_error(exc)

        @router.post("/admin/agent-nodes/{node_id}/maintenance/reconciliation/tasks/{task_id}/resolve")
        def resolve_expired_task(node_id: str, task_id: str,
                                 request: AdminExpiredTaskResolutionRequest,
                                 principal=Depends(admin_authorizer)):
            actor = require_admin_scope(principal, request.tenant_id)
            try:
                return task_queue.resolve_expired_remote_task(
                    node_id=node_id, task_id=task_id, actor=actor, **request.model_dump())
            except Exception as exc:
                _http_error(exc)

        @router.post("/admin/agent-nodes/{node_id}/maintenance/resume")
        def resume_maintenance(node_id: str, request: AdminResumeRequest,
                               principal=Depends(admin_authorizer)):
            actor = require_admin_scope(principal, request.tenant_id)
            try:
                raw = registry.maintenance_status(
                    tenant_id=request.tenant_id, node_id=node_id, instance_id=request.instance_id)
                status = drain_status(raw, request.tenant_id)
                if not status["drained"] or status["maintenance_id"] != request.maintenance_id:
                    raise HTTPException(status_code=409, detail="maintenance generation not drained")
                # Registry rechecks generation and zero reserved slots atomically.
                ended = registry.end_maintenance(
                    tenant_id=request.tenant_id, node_id=node_id, instance_id=request.instance_id,
                    maintenance_id=request.maintenance_id, resumed_by=actor)
                return drain_status(ended, request.tenant_id)
            except HTTPException:
                raise
            except Exception as exc:
                _http_error(exc)

    @router.get("/agent-nodes/maintenance")
    def own_maintenance_status(instance_id: str = Query(..., min_length=1, max_length=256),
                               node=Depends(authenticated_node)):
        check_instance(node, instance_id)
        try:
            return drain_status(registry.node_maintenance_status(
                node_id=node["node_id"], node_secret=node["_authenticated_secret"],
                instance_id=instance_id), node["tenant_id"])
        except Exception as exc:
            _http_error(exc)

    @router.post("/agent-nodes/instance/activate")
    def activate_instance(request: InstanceRequest, node=Depends(authenticated_node)):
        try:
            return registry.activate_instance(
                node_id=node["node_id"], node_secret=node["_authenticated_secret"],
                instance_id=request.instance_id)
        except Exception as exc:
            _http_error(exc)

    @router.post("/agent-nodes/heartbeat")
    def heartbeat(request: HeartbeatRequest, node=Depends(authenticated_node)):
        check_instance(node, request.instance_id)
        try:
            return registry.heartbeat(
                node_id=node["node_id"], node_secret=node["_authenticated_secret"],
                instance_id=request.instance_id,
                current_concurrency=None,
                agent_version=request.agent_version, metadata=request.metadata)
        except Exception as exc:
            _http_error(exc)

    @router.post("/agent-nodes/runtimes/report")
    def report_runtime(request: RuntimeReportRequest, node=Depends(authenticated_node)):
        check_instance(node, request.instance_id)
        try:
            return registry.report_runtime(
                node_id=node["node_id"], node_secret=node["_authenticated_secret"],
                instance_id=request.instance_id, runtime_id=request.runtime_id,
                version=request.version, capabilities=request.capabilities)
        except NameError:
            raise HTTPException(status_code=500, detail="Node credential dependency is not configured")
        except Exception as exc:
            _http_error(exc)

    @router.post("/agent-nodes/tasks/claim")
    def claim_task(request: ClaimRequest, node=Depends(authenticated_node)):
        check_instance(node, request.instance_id)
        owner = lease_owner(node, request.instance_id)
        # Idle workers receive an empty claim during maintenance, preserving the
        # existing heartbeat/backoff contract. The atomic reservation below is
        # authoritative even when this authentication snapshot is stale.
        if node.get("maintenance_id") is not None:
            return {"task": None, "maintenance": True}
        approved = registry.list_approved_runtimes(
            tenant_id=node["tenant_id"], node_id=node["node_id"])
        approved_by_id = {item["runtime_id"]: item for item in approved}
        if request.runtime_id not in approved_by_id:
            raise HTTPException(status_code=403, detail="requested Runtime is not approved")
        approved_caps = set()
        for runtime_id in [request.runtime_id]:
            item = approved_by_id[runtime_id]
            if item["approved_version"] != item["version"]:
                raise HTTPException(status_code=403, detail="Runtime approval is stale")
            approved_caps.update(item["approved_capabilities"])
        def gate_active():
            return registry.maintenance_status(
                tenant_id=node["tenant_id"], node_id=node["node_id"],
                instance_id=request.instance_id)["maintenance_active"]

        try:
            deadline = time.monotonic() + request.wait_seconds
            while True:
                if gate_active():
                    return {"task": None, "maintenance": True}
                # No reservation exists for empty/in-flight polls. The queue
                # obtains capacity, lease and ledger row in one transaction.
                task = task_queue.claim_next(
                    tenant_id=node["tenant_id"], node_id=node["node_id"],
                    lease_owner_id=owner, capabilities=sorted(approved_caps),
                    agent_runtime_ids=[request.runtime_id], lease_seconds=60,
                    admitted_instance_id=request.instance_id, execution_protocol=request.execution_protocol)
                if task is not None:
                    return {"task": task, "maintenance": False}
                if gate_active():
                    return {"task": None, "maintenance": True}
                if time.monotonic() >= deadline:
                    return {"task": None, "maintenance": False}
                time.sleep(0.5)
        except Exception as exc:
            _http_error(exc)

    @router.post("/agent-nodes/tasks/{task_id}/workspace")
    def assign_task_workspace(task_id: str, request: WorkspaceAssignRequest,
                              node=Depends(authenticated_node)):
        owner = lease_owner(node, request.instance_id)
        try:
            return task_queue.assign_claimed_workspace(
                tenant_id=node["tenant_id"], task_id=task_id,
                node_id=node["node_id"], lease_owner_id=owner,
                fencing_token=request.fencing_token, execution_id=request.execution_id,
                workspace_id=request.workspace_id)
        except Exception as exc:
            _http_error(exc)

    @router.post("/agent-nodes/tasks/{task_id}/start")
    def start_task(task_id: str, request: TaskLeaseRequest,
                   node=Depends(authenticated_node)):
        owner = lease_owner(node, request.instance_id)
        try:
            return task_queue.start(
                tenant_id=node["tenant_id"], task_id=task_id, node_id=node["node_id"],
                lease_owner_id=owner, fencing_token=request.fencing_token, execution_id=request.execution_id)
        except Exception as exc:
            _http_error(exc)

    @router.post("/agent-nodes/tasks/{task_id}/renew")
    def renew_task(task_id: str, request: TaskLeaseRequest,
                   node=Depends(authenticated_node)):
        owner = lease_owner(node, request.instance_id)
        try:
            return task_queue.renew_lease(
                tenant_id=node["tenant_id"], task_id=task_id, node_id=node["node_id"],
                lease_owner_id=owner, fencing_token=request.fencing_token, execution_id=request.execution_id,
                lease_seconds=request.lease_seconds)
        except Exception as exc:
            _http_error(exc)

    @router.get("/agent-nodes/tasks/{task_id}")
    def get_task(task_id: str, instance_id: str = Query(..., min_length=1, max_length=256),
                 fencing_token: int = Query(..., ge=1),
                 execution_id: str | None = Query(None, pattern=r"^[a-f0-9]{32}$"),
                 node=Depends(authenticated_node)):
        owner = lease_owner(node, instance_id)
        try:
            return task_queue.get_owned_task(
                tenant_id=node["tenant_id"], task_id=task_id, node_id=node["node_id"],
                lease_owner_id=owner, fencing_token=fencing_token, execution_id=execution_id)
        except Exception as exc:
            _http_error(exc)

    @router.post("/agent-nodes/tasks/{task_id}/events")
    def append_task_event(task_id: str, request: TaskEventRequest,
                          node=Depends(authenticated_node)):
        owner = lease_owner(node, request.instance_id)
        try:
            return task_queue.append_event(
                tenant_id=node["tenant_id"], task_id=task_id,
                execution_id=request.execution_id, node_id=node["node_id"],
                lease_owner_id=owner, fencing_token=request.fencing_token,
                sequence=request.sequence, event_type=request.event_type,
                payload=request.payload)
        except Exception as exc:
            _http_error(exc)

    @router.post("/agent-nodes/tasks/{task_id}/complete")
    def complete_task(task_id: str, request: TaskCompleteRequest,
                      node=Depends(authenticated_node)):
        owner = lease_owner(node, request.instance_id)
        try:
            result = task_queue.complete(
                tenant_id=node["tenant_id"], task_id=task_id, node_id=node["node_id"],
                lease_owner_id=owner, fencing_token=request.fencing_token, execution_id=request.execution_id,
                result=request.result, **({"change_package": request.change_package}
                                          if request.change_package is not None else {}))
            return result
        except Exception as exc:
            _http_error(exc)

    @router.post("/agent-nodes/tasks/{task_id}/fail")
    def fail_task(task_id: str, request: TaskFailRequest,
                  node=Depends(authenticated_node)):
        owner = lease_owner(node, request.instance_id)
        try:
            result = task_queue.fail(
                tenant_id=node["tenant_id"], task_id=task_id, node_id=node["node_id"],
                lease_owner_id=owner, fencing_token=request.fencing_token, execution_id=request.execution_id,
                error_code=request.error_code, error=request.error,
                retry_delay_seconds=request.retry_delay_seconds)
            return result
        except Exception as exc:
            _http_error(exc)

    @router.post("/agent-nodes/tasks/{task_id}/cancelled")
    def acknowledge_cancel(task_id: str, request: TaskLeaseRequest,
                           node=Depends(authenticated_node)):
        owner = lease_owner(node, request.instance_id)
        try:
            result = task_queue.acknowledge_cancel(
                tenant_id=node["tenant_id"], task_id=task_id, node_id=node["node_id"],
                lease_owner_id=owner, fencing_token=request.fencing_token, execution_id=request.execution_id)
            return result
        except Exception as exc:
            _http_error(exc)

    app.include_router(router)


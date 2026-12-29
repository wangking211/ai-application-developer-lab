"""In-memory, policy-enforced tool router for LAB-004B/H.

Only trusted application code registers tools and supplies actor/reviewer claims.
The process-local state is not a durable audit ledger or exactly-once guarantee.
"""
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
import json
from threading import RLock
import uuid
from typing import Any, Callable


def _now():
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class ActorContext:
    user_id: str
    tenant_id: str
    roles: tuple[str, ...] = ()


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    handler: Callable[..., Any]
    parameters: dict[str, type]
    required_roles: tuple[str, ...] = ()
    risk_level: str = "low"
    requires_approval: bool = False
    # Actor is injected by the router, never accepted as a model argument.
    with_actor: bool = False
    # Disable replay for dynamic ACL-protected reads.
    allow_idempotency: bool = True
    allowed_tenants: tuple[str, ...] = ()


@dataclass
class ApprovalRequest:
    approval_id: str
    tool_name: str
    args: dict
    actor_user_id: str
    tenant_id: str
    status: str = "pending"
    decided_by: str | None = None
    execution_id: str = ""
    actor_roles: tuple[str, ...] = ()


@dataclass
class ToolExecution:
    execution_id: str
    tool_name: str
    tenant_id: str
    actor_user_id: str
    status: str
    started_at: str
    finished_at: str | None = None
    result: Any = None
    error: str | None = None
    approval_id: str | None = None
    idempotency_key: str | None = None


class ToolRouter:
    def __init__(self, *, max_calls_per_actor: int = 100,
                 max_executions: int = 1000, max_input_bytes: int = 16384,
                 max_result_bytes: int = 65536,
                 resolve_actor: Callable[[str, str], ActorContext] | None = None):
        if min(max_calls_per_actor, max_executions, max_input_bytes, max_result_bytes) < 1:
            raise ValueError("router limits must be positive")
        self._tools: dict[str, ToolDefinition] = {}
        self._approvals: dict[str, ApprovalRequest] = {}
        self._executions: dict[str, ToolExecution] = {}
        self._idempotent: dict[tuple[str, str, str], tuple[str, str]] = {}
        self._usage: dict[tuple[str, str], int] = {}
        self._events: dict[str, list[dict]] = {}
        self._lock = RLock()
        self._max_calls = max_calls_per_actor
        self._max_executions = max_executions
        self._max_input = max_input_bytes
        self._max_result = max_result_bytes
        self._resolve_actor = resolve_actor

    @property
    def approvals(self):
        """Trusted operator-only snapshot; never expose wholesale to a client."""
        with self._lock:
            return deepcopy(self._approvals)

    @property
    def executions(self):
        """Trusted operator-only snapshot; use trace for caller-scoped access."""
        with self._lock:
            return deepcopy(list(self._executions.values()))

    def register(self, tool: ToolDefinition) -> None:
        with self._lock:
            if not tool.name or tool.name in self._tools:
                raise ValueError("tool name must be unique")
            if tool.risk_level not in {"low", "medium", "high"}:
                raise ValueError("invalid risk level")
            if any(type(k) is not str or v not in (str, int, float, bool, list, dict)
                   for k, v in tool.parameters.items()):
                raise ValueError("parameters must use supported JSON types")
            if tool.with_actor and "actor" in tool.parameters:
                raise ValueError("actor is reserved for trusted context")
            self._tools[tool.name] = replace(tool, parameters=dict(tool.parameters),
                                             required_roles=tuple(tool.required_roles),
                                             allowed_tenants=tuple(tool.allowed_tenants))

    def list_tools(self, actor: ActorContext | None = None) -> list[dict]:
        """Trusted catalog when actor omitted; filtered catalog otherwise."""
        if actor is not None:
            self._check_actor(actor)
        with self._lock:
            return [{"name": t.name, "description": t.description,
                     "risk_level": t.risk_level,
                     "requires_approval": t.requires_approval or t.risk_level == "high",
                     "parameters": {k: v.__name__ for k, v in t.parameters.items()}}
                    for t in sorted(self._tools.values(), key=lambda x: x.name)
                    if actor is None or (
                        (not t.required_roles or set(t.required_roles).intersection(actor.roles))
                        and (not t.allowed_tenants or actor.tenant_id in t.allowed_tenants))]

    @staticmethod
    def _json(value, limit):
        # JSON round-trip rejects NaN/Infinity and produces defensive copies.
        def check(v, depth=0):
            if depth > 32:
                raise ValueError("JSON nesting limit exceeded")
            if type(v) is dict:
                if any(type(k) is not str for k in v):
                    raise ValueError("JSON object keys must be strings")
                for child in v.values():
                    check(child, depth + 1)
            elif type(v) is list:
                for child in v:
                    check(child, depth + 1)
            elif type(v) not in (str, int, float, bool, type(None)):
                raise ValueError("unsupported JSON value")
        check(value)
        raw = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":"))
        if len(raw.encode("utf-8")) > limit:
            raise ValueError("JSON byte limit exceeded")
        return raw

    def _validate(self, tool: ToolDefinition, args: dict) -> tuple[dict, str]:
        if type(args) is not dict:
            raise ValueError("tool args must be an object")
        raw = self._json(args, self._max_input)
        if set(args) != set(tool.parameters):
            raise ValueError("tool argument names do not match schema")
        for name, expected in tool.parameters.items():
            if type(args[name]) is not expected:
                raise ValueError(f"{name} must be {expected.__name__}")
        return json.loads(raw), raw

    @staticmethod
    def _check_actor(actor):
        if (not isinstance(actor, ActorContext) or not isinstance(actor.user_id, str)
                or not actor.user_id.strip() or not isinstance(actor.tenant_id, str)
                or not actor.tenant_id.strip() or not isinstance(actor.roles, tuple)
                or any(not isinstance(role, str) for role in actor.roles)):
            raise PermissionError("authenticated actor context required")

    def _authorize(self, tool, actor):
        self._check_actor(actor)
        if tool.allowed_tenants and actor.tenant_id not in tool.allowed_tenants:
            raise PermissionError("tool is not permitted for this tenant")
        if tool.required_roles and not set(tool.required_roles).intersection(actor.roles):
            raise PermissionError("actor lacks required role")

    def _event(self, item, action, by):
        self._events.setdefault(item.execution_id, []).append({
            "action": action, "status": item.status, "at": _now(), "by": by,
        })

    @staticmethod
    def _response(item):
        return {"status": item.status, "execution_id": item.execution_id,
                "approval_id": item.approval_id, "result": deepcopy(item.result),
                "error": item.error}

    def submit(self, name: str, args: dict, actor: ActorContext, *,
               idempotency_key: str | None = None) -> dict:
        self._check_actor(actor)
        with self._lock:
            tool = self._tools.get(name)
            if tool is None:
                raise PermissionError("tool is not registered")
            self._authorize(tool, actor)
            snapshot, raw = self._validate(tool, args)
            key = None
            if idempotency_key is not None:
                if (not tool.allow_idempotency or type(idempotency_key) is not str
                        or not idempotency_key.strip() or len(idempotency_key) > 128):
                    raise ValueError("idempotency key is not allowed or invalid")
                key = (actor.tenant_id, actor.user_id, idempotency_key)
            fingerprint = sha256(json.dumps([name, raw, sorted(set(actor.roles))],
                                            ensure_ascii=False).encode()).hexdigest()
            if key in self._idempotent:
                old_hash, execution_id = self._idempotent[key]
                if old_hash != fingerprint:
                    raise ValueError("idempotency key conflicts with original request")
                return {**self._response(self._executions[execution_id]),
                        "idempotent_replay": True}
            scope = (actor.tenant_id, actor.user_id)
            if (self._usage.get(scope, 0) >= self._max_calls
                    or len(self._executions) >= self._max_executions):
                raise PermissionError("tool execution budget exhausted")
            self._usage[scope] = self._usage.get(scope, 0) + 1
            gated = tool.requires_approval or tool.risk_level == "high"
            item = ToolExecution(uuid.uuid4().hex, name, actor.tenant_id,
                                 actor.user_id, "awaiting_approval" if gated else "running",
                                 _now(), idempotency_key=idempotency_key)
            self._executions[item.execution_id] = item
            if key is not None:
                self._idempotent[key] = (fingerprint, item.execution_id)
            self._event(item, "submitted", actor.user_id)
            if gated:
                item.approval_id = uuid.uuid4().hex
                self._approvals[item.approval_id] = ApprovalRequest(
                    item.approval_id, name, snapshot, actor.user_id, actor.tenant_id,
                    execution_id=item.execution_id, actor_roles=actor.roles)
                self._event(item, "approval_required", actor.user_id)
                return self._response(item)
            self._event(item, "started", actor.user_id)
        return self._execute(tool, snapshot, actor, item)

    def _review_request(self, approval_id, reviewer):
        self._check_actor(reviewer)
        request = self._approvals.get(approval_id)
        if request is None:
            raise KeyError("approval request not found")
        if request.tenant_id != reviewer.tenant_id:
            raise PermissionError("cross-tenant approval denied")
        if not set(reviewer.roles).intersection({"admin", "approver"}):
            raise PermissionError("approver role required")
        if request.actor_user_id == reviewer.user_id:
            raise PermissionError("self approval denied")
        return request

    def approval_detail(self, approval_id: str, reviewer: ActorContext) -> dict:
        """A distinct same-tenant reviewer can inspect the exact proposed payload."""
        with self._lock:
            return deepcopy(vars(self._review_request(approval_id, reviewer)))

    def decide(self, approval_id: str, reviewer: ActorContext, *, approved: bool) -> dict:
        if type(approved) is not bool:
            raise ValueError("approval decision must be boolean")
        with self._lock:
            request = self._review_request(approval_id, reviewer)
            if request.status != "pending":
                raise ValueError("approval request already decided")
            item = self._executions[request.execution_id]
            tool = self._tools[request.tool_name]
            actor = ActorContext(request.actor_user_id, request.tenant_id, request.actor_roles)
            if approved:
                # A real service should resolve current authenticated claims here.
                if self._resolve_actor is not None:
                    fresh = self._resolve_actor(request.tenant_id, request.actor_user_id)
                    self._check_actor(fresh)
                    if (fresh.tenant_id, fresh.user_id) != (actor.tenant_id, actor.user_id):
                        raise PermissionError("actor resolution mismatch")
                    if set(fresh.roles) != set(actor.roles):
                        raise PermissionError("actor roles changed; resubmit for approval")
                    actor = fresh
                self._authorize(tool, actor)
                snapshot, _ = self._validate(tool, request.args)
            request.status = "approved" if approved else "rejected"
            request.decided_by = reviewer.user_id
            item.status = "running" if approved else "rejected"
            self._event(item, request.status, reviewer.user_id)
            if not approved:
                item.finished_at = _now()
                return self._response(item)
            self._event(item, "started", actor.user_id)
        return self._execute(tool, snapshot, actor, item)

    def _execute(self, tool, args, actor, item):
        result = None
        error = None
        try:
            payload = tool.handler(actor, **args) if tool.with_actor else tool.handler(**args)
            result = json.loads(self._json(payload, self._max_result))
            status = "succeeded"
        except Exception as exc:
            status, error = "failed", type(exc).__name__
        with self._lock:
            item.status, item.result, item.error = status, result, error
            item.finished_at = _now()
            self._event(item, status, actor.user_id)
            return self._response(item)

    def trace(self, execution_id: str, actor: ActorContext) -> dict:
        """Tenant-scoped metadata only: no arguments, raw result or key."""
        self._check_actor(actor)
        with self._lock:
            item = self._executions.get(execution_id)
            if item is None:
                raise KeyError("execution not found")
            if item.tenant_id != actor.tenant_id:
                raise PermissionError("cross-tenant trace denied")
            if item.actor_user_id != actor.user_id and not set(actor.roles).intersection({"admin", "auditor"}):
                raise PermissionError("trace access denied")
            return {**{k: v for k, v in vars(item).items()
                       if k not in {"result", "idempotency_key"}},
                    "events": deepcopy(self._events[execution_id])}

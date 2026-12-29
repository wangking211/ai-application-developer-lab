"""Policy-enforced tool router with approvals, idempotency and audit trace.

In-memory teaching implementation only. Production systems need durable storage,
trusted authentication context, distributed idempotency and tamper-evident audit.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
import uuid
from typing import Any, Callable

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
    risk_level: str = "low"  # low | medium | high
    requires_approval: bool = False

@dataclass
class ApprovalRequest:
    approval_id: str
    tool_name: str
    args: dict
    actor_user_id: str
    tenant_id: str
    status: str = "pending"
    decided_by: str | None = None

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
    def __init__(self):
        self._tools: dict[str, ToolDefinition] = {}
        self.approvals: dict[str, ApprovalRequest] = {}
        self.executions: list[ToolExecution] = []
        self._idempotent: dict[tuple[str,str], ToolExecution] = {}
    def register(self, tool: ToolDefinition) -> None:
        if not tool.name or tool.name in self._tools: raise ValueError("tool name must be unique")
        if tool.risk_level not in {"low","medium","high"}: raise ValueError("invalid risk level")
        self._tools[tool.name]=tool
    def list_tools(self) -> list[dict]:
        return [{"name":t.name,"description":t.description,"risk_level":t.risk_level,
                 "requires_approval":t.requires_approval,"parameters":{k:v.__name__ for k,v in t.parameters.items()}}
                for t in sorted(self._tools.values(),key=lambda x:x.name)]
    @staticmethod
    def _validate(tool: ToolDefinition,args: dict) -> None:
        if not isinstance(args,dict): raise ValueError("tool args must be an object")
        unknown=set(args)-set(tool.parameters)
        missing=set(tool.parameters)-set(args)
        if unknown: raise ValueError(f"unknown arguments: {sorted(unknown)}")
        if missing: raise ValueError(f"missing arguments: {sorted(missing)}")
        for name,expected in tool.parameters.items():
            value=args[name]
            if expected is int and isinstance(value,bool): raise ValueError(f"{name} must be int")
            if not isinstance(value,expected): raise ValueError(f"{name} must be {expected.__name__}")
    def _authorize(self,tool: ToolDefinition,actor: ActorContext) -> None:
        if not actor.user_id or not actor.tenant_id: raise PermissionError("authenticated actor context required")
        if tool.required_roles and not set(tool.required_roles).intersection(actor.roles):
            raise PermissionError("actor lacks required role")
    def submit(self,name: str,args: dict,actor: ActorContext,*,idempotency_key: str|None=None) -> dict:
        tool=self._tools.get(name)
        if tool is None: raise PermissionError("tool is not registered")
        self._authorize(tool,actor); self._validate(tool,args)
        if idempotency_key:
            cached=self._idempotent.get((actor.tenant_id,idempotency_key))
            if cached: return {"status":cached.status,"execution_id":cached.execution_id,"approval_id":cached.approval_id,"result":cached.result,"idempotent_replay":True}
        if tool.requires_approval or tool.risk_level == "high":
            approval_id=uuid.uuid4().hex
            approval=ApprovalRequest(approval_id,name,dict(args),actor.user_id,actor.tenant_id)
            self.approvals[approval_id]=approval
            execution=self._record(name,actor,"awaiting_approval",approval_id=approval_id,idempotency_key=idempotency_key)
            return {"status":"awaiting_approval","execution_id":execution.execution_id,"approval_id":approval_id}
        return self._execute(tool,args,actor,idempotency_key=idempotency_key)
    def decide(self,approval_id: str,reviewer: ActorContext,*,approved: bool) -> dict:
        request=self.approvals.get(approval_id)
        if request is None: raise KeyError("approval request not found")
        if request.tenant_id != reviewer.tenant_id: raise PermissionError("cross-tenant approval denied")
        if not set(reviewer.roles).intersection({"admin","approver"}): raise PermissionError("approver role required")
        if request.status != "pending": raise ValueError("approval request already decided")
        request.status="approved" if approved else "rejected"; request.decided_by=reviewer.user_id
        if not approved:
            execution=self._record(request.tool_name,reviewer,"rejected",approval_id=approval_id)
            return {"status":"rejected","execution_id":execution.execution_id}
        tool=self._tools[request.tool_name]
        actor=ActorContext(request.actor_user_id,request.tenant_id,())
        # Re-check role policy using the original submitter context is not possible from
        # untrusted request fields; approval records should persist trusted actor claims.
        # For this demo, approval-gated tools must not require an additional role.
        if tool.required_roles: raise PermissionError("approval demo requires no extra role-gated tool")
        return self._execute(tool,request.args,actor,approval_id=approval_id)
    def _record(self,name,actor,status,*,approval_id=None,idempotency_key=None,result=None,error=None):
        item=ToolExecution(uuid.uuid4().hex,name,actor.tenant_id,actor.user_id,status,
            datetime.now(timezone.utc).isoformat(),approval_id=approval_id,
            idempotency_key=idempotency_key,result=result,error=error)
        self.executions.append(item)
        if idempotency_key: self._idempotent[(actor.tenant_id,idempotency_key)]=item
        return item
    def _execute(self,tool,args,actor,*,approval_id=None,idempotency_key=None):
        item=self._record(tool.name,actor,"running",approval_id=approval_id,idempotency_key=idempotency_key)
        try:
            result=tool.handler(**args)
            item.status="succeeded"; item.result=result
            return {"status":"succeeded","execution_id":item.execution_id,"approval_id":approval_id,"result":result}
        except Exception as exc:
            item.status="failed"; item.error=type(exc).__name__
            return {"status":"failed","execution_id":item.execution_id,"error":type(exc).__name__}
        finally:
            item.finished_at=datetime.now(timezone.utc).isoformat()
    def trace(self,execution_id: str,actor: ActorContext) -> dict:
        for item in self.executions:
            if item.execution_id==execution_id:
                if item.tenant_id!=actor.tenant_id: raise PermissionError("cross-tenant trace denied")
                if item.actor_user_id!=actor.user_id and not set(actor.roles).intersection({"admin","auditor"}):
                    raise PermissionError("trace access denied")
                return {k:v for k,v in item.__dict__.items()}
        raise KeyError("execution not found")

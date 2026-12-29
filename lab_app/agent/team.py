"""Deterministic multi-agent team orchestration for LAB-004C.

This teaching runtime uses registered Python handlers rather than an LLM planner.
It demonstrates task dependencies, shared context, retries and traceability.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable
import uuid

@dataclass(frozen=True)
class AgentDefinition:
    name: str
    role: str
    capabilities: tuple[str, ...]
    handler: Callable[[dict, dict], dict]

@dataclass(frozen=True)
class TeamTask:
    task_id: str
    agent_name: str
    instruction: str
    depends_on: tuple[str, ...] = ()
    max_retries: int = 0

@dataclass
class TaskTrace:
    task_id: str
    agent_name: str
    status: str
    attempts: int
    started_at: str
    finished_at: str | None = None
    error: str | None = None

@dataclass
class TeamRun:
    run_id: str
    tenant_id: str
    status: str
    outputs: dict[str, dict] = field(default_factory=dict)
    traces: list[TaskTrace] = field(default_factory=list)
    shared_context: dict = field(default_factory=dict)

class AgentTeam:
    def __init__(self):
        self.agents: dict[str, AgentDefinition] = {}
    def register(self, agent: AgentDefinition) -> None:
        if not agent.name or agent.name in self.agents: raise ValueError("agent name must be unique")
        self.agents[agent.name]=agent
    @staticmethod
    def _validate_tasks(tasks: list[TeamTask], agents: dict[str,AgentDefinition]) -> list[TeamTask]:
        by_id={t.task_id:t for t in tasks}
        if len(by_id)!=len(tasks) or any(not t.task_id for t in tasks): raise ValueError("task IDs must be unique and non-empty")
        for task in tasks:
            if task.agent_name not in agents: raise ValueError(f"unknown agent: {task.agent_name}")
            if task.max_retries<0: raise ValueError("max_retries cannot be negative")
            if any(dep not in by_id for dep in task.depends_on): raise ValueError(f"unknown dependency in task {task.task_id}")
            if task.task_id in task.depends_on: raise ValueError("task cannot depend on itself")
        # Topological ordering; reject cycles before executing any handler.
        remaining={t.task_id:t for t in tasks}; ordered=[]; completed=set()
        while remaining:
            ready=[t for t in remaining.values() if set(t.depends_on)<=completed]
            if not ready: raise ValueError("task dependency cycle detected")
            for task in ready:
                ordered.append(task); completed.add(task.task_id); remaining.pop(task.task_id)
        return ordered
    def run(self, tasks: list[TeamTask], *, tenant_id: str, user_input: str,
            initial_context: dict | None=None) -> TeamRun:
        if not tenant_id.strip(): raise ValueError("tenant_id is required")
        ordered=self._validate_tasks(tasks,self.agents)
        run=TeamRun(uuid.uuid4().hex,tenant_id,"running",shared_context=dict(initial_context or {}))
        run.shared_context["user_input"]=user_input
        for task in ordered:
            agent=self.agents[task.agent_name]
            dependencies={dep:run.outputs[dep] for dep in task.depends_on}
            trace=TaskTrace(task.task_id,task.agent_name,"running",0,datetime.now(timezone.utc).isoformat())
            run.traces.append(trace)
            last_error=None
            for attempt in range(task.max_retries+1):
                trace.attempts=attempt+1
                try:
                    result=agent.handler({"task_id":task.task_id,"instruction":task.instruction,
                        "dependencies":dependencies,"tenant_id":tenant_id},dict(run.shared_context))
                    if not isinstance(result,dict): raise TypeError("agent handler must return a dict")
                    run.outputs[task.task_id]=result
                    # Namespaced outputs avoid collisions between agents.
                    run.shared_context[f"agent:{agent.name}:{task.task_id}"]=result
                    trace.status="succeeded"; last_error=None; break
                except Exception as exc:
                    last_error=type(exc).__name__
            trace.finished_at=datetime.now(timezone.utc).isoformat()
            if last_error:
                trace.status="failed"; trace.error=last_error; run.status="failed"
                return run
        run.status="succeeded"
        return run

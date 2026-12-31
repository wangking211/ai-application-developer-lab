"""LAB-005I-01A: durable tenant-scoped Agent task queue for PostgreSQL.

This queue is intentionally separate from the GitHub webhook delivery queue.
It provides atomic claims, leases with fencing tokens, dependency gating,
bounded retries, cancellation, and idempotent execution events.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from lab_app.agent.workspace import require_commit_sha


def _now():
    return datetime.now(timezone.utc)


class NodeCapacityError(RuntimeError):
    """The registered Node has no free execution slot."""


class ReservationConflictError(RuntimeError):
    """Reservation accounting is inconsistent; never guess a release."""


class PostgresAgentTaskQueue:
    def __init__(self, state_store, *, max_payload_bytes: int = 256 * 1024,
                 max_event_bytes: int = 64 * 1024):
        if not 1024 <= max_payload_bytes <= 2 * 1024 * 1024:
            raise ValueError("max_payload_bytes must be between 1 KiB and 2 MiB")
        if not 1024 <= max_event_bytes <= 512 * 1024:
            raise ValueError("max_event_bytes must be between 1 KiB and 512 KiB")
        if not callable(getattr(state_store, "_connect", None)):
            raise TypeError("a PostgreSQL state store is required")
        self.store = state_store
        self.max_payload_bytes = max_payload_bytes
        self.max_event_bytes = max_event_bytes
        with self.store._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS agent_tasks (
                    task_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    workspace_id TEXT,
                    task_type TEXT NOT NULL,
                    agent_runtime_id TEXT,
                    required_capabilities JSONB NOT NULL DEFAULT '[]'::jsonb,
                    payload JSONB NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    priority INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 5,
                    available_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    assigned_node_id TEXT,
                    affinity_node_id TEXT,
                    lease_owner_id TEXT,
                    lease_until TIMESTAMPTZ,
                    fencing_token BIGINT NOT NULL DEFAULT 0,
                    idempotency_key TEXT,
                    last_error_code TEXT,
                    last_error TEXT,
                    result JSONB,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    started_at TIMESTAMPTZ,
                    finished_at TIMESTAMPTZ,
                    UNIQUE (tenant_id, idempotency_key)
                )
            """)
            conn.execute("""
                ALTER TABLE agent_tasks
                ADD COLUMN IF NOT EXISTS affinity_node_id TEXT,
                ADD COLUMN IF NOT EXISTS lease_instance_id TEXT,
                ADD COLUMN IF NOT EXISTS reservation_id TEXT,
                ADD COLUMN IF NOT EXISTS execution_id TEXT
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS agent_task_reservations (
                    reservation_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    instance_id TEXT NOT NULL,
                    task_id TEXT NOT NULL REFERENCES agent_tasks(task_id),
                    fencing_token BIGINT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    released_at TIMESTAMPTZ,
                    release_reason TEXT,
                    UNIQUE(task_id,fencing_token),
                    CHECK ((released_at IS NULL) = (release_reason IS NULL))
                )
            """)
            conn.execute("""
                ALTER TABLE agent_task_reservations
                ADD COLUMN IF NOT EXISTS execution_id TEXT,
                ADD COLUMN IF NOT EXISTS execution_started_at TIMESTAMPTZ
            """)
            conn.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_task_reservations_execution
                  ON agent_task_reservations(execution_id) WHERE execution_id IS NOT NULL
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS agent_task_recovery_decisions (
                    tenant_id TEXT NOT NULL,
                    operation_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    instance_id TEXT NOT NULL,
                    maintenance_id TEXT NOT NULL,
                    task_id TEXT NOT NULL REFERENCES agent_tasks(task_id),
                    reservation_id TEXT NOT NULL REFERENCES agent_task_reservations(reservation_id),
                    fencing_token BIGINT NOT NULL,
                    expected_status TEXT NOT NULL,
                    expected_lease_until TIMESTAMPTZ NOT NULL,
                    actor TEXT NOT NULL,
                    evidence_ref TEXT NOT NULL,
                    service_stopped_attested BOOLEAN NOT NULL CHECK (service_stopped_attested),
                    processes_quiesced_attested BOOLEAN NOT NULL CHECK (processes_quiesced_attested),
                    side_effects_reviewed_attested BOOLEAN NOT NULL CHECK (side_effects_reviewed_attested),
                    outcome TEXT NOT NULL CHECK (outcome IN ('dead_letter','cancelled')),
                    decided_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                    PRIMARY KEY (tenant_id,operation_id),
                    UNIQUE(task_id,fencing_token)
                )
            """)
            conn.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_task_reservations_one_held
                  ON agent_task_reservations(task_id) WHERE released_at IS NULL
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_task_reservations_node_held
                  ON agent_task_reservations(tenant_id,node_id) WHERE released_at IS NULL
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_tasks_claimable
                ON agent_tasks(status, available_at, priority DESC, created_at)
                WHERE status IN ('queued','retry_wait')
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_tasks_tenant_run
                ON agent_tasks(tenant_id, run_id, created_at)
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_tasks_expired_lease
                ON agent_tasks(lease_until)
                WHERE status IN ('claimed','running','cancel_requested')
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_tasks_active_node
                ON agent_tasks(tenant_id,assigned_node_id)
                WHERE status IN ('claimed','running','cancel_requested')
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS agent_task_dependencies (
                    tenant_id TEXT NOT NULL,
                    task_id TEXT NOT NULL REFERENCES agent_tasks(task_id) ON DELETE CASCADE,
                    depends_on_task_id TEXT NOT NULL REFERENCES agent_tasks(task_id),
                    PRIMARY KEY (tenant_id, task_id, depends_on_task_id),
                    CHECK (task_id <> depends_on_task_id)
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_task_dependencies_parent
                ON agent_task_dependencies(tenant_id, depends_on_task_id)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS agent_change_packages (
                    package_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    task_id TEXT NOT NULL UNIQUE REFERENCES agent_tasks(task_id) ON DELETE CASCADE,
                    manifest JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS agent_execution_events (
                    event_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    task_id TEXT NOT NULL REFERENCES agent_tasks(task_id) ON DELETE CASCADE,
                    execution_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    sequence BIGINT NOT NULL,
                    event_type TEXT NOT NULL,
                    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    payload JSONB NOT NULL,
                    UNIQUE(task_id, execution_id, sequence)
                )
            """)
            conn.execute("""
                ALTER TABLE agent_execution_events
                ADD COLUMN IF NOT EXISTS fencing_token BIGINT,
                ADD COLUMN IF NOT EXISTS lease_owner_id TEXT
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_execution_events_task_time
                ON agent_execution_events(tenant_id, task_id, occurred_at)
            """)

    @staticmethod
    def _required(value: str, name: str, limit: int = 256) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise ValueError(f"{name} must be a non-empty string up to {limit} characters")
        return value.strip()

    @staticmethod
    def _json(value: Any, name: str, limit: int) -> str:
        try:
            raw = json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} must be valid JSON") from exc
        if len(raw.encode("utf-8")) > limit:
            raise ValueError(f"{name} exceeds {limit} bytes")
        return raw

    @staticmethod
    def _row(row):
        if row is None:
            return None
        return dict(row)

    @staticmethod
    def _planned_workspace(task_type, payload):
        return task_type in ("coding", "test") and any(
            k in payload for k in ("baseline_required", "base_commit", "artifact_refs"))

    @classmethod
    def _validate_plan_payload(cls, task_type, payload):
        if "change_package_required" in payload and (
                task_type != "coding" or payload["change_package_required"] is not True
                or payload.get("baseline_required") is not True):
            raise ValueError("change exchange requires a pinned coding task")
        if cls._planned_workspace(task_type, payload):
            if payload.get("baseline_required") is not True:
                raise ValueError("approved execution baseline required for planned workspace task")
            require_commit_sha(payload.get("base_commit"))
            cls._required(payload.get("repository_id"), "repository_id")

    @classmethod
    def _validate_parent_lineage(cls, task_type, payload, parent_type, parent_payload):
        if cls._planned_workspace(task_type, payload):
            if (parent_type not in ("coding", "test")
                    or parent_payload.get("baseline_required") is not True
                    or parent_payload.get("base_commit") != payload.get("base_commit")
                    or parent_payload.get("repository_id") != payload.get("repository_id")):
                raise ValueError("planned workspace predecessor must share repository and baseline")

    def enqueue(self, *, tenant_id: str, project_id: str, run_id: str,
                task_type: str, payload: dict, workspace_id: str | None = None,
                agent_runtime_id: str | None = None,
                required_capabilities: list[str] | None = None,
                depends_on: list[str] | None = None, priority: int = 0,
                max_attempts: int = 5, available_at=None,
                idempotency_key: str | None = None) -> dict:
        tenant_id = self._required(tenant_id, "tenant_id")
        project_id = self._required(project_id, "project_id")
        run_id = self._required(run_id, "run_id")
        task_type = self._required(task_type, "task_type", 100)
        if workspace_id is not None:
            workspace_id = self._required(workspace_id, "workspace_id")
        if agent_runtime_id is not None:
            agent_runtime_id = self._required(agent_runtime_id, "agent_runtime_id")
        if not isinstance(payload, dict):
            raise ValueError("payload must be an object")
        self._validate_plan_payload(task_type, payload)
        payload_json = self._json(payload, "payload", self.max_payload_bytes)
        capabilities = required_capabilities or []
        if (not isinstance(capabilities, list)
                or any(not isinstance(x, str) or not x.strip() for x in capabilities)
                or len(capabilities) > 50):
            raise ValueError("required_capabilities must be a list of up to 50 non-empty strings")
        capabilities = sorted(set(x.strip() for x in capabilities))
        capabilities_json = self._json(capabilities, "required_capabilities", 8192)
        dependencies = depends_on or []
        if (not isinstance(dependencies, list)
                or any(not isinstance(x, str) or not x.strip() for x in dependencies)
                or len(dependencies) > 100):
            raise ValueError("depends_on must be a list of up to 100 task IDs")
        dependencies = [x.strip() for x in dependencies]
        if len(dependencies) != len(set(dependencies)):
            raise ValueError("duplicate dependencies are not allowed")
        if payload.get("change_package_required") is True and (dependencies or workspace_id is not None):
            raise ValueError("change exchange requires an independent provisioned workspace")
        workspace_task = task_type in ("coding", "test")
        if workspace_task and len(dependencies) > 1:
            raise ValueError("coding/test tasks may have at most one workspace predecessor")
        if workspace_task and dependencies and workspace_id is not None:
            raise ValueError("dependent tasks inherit workspace; explicit workspace is not allowed")
        if not isinstance(priority, int) or not -100 <= priority <= 100:
            raise ValueError("priority must be between -100 and 100")
        if not isinstance(max_attempts, int) or not 1 <= max_attempts <= 20:
            raise ValueError("max_attempts must be between 1 and 20")
        if idempotency_key is not None:
            idempotency_key = self._required(idempotency_key, "idempotency_key")
        task_id = uuid.uuid4().hex
        available_at = available_at or _now()
        with self.store._connect() as conn:
            with conn.transaction():
                if idempotency_key:
                    prior = conn.execute("""
                        SELECT * FROM agent_tasks
                        WHERE tenant_id=%s AND idempotency_key=%s FOR UPDATE
                    """, (tenant_id, idempotency_key)).fetchone()
                    if prior:
                        if (prior["project_id"] != project_id or prior["run_id"] != run_id
                                or prior["task_type"] != task_type
                                or prior["payload"] != json.loads(payload_json)):
                            raise ValueError("idempotency key is already bound to another task")
                        return self._row(prior)
                affinity = None
                if dependencies:
                    # Serialize with parent completion. A late child must
                    # inherit an already-completed parent's local Worktree.
                    rows = conn.execute("""
                        SELECT * FROM agent_tasks
                        WHERE tenant_id=%s AND task_id = ANY(%s)
                        ORDER BY task_id FOR UPDATE
                    """, (tenant_id, dependencies)).fetchall()
                    found = {r["task_id"] for r in rows}
                    if found != set(dependencies):
                        raise ValueError("every dependency must exist in the same tenant")
                    if workspace_task:
                        parent = rows[0]
                        if parent["project_id"] != project_id or parent["run_id"] != run_id:
                            raise ValueError("workspace predecessor must belong to the same project/run")
                        self._validate_parent_lineage(task_type, payload, parent["task_type"], parent["payload"])
                        if parent["status"] == "succeeded" and parent["task_type"] in ("coding", "test"):
                            if parent["workspace_id"] is not None:
                                if not parent["assigned_node_id"]:
                                    raise ValueError("completed predecessor workspace lacks Node identity")
                                workspace_id = parent["workspace_id"]
                                affinity = parent["assigned_node_id"]
                            elif self._planned_workspace(task_type, payload):
                                raise ValueError("completed predecessor lacks its approved Worktree")
                conn.execute("""
                    INSERT INTO agent_tasks
                    (task_id,tenant_id,project_id,run_id,workspace_id,task_type,
                     agent_runtime_id,required_capabilities,payload,priority,
                     max_attempts,available_at,idempotency_key,affinity_node_id)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s,%s,%s,%s)
                """, (task_id, tenant_id, project_id, run_id, workspace_id, task_type,
                      agent_runtime_id, capabilities_json, payload_json, priority,
                      max_attempts, available_at, idempotency_key, affinity))
                for parent in dependencies:
                    conn.execute("""
                        INSERT INTO agent_task_dependencies
                        (tenant_id,task_id,depends_on_task_id) VALUES(%s,%s,%s)
                    """, (tenant_id, task_id, parent))
                row = conn.execute(
                    "SELECT * FROM agent_tasks WHERE task_id=%s", (task_id,)).fetchone()
        return self._row(row)

    def enqueue_batch(self, *, tenant_id: str, project_id: str, run_id: str,
                      tasks: list[dict]) -> list[dict]:
        """Atomically create a DAG batch; dependencies reference task_key values."""
        tenant_id = self._required(tenant_id, "tenant_id")
        project_id = self._required(project_id, "project_id")
        run_id = self._required(run_id, "run_id")
        if not isinstance(tasks, list) or not tasks or len(tasks) > 500:
            raise ValueError("tasks must contain between 1 and 500 items")
        prepared = {}
        for item in tasks:
            if not isinstance(item, dict):
                raise ValueError("each task specification must be an object")
            key = self._required(item.get("task_key"), "task_key", 120)
            if key in prepared:
                raise ValueError("task_key values must be unique")
            task_type = self._required(item.get("task_type"), "task_type", 100)
            payload = item.get("payload")
            if not isinstance(payload, dict):
                raise ValueError("task payload must be an object")
            self._validate_plan_payload(task_type, payload)
            payload_json = self._json(payload, "payload", self.max_payload_bytes)
            caps = item.get("required_capabilities", [])
            if (not isinstance(caps, list) or len(caps) > 50
                    or any(not isinstance(x, str) or not x.strip() for x in caps)):
                raise ValueError("required_capabilities must contain up to 50 strings")
            caps_json = self._json(sorted(set(x.strip() for x in caps)),
                                   "required_capabilities", 8192)
            deps = item.get("depends_on", [])
            if (not isinstance(deps, list) or len(deps) > 100
                    or any(not isinstance(x, str) or not x.strip() for x in deps)):
                raise ValueError("depends_on must contain up to 100 task keys")
            deps = [x.strip() for x in deps]
            if len(deps) != len(set(deps)):
                raise ValueError("duplicate dependencies are not allowed")
            if key in deps:
                raise ValueError("task cannot depend on itself")
            if task_type in ("coding", "test") and len(deps) > 1:
                raise ValueError("coding/test tasks may have at most one workspace predecessor")
            priority = item.get("priority", 0)
            max_attempts = item.get("max_attempts", 5)
            if not isinstance(priority, int) or not -100 <= priority <= 100:
                raise ValueError("priority must be between -100 and 100")
            if not isinstance(max_attempts, int) or not 1 <= max_attempts <= 20:
                raise ValueError("max_attempts must be between 1 and 20")
            workspace_id = item.get("workspace_id")
            runtime_id = item.get("agent_runtime_id")
            if payload.get("change_package_required") is True and (deps or workspace_id is not None):
                raise ValueError("change exchange requires an independent provisioned workspace")
            if workspace_id is not None:
                workspace_id = self._required(workspace_id, "workspace_id")
                if task_type in ("coding", "test") and deps:
                    raise ValueError("dependent tasks inherit workspace; explicit workspace is not allowed")
            if runtime_id is not None:
                runtime_id = self._required(runtime_id, "agent_runtime_id", 120)
            available_at = item.get("available_at")
            if available_at is None:
                available_at = _now()
            elif isinstance(available_at, str):
                try:
                    available_at = datetime.fromisoformat(available_at)
                except ValueError as exc:
                    raise ValueError("available_at must be an ISO timestamp") from exc
            if not isinstance(available_at, datetime) or available_at.tzinfo is None:
                raise ValueError("available_at must be timezone-aware")
            prepared[key] = {
                "available_at": available_at,
                "task_type": task_type, "payload_json": payload_json,
                "caps_json": caps_json, "depends_on": deps,
                "priority": priority, "max_attempts": max_attempts,
                "workspace_id": workspace_id, "runtime_id": runtime_id,
            }
        for key, item in prepared.items():
            unknown = set(item["depends_on"]) - set(prepared)
            if unknown:
                raise ValueError(f"unknown dependency task_key(s) for {key}: {sorted(unknown)}")
            for parent_key in item["depends_on"]:
                parent = prepared[parent_key]
                self._validate_parent_lineage(item["task_type"], json.loads(item["payload_json"]),
                                              parent["task_type"], json.loads(parent["payload_json"]))
        # Validate the DAG before any write.
        remaining = {key: set(item["depends_on"]) for key, item in prepared.items()}
        completed = set()
        while remaining:
            ready = [key for key, deps in remaining.items() if deps <= completed]
            if not ready:
                raise ValueError("task dependency cycle detected")
            for key in ready:
                completed.add(key)
                remaining.pop(key)
        ids = {key: uuid.uuid4().hex for key in prepared}
        now = _now()
        with self.store._connect() as conn:
            with conn.transaction():
                for key, item in prepared.items():
                    conn.execute("""
                        INSERT INTO agent_tasks
                        (task_id,tenant_id,project_id,run_id,workspace_id,task_type,
                         agent_runtime_id,required_capabilities,payload,priority,
                         max_attempts,available_at,idempotency_key)
                        VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s,%s,%s)
                    """, (ids[key], tenant_id, project_id, run_id,
                          item["workspace_id"], item["task_type"], item["runtime_id"],
                          item["caps_json"], item["payload_json"], item["priority"],
                          item["max_attempts"], item["available_at"], f"{run_id}:{key}"))
                for key, item in prepared.items():
                    for dependency_key in item["depends_on"]:
                        conn.execute("""
                            INSERT INTO agent_task_dependencies
                            (tenant_id,task_id,depends_on_task_id) VALUES(%s,%s,%s)
                        """, (tenant_id, ids[key], ids[dependency_key]))
                rows = conn.execute("""
                    SELECT * FROM agent_tasks WHERE tenant_id=%s AND run_id=%s
                    ORDER BY created_at,task_id
                """, (tenant_id, run_id)).fetchall()
        by_id = {row["task_id"]: self._row(row) for row in rows}
        return [{**by_id[ids[key]], "task_key": key} for key in prepared]

    def assign_claimed_workspace(self, *, tenant_id: str, task_id: str,
                                   node_id: str, lease_owner_id: str,
                                   fencing_token: int, workspace_id: str, execution_id: str | None = None) -> dict:
        """Bind a Node-local Worktree to a task under the current lease."""
        workspace_id = self._required(workspace_id, "workspace_id")
        with self.store._connect() as conn:
            with conn.transaction():
                current = self._lock_owned(
                    conn, tenant_id=tenant_id, task_id=task_id, node_id=node_id,
                    lease_owner_id=lease_owner_id, fencing_token=fencing_token, execution_id=execution_id)
                if current["status"] != "claimed":
                    raise ValueError("workspace can only be assigned before task start")
                if current["workspace_id"] is not None:
                    if current["workspace_id"] == workspace_id:
                        return self._row(current)
                    raise ValueError("task already has a different workspace")
                row = conn.execute("""
                    UPDATE agent_tasks SET workspace_id=%s,affinity_node_id=%s,updated_at=now()
                    WHERE tenant_id=%s AND task_id=%s AND status='claimed'
                      AND workspace_id IS NULL RETURNING *
                """, (workspace_id, node_id, tenant_id, task_id)).fetchone()
                if row is None:
                    raise ValueError("task workspace assignment conflicted")
        return self._row(row)

    def assign_workspace(self, *, tenant_id: str, task_id: str,
                         workspace_id: str) -> dict:
        workspace_id = self._required(workspace_id, "workspace_id")
        with self.store._connect() as conn:
            row = conn.execute("""
                UPDATE agent_tasks t SET workspace_id=%s,updated_at=now()
                WHERE tenant_id=%s AND task_id=%s AND status='queued'
                  AND workspace_id IS NULL
                  AND (t.task_type NOT IN ('coding','test') OR NOT EXISTS (
                    SELECT 1 FROM agent_task_dependencies d WHERE d.tenant_id=t.tenant_id
                      AND d.task_id=t.task_id))
                  RETURNING *
            """, (workspace_id, tenant_id, task_id)).fetchone()
        if row is None:
            raise ValueError("task is not queued or already has a workspace")
        return self._row(row)

    def activate_run_tasks(self, *, tenant_id: str, run_id: str) -> int:
        """Make a previously staged batch claimable after workspace setup succeeds."""
        with self.store._connect() as conn:
            result = conn.execute("""
                UPDATE agent_tasks SET available_at=now(),updated_at=now()
                WHERE tenant_id=%s AND run_id=%s AND status='queued'
            """, (tenant_id, run_id))
        return result.rowcount

    def claim_next(self, *, tenant_id: str, node_id: str, lease_owner_id: str,
                   capabilities: list[str], agent_runtime_ids: list[str],
                   lease_seconds: int = 60, admitted_instance_id: str | None = None,
                   execution_protocol: int = 2) -> dict | None:
        if type(execution_protocol) is not int or execution_protocol not in (1, 2, 3):
            raise ValueError("unsupported execution protocol")
        tenant_id = self._required(tenant_id, "tenant_id")
        node_id = self._required(node_id, "node_id")
        lease_owner_id = self._required(lease_owner_id, "lease_owner_id")
        if not 5 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 5 and 3600")
        if not isinstance(capabilities, list) or not isinstance(agent_runtime_ids, list):
            raise ValueError("capabilities and agent_runtime_ids must be lists")
        if any(not isinstance(x, str) or not x.strip() for x in capabilities + agent_runtime_ids):
            raise ValueError("capabilities and runtime IDs must contain non-empty strings")
        with self.store._connect() as conn:
            with conn.transaction():
                reservation_id = None
                if admitted_instance_id is not None:
                    admitted_instance_id = self._required(admitted_instance_id, "admitted_instance_id")
                    if lease_owner_id != f"{node_id}:{admitted_instance_id}":
                        raise PermissionError("admitted instance and lease owner mismatch")
                    # Registry row first, then task row. Capacity, task lease
                    # and unique reservation are committed together.
                    admitted = conn.execute("""
                        SELECT * FROM agent_nodes
                        WHERE tenant_id=%s AND node_id=%s AND instance_id=%s
                          AND status='online' AND revoked_at IS NULL
                        FOR UPDATE
                    """, (tenant_id, node_id, admitted_instance_id)).fetchone()
                    if admitted is None:
                        raise PermissionError("Node instance is stale or inactive")
                    if admitted["maintenance_id"] is not None:
                        return None
                    self._validate_reservation_floor(conn, admitted)
                    if admitted["current_concurrency"] >= admitted["max_concurrency"]:
                        raise NodeCapacityError("Agent Node concurrency limit reached")
                    reservation_id = uuid.uuid4().hex
                elif conn.execute("SELECT to_regclass('agent_nodes') AS registry").fetchone()["registry"] is not None:
                    # Keep legacy queue-only callers working for unregistered
                    # workers, but never bypass admission for enrolled Nodes.
                    registered = conn.execute("""
                        SELECT node_id FROM agent_nodes WHERE tenant_id=%s AND node_id=%s FOR SHARE
                    """, (tenant_id, node_id)).fetchone()
                    if registered is not None:
                        return None
                now = _now()
                row = conn.execute("""
                    SELECT t.* FROM agent_tasks t
                    WHERE t.tenant_id=%s
                      AND (t.affinity_node_id IS NULL OR t.affinity_node_id=%s)
                      AND t.status IN ('queued','retry_wait')
                      AND NOT EXISTS (SELECT 1 FROM agent_task_reservations r
                          WHERE r.task_id=t.task_id AND r.released_at IS NULL)
                      AND t.available_at <= %s
                      AND (t.agent_runtime_id IS NULL OR t.agent_runtime_id = ANY(%s))
                      AND t.required_capabilities <@ %s::jsonb
                      -- Protocol 1 Workers cannot check approved immutable Git bases.
                      AND (t.task_type NOT IN ('coding','test')
                        OR NOT (t.payload ?| ARRAY['baseline_required','base_commit','artifact_refs'])
                        OR (%s>=2 AND t.payload->'baseline_required' = 'true'::jsonb
                            AND t.payload->>'base_commit' ~ '^[0-9a-f]{40}([0-9a-f]{24})?$'
                            AND NULLIF(t.payload->>'repository_id','') IS NOT NULL))
                      AND (NOT (t.payload ? 'change_package_required')
                           OR (%s=3 AND %s::text IS NOT NULL AND t.task_type='coding'
                               AND t.payload->'change_package_required'='true'::jsonb
                               AND t.payload->'baseline_required'='true'::jsonb
                               AND NOT EXISTS (SELECT 1 FROM agent_task_dependencies d
                                   WHERE d.tenant_id=t.tenant_id AND d.task_id=t.task_id)))
                      -- Defense in depth for historical rows: never inherit
                      -- one parent's workspace from an ambiguous fan-in.
                      AND (t.task_type NOT IN ('coding','test') OR (
                        (SELECT count(*) FROM agent_task_dependencies d
                          WHERE d.tenant_id=t.tenant_id AND d.task_id=t.task_id) <= 1
                        AND NOT EXISTS (
                          SELECT 1 FROM agent_task_dependencies d
                          JOIN agent_tasks p ON p.task_id=d.depends_on_task_id
                          WHERE d.tenant_id=t.tenant_id AND d.task_id=t.task_id
                            AND (p.tenant_id IS DISTINCT FROM t.tenant_id
                              OR p.project_id IS DISTINCT FROM t.project_id
                              OR p.run_id IS DISTINCT FROM t.run_id
                              OR (p.task_type IN ('coding','test') AND p.workspace_id IS NOT NULL
                                  AND (p.assigned_node_id IS NULL
                                    OR t.workspace_id IS DISTINCT FROM p.workspace_id
                                    OR t.affinity_node_id IS DISTINCT FROM p.assigned_node_id))
                              OR (t.payload ?| ARRAY['baseline_required','base_commit','artifact_refs']
                                  AND (p.task_type NOT IN ('coding','test')
                                    OR p.workspace_id IS NULL OR p.assigned_node_id IS NULL
                                    OR p.payload->'baseline_required' IS DISTINCT FROM 'true'::jsonb
                                    OR p.payload->>'base_commit' IS DISTINCT FROM t.payload->>'base_commit'
                                    OR p.payload->>'repository_id' IS DISTINCT FROM t.payload->>'repository_id'))
                            ))
                        -- On enrolled Nodes, registry-row admission serializes
                        -- claims so two active tasks cannot share a Worktree.
                        AND (t.workspace_id IS NULL OR NOT EXISTS (
                          SELECT 1 FROM agent_tasks active WHERE active.tenant_id=t.tenant_id
                            AND active.task_id<>t.task_id AND active.workspace_id=t.workspace_id
                            AND active.status IN ('claimed','running','cancel_requested')))
                      ))
                      AND NOT EXISTS (
                        SELECT 1 FROM agent_task_dependencies d
                        JOIN agent_tasks p ON p.task_id=d.depends_on_task_id
                        WHERE d.tenant_id=t.tenant_id AND d.task_id=t.task_id
                          AND p.status <> 'succeeded'
                      )
                    ORDER BY t.priority DESC,t.created_at ASC
                    LIMIT 1 FOR UPDATE OF t SKIP LOCKED
                """, (tenant_id, node_id, now, agent_runtime_ids,
                      json.dumps(sorted(set(capabilities))), execution_protocol, execution_protocol, admitted_instance_id)).fetchone()
                if row is None:
                    return None
                fencing = int(row["fencing_token"]) + 1
                updated = conn.execute("""
                    UPDATE agent_tasks SET status='claimed', attempts=attempts+1,
                      assigned_node_id=%s, lease_owner_id=%s, lease_instance_id=%s, reservation_id=%s,
                      execution_id=%s,
                      lease_until=%s, fencing_token=%s,
                      started_at=COALESCE(started_at,now()), updated_at=now()
                    WHERE task_id=%s AND tenant_id=%s
                    RETURNING *
                """, (node_id, lease_owner_id, admitted_instance_id, reservation_id,
                      uuid.uuid4().hex if reservation_id else None, now + timedelta(seconds=lease_seconds),
                      fencing, row["task_id"], tenant_id)).fetchone()
                if reservation_id is not None:
                    self._persist_reservation(conn, updated, reservation_id)
        return self._row(updated)

    @staticmethod
    def _reservation_counts(conn, tenant_id, node_id):
        return conn.execute("""
            WITH active AS (
                SELECT * FROM agent_tasks WHERE tenant_id=%s AND assigned_node_id=%s
                  AND status IN ('claimed','running','cancel_requested')
            ), held AS (
                SELECT * FROM agent_task_reservations WHERE tenant_id=%s AND node_id=%s
                  AND released_at IS NULL
            ), matched AS (
                SELECT r.reservation_id FROM held r JOIN active t
                  ON t.reservation_id=r.reservation_id AND t.task_id=r.task_id
                 AND t.lease_instance_id=r.instance_id AND t.fencing_token=r.fencing_token
                 AND t.execution_id IS NOT DISTINCT FROM r.execution_id
            )
            SELECT (SELECT count(*) FROM active) AS active_tasks,
                   (SELECT count(*) FROM held) AS held,
                   (SELECT count(*) FROM matched) AS matched,
                   (SELECT count(*) FROM active WHERE reservation_id IS NOT NULL OR execution_id IS NOT NULL) AS managed_tasks
        """, (tenant_id, node_id, tenant_id, node_id)).fetchone()

    @classmethod
    def _validate_reservation_floor(cls, conn, node):
        counts = cls._reservation_counts(conn, node["tenant_id"], node["node_id"])
        if (node["current_concurrency"] < max(counts["active_tasks"], counts["held"])
                or counts["matched"] != counts["held"]
                or counts["matched"] != counts["managed_tasks"]):
            raise ReservationConflictError("Node reservation accounting is inconsistent")
        return counts

    @staticmethod
    def _persist_reservation(conn, task, reservation_id):
        conn.execute("""
            INSERT INTO agent_task_reservations
            (reservation_id,tenant_id,node_id,instance_id,task_id,fencing_token,execution_id)
            VALUES(%s,%s,%s,%s,%s,%s,%s)
        """, (reservation_id, task["tenant_id"], task["assigned_node_id"],
              task["lease_instance_id"], task["task_id"], task["fencing_token"], task["execution_id"]))
        row = conn.execute("""
            UPDATE agent_nodes SET current_concurrency=current_concurrency+1
            WHERE tenant_id=%s AND node_id=%s AND instance_id=%s
              AND revoked_at IS NULL AND status='online'
              AND maintenance_id IS NULL AND current_concurrency<max_concurrency
            RETURNING node_id
        """, (task["tenant_id"], task["assigned_node_id"], task["lease_instance_id"])).fetchone()
        if row is None:
            raise ReservationConflictError("Node capacity or admission changed")

    def _lock_terminal_owned(self, conn, *, tenant_id, task_id, node_id,
                             lease_owner_id, fencing_token, execution_id=None):
        # All managed terminal paths take the same node->task lock order as
        # admission. No caller-provided reservation ID is trusted.
        node = None
        if conn.execute("SELECT to_regclass('agent_nodes') AS registry").fetchone()["registry"] is not None:
            node = conn.execute("""
                SELECT * FROM agent_nodes WHERE tenant_id=%s AND node_id=%s FOR UPDATE
            """, (tenant_id, node_id)).fetchone()
        task = self._lock_owned(conn, tenant_id=tenant_id, task_id=task_id,
                                node_id=node_id, lease_owner_id=lease_owner_id,
                                fencing_token=fencing_token, execution_id=execution_id)
        if node is None:
            if task["reservation_id"] is not None or task["lease_instance_id"] is not None:
                raise ReservationConflictError("Registered Node reservation has no registry record")
            return task, None
        if (node["revoked_at"] is not None or node["status"] == "disabled"
                or lease_owner_id != f'{node_id}:{node["instance_id"]}'
                or task["lease_instance_id"] not in (None, node["instance_id"])):
            raise PermissionError("Node instance or lease ownership is stale")
        counts = self._validate_reservation_floor(conn, node)
        if node["current_concurrency"] <= 0:
            raise ReservationConflictError("No execution reservation to release")
        if task["reservation_id"] is None and node["current_concurrency"] <= counts["held"]:
            raise ReservationConflictError("Legacy assignment has no unmatched reservation")
        return task, node

    @staticmethod
    def _release_terminal_reservation(conn, task, node, reason):
        if node is None:
            return
        if task["reservation_id"] is not None:
            released = conn.execute("""
                UPDATE agent_task_reservations SET released_at=now(),release_reason=%s
                WHERE reservation_id=%s AND tenant_id=%s AND node_id=%s
                  AND instance_id=%s AND task_id=%s AND fencing_token=%s
                  AND execution_id IS NOT DISTINCT FROM %s AND released_at IS NULL
                RETURNING reservation_id
            """, (reason, task["reservation_id"], task["tenant_id"], node["node_id"],
                  node["instance_id"], task["task_id"], task["fencing_token"], task["execution_id"])).fetchone()
            if released is None:
                raise ReservationConflictError("Task reservation is missing, stale or already released")
        changed = conn.execute("""
            UPDATE agent_nodes SET current_concurrency=current_concurrency-1
            WHERE tenant_id=%s AND node_id=%s AND instance_id=%s
              AND current_concurrency>0 AND revoked_at IS NULL
            RETURNING node_id
        """, (task["tenant_id"], node["node_id"], node["instance_id"])).fetchone()
        if changed is None:
            raise ReservationConflictError("Node reservation counter changed")

    def _lock_owned(self, conn, *, tenant_id, task_id, node_id,
                    lease_owner_id, fencing_token, execution_id=None):
        row = conn.execute("""
            SELECT * FROM agent_tasks
            WHERE tenant_id=%s AND task_id=%s FOR UPDATE
        """, (tenant_id, task_id)).fetchone()
        if (row is None or row["assigned_node_id"] != node_id
                or row["lease_owner_id"] != lease_owner_id
                or row["fencing_token"] != fencing_token
                or row["status"] not in ("claimed", "running", "cancel_requested")
                or row["lease_until"] is None or row["lease_until"] <= _now()):
            raise PermissionError("task lease ownership or fencing token is no longer valid")
        if row["execution_id"] is not None and row["execution_id"] != execution_id:
            raise PermissionError("task execution identity is stale or missing")
        # Detect a partially corrupted binding, not just a mismatch in the
        # task row. The task lock serializes normal release/claim changes.
        if row["reservation_id"] is not None:
            held = conn.execute("""
                SELECT reservation_id FROM agent_task_reservations
                WHERE reservation_id=%s AND tenant_id=%s AND node_id=%s
                  AND instance_id=%s AND task_id=%s AND fencing_token=%s
                  AND execution_id IS NOT DISTINCT FROM %s AND released_at IS NULL
            """, (row["reservation_id"], tenant_id, node_id, row["lease_instance_id"],
                  task_id, fencing_token, row["execution_id"])).fetchone()
            if held is None:
                raise ReservationConflictError("task execution reservation binding is inconsistent")
        elif row["execution_id"] is not None:
            raise ReservationConflictError("task execution has no reservation")
        return row

    def get_owned_task(self, *, tenant_id: str, task_id: str, node_id: str,
                       lease_owner_id: str, fencing_token: int,
                       execution_id: str | None = None) -> dict:
        with self.store._connect() as conn:
            return self._row(self._lock_owned(
                conn, tenant_id=tenant_id, task_id=task_id, node_id=node_id,
                lease_owner_id=lease_owner_id, fencing_token=fencing_token,
                execution_id=execution_id))

    def start(self, *, tenant_id: str, task_id: str, node_id: str,
              lease_owner_id: str, fencing_token: int, execution_id: str | None = None) -> dict:
        with self.store._connect() as conn:
            with conn.transaction():
                current = self._lock_owned(conn, tenant_id=tenant_id, task_id=task_id,
                                           node_id=node_id, lease_owner_id=lease_owner_id,
                                           fencing_token=fencing_token, execution_id=execution_id)
                if current["task_type"] in ("coding", "test") and not current["workspace_id"]:
                    raise ValueError("Agent Node must assign its local Worktree before task start")
                row = conn.execute("""
                    UPDATE agent_tasks SET status='running',updated_at=now()
                    WHERE tenant_id=%s AND task_id=%s AND status='claimed'
                    RETURNING *
                """, (tenant_id, task_id)).fetchone()
                if row is None:
                    raise PermissionError("task is not in claimed state")
                if current["execution_id"] is not None:
                    started = conn.execute("""
                        UPDATE agent_task_reservations SET execution_started_at=clock_timestamp()
                        WHERE reservation_id=%s AND execution_id=%s AND released_at IS NULL
                          AND execution_started_at IS NULL RETURNING reservation_id
                    """, (current["reservation_id"],execution_id)).fetchone()
                    if started is None:
                        raise ReservationConflictError("execution start record conflicts")
        return self._row(row)

    def renew_lease(self, *, tenant_id: str, task_id: str, node_id: str,
                    lease_owner_id: str, fencing_token: int,
                    lease_seconds: int = 60, execution_id: str | None = None) -> dict:
        if not 5 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 5 and 3600")
        with self.store._connect() as conn:
            with conn.transaction():
                self._lock_owned(conn, tenant_id=tenant_id, task_id=task_id,
                                 node_id=node_id, lease_owner_id=lease_owner_id,
                                 fencing_token=fencing_token, execution_id=execution_id)
                row = conn.execute("""
                    UPDATE agent_tasks SET lease_until=%s,updated_at=now()
                    WHERE tenant_id=%s AND task_id=%s RETURNING *
                """, (_now() + timedelta(seconds=lease_seconds), tenant_id, task_id)).fetchone()
        return self._row(row)

    def complete(self, *, tenant_id: str, task_id: str, node_id: str,
                 lease_owner_id: str, fencing_token: int, result: dict, execution_id: str | None = None,
                 change_package: dict | None = None) -> dict:
        if not isinstance(result, dict) or "change_package_id" in result:
            raise ValueError("result must be an object")
        result_json = self._json(result, "result", self.max_payload_bytes)
        with self.store._connect() as conn:
            with conn.transaction():
                current, node = self._lock_terminal_owned(conn, tenant_id=tenant_id, task_id=task_id,
                                           node_id=node_id, lease_owner_id=lease_owner_id,
                                           fencing_token=fencing_token, execution_id=execution_id)
                if current["status"] == "cancel_requested":
                    raise PermissionError("task cancellation has been requested")
                if self._planned_workspace(current["task_type"], current["payload"]):
                    self._validate_plan_payload(current["task_type"], current["payload"])
                    if (not current["workspace_id"]
                            or result.get("workspace_id") != current["workspace_id"]
                            or result.get("base_commit_verified") != current["payload"]["base_commit"]):
                        raise ValueError("terminal result lacks approved Worktree baseline evidence")
                required = current["payload"].get("change_package_required") is True
                if required != (change_package is not None):
                    raise ValueError("required or unexpected change package")
                if required:
                    from lab_app.agent.change_package import validate_package
                    if (current["task_type"] != "coding" or node is None
                            or current["reservation_id"] is None or not execution_id):
                        raise PermissionError("change package requires registered coding execution")
                    if (current["status"] != "running" or result.get("status") != "succeeded"
                            or result.get("root_exit_observed") is not True
                            or result.get("contained_scope_empty_observed") is not True
                            or result.get("output_stream_closed") is not True
                            or result.get("scope_had_residual_processes") is not False):
                        raise ValueError("change exchange requires successful process-scope completion evidence")
                    identity = {
                        "tenant_id": tenant_id, "project_id": current["project_id"],
                        "run_id": current["run_id"], "task_id": task_id,
                        "repository_id": current["payload"]["repository_id"],
                        "base_commit": current["payload"]["base_commit"],
                        "workspace_id": current["workspace_id"], "node_id": node_id,
                        "instance_id": current["lease_instance_id"], "execution_id": execution_id,
                        "fencing_token": fencing_token,
                    }
                    package_id = validate_package(change_package, expected=identity)
                    result_json = self._json({**result, "change_package_id": package_id},
                                             "result", self.max_payload_bytes)
                    conn.execute("""
                        INSERT INTO agent_change_packages
                          (package_id,tenant_id,project_id,run_id,task_id,manifest)
                        VALUES (%s,%s,%s,%s,%s,%s::jsonb)
                    """, (package_id, tenant_id, current["project_id"], current["run_id"],
                          task_id, json.dumps(change_package, ensure_ascii=True, allow_nan=False)))
                row = conn.execute("""
                    UPDATE agent_tasks SET status='succeeded',result=%s::jsonb,
                      lease_until=NULL,lease_owner_id=NULL,finished_at=now(),updated_at=now()
                    WHERE tenant_id=%s AND task_id=%s RETURNING *
                """, (result_json, tenant_id, task_id)).fetchone()
                if current["task_type"] in ("coding", "test") and current["workspace_id"]:
                    # Dependent coding/test work remains on the Node that owns
                    # this local Worktree; independent tasks remain schedulable
                    # on any approved Node.
                    conn.execute("""
                        UPDATE agent_tasks child SET
                          workspace_id=COALESCE(child.workspace_id,%s),
                          affinity_node_id=COALESCE(child.affinity_node_id,%s),
                          updated_at=now()
                        WHERE child.tenant_id=%s AND child.status='queued'
                          AND child.task_type IN ('coding','test')
                          AND child.project_id=%s AND child.run_id=%s
                          AND (child.workspace_id IS NULL OR child.workspace_id=%s)
                          AND (child.affinity_node_id IS NULL OR child.affinity_node_id=%s)
                          AND (SELECT count(*) FROM agent_task_dependencies d
                              WHERE d.tenant_id=child.tenant_id AND d.task_id=child.task_id)=1
                          AND EXISTS (
                            SELECT 1 FROM agent_task_dependencies d
                            WHERE d.tenant_id=child.tenant_id
                              AND d.task_id=child.task_id
                              AND d.depends_on_task_id=%s
                          )
                    """, (current["workspace_id"], current["assigned_node_id"],
                          tenant_id, current["project_id"], current["run_id"],
                          current["workspace_id"], current["assigned_node_id"], task_id))
                self._release_terminal_reservation(conn, current, node, 'succeeded')
        return self._row(row)

    def fail(self, *, tenant_id: str, task_id: str, node_id: str,
             lease_owner_id: str, fencing_token: int, error_code: str,
             error: str, retry_delay_seconds: int | None = None, execution_id: str | None = None) -> dict:
        error_code = self._required(error_code, "error_code", 100)
        if not isinstance(error, str):
            raise ValueError("error must be text")
        with self.store._connect() as conn:
            with conn.transaction():
                current, node = self._lock_terminal_owned(conn, tenant_id=tenant_id, task_id=task_id,
                                           node_id=node_id, lease_owner_id=lease_owner_id,
                                           fencing_token=fencing_token, execution_id=execution_id)
                if current["status"] == "cancel_requested":
                    target = "cancelled"
                    available = None
                    finished = True
                else:
                    target = "retry_wait" if current["attempts"] < current["max_attempts"] else "dead_letter"
                    delay = retry_delay_seconds
                    if delay is None:
                        delay = min(2 ** max(0, current["attempts"] - 1), 900)
                    if not isinstance(delay, int) or not 0 <= delay <= 86400:
                        raise ValueError("retry_delay_seconds must be between 0 and 86400")
                    available = _now() + timedelta(seconds=delay) if target == "retry_wait" else None
                    finished = target == "dead_letter"
                row = conn.execute("""
                    UPDATE agent_tasks SET status=%s,available_at=COALESCE(%s,available_at),
                      affinity_node_id=CASE WHEN workspace_id IS NOT NULL
                        THEN COALESCE(affinity_node_id,assigned_node_id)
                        ELSE affinity_node_id END,
                      assigned_node_id=NULL,lease_until=NULL,lease_owner_id=NULL,
                      last_error_code=%s,last_error=%s,
                      finished_at=CASE WHEN %s THEN now() ELSE NULL END,updated_at=now()
                    WHERE tenant_id=%s AND task_id=%s RETURNING *
                """, (target, available, error_code, error[:2000], finished,
                      tenant_id, task_id)).fetchone()
                self._release_terminal_reservation(conn, current, node, target)
        return self._row(row)

    def request_cancel(self, *, tenant_id: str, task_id: str) -> dict:
        with self.store._connect() as conn:
            with conn.transaction():
                row = conn.execute("""
                    SELECT * FROM agent_tasks WHERE tenant_id=%s AND task_id=%s FOR UPDATE
                """, (tenant_id, task_id)).fetchone()
                if row is None:
                    raise KeyError("task not found")
                if row["status"] in ("succeeded", "failed", "cancelled", "dead_letter"):
                    return self._row(row)
                if row["status"] in ("queued", "retry_wait"):
                    status = "cancelled"
                    finished = _now()
                else:
                    status = "cancel_requested"
                    finished = None
                updated = conn.execute("""
                    UPDATE agent_tasks SET status=%s,finished_at=%s,updated_at=now()
                    WHERE tenant_id=%s AND task_id=%s RETURNING *
                """, (status, finished, tenant_id, task_id)).fetchone()
        return self._row(updated)

    @staticmethod
    def _recovery_receipt(decision, *, replayed):
        # A historical receipt, not a fresh drain or OS process check.
        return {**{key: decision[key] for key in (
            "tenant_id", "operation_id", "node_id", "instance_id", "maintenance_id", "task_id",
            "reservation_id", "fencing_token", "expected_status", "expected_lease_until",
            "actor", "evidence_ref", "outcome", "decided_at")},
            "operator_attested": True, "process_exit_verified": False,
            "reservation_released": True, "requeued": False,
            "maintenance_resumed": False, "replayed": replayed}

    def resolve_expired_remote_task(
            self, *, tenant_id: str, node_id: str, instance_id: str,
            maintenance_id: str, task_id: str, reservation_id: str,
            fencing_token: int, expected_status: str, expected_lease_until: datetime,
            operation_id: str, actor: str, evidence_ref: str,
            confirm_service_disabled_and_stopped: bool,
            confirm_all_execution_processes_quiesced: bool,
            confirm_side_effects_reviewed: bool) -> dict:
        """Terminal-only, explicit operator attestation; never an automatic retry.

        Caller must be a trusted authorized admin. This method does not inspect
        the host, kill processes, or infer exit from the expired lease.
        """
        for value, name in ((tenant_id,"tenant_id"), (node_id,"node_id"),
                            (instance_id,"instance_id"), (task_id,"task_id"), (actor,"actor")):
            self._required(value, name)
        for value, name in ((maintenance_id,"maintenance_id"),
                            (reservation_id,"reservation_id"), (operation_id,"operation_id")):
            if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
                raise ValueError(f"invalid {name}")
        if type(fencing_token) is not int or not 1 <= fencing_token < 2**63:
            raise ValueError("invalid fencing_token")
        if expected_status not in ("claimed", "running", "cancel_requested"):
            raise ValueError("expected_status must be an active task status")
        if (not isinstance(expected_lease_until, datetime)
                or expected_lease_until.utcoffset() is None):
            raise ValueError("expected_lease_until must be timezone-aware")
        if not isinstance(evidence_ref, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", evidence_ref):
            raise ValueError("evidence_ref must be an opaque incident reference")
        if (confirm_service_disabled_and_stopped is not True
                or confirm_all_execution_processes_quiesced is not True
                or confirm_side_effects_reviewed is not True):
            raise ValueError("all three operator attestations are required")
        identity = dict(node_id=node_id, instance_id=instance_id,
                        maintenance_id=maintenance_id, task_id=task_id,
                        reservation_id=reservation_id, fencing_token=fencing_token,
                        expected_status=expected_status, expected_lease_until=expected_lease_until,
                        actor=actor, evidence_ref=evidence_ref)
        with self.store._connect() as conn:
            with conn.transaction():
                # Match admission and normal terminal lock order. Historical
                # receipt replay is read-only even if the gate later changes.
                node = conn.execute("""
                    SELECT * FROM agent_nodes WHERE tenant_id=%s AND node_id=%s FOR UPDATE
                """, (tenant_id,node_id)).fetchone()
                if node is None:
                    raise KeyError("Node not found")
                prior = conn.execute("""
                    SELECT * FROM agent_task_recovery_decisions
                    WHERE tenant_id=%s AND operation_id=%s
                """, (tenant_id,operation_id)).fetchone()
                if prior is not None:
                    if any(prior[key] != value for key,value in identity.items()):
                        raise ReservationConflictError("recovery operation identity changed")
                    return self._recovery_receipt(prior, replayed=True)
                if (node["instance_id"] != instance_id or node["maintenance_id"] != maintenance_id
                        or node["revoked_at"] is not None or node["status"] == "disabled"):
                    raise ReservationConflictError("current Node instance and maintenance generation required")
                task = conn.execute("""
                    SELECT * FROM agent_tasks WHERE tenant_id=%s AND task_id=%s FOR UPDATE
                """, (tenant_id,task_id)).fetchone()
                if task is None:
                    raise KeyError("task not found")
                if (task["assigned_node_id"] != node_id or task["lease_instance_id"] != instance_id
                        or task["lease_owner_id"] != f"{node_id}:{instance_id}"
                        or task["reservation_id"] != reservation_id
                        or task["fencing_token"] != fencing_token
                        or task["status"] != expected_status
                        or task["lease_until"] != expected_lease_until):
                    raise ReservationConflictError("task attempt or observed lease changed")
                db_now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
                if task["lease_until"] > db_now or task["lease_until"] > _now():
                    raise ReservationConflictError("task lease has not expired")
                counts = self._validate_reservation_floor(conn,node)
                if node["current_concurrency"] != counts["active_tasks"]:
                    raise ReservationConflictError("Node counter drift requires separate reconciliation")
                outcome = "cancelled" if expected_status == "cancel_requested" else "dead_letter"
                # Preserve assignment/worktree/attempt identity and do not
                # activate dependent tasks or issue a replacement attempt.
                conn.execute("""
                    UPDATE agent_tasks SET status=%s,lease_until=NULL,lease_owner_id=NULL,
                      last_error_code='OPERATOR_RESOLVED_EXPIRED_LEASE',
                      last_error='Operator attested quiescence and reviewed side effects; no automatic retry',
                      finished_at=clock_timestamp(),updated_at=clock_timestamp()
                    WHERE tenant_id=%s AND task_id=%s
                """, (outcome,tenant_id,task_id))
                self._release_terminal_reservation(conn,task,node,'operator_resolved_expired_lease')
                # Concurrent operation ID reuse on another Node cannot commit
                # either a second decision or its task/slot changes.
                decision = conn.execute("""
                    INSERT INTO agent_task_recovery_decisions
                    (tenant_id,operation_id,node_id,instance_id,maintenance_id,task_id,
                     reservation_id,fencing_token,expected_status,expected_lease_until,
                     actor,evidence_ref,service_stopped_attested,processes_quiesced_attested,
                     side_effects_reviewed_attested,outcome)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true,true,true,%s)
                    ON CONFLICT DO NOTHING RETURNING *
                """, (tenant_id,operation_id,node_id,instance_id,maintenance_id,task_id,
                      reservation_id,fencing_token,expected_status,expected_lease_until,
                      actor,evidence_ref,outcome)).fetchone()
                if decision is None:
                    raise ReservationConflictError("recovery operation or attempt already decided")
                return self._recovery_receipt(decision, replayed=False)

    def recover_expired_leases(self, *, tenant_id: str, limit: int = 100) -> list[dict]:
        """Recover legacy queue-only leases, not admitted remote Node work.

        Lease timeout fences API mutations, but is not process-exit evidence.
        Remote assignments stay quarantined in their active state until a
        separately authorized reconciliation protocol can establish quiescence.
        Legacy admitted tasks predating lease_instance_id are protected by
        matching their enrolled Node; revocation also does not prove exit.
        """
        if not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        recovered = []
        now = _now()
        with self.store._connect() as conn:
            with conn.transaction():
                has_registry = conn.execute(
                    "SELECT to_regclass('agent_nodes') AS registry").fetchone()["registry"] is not None
                # Only a static SQL fragment is selected; all external values
                # remain bound parameters. Skip registered Node assignments,
                # including revoked and legacy rows, before applying LIMIT.
                registry_guard = ("""
                      AND NOT EXISTS (
                        SELECT 1 FROM agent_nodes n
                        WHERE n.tenant_id=t.tenant_id AND n.node_id=t.assigned_node_id
                      )
                """ if has_registry else "")
                rows = conn.execute("""
                    SELECT t.* FROM agent_tasks t
                    WHERE t.tenant_id=%s
                      AND t.status IN ('claimed','running','cancel_requested')
                      AND t.lease_until <= %s AND t.lease_instance_id IS NULL
                      AND t.reservation_id IS NULL AND t.execution_id IS NULL
                      AND NOT EXISTS (SELECT 1 FROM agent_task_reservations r
                          WHERE r.task_id=t.task_id AND r.released_at IS NULL)
                """ + registry_guard + """
                    ORDER BY t.lease_until ASC,t.task_id ASC LIMIT %s
                    FOR UPDATE OF t SKIP LOCKED
                """, (tenant_id, now, limit)).fetchall()
                for task in rows:
                    if task["status"] == "cancel_requested":
                        status = "cancelled"
                    elif task["attempts"] >= task["max_attempts"]:
                        status = "dead_letter"
                    else:
                        status = "retry_wait"
                    available = now + timedelta(seconds=min(2 ** max(0, task["attempts"] - 1), 900))
                    updated = conn.execute("""
                        UPDATE agent_tasks SET status=%s,
                          available_at=CASE WHEN %s='retry_wait' THEN %s ELSE available_at END,
                          affinity_node_id=CASE WHEN workspace_id IS NOT NULL
                            THEN COALESCE(affinity_node_id,assigned_node_id)
                            ELSE affinity_node_id END,
                          assigned_node_id=NULL,lease_owner_id=NULL,lease_until=NULL,
                          finished_at=CASE WHEN %s IN ('cancelled','dead_letter') THEN now() ELSE NULL END,
                          last_error_code='LEASE_EXPIRED',last_error='Agent node lease expired',
                          updated_at=now()
                        WHERE tenant_id=%s AND task_id=%s RETURNING *
                    """, (status, status, available, status, tenant_id, task["task_id"])).fetchone()
                    recovered.append(self._row(updated))
        return recovered

    def append_event(self, *, tenant_id: str, task_id: str, execution_id: str,
                     node_id: str, lease_owner_id: str, fencing_token: int,
                     sequence: int, event_type: str, payload: dict) -> dict:
        execution_id = self._required(execution_id, "execution_id")
        node_id = self._required(node_id, "node_id")
        lease_owner_id = self._required(lease_owner_id, "lease_owner_id")
        event_type = self._required(event_type, "event_type", 100)
        if not isinstance(sequence, int) or sequence < 0:
            raise ValueError("sequence must be a non-negative integer")
        if not isinstance(payload, dict):
            raise ValueError("payload must be an object")
        encoded = self._json(payload, "event payload", self.max_event_bytes)
        event_id = uuid.uuid4().hex
        with self.store._connect() as conn:
            with conn.transaction():
                # Exact retransmissions remain idempotent even if the task has
                # since completed. New events must prove the current live lease.
                existing = conn.execute("""
                    SELECT * FROM agent_execution_events
                    WHERE task_id=%s AND execution_id=%s AND sequence=%s
                """, (task_id, execution_id, sequence)).fetchone()
                if existing is not None:
                    if existing["fencing_token"] is None or existing["lease_owner_id"] is None:
                        self._lock_owned(conn, tenant_id=tenant_id, task_id=task_id,
                            node_id=node_id, lease_owner_id=lease_owner_id,
                            fencing_token=fencing_token, execution_id=execution_id)
                    elif (existing["fencing_token"] != fencing_token
                          or existing["lease_owner_id"] != lease_owner_id):
                        raise PermissionError("event execution lease identity changed")
                    if (existing["tenant_id"] != tenant_id or existing["node_id"] != node_id
                            or existing["event_type"] != event_type
                            or existing["payload"] != json.loads(encoded)):
                        raise ValueError("event sequence is already bound to different content")
                    return {k:v for k,v in existing.items() if k != "lease_owner_id"}
                self._lock_owned(
                    conn, tenant_id=tenant_id, task_id=task_id, node_id=node_id,
                    lease_owner_id=lease_owner_id, fencing_token=fencing_token, execution_id=execution_id)
                row = conn.execute("""
                    INSERT INTO agent_execution_events
                    (event_id,tenant_id,task_id,execution_id,node_id,sequence,event_type,payload,fencing_token,lease_owner_id)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s)
                    ON CONFLICT(task_id,execution_id,sequence) DO NOTHING
                    RETURNING *
                """, (event_id, tenant_id, task_id, execution_id, node_id,
                      sequence, event_type, encoded, fencing_token, lease_owner_id)).fetchone()
                if row is None:
                    row = conn.execute("""
                        SELECT * FROM agent_execution_events
                        WHERE task_id=%s AND execution_id=%s AND sequence=%s
                    """, (task_id, execution_id, sequence)).fetchone()
                    if row["fencing_token"] != fencing_token or row["lease_owner_id"] != lease_owner_id:
                        raise PermissionError("event execution lease identity changed")
                    if (row["tenant_id"] != tenant_id or row["node_id"] != node_id
                            or row["event_type"] != event_type
                            or row["payload"] != json.loads(encoded)):
                        raise ValueError("event sequence is already bound to different content")
        return {k:v for k,v in row.items() if k != "lease_owner_id"}

    def inspect_node_reconciliation(self, *, tenant_id: str, node_id: str,
                                    instance_id: str, limit: int = 100) -> dict:
        """One statement/MVCC snapshot; strictly read-only operational evidence.

        Never infer local process termination or safe releases from the counts.
        No task payloads, workspace paths, credentials or raw owner IDs leave
        this method. Counts remain complete even when detail is truncated.
        """
        tenant_id = self._required(tenant_id, "tenant_id")
        node_id = self._required(node_id, "node_id")
        instance_id = self._required(instance_id, "instance_id")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        with self.store._connect() as conn:
            row = conn.execute("""
                WITH node AS (
                    SELECT tenant_id,node_id,instance_id,maintenance_id,
                           current_concurrency,max_concurrency,last_heartbeat_at
                    FROM agent_nodes
                    WHERE tenant_id=%s AND node_id=%s AND instance_id=%s
                      AND revoked_at IS NULL AND status <> 'disabled'
                ), active AS (
                    SELECT t.task_id,t.status,t.fencing_token,t.lease_until,t.reservation_id,
                           t.lease_instance_id,t.execution_id,t.attempts,t.max_attempts,
                           t.lease_instance_id IS NOT NULL AS instance_recorded,
                           COALESCE(
                             t.lease_owner_id=n.node_id || ':' || n.instance_id
                             AND (t.lease_instance_id IS NULL OR t.lease_instance_id=n.instance_id),
                             false) AS owner_matches_instance,
                           CASE WHEN t.lease_until IS NULL THEN 'missing'
                                WHEN t.lease_until <= statement_timestamp() THEN 'expired'
                                ELSE 'unexpired' END AS lease_state
                    FROM agent_tasks t JOIN node n
                      ON t.tenant_id=n.tenant_id AND t.assigned_node_id=n.node_id
                    WHERE t.status IN ('claimed','running','cancel_requested')
                ), held AS (
                    SELECT r.reservation_id,r.task_id,r.instance_id,r.fencing_token,r.execution_id,r.execution_started_at
                    FROM agent_task_reservations r JOIN node n
                      ON r.tenant_id=n.tenant_id AND r.node_id=n.node_id
                    WHERE r.released_at IS NULL
                ), matched AS (
                    SELECT r.reservation_id,r.execution_started_at FROM held r JOIN active t
                      ON t.reservation_id=r.reservation_id AND t.task_id=r.task_id
                     AND t.lease_instance_id=r.instance_id AND t.fencing_token=r.fencing_token
                 AND t.execution_id IS NOT DISTINCT FROM r.execution_id
                ), stats AS (
                    SELECT count(*) AS active_tasks,
                           count(*) FILTER (WHERE owner_matches_instance) AS current_instance_tasks,
                           count(*) FILTER (WHERE NOT owner_matches_instance) AS foreign_owner_tasks,
                           count(*) FILTER (WHERE lease_state='expired') AS expired_leases,
                           count(*) FILTER (WHERE lease_state='missing') AS missing_leases,
                           count(*) FILTER (WHERE lease_state='unexpired') AS unexpired_leases,
                           count(*) FILTER (WHERE NOT instance_recorded) AS legacy_assignments,
                           count(*) FILTER (WHERE reservation_id IS NULL) AS untracked_assignments,
                           count(*) FILTER (WHERE reservation_id IS NULL AND execution_id IS NOT NULL) AS orphan_execution_bindings
                    FROM active
                ), sample AS (
                    SELECT task_id,status,fencing_token,lease_until,reservation_id,execution_id,attempts,max_attempts,
                           (SELECT m.execution_started_at FROM matched m WHERE m.reservation_id=active.reservation_id) AS execution_started_at,
                           instance_recorded,owner_matches_instance,lease_state,
                           EXISTS(SELECT 1 FROM matched m WHERE m.reservation_id=active.reservation_id) AS reservation_matches
                    FROM active ORDER BY
                        CASE lease_state WHEN 'missing' THEN 0 WHEN 'expired' THEN 1 ELSE 2 END,
                        task_id LIMIT %s
                )
                SELECT n.node_id,n.instance_id,n.maintenance_id,
                       n.current_concurrency AS reserved_slots,n.max_concurrency,
                       n.last_heartbeat_at, statement_timestamp() AS observed_at,
                       stats.*,
                       (SELECT count(*) FROM held) AS held_reservations,
                       (SELECT count(*) FROM matched) AS matched_reservations,
                       COALESCE((SELECT jsonb_agg(to_jsonb(s) ORDER BY
                           CASE s.lease_state WHEN 'missing' THEN 0 WHEN 'expired' THEN 1 ELSE 2 END,
                           s.task_id) FROM sample s),'[]'::jsonb) AS tasks
                FROM node n CROSS JOIN stats
            """, (tenant_id, node_id, instance_id, limit)).fetchone()
        if row is None:
            raise KeyError("active Node instance not found")
        report = dict(row)
        reserved, active_count = report["reserved_slots"], report["active_tasks"]
        own = report["current_instance_tasks"]
        held, matched = report["held_reservations"], report["matched_reservations"]
        ledger_mismatch = (held != matched or active_count - report["untracked_assignments"] != matched
                           or report["orphan_execution_bindings"] > 0)
        report.update(
            ledger_mismatch=ledger_mismatch, untracked_reserved_slots=max(0, reserved-held),
            schema_version=2, read_only=True, process_exit_verified=False,
            release_authorized=False, maintenance_active=report["maintenance_id"] is not None,
            unaccounted_reservations=max(0, reserved-own),
            current_tasks_without_reservations=max(0, own-reserved),
            details_truncated=active_count > len(report["tasks"]),
            drained=report["maintenance_id"] is not None and reserved == 0 and active_count == 0 and held == 0)
        if not report["maintenance_active"]:
            decision = "maintenance_required"
        elif (report["foreign_owner_tasks"] or report["missing_leases"] or own > reserved
              or held > reserved or ledger_mismatch):
            decision = "assignment_inconsistency_manual_review"
        elif report["expired_leases"]:
            decision = "expired_lease_quarantined"
        elif active_count:
            decision = "wait_for_active_tasks"
        elif reserved:
            decision = "residual_reservations_manual_review"
        else:
            decision = "drained"
        report["decision"] = decision
        return report

    def count_active_node_tasks(self, *, tenant_id: str, node_id: str) -> int:
        """Conservative drain check, including expired but unreconciled leases.

        Count all active assignments to this enrolled Node, including a stale
        instance. Never treat lease expiry as proof a local process stopped.
        """
        with self.store._connect() as conn:
            row = conn.execute("""
                SELECT count(*) AS active_count FROM agent_tasks
                WHERE tenant_id=%s AND assigned_node_id=%s
                  AND status IN ('claimed','running','cancel_requested')
            """, (tenant_id, node_id)).fetchone()
        return row["active_count"]

    def get_change_package(self, *, tenant_id: str, project_id: str, run_id: str, task_id: str) -> dict:
        """Trusted read. Callers must authorize tenant/project/run before use."""
        from lab_app.agent.change_package import validate_package
        with self.store._connect() as conn:
            row = conn.execute("""
                SELECT p.*, t.result->>'change_package_id' AS receipt,
                       t.payload, t.workspace_id, t.assigned_node_id, t.execution_id,
                       t.lease_instance_id, t.fencing_token
                FROM agent_change_packages p JOIN agent_tasks t ON t.task_id=p.task_id
                WHERE p.tenant_id=%s AND p.project_id=%s AND p.run_id=%s AND p.task_id=%s
                  AND t.tenant_id=p.tenant_id AND t.project_id=p.project_id AND t.run_id=p.run_id
                  AND t.status='succeeded' AND t.task_type='coding'
            """, (tenant_id, project_id, run_id, task_id)).fetchone()
        if row is None:
            raise KeyError("change package not found")
        package_id = validate_package(row["manifest"], expected={
            "tenant_id": tenant_id, "project_id": project_id, "run_id": run_id,
            "task_id": task_id, "repository_id": row["payload"]["repository_id"],
            "base_commit": row["payload"]["base_commit"], "workspace_id": row["workspace_id"],
            "node_id": row["assigned_node_id"], "execution_id": row["execution_id"],
            "instance_id": row["lease_instance_id"], "fencing_token": row["fencing_token"]})
        if package_id != row["package_id"] or package_id != row["receipt"]:
            raise ValueError("change package receipt mismatch")
        return row["manifest"]

    def get_task(self, *, tenant_id: str, task_id: str) -> dict:
        """Read a task by tenant; Node APIs must authorize the caller before use."""
        with self.store._connect() as conn:
            row = conn.execute("""
                SELECT * FROM agent_tasks WHERE tenant_id=%s AND task_id=%s
            """, (tenant_id, task_id)).fetchone()
        if row is None:
            raise KeyError("task not found")
        return self._row(row)

    def acknowledge_cancel(self, *, tenant_id: str, task_id: str, node_id: str,
                           lease_owner_id: str, fencing_token: int, execution_id: str | None = None) -> dict:
        """Confirm that the current lease owner stopped the task process."""
        with self.store._connect() as conn:
            with conn.transaction():
                current, node = self._lock_terminal_owned(
                    conn, tenant_id=tenant_id, task_id=task_id, node_id=node_id,
                    lease_owner_id=lease_owner_id, fencing_token=fencing_token, execution_id=execution_id)
                if current["status"] != "cancel_requested":
                    raise ValueError("task cancellation has not been requested")
                row = conn.execute("""
                    UPDATE agent_tasks SET status='cancelled',lease_until=NULL,
                      lease_owner_id=NULL,finished_at=now(),updated_at=now()
                    WHERE tenant_id=%s AND task_id=%s RETURNING *
                """, (tenant_id, task_id)).fetchone()
                self._release_terminal_reservation(conn, current, node, 'cancelled')
        return self._row(row)

    def list_tasks(self, *, tenant_id: str, run_id: str | None = None,
                   limit: int = 100) -> list[dict]:
        if not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        with self.store._connect() as conn:
            if run_id:
                rows = conn.execute("""
                    SELECT * FROM agent_tasks WHERE tenant_id=%s AND run_id=%s
                    ORDER BY created_at LIMIT %s
                """, (tenant_id, run_id, limit)).fetchall()
            else:
                rows = conn.execute("""
                    SELECT * FROM agent_tasks WHERE tenant_id=%s
                    ORDER BY created_at DESC LIMIT %s
                """, (tenant_id, limit)).fetchall()
        return [self._row(row) for row in rows]


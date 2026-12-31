"""LAB-005I-01D: persistent SoftwareRun planning and DAG scheduling.

The planner persists LAB-005A artifacts, requires independent plan approval,
creates isolated per-coding-task Worktrees, stages the task DAG, then activates
the batch only after workspace assignment has completed.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from lab_app.agent.software_team import (
    SoftwareProjectRequest, SoftwareReviewGate, decide_software_delivery, run_software_team,
)

from lab_app.agent.workspace import require_commit_sha


def _now():
    return datetime.now(timezone.utc)


class PostgresSoftwareRunPlanner:
    def __init__(self, state_store, task_queue, workspace_manager=None):
        self.store = state_store
        self.queue = task_queue
        self.workspace_manager = workspace_manager
        with self.store._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS software_runs (
                    run_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    requester_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    goal TEXT NOT NULL,
                    repository_url TEXT,
                    target_branch TEXT NOT NULL,
                    status TEXT NOT NULL,
                    request_json JSONB NOT NULL,
                    review_gate_json JSONB NOT NULL,
                    delivery_json JSONB NOT NULL,
                    execution_boundary_json JSONB NOT NULL,
                    plan_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                    last_error TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_software_runs_tenant_status
                ON software_runs(tenant_id,status,created_at DESC)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS software_artifacts (
                    artifact_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES software_runs(run_id) ON DELETE CASCADE,
                    tenant_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    artifact_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL,
                    content JSONB NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_software_artifacts_run
                ON software_artifacts(tenant_id,run_id,artifact_type)
            """)

    @staticmethod
    def _json(value):
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)

    def create_run(self, request: SoftwareProjectRequest | dict[str, Any]) -> dict:
        if isinstance(request, dict):
            request = SoftwareProjectRequest.from_dict(request)
        if not isinstance(request, SoftwareProjectRequest):
            raise ValueError("SoftwareProjectRequest is required")
        result = run_software_team(request)
        if result.get("status") != "succeeded" or not result.get("artifacts"):
            raise RuntimeError("LAB-005A software team did not produce a complete plan")
        with self.store._connect() as conn:
            with conn.transaction():
                conn.execute("""
                    INSERT INTO software_runs
                    (run_id,tenant_id,project_id,requester_id,title,goal,
                     repository_url,target_branch,status,request_json,
                     review_gate_json,delivery_json,execution_boundary_json)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'awaiting_plan_review',
                           %s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb)
                """, (result["run_id"], request.tenant_id, request.project_id,
                      request.requester_id, request.title, request.goal,
                      request.repository_url, request.target_branch,
                      self._json(request.__dict__), self._json(result["review_gate"]),
                      self._json(result["delivery"]),
                      self._json(result["execution_boundary"])))
                for artifact in result["artifacts"]:
                    conn.execute("""
                        INSERT INTO software_artifacts
                        (artifact_id,run_id,tenant_id,project_id,artifact_type,title,
                         status,content,content_sha256,created_at)
                        VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s)
                    """, (artifact["artifact_id"], artifact["run_id"],
                          artifact["tenant_id"], artifact["project_id"],
                          artifact["artifact_type"], artifact["title"],
                          artifact["status"], self._json(artifact["content"]),
                          artifact["content_sha256"], artifact["created_at"]))
        return self.get_run(tenant_id=request.tenant_id, run_id=result["run_id"])

    def get_run(self, *, tenant_id: str, run_id: str) -> dict:
        with self.store._connect() as conn:
            run = conn.execute("""
                SELECT * FROM software_runs WHERE tenant_id=%s AND run_id=%s
            """, (tenant_id, run_id)).fetchone()
            if run is None:
                raise KeyError("SoftwareRun not found")
            artifacts = conn.execute("""
                SELECT * FROM software_artifacts
                WHERE tenant_id=%s AND run_id=%s ORDER BY created_at,artifact_type
            """, (tenant_id, run_id)).fetchall()
        data = dict(run)
        data["artifacts"] = [dict(item) for item in artifacts]
        return data

    def approve_plan(self, *, tenant_id: str, run_id: str,
                     reviewer: dict, approved: bool, comment: str = "") -> dict:
        from lab_app.agent.software_team import verify_artifact_integrity
        with self.store._connect() as conn:
            with conn.transaction():
                run = conn.execute("""
                    SELECT * FROM software_runs
                    WHERE tenant_id=%s AND run_id=%s FOR UPDATE
                """, (tenant_id, run_id)).fetchone()
                if run is None:
                    raise KeyError("SoftwareRun not found")
                if run["status"] != "awaiting_plan_review":
                    raise ValueError("SoftwareRun is not awaiting plan review")
                rows = conn.execute("""
                    SELECT * FROM software_artifacts
                    WHERE tenant_id=%s AND run_id=%s ORDER BY created_at
                """, (tenant_id, run_id)).fetchall()
                artifacts = [{
                    "artifact_id": x["artifact_id"], "run_id": x["run_id"],
                    "project_id": x["project_id"], "tenant_id": x["tenant_id"],
                    "artifact_type": x["artifact_type"], "title": x["title"],
                    "status": x["status"], "content": x["content"],
                    "content_sha256": x["content_sha256"],
                    "created_at": x["created_at"].isoformat(),
                } for x in rows]
                if not artifacts or any(not verify_artifact_integrity(x) for x in artifacts):
                    raise ValueError("SoftwareRun artifact integrity check failed")
                result = {
                    "review_gate": run["review_gate_json"],
                    "artifacts": artifacts,
                    "delivery": run["delivery_json"],
                }
                decision = decide_software_delivery(
                    result, reviewer, approved=approved, comment=comment)
                status = "approved_for_workspace" if approved else "rejected"
                conn.execute("""
                    UPDATE software_runs SET status=%s,review_gate_json=%s::jsonb,
                      delivery_json=%s::jsonb,updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s
                """, (status, self._json(result["review_gate"]),
                      self._json(result["delivery"]), tenant_id, run_id))
                conn.execute("""
                    UPDATE software_artifacts SET status=%s
                    WHERE tenant_id=%s AND run_id=%s
                """, (decision["artifact_status"], tenant_id, run_id))
        return self.get_run(tenant_id=tenant_id, run_id=run_id)

    def approve_execution_baseline(self, *, tenant_id: str, run_id: str, repository_id: str,
                                   expected_base_commit: str, reviewer: dict,
                                   comment: str = "", workspace_manager=None, allow_change_exchange: bool = False) -> dict:
        """Record a separate independent approval of the exact Git commit.

        Callers must show the trusted registry's resolved SHA to the reviewer.
        No branch drift, missing approval, or second decision can silently replace it.
        """
        if type(allow_change_exchange) is not bool:
            raise ValueError("change exchange approval must be boolean")
        expected = require_commit_sha(expected_base_commit)
        manager = workspace_manager or self.workspace_manager
        if manager is None:
            raise ValueError("trusted repository registry is required")
        with self.store._connect() as conn:
            with conn.transaction():
                run = conn.execute("""
                    SELECT * FROM software_runs
                    WHERE tenant_id=%s AND run_id=%s FOR UPDATE
                """, (tenant_id, run_id)).fetchone()
                if run is None:
                    raise KeyError("SoftwareRun not found")
                if (run["status"] != "approved_for_workspace"
                        or run["review_gate_json"].get("status") != "approved"):
                    raise PermissionError("approve the plan before reviewing its Git baseline")
                if run["plan_json"].get("baseline") is not None:
                    raise ValueError("execution baseline is already approved; create a new run to change it")
                decision = SoftwareReviewGate(run_id=run_id, tenant_id=tenant_id,
                    requester_id=run["requester_id"]).decide(reviewer, approved=True, comment=comment)
                observed = manager.resolve_repository_baseline(repository_id, tenant_id=tenant_id,
                                                              target_branch=run["target_branch"])
                if (observed.get("repository_id") != repository_id
                        or observed.get("project_id") != run["project_id"]
                        or observed.get("target_branch") != run["target_branch"]):
                    raise PermissionError("repository/branch is not registered to this project")
                if observed.get("base_commit") != expected:
                    raise ValueError("reviewed commit does not match the trusted branch snapshot")
                baseline = {"schema_version": 1, "repository_id": repository_id,
                            "target_branch": run["target_branch"], "base_commit": expected,
                            "approval": decision, "change_exchange_approved": allow_change_exchange}
                plan = {**run["plan_json"], "baseline": baseline}
                conn.execute("""
                    UPDATE software_runs SET plan_json=%s::jsonb,updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s
                """, (self._json(plan), tenant_id, run_id))
        return self.get_run(tenant_id=tenant_id, run_id=run_id)

    @staticmethod
    def _build_dag(run: dict, artifacts: list[dict]) -> tuple[list[dict], dict]:
        by_type = {item["artifact_type"]: item for item in artifacts}
        implementation = by_type.get("implementation_plan", {}).get("content", {})
        test_plan = by_type.get("test_plan", {}).get("content", {})
        work_items = implementation.get("work_items", [])
        test_cases = test_plan.get("test_cases", [])
        if not work_items:
            work_items = [{
                "work_item_id": "DEV-001", "title": run["title"],
                "description": run["goal"], "depends_on": [],
                "completion_evidence": ["代码变更", "自动化测试"],
            }]
        keys_by_work_id = {
            item.get("work_item_id", f"DEV-{index+1:03d}"): f"code-{index+1:03d}"
            for index, item in enumerate(work_items)
        }
        specs = []
        for index, item in enumerate(work_items):
            work_id = item.get("work_item_id", f"DEV-{index+1:03d}")
            declared_dependencies = item.get("depends_on", [])
            unknown_dependencies = set(declared_dependencies) - set(keys_by_work_id)
            if unknown_dependencies:
                raise ValueError("work item references unknown dependencies")
            deps = [keys_by_work_id[dep] for dep in declared_dependencies]
            specs.append({
                "task_key": keys_by_work_id[work_id], "task_type": "coding",
                "payload": {
                    "work_item": item, "run_id": run["run_id"],
                    "project_id": run["project_id"],
                    "artifact_refs": [x["artifact_id"] for x in artifacts],
                    "repository_url": run["repository_url"],
                    "target_branch": run["target_branch"],
                },
                "required_capabilities": ["coding"],
                "depends_on": deps,
            })
        test_keys = []
        for index, case in enumerate(test_cases):
            work_key = list(keys_by_work_id.values())[
                min(index, len(keys_by_work_id) - 1)]
            key = f"test-{index+1:03d}"
            test_keys.append(key)
            specs.append({
                "task_key": key, "task_type": "test",
                "payload": {
                    "test_case": case, "run_id": run["run_id"],
                    "project_id": run["project_id"],
                    "artifact_refs": [x["artifact_id"] for x in artifacts],
                },
                "required_capabilities": ["test"],
                "depends_on": [work_key],
            })
        review_dependencies = test_keys or list(keys_by_work_id.values())
        specs.append({
            "task_key": "quality-review", "task_type": "review",
            "payload": {
                "run_id": run["run_id"], "project_id": run["project_id"],
                "artifact_refs": [x["artifact_id"] for x in artifacts],
                "review_policy": "human_review_required",
            },
            "required_capabilities": ["review"],
            "depends_on": review_dependencies,
        })
        mapping = {
            "coding_task_keys": list(keys_by_work_id.values()),
            "test_task_keys": test_keys,
            "review_task_key": "quality-review",
            "work_item_to_task_key": keys_by_work_id,
        }
        return specs, mapping

    def schedule_approved_run(self, *, tenant_id: str, run_id: str,
                              repository_id: str, workspace_manager=None) -> dict:
        """Schedule a reviewed DAG; Worktrees are provisioned locally by each Node."""
        manager = workspace_manager or self.workspace_manager
        if manager is None:
            raise ValueError("trusted repository registry is required")
        run = self.get_run(tenant_id=tenant_id, run_id=run_id)
        if run["status"] != "approved_for_workspace":
            raise PermissionError("independent plan approval is required before scheduling")
        # This manager is used only as the server-side trusted repository registry.
        # It must not create Worktrees: each remote Agent Node creates its own local one.
        repo = manager.inspect_repository(repository_id, tenant_id=tenant_id)
        if repo["project_id"] != run["project_id"]:
            raise PermissionError("repository is not registered to this project")
        baseline = run["plan_json"].get("baseline")
        if (not isinstance(baseline, dict) or baseline.get("schema_version") != 1
                or baseline.get("repository_id") != repository_id
                or baseline.get("target_branch") != run["target_branch"]
                or baseline.get("approval", {}).get("status") != "approved"):
            raise PermissionError("independent approval of this repository's immutable Git baseline is required")
        base_commit = require_commit_sha(baseline.get("base_commit"))
        artifacts = run["artifacts"]
        from lab_app.agent.software_team import verify_artifact_integrity
        if (not artifacts or any(a["status"] != "approved"
                                  or not verify_artifact_integrity(a) for a in artifacts)):
            raise ValueError("approved plan artifacts failed integrity verification")
        specs, mapping = self._build_dag(run, artifacts)
        if baseline.get("change_exchange_approved") is True and any(
                spec["task_type"] == "coding" and spec["depends_on"] for spec in specs):
            raise ValueError("change exchange currently requires independent coding work items")
        for spec in specs:
            spec["payload"].update(repository_id=repository_id,
                                   target_branch=baseline["target_branch"],
                                   base_commit=base_commit, baseline_required=True)
            if baseline.get("change_exchange_approved") is True and spec["task_type"] == "coding":
                spec["payload"]["change_package_required"] = True
            spec["available_at"] = _now() + timedelta(days=30)
        batch = self.queue.enqueue_batch(
            tenant_id=tenant_id, project_id=run["project_id"],
            run_id=run_id, tasks=specs)
        plan = {
            **mapping,
            "tasks": {item["task_key"]: item["task_id"] for item in batch},
            "repository_id": repository_id,
            "baseline": baseline,
            "workspace_provisioning": "agent_node_local",
        }
        # Activate only after the entire DAG has been persisted. The same
        # transaction publishes the run and makes every task claimable.
        with self.store._connect() as conn:
            with conn.transaction():
                updated = conn.execute("""
                    UPDATE software_runs SET status='queued',plan_json=%s::jsonb,
                      updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s
                      AND status='approved_for_workspace' AND plan_json->'baseline'=%s::jsonb
                    RETURNING run_id
                """, (self._json(plan), tenant_id, run_id, self._json(baseline))).fetchone()
                if updated is None:
                    raise ValueError("SoftwareRun changed before task activation")
                conn.execute("""
                    UPDATE agent_tasks SET available_at=now(),updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s AND status='queued'
                """, (tenant_id, run_id))
        return self.get_run(tenant_id=tenant_id, run_id=run_id)

    def _task_dependencies(self, *, tenant_id: str, task_id: str) -> list[dict]:
        with self.store._connect() as conn:
            rows = conn.execute("""
                SELECT depends_on_task_id FROM agent_task_dependencies
                WHERE tenant_id=%s AND task_id=%s
            """, (tenant_id, task_id)).fetchall()
        return [dict(row) for row in rows]

    def refresh_run_status(self, *, tenant_id: str, run_id: str) -> dict:
        with self.store._connect() as conn:
            with conn.transaction():
                run = conn.execute("""
                    SELECT * FROM software_runs
                    WHERE tenant_id=%s AND run_id=%s FOR UPDATE
                """, (tenant_id, run_id)).fetchone()
                if run is None:
                    raise KeyError("SoftwareRun not found")
                # Historical planned runs created before baseline approval was
                # introduced must not silently appear runnable. Do not touch
                # active reservations; operators reconcile those separately.
                if run["status"] in (
                        "awaiting_plan_review", "approved_for_workspace", "rejected",
                        "integrating", "integration_conflict", "integration_needs_reconciliation",
                        "awaiting_quality_gate", "testing", "quality_failed",
                        "awaiting_code_review", "approved_for_publish",
                        "delivery_rejected", "delivery_needs_reconciliation"):
                    return self.get_run(tenant_id=tenant_id, run_id=run_id)
                conn.execute("""
                    UPDATE agent_tasks t SET status='failed',
                      last_error_code='WORKSPACE_BASELINE_OR_LINEAGE_INVALID',
                      last_error='Execution requires an approved Git baseline and unambiguous Worktree lineage',
                      finished_at=now(),updated_at=now()
                    WHERE t.tenant_id=%s AND t.run_id=%s AND t.status IN ('queued','retry_wait')
                      AND t.task_type IN ('coding','test')
                      AND NOT EXISTS (SELECT 1 FROM agent_task_reservations r
                        WHERE r.task_id=t.task_id AND r.released_at IS NULL)
                      AND (
                        t.payload->'baseline_required' IS DISTINCT FROM 'true'::jsonb
                        OR COALESCE(t.payload->>'base_commit','') !~ '^[0-9a-f]{40}([0-9a-f]{24})?$'
                        OR NULLIF(t.payload->>'repository_id','') IS NULL
                        OR (SELECT count(*) FROM agent_task_dependencies d
                            WHERE d.tenant_id=t.tenant_id AND d.task_id=t.task_id)>1
                        OR EXISTS (
                            SELECT 1 FROM agent_task_dependencies d
                            JOIN agent_tasks p ON p.task_id=d.depends_on_task_id
                            WHERE d.tenant_id=t.tenant_id AND d.task_id=t.task_id AND p.status='succeeded'
                              AND (p.tenant_id IS DISTINCT FROM t.tenant_id
                                OR p.project_id IS DISTINCT FROM t.project_id
                                OR p.run_id IS DISTINCT FROM t.run_id
                                OR p.task_type NOT IN ('coding','test')
                                OR p.workspace_id IS NULL OR p.assigned_node_id IS NULL
                                OR t.workspace_id IS DISTINCT FROM p.workspace_id
                                OR t.affinity_node_id IS DISTINCT FROM p.assigned_node_id
                                OR p.payload->>'base_commit' IS DISTINCT FROM t.payload->>'base_commit'
                                OR p.payload->>'repository_id' IS DISTINCT FROM t.payload->>'repository_id'
                              )
                        )
                      )
                """, (tenant_id, run_id))
                # Fail downstream tasks whose prerequisites can never succeed.
                while True:
                    blocked = conn.execute("""
                        UPDATE agent_tasks t SET status='failed',
                          last_error_code='DEPENDENCY_FAILED',
                          last_error='A prerequisite task did not succeed',
                          finished_at=now(),updated_at=now()
                        WHERE t.tenant_id=%s AND t.run_id=%s
                          AND t.status IN ('queued','retry_wait')
                          AND EXISTS (
                            SELECT 1 FROM agent_task_dependencies d
                            JOIN agent_tasks p ON p.task_id=d.depends_on_task_id
                            WHERE d.tenant_id=t.tenant_id AND d.task_id=t.task_id
                              AND p.status IN ('failed','dead_letter','cancelled')
                          )
                    """, (tenant_id, run_id))
                    if blocked.rowcount == 0:
                        break
                rows = conn.execute("""
                    SELECT status,count(*) AS n FROM agent_tasks
                    WHERE tenant_id=%s AND run_id=%s GROUP BY status
                """, (tenant_id, run_id)).fetchall()
                counts = {row["status"]: row["n"] for row in rows}
                total = sum(counts.values())
                if counts.get("failed", 0) or counts.get("dead_letter", 0):
                    status = "failed"
                elif total and counts.get("succeeded", 0) == total:
                    status = "awaiting_change_review"
                elif counts.get("cancelled", 0) == total and total:
                    status = "cancelled"
                elif any(counts.get(x, 0) for x in ("claimed", "running", "cancel_requested")):
                    status = "running"
                else:
                    status = "queued"
                conn.execute("""
                    UPDATE software_runs SET status=%s,updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s
                """, (status, tenant_id, run_id))
        return self.get_run(tenant_id=tenant_id, run_id=run_id)

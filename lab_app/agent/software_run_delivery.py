"""Durable SoftwareRun integration, test and independent review gates.

This service is the trusted server-side orchestrator. Agent Nodes never receive
raw cross-node Change Packages or authority to integrate/publish them.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from lab_app.agent.change_package import integrate_packages


def _now():
    return datetime.now(timezone.utc)


class PostgresSoftwareRunDelivery:
    """Persist the integration/test/review state machine for one SoftwareRun."""

    def __init__(self, state_store, task_queue, workspace_manager, test_runner,
                 *, integration_executor=None, git_provider=None):
        self.store = state_store
        self.queue = task_queue
        self.workspace_manager = workspace_manager
        self.test_runner = test_runner
        self.integration_executor = integration_executor or integrate_packages
        self.git_provider = git_provider
        with self.store._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS software_run_integrations (
                    integration_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    repository_id TEXT NOT NULL,
                    base_commit TEXT NOT NULL,
                    status TEXT NOT NULL,
                    package_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
                    conflicts JSONB NOT NULL DEFAULT '[]'::jsonb,
                    workspace_json JSONB,
                    test_profile_id TEXT,
                    test_result JSONB,
                    test_started_at TIMESTAMPTZ,
                    test_finished_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    UNIQUE(tenant_id,run_id)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS software_run_reviews (
                    review_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    integration_id TEXT NOT NULL REFERENCES software_run_integrations(integration_id),
                    reviewer_id TEXT NOT NULL,
                    decision TEXT NOT NULL CHECK (decision IN ('approved','rejected')),
                    comment TEXT NOT NULL DEFAULT '',
                    evidence_sha256 TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    UNIQUE(tenant_id,run_id),
                    UNIQUE(integration_id,reviewer_id)
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_software_run_integrations_status
                ON software_run_integrations(tenant_id,status,updated_at DESC)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS software_run_publications (
                    publication_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    integration_id TEXT NOT NULL REFERENCES software_run_integrations(integration_id),
                    provider TEXT NOT NULL,
                    status TEXT NOT NULL,
                    branch_name TEXT NOT NULL,
                    commit_sha TEXT,
                    pull_request_number BIGINT,
                    pull_request_url TEXT,
                    result_json JSONB,
                    error_code TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    UNIQUE(tenant_id,run_id)
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_software_run_publications_status
                ON software_run_publications(tenant_id,status,updated_at DESC)
            """)

    @staticmethod
    def _json(value):
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)

    def _run(self, conn, tenant_id, run_id, *, lock=False):
        suffix = " FOR UPDATE" if lock else ""
        row = conn.execute(
            "SELECT * FROM software_runs WHERE tenant_id=%s AND run_id=%s" + suffix,
            (tenant_id, run_id)).fetchone()
        if row is None:
            raise KeyError("SoftwareRun not found")
        return dict(row)

    def get_integration(self, *, tenant_id: str, run_id: str) -> dict:
        with self.store._connect() as conn:
            row = conn.execute("""
                SELECT * FROM software_run_integrations
                WHERE tenant_id=%s AND run_id=%s
            """, (tenant_id, run_id)).fetchone()
            if row is None:
                raise KeyError("SoftwareRun integration not found")
            review = conn.execute("""
                SELECT reviewer_id,decision,comment,evidence_sha256,created_at
                FROM software_run_reviews WHERE tenant_id=%s AND run_id=%s
            """, (tenant_id, run_id)).fetchone()
            requester = conn.execute("""
                SELECT requester_id FROM software_runs
                WHERE tenant_id=%s AND run_id=%s
            """, (tenant_id, run_id)).fetchone()
        result = dict(row)
        result["review"] = dict(review) if review else None
        result["requester_id"] = requester["requester_id"] if requester else None
        with self.store._connect() as conn:
            publication = conn.execute("""
                SELECT * FROM software_run_publications
                WHERE tenant_id=%s AND run_id=%s
            """, (tenant_id, run_id)).fetchone()
        result["publication"] = dict(publication) if publication else None
        return result

    def prepare_integration(self, *, tenant_id: str, run_id: str,
                            repository_id: str) -> dict:
        """Create one durable integration intent; never repeat an ambiguous attempt."""
        integration_id = uuid.uuid4().hex
        with self.store._connect() as conn:
            with conn.transaction():
                run = self._run(conn, tenant_id, run_id, lock=True)
                existing = conn.execute("""
                    SELECT * FROM software_run_integrations
                    WHERE tenant_id=%s AND run_id=%s FOR UPDATE
                """, (tenant_id, run_id)).fetchone()
                if existing:
                    current = dict(existing)
                    if current["repository_id"] != repository_id:
                        raise PermissionError("integration repository cannot change after creation")
                    if current["status"] in (
                            "ready_for_test", "conflict", "testing", "test_failed",
                            "awaiting_review", "approved_for_publish", "rejected",
                            "needs_reconciliation", "pull_request_open"):
                        return self.get_integration(tenant_id=tenant_id, run_id=run_id)
                    raise RuntimeError("integration attempt is in progress or needs operator reconciliation")
                if run["status"] != "awaiting_change_review":
                    raise PermissionError("SoftwareRun must have all execution tasks succeeded")
                plan = run["plan_json"]
                baseline = plan.get("baseline", {})
                if (baseline.get("change_exchange_approved") is not True
                        or baseline.get("repository_id") != repository_id
                        or baseline.get("approval", {}).get("status") != "approved"):
                    raise PermissionError("explicit Change Package exchange approval is required")
                coding_keys = plan.get("coding_task_keys", [])
                task_map = plan.get("tasks", {})
                coding_ids = [task_map.get(key) for key in coding_keys]
                if not coding_ids or any(not isinstance(x, str) for x in coding_ids):
                    raise ValueError("SoftwareRun has no complete coding task map")
                rows = conn.execute("""
                    SELECT * FROM agent_tasks
                    WHERE tenant_id=%s AND run_id=%s AND task_id=ANY(%s)
                    ORDER BY task_id
                """, (tenant_id, run_id, coding_ids)).fetchall()
                if len(rows) != len(coding_ids) or any(
                        row["status"] != "succeeded" for row in rows):
                    raise PermissionError("every coding task must succeed before integration")
                project_id = run["project_id"]
                base_commit = baseline.get("base_commit")
                conn.execute("""
                    INSERT INTO software_run_integrations
                    (integration_id,tenant_id,project_id,run_id,repository_id,
                     base_commit,status)
                    VALUES(%s,%s,%s,%s,%s,%s,'integrating')
                """, (integration_id, tenant_id, project_id, run_id,
                      repository_id, base_commit))
                conn.execute("""
                    UPDATE software_runs SET status='integrating',updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s
                """, (tenant_id, run_id))

        # Package retrieval and replay are one guarded attempt. If a receipt
        # lookup fails, preserve a reconciliation state rather than leaving a
        # permanently ambiguous "integrating" row.
        package_ids = []
        scope = {"tenant_id": tenant_id, "project_id": project_id,
                 "run_id": run_id, "repository_id": repository_id,
                 "base_commit": base_commit}
        try:
            packages = [self.queue.get_change_package(
                tenant_id=tenant_id, project_id=project_id, run_id=run_id, task_id=task_id)
                for task_id in coding_ids]
            package_ids = [package["package_id"] for package in packages]
            outcome = self.integration_executor(
                self.workspace_manager, scope=scope, packages=packages,
                task_id="integration-" + integration_id)
            if outcome.get("status") not in ("conflict", "ready_for_test"):
                raise ValueError("integration executor returned an unsupported state")
            workspace = outcome.get("workspace")
            if outcome["status"] == "ready_for_test":
                if not isinstance(workspace, dict) or not workspace.get("workspace_id"):
                    raise ValueError("integration workspace identity is missing")
                self.workspace_manager.verify_workspace_baseline(
                    workspace["workspace_id"], tenant_id=tenant_id,
                    project_id=project_id, repository_id=repository_id,
                    expected_base_commit=base_commit)
            with self.store._connect() as conn:
                conn.execute("""
                    UPDATE software_run_integrations
                    SET status=%s,package_ids=%s::jsonb,conflicts=%s::jsonb,
                        workspace_json=%s::jsonb,updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s AND integration_id=%s
                      AND status='integrating'
                """, (outcome["status"], self._json(package_ids),
                      self._json(outcome.get("conflicts", [])),
                      self._json(workspace) if workspace else None,
                      tenant_id, run_id, integration_id))
                conn.execute("""
                    UPDATE software_runs SET status=%s,updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s
                """, ("integration_conflict" if outcome["status"] == "conflict"
                      else "awaiting_quality_gate", tenant_id, run_id))
        except Exception as exc:
            # Keep the durable intent and mark it failed. Do not blindly retry:
            # cleanup may have failed or a process may have stopped mid-flight.
            with self.store._connect() as conn:
                conn.execute("""
                    UPDATE software_run_integrations
                    SET status='needs_reconciliation',
                        conflicts=%s::jsonb,updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s AND integration_id=%s
                      AND status='integrating'
                """, (self._json([{"code": type(exc).__name__}]),
                      tenant_id, run_id, integration_id))
                conn.execute("""
                    UPDATE software_runs SET status='delivery_needs_reconciliation',updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s
                """, (tenant_id, run_id))
            raise
        return self.get_integration(tenant_id=tenant_id, run_id=run_id)

    def run_quality_gate(self, *, tenant_id: str, run_id: str,
                         profile_id: str) -> dict:
        """Run only a server-registered immutable sandbox profile."""
        if not isinstance(profile_id, str) or not profile_id.strip() or len(profile_id) > 120:
            raise ValueError("valid registered test profile id is required")
        with self.store._connect() as conn:
            with conn.transaction():
                run = self._run(conn, tenant_id, run_id, lock=True)
                row = conn.execute("""
                    SELECT * FROM software_run_integrations
                    WHERE tenant_id=%s AND run_id=%s FOR UPDATE
                """, (tenant_id, run_id)).fetchone()
                if row is None:
                    raise KeyError("SoftwareRun integration not found")
                item = dict(row)
                if item["status"] in ("awaiting_review", "approved_for_publish", "pull_request_open"):
                    return self.get_integration(tenant_id=tenant_id, run_id=run_id)
                if item["status"] != "ready_for_test":
                    raise PermissionError("integration must be ready_for_test before quality gate")
                workspace = item["workspace_json"]
                if not workspace or not workspace.get("workspace_id"):
                    raise ValueError("integration workspace is missing")
                conn.execute("""
                    UPDATE software_run_integrations SET status='testing',
                      test_profile_id=%s,test_started_at=now(),test_finished_at=NULL,
                      test_result=NULL,updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s
                """, (profile_id, tenant_id, run_id))
                conn.execute("""
                    UPDATE software_runs SET status='testing',updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s
                """, (tenant_id, run_id))
        try:
            result = self.test_runner.run(
                profile_id=profile_id, workspace_id=workspace["workspace_id"],
                tenant_id=tenant_id)
            safe_result = {
                key: result.get(key) for key in (
                    "test_id", "profile_id", "status", "exit_code", "output",
                    "error", "root_exit_observed", "container_exit_verified",
                    "container_removed_verified", "container_normal_exit_verified")
            }
            passed = (result.get("status") == "passed"
                      and result.get("root_exit_observed") is True
                      and result.get("container_exit_verified") is True
                      and result.get("container_removed_verified") is True
                      and result.get("container_normal_exit_verified") is True)
            status = "awaiting_review" if passed else "test_failed"
            with self.store._connect() as conn:
                conn.execute("""
                    UPDATE software_run_integrations
                    SET status=%s,test_result=%s::jsonb,test_finished_at=now(),
                        updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s AND status='testing'
                """, (status, self._json(safe_result), tenant_id, run_id))
                conn.execute("""
                    UPDATE software_runs SET status=%s,updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s
                """, ("awaiting_code_review" if passed else "quality_failed",
                      tenant_id, run_id))
        except Exception:
            # A lost process/container observation is not a test failure or pass.
            # Leave an explicit uncertain state for operator reconciliation.
            with self.store._connect() as conn:
                conn.execute("""
                    UPDATE software_run_integrations
                    SET status='needs_reconciliation',updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s AND status='testing'
                """, (tenant_id, run_id))
                conn.execute("""
                    UPDATE software_runs SET status='delivery_needs_reconciliation',updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s
                """, (tenant_id, run_id))
            raise
        return self.get_integration(tenant_id=tenant_id, run_id=run_id)

    def decide_code_review(self, *, tenant_id: str, run_id: str,
                           reviewer: dict, approved: bool, comment: str = "") -> dict:
        """Record an independent code-review decision; never publish or merge."""
        if type(approved) is not bool or not isinstance(reviewer, dict):
            raise ValueError("explicit review decision and reviewer principal are required")
        reviewer_id = reviewer.get("user_id") or reviewer.get("sub")
        roles = reviewer.get("roles", [])
        if (not isinstance(reviewer_id, str) or not reviewer_id.strip()
                or not isinstance(roles, list)
                or not set(roles).intersection({"code_reviewer", "engineering_lead", "platform_admin"})):
            raise PermissionError("an authorized independent code reviewer is required")
        if not isinstance(comment, str) or len(comment) > 4000:
            raise ValueError("review comment exceeds limit")
        decision = "approved" if approved else "rejected"
        import hashlib
        with self.store._connect() as conn:
            with conn.transaction():
                run = self._run(conn, tenant_id, run_id, lock=True)
                if run["requester_id"] == reviewer_id:
                    raise PermissionError("requester cannot approve their own SoftwareRun")
                row = conn.execute("""
                    SELECT * FROM software_run_integrations
                    WHERE tenant_id=%s AND run_id=%s FOR UPDATE
                """, (tenant_id, run_id)).fetchone()
                if row is None:
                    raise KeyError("SoftwareRun integration not found")
                if row["status"] != "awaiting_review":
                    raise PermissionError("a passed quality gate is required before code review")
                evidence = {
                    "integration_id": row["integration_id"],
                    "package_ids": row["package_ids"],
                    "test_result": row["test_result"],
                    "reviewer_id": reviewer_id, "decision": decision,
                    "comment": comment,
                }
                digest = hashlib.sha256(self._json(evidence).encode("utf-8")).hexdigest()
                conn.execute("""
                    INSERT INTO software_run_reviews
                    (review_id,tenant_id,project_id,run_id,integration_id,
                     reviewer_id,decision,comment,evidence_sha256)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """, (uuid.uuid4().hex, tenant_id, run["project_id"], run_id,
                      row["integration_id"], reviewer_id, decision, comment, digest))
                conn.execute("""
                    UPDATE software_run_integrations SET status=%s,updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s AND status='awaiting_review'
                """, ("approved_for_publish" if approved else "rejected",
                      tenant_id, run_id))
                conn.execute("""
                    UPDATE software_runs SET status=%s,updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s
                """, ("approved_for_publish" if approved else "delivery_rejected",
                      tenant_id, run_id))
        return self.get_integration(tenant_id=tenant_id, run_id=run_id)

    def publish_approved_run(self, *, tenant_id: str, run_id: str) -> dict:
        """Publish the approved integration as a deterministic draft Pull Request.

        This creates a branch and draft PR only. It never merges, deploys or
        releases. Ambiguous provider outcomes are quarantined for reconciliation.
        """
        if self.git_provider is None:
            raise RuntimeError("a trusted Git Provider is not configured")
        publication_id = uuid.uuid4().hex
        with self.store._connect() as conn:
            with conn.transaction():
                run = self._run(conn, tenant_id, run_id, lock=True)
                row = conn.execute("""
                    SELECT * FROM software_run_integrations
                    WHERE tenant_id=%s AND run_id=%s FOR UPDATE
                """, (tenant_id, run_id)).fetchone()
                if row is None:
                    raise KeyError("SoftwareRun integration not found")
                integration = dict(row)
                if integration["status"] == "pull_request_open":
                    pub = conn.execute("""
                        SELECT * FROM software_run_publications
                        WHERE tenant_id=%s AND run_id=%s
                    """, (tenant_id, run_id)).fetchone()
                    if pub is None:
                        raise RuntimeError("publication record is missing; reconcile before proceeding")
                    return dict(pub)
                if integration["status"] != "approved_for_publish":
                    raise PermissionError("independent code review approval is required before publication")
                review = conn.execute("""
                    SELECT * FROM software_run_reviews
                    WHERE tenant_id=%s AND run_id=%s
                """, (tenant_id, run_id)).fetchone()
                if review is None or review["decision"] != "approved":
                    raise PermissionError("approved independent review evidence is required")
                existing = conn.execute("""
                    SELECT * FROM software_run_publications
                    WHERE tenant_id=%s AND run_id=%s FOR UPDATE
                """, (tenant_id, run_id)).fetchone()
                if existing:
                    raise RuntimeError("publication attempt exists; reconcile provider state before retrying")
                workspace = integration["workspace_json"]
                if (not isinstance(workspace, dict) or not workspace.get("workspace_id")
                        or workspace.get("released") is True):
                    raise ValueError("approved integration worktree is unavailable")
                conn.execute("""
                    INSERT INTO software_run_publications
                    (publication_id,tenant_id,project_id,run_id,integration_id,
                     provider,status,branch_name)
                    VALUES(%s,%s,%s,%s,%s,'github','publishing',%s)
                """, (publication_id, tenant_id, run["project_id"], run_id,
                      integration["integration_id"],
                      "mindos/software-run/" + run_id.lower().replace("_", "-")[:72]))
                conn.execute("""
                    UPDATE software_runs SET status='publishing',updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s AND status='approved_for_publish'
                """, (tenant_id, run_id))
        try:
            changes = self.workspace_manager.export_publication_changes(
                workspace_id=workspace["workspace_id"], tenant_id=tenant_id,
                project_id=run["project_id"], repository_id=integration["repository_id"],
                expected_base_commit=integration["base_commit"])
            if not changes:
                raise ValueError("integration worktree contains no publishable changes")
            result = self.git_provider.publish_pull_request(
                tenant_id=tenant_id, repository_id=integration["repository_id"],
                run_id=run_id, base_commit=integration["base_commit"],
                base_branch=run["target_branch"],
                changes=changes, title="SoftwareRun: " + run["title"],
                body=("## MindOS SoftwareRun delivery\n\n"
                      + run["goal"] + "\n\n"
                      + "- Run ID: " + run_id + "\n"
                      + "- Base commit: " + integration["base_commit"] + "\n"
                      + "- Integration ID: " + integration["integration_id"] + "\n"
                      + "- Review evidence SHA-256: " + review["evidence_sha256"] + "\n\n"
                      + "This is a draft PR. Merge and deployment require separate approval."))
            if (not isinstance(result, dict) or result.get("provider") != "github"
                    or not isinstance(result.get("commit_sha"), str)
                    or not isinstance(result.get("pull_request_number"), int)
                    or not isinstance(result.get("pull_request_url"), str)):
                raise ValueError("Git Provider returned an invalid publication receipt")
            with self.store._connect() as conn:
                with conn.transaction():
                    conn.execute("""
                        UPDATE software_run_publications SET status='pull_request_open',
                          branch_name=%s,commit_sha=%s,pull_request_number=%s,pull_request_url=%s,
                          result_json=%s::jsonb,updated_at=now()
                        WHERE tenant_id=%s AND run_id=%s AND publication_id=%s
                          AND status='publishing'
                    """, (result["branch"], result["commit_sha"], result["pull_request_number"],
                          result["pull_request_url"], self._json(result),
                          tenant_id, run_id, publication_id))
                    conn.execute("""
                        UPDATE software_run_integrations SET status='pull_request_open',updated_at=now()
                        WHERE tenant_id=%s AND run_id=%s AND status='approved_for_publish'
                    """, (tenant_id, run_id))
                    conn.execute("""
                        UPDATE software_runs SET status='pull_request_open',updated_at=now()
                        WHERE tenant_id=%s AND run_id=%s AND status='publishing'
                    """, (tenant_id, run_id))
        except Exception as exc:
            with self.store._connect() as conn:
                with conn.transaction():
                    conn.execute("""
                        UPDATE software_run_publications SET status='needs_reconciliation',
                          error_code=%s,updated_at=now()
                        WHERE tenant_id=%s AND run_id=%s AND publication_id=%s
                          AND status='publishing'
                    """, (type(exc).__name__, tenant_id, run_id, publication_id))
                    conn.execute("""
                        UPDATE software_runs SET status='delivery_needs_reconciliation',updated_at=now()
                        WHERE tenant_id=%s AND run_id=%s
                    """, (tenant_id, run_id))
            raise
        with self.store._connect() as conn:
            row = conn.execute("""
                SELECT * FROM software_run_publications
                WHERE tenant_id=%s AND run_id=%s
            """, (tenant_id, run_id)).fetchone()
        return dict(row)

    def release_integration_workspace(self, *, tenant_id: str, run_id: str) -> dict:
        """Explicit cleanup after review/rejection; retain audit metadata."""
        with self.store._connect() as conn:
            with conn.transaction():
                row = conn.execute("""
                    SELECT * FROM software_run_integrations
                    WHERE tenant_id=%s AND run_id=%s FOR UPDATE
                """, (tenant_id, run_id)).fetchone()
                if row is None:
                    raise KeyError("SoftwareRun integration not found")
                item = dict(row)
                if item["status"] not in ("pull_request_open", "rejected", "merged"):
                    raise PermissionError("integration workspace is retained until a PR is opened or delivery is rejected")
                workspace = item["workspace_json"]
                if workspace and workspace.get("workspace_id"):
                    self.workspace_manager.remove_worktree(
                        workspace_id=workspace["workspace_id"], tenant_id=tenant_id)
                updated = dict(workspace or {})
                updated["released"] = True
                conn.execute("""
                    UPDATE software_run_integrations SET workspace_json=%s::jsonb,
                      updated_at=now() WHERE tenant_id=%s AND run_id=%s
                """, (self._json(updated), tenant_id, run_id))
        return self.get_integration(tenant_id=tenant_id, run_id=run_id)

"""PostgreSQL integration tests for LAB-005I-01D SoftwareRun Planner."""
import os
import unittest
import uuid

from lab_app.agent.postgres_state_store import PostgresStateStore
from lab_app.agent.postgres_agent_task_queue import PostgresAgentTaskQueue
from lab_app.agent.postgres_software_run_planner import PostgresSoftwareRunPlanner


DSN = os.getenv("LAB_TEST_POSTGRES_DSN")
BASE = "a" * 40


class FakeWorkspaceManager:
    def __init__(self, project_id):
        self.project_id = project_id
        self.created = []
        self.removed = []
        self.base = BASE

    def inspect_repository(self, repository_id, *, tenant_id):
        return {"repository_id": repository_id, "project_id": self.project_id}

    def resolve_repository_baseline(self, repository_id, *, tenant_id, target_branch):
        return {**self.inspect_repository(repository_id, tenant_id=tenant_id),
                "target_branch": target_branch, "base_commit": self.base}

    def create_worktree(self, *, repository_id, tenant_id, project_id, task_id,
                        base_ref=None):
        workspace = {
            "workspace_id": "ws-" + uuid.uuid4().hex,
            "task_id": task_id, "tenant_id": tenant_id,
            "project_id": project_id, "repository_id": repository_id,
        }
        self.created.append(workspace)
        return workspace

    def remove_worktree(self, *, workspace_id, tenant_id):
        self.removed.append(workspace_id)
        return {"workspace_id": workspace_id, "status": "removed"}


@unittest.skipUnless(DSN, "LAB_TEST_POSTGRES_DSN is not configured")
class PostgresSoftwareRunPlannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStateStore(DSN)
        cls.queue = PostgresAgentTaskQueue(cls.store)
        cls.planner = PostgresSoftwareRunPlanner(cls.store, cls.queue)

    def make_request(self):
        return {
            "project_id": "project-" + uuid.uuid4().hex[:8],
            "tenant_id": "planner-test-" + uuid.uuid4().hex,
            "requester_id": "requester-1",
            "title": "Build a sample service",
            "goal": "Deliver a tested service endpoint",
            "scope_in": ["Create endpoint", "Add tests"],
            "acceptance_criteria": [
                "Endpoint returns valid response",
                "Unauthorized access is rejected",
            ],
            "scope_out": ["Production deployment"],
            "constraints": ["Reuse existing framework"],
            "repository_url": "https://github.com/example/sample",
            "target_branch": "main",
        }

    def approve(self, run):
        return self.planner.approve_plan(
            tenant_id=run["tenant_id"], run_id=run["run_id"],
            reviewer={
                "user_id": "independent-reviewer",
                "tenant_id": run["tenant_id"],
                "roles": ["engineering_lead"],
            },
            approved=True, comment="Plan reviewed and approved for workspace setup")

    def approve_baseline(self, run, manager, **overrides):
        kwargs = dict(tenant_id=run["tenant_id"], run_id=run["run_id"],
                      repository_id="repo-1", expected_base_commit=BASE,
                      reviewer={"user_id": "independent-reviewer", "tenant_id": run["tenant_id"],
                                "roles": ["engineering_lead"]}, workspace_manager=manager)
        kwargs.update(overrides)
        return self.planner.approve_execution_baseline(**kwargs)

    def test_persist_plan_require_independent_approval_and_schedule_dag(self):
        run = self.planner.create_run(self.make_request())
        self.assertEqual(run["status"], "awaiting_plan_review")
        self.assertEqual(len(run["artifacts"]), 6)
        with self.assertRaises(PermissionError):
            self.planner.schedule_approved_run(
                tenant_id=run["tenant_id"], run_id=run["run_id"],
                repository_id="repo-1", workspace_manager=FakeWorkspaceManager(run["project_id"]))
        approved = self.approve(run)
        self.assertEqual(approved["status"], "approved_for_workspace")

        manager = FakeWorkspaceManager(run["project_id"])
        with self.assertRaises(PermissionError):
            self.planner.schedule_approved_run(tenant_id=run["tenant_id"], run_id=run["run_id"],
                repository_id="repo-1", workspace_manager=manager)
        approved_base = self.approve_baseline(run, manager)
        self.assertEqual(approved_base["plan_json"]["baseline"]["base_commit"], BASE)
        manager.base = "b" * 40  # scheduling retains the reviewed snapshot after branch drift
        scheduled = self.planner.schedule_approved_run(
            tenant_id=run["tenant_id"], run_id=run["run_id"],
            repository_id="repo-1", workspace_manager=manager)
        self.assertEqual(scheduled["status"], "queued")
        tasks = self.queue.list_tasks(tenant_id=run["tenant_id"], run_id=run["run_id"])
        self.assertTrue(all(x["payload"]["base_commit"] == BASE for x in tasks))
        self.assertEqual(scheduled["plan_json"]["baseline"]["base_commit"], BASE)
        self.assertEqual(len(tasks), 5)  # 2 coding + 2 tests + 1 quality review
        coding = [x for x in tasks if x["task_type"] == "coding"]
        tests = [x for x in tasks if x["task_type"] == "test"]
        review = [x for x in tasks if x["task_type"] == "review"]
        self.assertEqual(len(coding), 2)
        self.assertEqual(len(tests), 2)
        self.assertEqual(len(review), 1)
        self.assertTrue(all(x["workspace_id"] is None for x in coding + tests))
        self.assertEqual(len(manager.created), 0)

        workspace_by_coding_task = {}
        for index in range(2):
            task = self.queue.claim_next(
                tenant_id=run["tenant_id"], node_id="node-code",
                lease_owner_id="owner-code-" + str(index),
                capabilities=["coding"], agent_runtime_ids=["codex"])
            self.assertIsNotNone(task)
            workspace = manager.create_worktree(
                repository_id="repo-1", tenant_id=run["tenant_id"],
                project_id=run["project_id"], task_id=task["task_id"],
                base_ref=BASE)
            workspace_by_coding_task[task["task_id"]] = workspace["workspace_id"]
            self.queue.assign_claimed_workspace(
                tenant_id=run["tenant_id"], task_id=task["task_id"],
                node_id="node-code", lease_owner_id=task["lease_owner_id"],
                fencing_token=task["fencing_token"],
                workspace_id=workspace["workspace_id"])
            self.queue.start(
                tenant_id=run["tenant_id"], task_id=task["task_id"],
                node_id="node-code", lease_owner_id=task["lease_owner_id"],
                fencing_token=task["fencing_token"])
            self.queue.complete(
                tenant_id=run["tenant_id"], task_id=task["task_id"],
                node_id="node-code", lease_owner_id=task["lease_owner_id"],
                fencing_token=task["fencing_token"], result={"diff": "ready", "base_commit_verified": BASE, "workspace_id": workspace["workspace_id"]})
        self.assertEqual(len(manager.created), 2)
        for index in range(2):
            task = self.queue.claim_next(
                tenant_id=run["tenant_id"], node_id="node-code",
                lease_owner_id="owner-test-" + str(index),
                capabilities=["test"], agent_runtime_ids=["codex"])
            self.assertIsNotNone(task)
            dependency = self.planner._task_dependencies(
                tenant_id=run["tenant_id"], task_id=task["task_id"])[0]
            workspace_id = workspace_by_coding_task[dependency["depends_on_task_id"]]
            self.queue.assign_claimed_workspace(
                tenant_id=run["tenant_id"], task_id=task["task_id"],
                node_id="node-code", lease_owner_id=task["lease_owner_id"],
                fencing_token=task["fencing_token"], workspace_id=workspace_id)
            self.queue.start(
                tenant_id=run["tenant_id"], task_id=task["task_id"],
                node_id="node-code", lease_owner_id=task["lease_owner_id"],
                fencing_token=task["fencing_token"])
            self.queue.complete(
                tenant_id=run["tenant_id"], task_id=task["task_id"],
                node_id="node-code", lease_owner_id=task["lease_owner_id"],
                fencing_token=task["fencing_token"], result={"tests_passed": True, "base_commit_verified": BASE, "workspace_id": workspace_id})
        final_review = self.queue.claim_next(
            tenant_id=run["tenant_id"], node_id="node-review",
            lease_owner_id="owner-review", capabilities=["review"],
            agent_runtime_ids=["codex"])
        self.assertIsNotNone(final_review)
        self.queue.start(
            tenant_id=run["tenant_id"], task_id=final_review["task_id"],
            node_id="node-review", lease_owner_id=final_review["lease_owner_id"],
            fencing_token=final_review["fencing_token"])
        self.queue.complete(
            tenant_id=run["tenant_id"], task_id=final_review["task_id"],
            node_id="node-review", lease_owner_id=final_review["lease_owner_id"],
            fencing_token=final_review["fencing_token"], result={"quality": "passed"})
        refreshed = self.planner.refresh_run_status(
            tenant_id=run["tenant_id"], run_id=run["run_id"])
        self.assertEqual(refreshed["status"], "awaiting_change_review")

    def test_baseline_approval_scope_and_stale_branch_rejected(self):
        run = self.planner.create_run(self.make_request())
        manager = FakeWorkspaceManager(run["project_id"])
        with self.assertRaises(PermissionError):
            self.approve_baseline(run, manager)
        self.approve(run)
        with self.assertRaises(PermissionError):
            self.approve_baseline(run, manager, reviewer={"user_id": "requester-1",
                "tenant_id": run["tenant_id"], "roles": ["engineering_lead"]})
        with self.assertRaises(PermissionError):
            self.approve_baseline(run, FakeWorkspaceManager("different-project"))
        with self.assertRaises(ValueError):
            self.approve_baseline(run, manager, expected_base_commit="b" * 40)
        with self.assertRaises(ValueError):
            self.approve_baseline(run, manager, expected_base_commit="main")
        self.approve_baseline(run, manager)
        with self.assertRaises(ValueError):
            self.approve_baseline(run, manager)
        with self.assertRaises(PermissionError):
            self.planner.schedule_approved_run(tenant_id=run["tenant_id"], run_id=run["run_id"],
                repository_id="different-repo", workspace_manager=manager)
        self.assertEqual(self.queue.list_tasks(tenant_id=run["tenant_id"], run_id=run["run_id"]), [])

    def test_plan_review_rejects_self_approval_and_cross_tenant(self):
        run = self.planner.create_run(self.make_request())
        with self.assertRaises(PermissionError):
            self.planner.approve_plan(
                tenant_id=run["tenant_id"], run_id=run["run_id"],
                reviewer={"user_id": "requester-1", "tenant_id": run["tenant_id"],
                          "roles": ["engineering_lead"]}, approved=True)
        with self.assertRaises(PermissionError):
            self.planner.approve_plan(
                tenant_id=run["tenant_id"], run_id=run["run_id"],
                reviewer={"user_id": "reviewer-2", "tenant_id": "other-tenant",
                          "roles": ["engineering_lead"]}, approved=True)

    def test_artifact_tampering_blocks_plan_approval(self):
        run = self.planner.create_run(self.make_request())
        artifact_id = run["artifacts"][0]["artifact_id"]
        with self.store._connect() as conn:
            conn.execute("""
                UPDATE software_artifacts SET content='{"tampered":true}'::jsonb
                WHERE artifact_id=%s
            """, (artifact_id,))
        with self.assertRaises(ValueError):
            self.approve(run)

    def test_failed_prerequisite_propagates_to_downstream_dag(self):
        request = self.make_request()
        request["acceptance_criteria"] = ["Single coding task must pass"]
        run = self.planner.create_run(request)
        self.approve(run)
        manager = FakeWorkspaceManager(run["project_id"])
        self.approve_baseline(run, manager)
        self.planner.schedule_approved_run(
            tenant_id=run["tenant_id"], run_id=run["run_id"],
            repository_id="repo-1", workspace_manager=manager)
        task = self.queue.claim_next(
            tenant_id=run["tenant_id"], node_id="node-code",
            lease_owner_id="owner-code", capabilities=["coding"],
            agent_runtime_ids=["codex"])
        failed = self.queue.fail(
            tenant_id=run["tenant_id"], task_id=task["task_id"],
            node_id="node-code", lease_owner_id=task["lease_owner_id"],
            fencing_token=task["fencing_token"],
            error_code="AGENT_CRASH", error="worker crashed")
        self.assertEqual(failed["status"], "retry_wait")
        # Exhaust attempts to create a terminal prerequisite failure.
        with self.store._connect() as conn:
            conn.execute("""
                UPDATE agent_tasks SET attempts=max_attempts,available_at=now()
                WHERE tenant_id=%s AND task_id=%s
            """, (run["tenant_id"], task["task_id"]))
        task2 = self.queue.claim_next(
            tenant_id=run["tenant_id"], node_id="node-code-2",
            lease_owner_id="owner-code-2", capabilities=["coding"],
            agent_runtime_ids=["codex"])
        self.assertIsNotNone(task2)
        failed2 = self.queue.fail(
            tenant_id=run["tenant_id"], task_id=task2["task_id"],
            node_id="node-code-2", lease_owner_id=task2["lease_owner_id"],
            fencing_token=task2["fencing_token"],
            error_code="AGENT_CRASH", error="worker crashed again")
        self.assertEqual(failed2["status"], "dead_letter")
        refreshed = self.planner.refresh_run_status(
            tenant_id=run["tenant_id"], run_id=run["run_id"])
        self.assertEqual(refreshed["status"], "failed")
        statuses = [x["status"] for x in self.queue.list_tasks(
            tenant_id=run["tenant_id"], run_id=run["run_id"])]
        self.assertIn("failed", statuses)


if __name__ == "__main__":
    unittest.main()

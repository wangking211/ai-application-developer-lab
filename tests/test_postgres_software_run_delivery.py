"""PostgreSQL integration tests for durable SoftwareRun delivery gates."""
import os
import uuid
import unittest
from unittest.mock import patch

from lab_app.agent.postgres_state_store import PostgresStateStore
from lab_app.agent.postgres_agent_task_queue import PostgresAgentTaskQueue
from lab_app.agent.software_run_delivery import PostgresSoftwareRunDelivery

DSN = os.getenv("LAB_TEST_POSTGRES_DSN")
BASE = "a" * 40


class FakeWorkspaceManager:
    def __init__(self):
        self.released = []
    def verify_workspace_baseline(self, *args, **kwargs):
        return BASE
    def export_publication_changes(self, **kwargs):
        return [{"path": "src/example.py", "content": "print('ok')\\n", "mode": "100644"}]
    def remove_worktree(self, *, workspace_id, tenant_id):
        self.released.append((tenant_id, workspace_id))


class FakeRunner:
    def __init__(self, result=None):
        self.result = result or {
            "test_id": "test-evidence", "profile_id": "strict-ci",
            "status": "passed", "exit_code": 0, "output": "all checks passed",
            "error": None, "root_exit_observed": True,
            "container_exit_verified": True, "container_removed_verified": True,
            "container_normal_exit_verified": True,
        }
    def run(self, **kwargs):
        self.kwargs = kwargs
        return dict(self.result)


class FakeGitProvider:
    def publish_pull_request(self, **kwargs):
        self.kwargs = kwargs
        return {
            "provider": "github", "repository": "acme/example",
            "branch": "mindos/software-run/" + kwargs["run_id"],
            "base_branch": "main", "base_commit": BASE,
            "commit_sha": "b" * 40, "pull_request_number": 42,
            "pull_request_url": "https://github.com/acme/example/pull/42",
            "pull_request_state": "open", "draft": True,
        }


@unittest.skipUnless(DSN, "LAB_TEST_POSTGRES_DSN is not configured")
class SoftwareRunDeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStateStore(DSN)

    def setUp(self):
        self.queue = PostgresAgentTaskQueue(self.store)
        self.tenant = "delivery-" + uuid.uuid4().hex
        self.project = "project-" + uuid.uuid4().hex[:10]
        self.run_id = "run-" + uuid.uuid4().hex[:10]
        self.repository_id = "repo-" + uuid.uuid4().hex[:10]
        self.task_id = self.queue.enqueue(
            tenant_id=self.tenant, project_id=self.project, run_id=self.run_id,
            task_type="coding",
            payload={"baseline_required": True, "base_commit": BASE,
                     "repository_id": self.repository_id},
            required_capabilities=["coding"])["task_id"]
        self.task_map = {"code-001": self.task_id}
        self.plan = {
            "coding_task_keys": ["code-001"], "tasks": self.task_map,
            "baseline": {"schema_version": 1, "repository_id": self.repository_id,
                         "target_branch": "main", "base_commit": BASE,
                         "approval": {"status": "approved"},
                         "change_exchange_approved": True},
        }
        with self.store._connect() as conn:
            conn.execute("""
                UPDATE agent_tasks SET status='succeeded',workspace_id='node-local',
                  assigned_node_id='node-a',result=%s::jsonb,finished_at=now()
                WHERE tenant_id=%s AND task_id=%s
            """, ('{"ok":true}', self.tenant, self.task_id))
            conn.execute("""
                INSERT INTO software_runs
                (run_id,tenant_id,project_id,requester_id,title,goal,
                 target_branch,status,request_json,review_gate_json,delivery_json,
                 execution_boundary_json,plan_json)
                VALUES(%s,%s,%s,'requester','Test delivery','Validate delivery',
                       'main','awaiting_change_review','{}'::jsonb,'{}'::jsonb,
                       '{}'::jsonb,'{}'::jsonb,%s::jsonb)
            """, (self.run_id, self.tenant, self.project,
                  __import__("json").dumps(self.plan)))
        self.manager = FakeWorkspaceManager()
        self.runner = FakeRunner()
        self.outcome = {"status": "ready_for_test",
                        "workspace": {"workspace_id": "integration-ws",
                                      "worktree_path": "/tmp/integration-ws"},
                        "package_ids": ["pkg-1"]}
        self.delivery = PostgresSoftwareRunDelivery(
            self.store, self.queue, self.manager, self.runner,
            integration_executor=lambda *args, **kwargs: dict(self.outcome),
            git_provider=FakeGitProvider())

    def package(self, **kwargs):
        return {"package_id": "pkg-1", "identity": {"task_id": self.task_id},
                "changes": []}

    def prepare(self):
        with patch.object(self.queue, "get_change_package", side_effect=self.package):
            return self.delivery.prepare_integration(
                tenant_id=self.tenant, run_id=self.run_id,
                repository_id=self.repository_id)

    def reviewer(self, user="reviewer"):
        return {"user_id": user, "tenant_id": self.tenant,
                "roles": ["code_reviewer"]}

    def test_postgres_claim_once_is_create_only_and_idempotent(self):
        tenant = "claim-" + uuid.uuid4().hex
        claimed, first = self.store.claim_once(
            tenant_id=tenant, namespace="merge-test",
            record_id="operation-1", payload={"status": "pending"},
            idempotency_key="merge-once")
        self.assertTrue(claimed)
        self.assertEqual(first["status"], "pending")
        claimed_again, existing = self.store.claim_once(
            tenant_id=tenant, namespace="merge-test",
            record_id="operation-1", payload={"status": "merged"},
            idempotency_key="merge-once")
        self.assertFalse(claimed_again)
        self.assertEqual(existing["status"], "pending")

    def test_successful_integration_quality_gate_review_and_cleanup(self):
        prepared = self.prepare()
        self.assertEqual(prepared["status"], "ready_for_test")
        self.assertEqual(prepared["package_ids"], ["pkg-1"])
        self.assertEqual(self.prepare()["integration_id"], prepared["integration_id"])
        tested = self.delivery.run_quality_gate(
            tenant_id=self.tenant, run_id=self.run_id, profile_id="strict-ci")
        self.assertEqual(tested["status"], "awaiting_review")
        self.assertTrue(tested["test_result"]["container_removed_verified"])
        with self.assertRaises(PermissionError):
            self.delivery.decide_code_review(
                tenant_id=self.tenant, run_id=self.run_id,
                reviewer=self.reviewer("requester"), approved=True)
        approved = self.delivery.decide_code_review(
            tenant_id=self.tenant, run_id=self.run_id,
            reviewer=self.reviewer(), approved=True, comment="Reviewed")
        self.assertEqual(approved["status"], "approved_for_publish")
        with self.assertRaises(PermissionError):
            self.delivery.release_integration_workspace(
                tenant_id=self.tenant, run_id=self.run_id)
        publication = self.delivery.publish_approved_run(
            tenant_id=self.tenant, run_id=self.run_id)
        self.assertEqual(publication["status"], "pull_request_open")
        self.assertEqual(publication["pull_request_number"], 42)
        integration = self.delivery.get_integration(
            tenant_id=self.tenant, run_id=self.run_id)
        self.assertEqual(integration["requester_id"], "requester")
        self.assertEqual(
            self.delivery.publish_approved_run(tenant_id=self.tenant, run_id=self.run_id)["publication_id"],
            publication["publication_id"])
        released = self.delivery.release_integration_workspace(
            tenant_id=self.tenant, run_id=self.run_id)
        self.assertTrue(released["workspace_json"]["released"])
        self.assertEqual(self.manager.released, [(self.tenant, "integration-ws")])
        with self.store._connect() as conn:
            run = conn.execute("SELECT status FROM software_runs WHERE tenant_id=%s AND run_id=%s",
                               (self.tenant, self.run_id)).fetchone()
        self.assertEqual(run["status"], "pull_request_open")

    def test_merged_integration_workspace_can_be_released_explicitly(self):
        self.prepare()
        with self.store._connect() as conn:
            conn.execute("""
                UPDATE software_run_integrations SET status='merged'
                WHERE tenant_id=%s AND run_id=%s
            """, (self.tenant, self.run_id))
        released = self.delivery.release_integration_workspace(
            tenant_id=self.tenant, run_id=self.run_id)
        self.assertTrue(released["workspace_json"]["released"])
        self.assertEqual(self.manager.released, [(self.tenant, "integration-ws")])

    def test_conflict_is_durable_and_blocks_quality_gate(self):
        self.outcome = {"status": "conflict", "conflicts": [{"paths": ["a.py", "a.py"]}],
                        "package_ids": ["pkg-1"]}
        result = self.prepare()
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["conflicts"][0]["paths"], ["a.py", "a.py"])
        with self.assertRaises(PermissionError):
            self.delivery.run_quality_gate(
                tenant_id=self.tenant, run_id=self.run_id, profile_id="strict-ci")

    def test_failed_or_uncertain_quality_gate_never_reaches_review(self):
        self.prepare()
        self.runner.result = {
            "status": "execution_uncertain", "root_exit_observed": False,
            "container_exit_verified": False, "container_removed_verified": False,
            "container_normal_exit_verified": False,
        }
        result = self.delivery.run_quality_gate(
            tenant_id=self.tenant, run_id=self.run_id, profile_id="strict-ci")
        self.assertEqual(result["status"], "test_failed")
        with self.assertRaises(PermissionError):
            self.delivery.decide_code_review(
                tenant_id=self.tenant, run_id=self.run_id,
                reviewer=self.reviewer(), approved=True)

    def test_tenant_scope_and_review_role_are_enforced(self):
        self.prepare()
        with self.assertRaises(KeyError):
            self.delivery.get_integration(tenant_id="wrong-tenant", run_id=self.run_id)
        self.delivery.run_quality_gate(
            tenant_id=self.tenant, run_id=self.run_id, profile_id="strict-ci")
        with self.assertRaises(PermissionError):
            self.delivery.decide_code_review(
                tenant_id=self.tenant, run_id=self.run_id,
                reviewer={"user_id": "reviewer", "roles": ["viewer"]}, approved=True)

    def test_missing_durable_package_moves_run_to_reconciliation(self):
        with patch.object(self.queue, "get_change_package", side_effect=KeyError("package missing")):
            with self.assertRaises(KeyError):
                self.delivery.prepare_integration(
                    tenant_id=self.tenant, run_id=self.run_id,
                    repository_id=self.repository_id)
        state = self.delivery.get_integration(tenant_id=self.tenant, run_id=self.run_id)
        self.assertEqual(state["status"], "needs_reconciliation")
        with self.store._connect() as conn:
            run = conn.execute("SELECT status FROM software_runs WHERE tenant_id=%s AND run_id=%s",
                               (self.tenant, self.run_id)).fetchone()
        self.assertEqual(run["status"], "delivery_needs_reconciliation")

    def test_non_exchange_run_cannot_start_server_integration(self):
        plan = dict(self.plan)
        plan["baseline"] = dict(plan["baseline"], change_exchange_approved=False)
        with self.store._connect() as conn:
            conn.execute("UPDATE software_runs SET plan_json=%s::jsonb WHERE tenant_id=%s AND run_id=%s",
                         (__import__("json").dumps(plan), self.tenant, self.run_id))
        with self.assertRaises(PermissionError):
            self.prepare()


if __name__ == "__main__":
    unittest.main()

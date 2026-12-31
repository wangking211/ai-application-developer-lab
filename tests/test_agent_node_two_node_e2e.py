"""Two-Node PostgreSQL-backed end-to-end pilot for LAB-005I-01E."""
import os
import unittest
import uuid
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lab_app.agent.agent_node_api import install_agent_node_api
from lab_app.agent.postgres_state_store import PostgresStateStore
from lab_app.agent.postgres_agent_task_queue import PostgresAgentTaskQueue
from lab_app.agent.postgres_agent_node_registry import PostgresAgentNodeRegistry
from lab_app.agent.postgres_software_run_planner import PostgresSoftwareRunPlanner


DSN = os.getenv("LAB_TEST_POSTGRES_DSN")
BASE = "a" * 40


class RepoRegistry:
    def __init__(self, project_id):
        self.project_id = project_id

    def inspect_repository(self, repository_id, *, tenant_id):
        return {"repository_id": repository_id, "project_id": self.project_id}


    def resolve_repository_baseline(self, repository_id, *, tenant_id, target_branch):
        return {**self.inspect_repository(repository_id, tenant_id=tenant_id),
                "target_branch": target_branch, "base_commit": BASE}


class NodeLocalWorkspaceManager:
    def __init__(self, node_id):
        self.node_id = node_id
        self.created = {}

    def create_worktree(self, *, repository_id, tenant_id, project_id, task_id,
                        base_ref):
        workspace_id = f"{self.node_id}-ws-{uuid.uuid4().hex[:10]}"
        self.created[task_id] = workspace_id
        return {"workspace_id": workspace_id, "task_id": task_id}


@unittest.skipUnless(DSN, "LAB_TEST_POSTGRES_DSN is not configured")
class TwoNodeAgentPilotE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStateStore(DSN)
        cls.queue = PostgresAgentTaskQueue(cls.store)
        cls.registry = PostgresAgentNodeRegistry(cls.store)
        cls.planner = PostgresSoftwareRunPlanner(cls.store, cls.queue)

    def setUp(self):
        self.tenant = "two-node-e2e-" + uuid.uuid4().hex
        self.project = "project-" + uuid.uuid4().hex[:8]
        self.app = FastAPI()
        install_agent_node_api(self.app, registry=self.registry, task_queue=self.queue,
                               admin_authorizer=lambda: {"sub": "test-admin", "tenant_ids": [self.tenant]})
        self.client = TestClient(self.app)
        self.nodes = {}
        self.workspaces = {}

        for node_id, runtime_id in (("node-a", "codex"), ("node-b", "opencode")):
            enrollment = self.registry.create_enrollment(
                tenant_id=self.tenant, display_name=node_id,
                created_by="platform-admin", max_concurrency=2)
            registered = self.registry.consume_enrollment(
                enrollment_code=enrollment["enrollment_code"],
                instance_id=f"{node_id}-boot-1", os_arch="linux-x86_64")
            node = registered["node"]
            secret = registered["node_secret"]
            self.registry.report_runtime(
                node_id=node["node_id"], node_secret=secret,
                instance_id=node["instance_id"], runtime_id=runtime_id,
                version="1.0.0", capabilities=["coding", "test", "review"])
            self.registry.approve_runtime(
                tenant_id=self.tenant, node_id=node["node_id"],
                runtime_id=runtime_id,
                approved_capabilities=["coding", "test", "review"],
                approved_by="platform-admin")
            self.nodes[node_id] = {
                "node": node, "secret": secret, "runtime": runtime_id,
                "headers": {
                    "X-Agent-Node-ID": node["node_id"],
                    "Authorization": f"Bearer {secret}",
                },
            }
            self.workspaces[node_id] = NodeLocalWorkspaceManager(node_id)

    def api(self, node_key, method, path, body=None, params=None):
        node = self.nodes[node_key]
        return self.client.request(
            method, "/api" + path, headers=node["headers"],
            json=body, params=params)

    def claim(self, node_key, runtime_id=None):
        node = self.nodes[node_key]
        response = self.api(node_key, "POST", "/agent-nodes/tasks/claim", {
            "instance_id": node["node"]["instance_id"],
            "runtime_id": runtime_id or node["runtime"],
            "wait_seconds": 0, "execution_protocol": 2,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["task"]

    def run_workspace_task(self, node_key, task):
        node = self.nodes[node_key]
        workspace_id = task.get("workspace_id")
        if not workspace_id:
            workspace = self.workspaces[node_key].create_worktree(
                repository_id=task["payload"]["repository_id"],
                tenant_id=self.tenant, project_id=self.project,
                task_id=task["task_id"], base_ref=task["payload"].get("base_commit", task["payload"]["target_branch"]))
            workspace_id = workspace["workspace_id"]
            assigned = self.api(node_key, "POST",
                f"/agent-nodes/tasks/{task['task_id']}/workspace", {
                    "instance_id": node["node"]["instance_id"],
                    "fencing_token": task["fencing_token"], "execution_id": task["execution_id"],
                    "workspace_id": workspace_id,
                })
            self.assertEqual(assigned.status_code, 200, assigned.text)
        started = self.api(node_key, "POST",
            f"/agent-nodes/tasks/{task['task_id']}/start", {
                "instance_id": node["node"]["instance_id"],
                "fencing_token": task["fencing_token"], "execution_id": task["execution_id"],
            })
        self.assertEqual(started.status_code, 200, started.text)
        event = self.api(node_key, "POST",
            f"/agent-nodes/tasks/{task['task_id']}/events", {
                "instance_id": node["node"]["instance_id"],
                "fencing_token": task["fencing_token"], "execution_id": task["execution_id"],
                "sequence": 1, "event_type": "progress",
                "payload": {"stage": task["task_type"], "node": node_key},
            })
        self.assertEqual(event.status_code, 200, event.text)
        completed = self.api(node_key, "POST",
            f"/agent-nodes/tasks/{task['task_id']}/complete", {
                "instance_id": node["node"]["instance_id"],
                "fencing_token": task["fencing_token"], "execution_id": task["execution_id"],
                "result": {"status": "passed", "workspace_id": workspace_id,
                           "base_commit_verified": task["payload"].get("base_commit")},
            })
        self.assertEqual(completed.status_code, 200, completed.text)

    def test_two_nodes_execute_independent_worktrees_and_pinned_tests(self):
        run = self.planner.create_run({
            "project_id": self.project, "tenant_id": self.tenant,
            "requester_id": "requester-1", "title": "Two-node pilot",
            "goal": "Implement and test two independent acceptance criteria",
            "scope_in": ["API behavior", "Access control"],
            "acceptance_criteria": ["API returns valid response",
                                    "Unauthorized request is rejected"],
            "repository_url": "https://github.com/example/pilot",
            "target_branch": "main",
        })
        approved = self.planner.approve_plan(
            tenant_id=self.tenant, run_id=run["run_id"],
            reviewer={"user_id": "reviewer-1", "tenant_id": self.tenant,
                      "roles": ["engineering_lead"]},
            approved=True, comment="Approved for two-node pilot")
        self.assertEqual(approved["status"], "approved_for_workspace")
        manager = RepoRegistry(self.project)
        self.planner.approve_execution_baseline(tenant_id=self.tenant, run_id=run["run_id"],
            repository_id="repo-pilot", expected_base_commit=BASE,
            reviewer={"user_id": "reviewer-1", "tenant_id": self.tenant,
                      "roles": ["engineering_lead"]}, workspace_manager=manager)
        scheduled = self.planner.schedule_approved_run(
            tenant_id=self.tenant, run_id=run["run_id"],
            repository_id="repo-pilot", workspace_manager=manager)
        self.assertEqual(scheduled["status"], "queued")

        coding_a = self.claim("node-a")
        coding_b = self.claim("node-b")
        self.assertNotEqual(coding_a["task_id"], coding_b["task_id"])

        # Node B must not read Node A's active task, even within the same tenant.
        denied = self.api("node-b", "GET",
            f"/agent-nodes/tasks/{coding_a['task_id']}",
            params={"instance_id": self.nodes["node-b"]["node"]["instance_id"],
                    "fencing_token": coding_a["fencing_token"], "execution_id": coding_a["execution_id"]})
        self.assertEqual(denied.status_code, 403)

        self.run_workspace_task("node-a", coding_a)
        self.run_workspace_task("node-b", coding_b)

        test_a = self.claim("node-a")
        test_b = self.claim("node-b")
        self.assertEqual(test_a["task_type"], "test")
        self.assertEqual(test_b["task_type"], "test")
        self.assertEqual(test_a["affinity_node_id"], self.nodes["node-a"]["node"]["node_id"])
        self.assertEqual(test_b["affinity_node_id"], self.nodes["node-b"]["node"]["node_id"])
        self.assertEqual(test_a["workspace_id"].split("-ws-")[0], "node-a")
        self.assertEqual(test_b["workspace_id"].split("-ws-")[0], "node-b")

        self.run_workspace_task("node-a", test_a)
        self.run_workspace_task("node-b", test_b)

        review = self.claim("node-a")
        self.assertEqual(review["task_type"], "review")
        review_started = self.api("node-a", "POST",
            f"/agent-nodes/tasks/{review['task_id']}/start", {
                "instance_id": self.nodes["node-a"]["node"]["instance_id"],
                "fencing_token": review["fencing_token"], "execution_id": review["execution_id"],
            })
        self.assertEqual(review_started.status_code, 200, review_started.text)
        review_done = self.api("node-a", "POST",
            f"/agent-nodes/tasks/{review['task_id']}/complete", {
                "instance_id": self.nodes["node-a"]["node"]["instance_id"],
                "fencing_token": review["fencing_token"], "execution_id": review["execution_id"],
                "result": {"quality": "passed"},
            })
        self.assertEqual(review_done.status_code, 200, review_done.text)

        final = self.planner.refresh_run_status(
            tenant_id=self.tenant, run_id=run["run_id"])
        self.assertEqual(final["status"], "awaiting_change_review")
        self.assertEqual(len(self.workspaces["node-a"].created), 1)
        self.assertEqual(len(self.workspaces["node-b"].created), 1)
        for key in ("node-a", "node-b"):
            current = self.registry.list_nodes(tenant_id=self.tenant)
            item = next(x for x in current if x["node_id"] == self.nodes[key]["node"]["node_id"])
            self.assertEqual(item["current_concurrency"], 0)

    def test_maintenance_drains_node_a_while_node_b_remains_available(self):
        for runtime in ("codex", "opencode", "codex"):
            self.queue.enqueue(tenant_id=self.tenant, project_id=self.project,
                run_id="maintenance-e2e-" + uuid.uuid4().hex, task_type="review",
                payload={"test": True}, agent_runtime_id=runtime, required_capabilities=["review"])
        a = self.nodes["node-a"]["node"]
        scope = {"tenant_id": self.tenant, "instance_id": a["instance_id"]}
        path = f"/api/admin/agent-nodes/{a['node_id']}/maintenance"
        task_a = self.claim("node-a")
        self.assertIsNotNone(task_a)
        begun = self.client.post(path, json=scope)
        self.assertEqual(begun.status_code, 200, begun.text)
        gate = begun.json()
        self.assertEqual(gate["reserved_slots"], 1)
        self.assertEqual(gate["active_tasks"], 1)
        self.assertFalse(gate["drained"])
        gen = gate["maintenance_id"]
        self.assertIsNone(self.claim("node-a"))
        # Bypass the HTTP polling precheck to prove the actual PostgreSQL claim
        # transaction rejects a previously reserved admission after the gate.
        self.assertIsNone(self.queue.claim_next(
            tenant_id=self.tenant, node_id=a["node_id"],
            lease_owner_id=f"{a['node_id']}:{a['instance_id']}", capabilities=["review"],
            agent_runtime_ids=["codex"], admitted_instance_id=a["instance_id"]))
        self.assertEqual(self.client.post(path + "/resume",
            json={**scope, "maintenance_id": gen}).status_code, 409)
        self.assertEqual(self.api("node-a", "POST", "/agent-nodes/instance/activate",
            {"instance_id": a["instance_id"]}).status_code, 403)

        # An already claimed task may still start, renew, stream and complete.
        body = {"instance_id": a["instance_id"], "fencing_token": task_a["fencing_token"], "execution_id": task_a["execution_id"]}
        task_path = f"/agent-nodes/tasks/{task_a['task_id']}"
        for action in ("start", "renew"):
            response = self.api("node-a", "POST", task_path + "/" + action, body)
            self.assertEqual(response.status_code, 200, response.text)

        # Node B operates independently while A's maintenance gate is closed.
        task_b = self.claim("node-b")
        self.assertIsNotNone(task_b)
        self.assertNotEqual(task_b["task_id"], task_a["task_id"])
        self.run_workspace_task_on_review("node-b", task_b)
        completed = self.api("node-a", "POST", task_path + "/complete",
                             {**body, "result": {"quality": "passed"}})
        self.assertEqual(completed.status_code, 200, completed.text)
        check = self.api("node-a", "GET", "/agent-nodes/maintenance",
                         params={"instance_id": a["instance_id"]})
        self.assertEqual(check.status_code, 200, check.text)
        self.assertTrue(check.json()["drained"])
        self.assertEqual(check.json()["reserved_slots"], 0)
        self.assertEqual(check.json()["active_tasks"], 0)
        # Same instance can restart under maintenance without reopening admission.
        restarted = self.api("node-a", "POST", "/agent-nodes/instance/activate",
                             {"instance_id": a["instance_id"]})
        self.assertEqual(restarted.status_code, 200, restarted.text)
        self.assertEqual(restarted.json()["maintenance_id"], gen)
        self.assertIsNone(self.claim("node-a"))
        resumed = self.client.post(path + "/resume", json={**scope, "maintenance_id": gen})
        self.assertEqual(resumed.status_code, 200, resumed.text)
        self.assertFalse(resumed.json()["maintenance_active"])
        next_a = self.claim("node-a")
        self.assertIsNotNone(next_a)
        self.assertNotEqual(next_a["task_id"], task_a["task_id"])
        self.run_workspace_task_on_review("node-a", next_a)

    def test_expired_lease_does_not_prove_maintenance_is_drained(self):
        a = self.nodes["node-a"]["node"]
        self.queue.enqueue(tenant_id=self.tenant, project_id=self.project,
            run_id="expired-drain-" + uuid.uuid4().hex, task_type="review",
            payload={"test": True}, agent_runtime_id="codex", required_capabilities=["review"])
        task = self.claim("node-a")
        with self.store._connect() as conn:
            conn.execute("UPDATE agent_tasks SET lease_until=now()-interval '1 second' WHERE task_id=%s",
                         (task["task_id"],))
        path = f"/api/admin/agent-nodes/{a['node_id']}/maintenance"
        scope = {"tenant_id": self.tenant, "instance_id": a["instance_id"]}
        response = self.client.post(path, json=scope)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["active_tasks"], 1)
        self.assertFalse(response.json()["drained"])
        self.assertEqual(self.queue.recover_expired_leases(tenant_id=self.tenant), [])
        check = self.client.get(path, params=scope)
        self.assertEqual(check.json()["active_tasks"], 1)
        self.assertEqual(check.json()["reserved_slots"], 1)
        self.assertFalse(check.json()["drained"])
        # Expired enrolled Node task remains assigned (not available to B).
        self.assertEqual(self.queue.get_task(tenant_id=self.tenant, task_id=task["task_id"])["status"], "claimed")
        generation = response.json()["maintenance_id"]
        report = self.client.get(path + "/reconciliation",
            params={**scope, "maintenance_id": generation})
        self.assertEqual(report.status_code, 200, report.text)
        d = report.json()
        self.assertEqual(d["decision"], "expired_lease_quarantined")
        self.assertEqual(d["expired_leases"], 1)
        self.assertEqual(d["current_instance_tasks"], 1)
        self.assertFalse(d["release_authorized"])
        self.assertFalse(d["process_exit_verified"])
        self.assertEqual(d["tasks"][0]["task_id"], task["task_id"])
        self.assertEqual(d["tasks"][0]["fencing_token"], task["fencing_token"])
        self.assertNotIn("payload", d["tasks"][0])
        self.assertNotIn("lease_owner_id", d["tasks"][0])
        self.assertEqual(self.client.post(path + "/resume",
            json={**scope, "maintenance_id": generation}).status_code, 409)
        # Simulate legacy counter drift. A zero count cannot allow resume or
        # instance rotation while the active assignment still exists.
        with self.store._connect() as conn:
            conn.execute("UPDATE agent_nodes SET current_concurrency=0 WHERE node_id=%s",
                         (a["node_id"],))
        with self.assertRaises(ValueError):
            self.registry.end_maintenance(**scope, node_id=a["node_id"],
                maintenance_id=generation, resumed_by="test-admin")
        self.assertEqual(self.api("node-a", "POST", "/agent-nodes/instance/activate",
            {"instance_id": a["instance_id"]}).status_code, 403)

    def test_reconciliation_preserves_legacy_and_remote_tasks_and_counts_complete(self):
        a = self.nodes["node-a"]["node"]
        b = self.nodes["node-b"]["node"]
        for _ in range(2):
            self.queue.enqueue(tenant_id=self.tenant, project_id=self.project,
                run_id="reconcile-" + uuid.uuid4().hex, task_type="review",
                payload={"private": "must-not-leak"}, agent_runtime_id="codex",
                required_capabilities=["review"])
        first, second = self.claim("node-a"), self.claim("node-a")
        self.assertEqual(first["lease_instance_id"], a["instance_id"])
        # Queue-only legacy executor is still eligible for normal recovery.
        legacy = self.queue.enqueue(tenant_id=self.tenant, project_id=self.project,
            run_id="legacy-" + uuid.uuid4().hex, task_type="review", payload={},
            agent_runtime_id="legacy", required_capabilities=["review"])
        self.queue.claim_next(tenant_id=self.tenant, node_id="legacy-worker",
            lease_owner_id="legacy-owner", capabilities=["review"], agent_runtime_ids=["legacy"])
        with self.store._connect() as conn:
            conn.execute("UPDATE agent_tasks SET lease_until=now()-interval '10 seconds' WHERE task_id=%s",
                         (first["task_id"],))
            # Protect old assignments created before the new provenance column.
            conn.execute("DELETE FROM agent_task_reservations WHERE reservation_id=%s",
                         (first["reservation_id"],))
            conn.execute("UPDATE agent_tasks SET lease_instance_id=NULL,reservation_id=NULL,execution_id=NULL WHERE task_id=%s",
                         (first["task_id"],))
            conn.execute("UPDATE agent_tasks SET lease_until=now()-interval '1 second' WHERE task_id=%s",
                         (legacy["task_id"],))
        # The expired enrolled assignment is skipped even before maintenance.
        recovered = self.queue.recover_expired_leases(tenant_id=self.tenant, limit=1)
        self.assertEqual([t["task_id"] for t in recovered], [legacy["task_id"]])
        self.assertEqual(self.queue.get_task(tenant_id=self.tenant, task_id=first["task_id"])["status"], "claimed")
        path = f"/api/admin/agent-nodes/{a['node_id']}/maintenance"
        scope = {"tenant_id": self.tenant, "instance_id": a["instance_id"]}
        gen = self.client.post(path, json=scope).json()["maintenance_id"]
        params = {**scope, "maintenance_id": gen, "limit": 1}
        report = self.client.get(path + "/reconciliation", params=params).json()
        self.assertEqual(report["active_tasks"], 2)
        self.assertEqual(report["expired_leases"], 1)
        self.assertEqual(report["unexpired_leases"], 1)
        self.assertEqual(report["legacy_assignments"], 1)
        self.assertTrue(report["details_truncated"])
        self.assertEqual(len(report["tasks"]), 1)
        self.assertEqual(report["tasks"][0]["task_id"], first["task_id"])
        self.assertNotIn("must-not-leak", str(report))
        self.assertEqual(self.client.get(path + "/reconciliation",
            params={**params, "maintenance_id": "f"*32}).status_code, 409)
        self.assertEqual(self.client.get(path + "/reconciliation",
            params={**params, "instance_id": b["instance_id"]}).status_code, 404)
        # A direct call cannot bypass registered-Node admission.
        self.assertIsNone(self.queue.claim_next(tenant_id=self.tenant,
            node_id=a["node_id"], lease_owner_id="legacy-bypass",
            capabilities=["review"], agent_runtime_ids=["legacy"]))
        # B remains independently operational.
        self.queue.enqueue(tenant_id=self.tenant, project_id=self.project,
            run_id="node-b-" + uuid.uuid4().hex, task_type="review", payload={},
            agent_runtime_id="opencode", required_capabilities=["review"])
        task_b = self.claim("node-b")
        self.run_workspace_task_on_review("node-b", task_b)
        self.assertEqual(self.queue.get_task(tenant_id=self.tenant, task_id=second["task_id"])["status"], "claimed")

    def test_reconciliation_identifies_residual_slot_without_releasing_it(self):
        a = self.nodes["node-a"]["node"]
        self.assertTrue(self.registry.reserve_slot(node_id=a["node_id"],
            node_secret=self.nodes["node-a"]["secret"], instance_id=a["instance_id"]))
        scope = {"tenant_id": self.tenant, "instance_id": a["instance_id"]}
        path = f"/api/admin/agent-nodes/{a['node_id']}/maintenance"
        gen = self.client.post(path, json=scope).json()["maintenance_id"]
        for _ in range(2):
            report = self.client.get(path + "/reconciliation",
                params={**scope, "maintenance_id": gen}).json()
            self.assertEqual(report["reserved_slots"], 1)
            self.assertEqual(report["active_tasks"], 0)
            self.assertEqual(report["unaccounted_reservations"], 1)
            self.assertEqual(report["decision"], "residual_reservations_manual_review")
            self.assertFalse(report["release_authorized"])
        self.assertEqual(self.client.post(path + "/resume",
            json={**scope, "maintenance_id": gen}).status_code, 409)

    def _enqueue_review(self):
        return self.queue.enqueue(tenant_id=self.tenant, project_id=self.project,
            run_id="atomic-reservation-" + uuid.uuid4().hex, task_type="review",
            payload={}, agent_runtime_id="codex", required_capabilities=["review"])

    def _ledger(self, task):
        with self.store._connect() as conn:
            return conn.execute("SELECT * FROM agent_task_reservations WHERE reservation_id=%s",
                                (task["reservation_id"],)).fetchone()

    def _reservation_count(self, key="node-a"):
        node = self.nodes[key]["node"]
        return next(x["current_concurrency"] for x in self.registry.list_nodes(tenant_id=self.tenant)
                    if x["node_id"] == node["node_id"])

    def _direct_claim_a(self):
        a = self.nodes["node-a"]["node"]
        return self.queue.claim_next(tenant_id=self.tenant, node_id=a["node_id"],
            lease_owner_id=f"{a['node_id']}:{a['instance_id']}", admitted_instance_id=a["instance_id"],
            capabilities=["review"], agent_runtime_ids=["codex"])

    def test_atomic_claim_failure_rolls_back_lease_counter_and_ledger(self):
        from unittest.mock import patch
        task = self._enqueue_review()
        original = self.queue._persist_reservation
        def injected(conn, claimed, reservation_id):
            original(conn, claimed, reservation_id)
            raise RuntimeError("injected after ledger and counter write")
        with patch.object(self.queue, "_persist_reservation", side_effect=injected):
            with self.assertRaises(RuntimeError):
                self._direct_claim_a()
        row = self.queue.get_task(tenant_id=self.tenant, task_id=task["task_id"])
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["attempts"], 0)
        self.assertIsNone(row["reservation_id"])
        self.assertEqual(self._reservation_count(), 0)
        with self.store._connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM agent_task_reservations WHERE task_id=%s",
                                         (task["task_id"],)).fetchone()["n"], 0)
        claimed = self.claim("node-a")
        self.assertIsNotNone(claimed["reservation_id"])
        self.assertEqual(self._reservation_count(), 1)
        self.assertIsNone(self._ledger(claimed)["released_at"])

    def test_atomic_completion_failure_retry_and_stale_duplicate(self):
        from unittest.mock import patch
        self._enqueue_review()
        self._enqueue_review()
        task = self.claim("node-a")
        a = self.nodes["node-a"]["node"]
        args = dict(tenant_id=self.tenant, task_id=task["task_id"], node_id=a["node_id"],
                    lease_owner_id=task["lease_owner_id"], fencing_token=task["fencing_token"], execution_id=task["execution_id"], result={})
        original = self.queue._release_terminal_reservation
        def injected(conn, current, node, reason):
            original(conn, current, node, reason)
            raise RuntimeError("injected after release write")
        with patch.object(self.queue, "_release_terminal_reservation", side_effect=injected):
            with self.assertRaises(RuntimeError):
                self.queue.complete(**args)
        self.assertEqual(self.queue.get_task(tenant_id=self.tenant, task_id=task["task_id"])["status"], "claimed")
        self.assertIsNone(self._ledger(task)["released_at"])
        self.assertEqual(self._reservation_count(), 1)
        self.assertEqual(self.queue.complete(**args)["status"], "succeeded")
        self.assertEqual(self._ledger(task)["release_reason"], "succeeded")
        self.assertEqual(self._reservation_count(), 0)
        other = self.claim("node-a")
        self.assertNotEqual(other["reservation_id"], task["reservation_id"])
        with self.assertRaises(PermissionError):
            self.queue.complete(**args)
        self.assertEqual(self._reservation_count(), 1)
        # Legacy direct release and heartbeat cannot consume the new held slot.
        self.assertEqual(self.registry.release_slot(node_id=a["node_id"],
            node_secret=self.nodes["node-a"]["secret"], instance_id=a["instance_id"]), 1)
        self.registry.heartbeat(node_id=a["node_id"], node_secret=self.nodes["node-a"]["secret"],
            instance_id=a["instance_id"], current_concurrency=0)
        self.assertEqual(self._reservation_count(), 1)

    def test_concurrent_atomic_claims_never_overbook_and_empty_poll_is_free(self):
        from concurrent.futures import ThreadPoolExecutor
        from lab_app.agent.postgres_agent_task_queue import NodeCapacityError
        self.assertIsNone(self.claim("node-a"))
        self.assertEqual(self._reservation_count(), 0)
        for _ in range(4):
            self._enqueue_review()
        def claim(_):
            try:
                return self._direct_claim_a()
            except NodeCapacityError:
                return None
        with ThreadPoolExecutor(max_workers=6) as pool:
            claimed = [t for t in pool.map(claim, range(6)) if t is not None]
        self.assertEqual(len(claimed), 2)
        self.assertEqual(len({t["reservation_id"] for t in claimed}), 2)
        self.assertEqual(len({t["task_id"] for t in claimed}), 2)
        self.assertEqual(self._reservation_count(), 2)
        a = self.nodes["node-a"]["node"]
        path = f"/api/admin/agent-nodes/{a['node_id']}/maintenance"
        scope = {"tenant_id": self.tenant, "instance_id": a["instance_id"]}
        gen = self.client.post(path, json=scope).json()["maintenance_id"]
        report = self.client.get(path+"/reconciliation", params={**scope, "maintenance_id":gen}).json()
        self.assertEqual(report["held_reservations"], 2)
        self.assertEqual(report["matched_reservations"], 2)
        self.assertFalse(report["ledger_mismatch"])
        for t in claimed:
            self.run_workspace_task_on_review("node-a", t)
        self.assertEqual(self._reservation_count(), 0)

    def test_retry_and_cancel_each_release_only_their_own_reservation(self):
        self._enqueue_review()
        task = self.claim("node-a")
        a = self.nodes["node-a"]["node"]
        body = {"instance_id": a["instance_id"], "fencing_token": task["fencing_token"], "execution_id": task["execution_id"]}
        path = f"/agent-nodes/tasks/{task['task_id']}"
        failed = self.api("node-a", "POST", path+"/fail",
            {**body, "error_code":"TEST", "error":"fixture", "retry_delay_seconds":0})
        self.assertEqual(failed.status_code, 200, failed.text)
        self.assertEqual(self._ledger(task)["release_reason"], "retry_wait")
        self.assertEqual(self._reservation_count(), 0)
        retry = self.claim("node-a")
        self.assertEqual(retry["task_id"], task["task_id"])
        self.assertNotEqual(retry["reservation_id"], task["reservation_id"])
        self.assertGreater(retry["fencing_token"], task["fencing_token"])
        self.assertEqual(self.api("node-a", "POST", path+"/complete", body).status_code, 403)
        self.assertEqual(self._reservation_count(), 1)
        self.queue.request_cancel(tenant_id=self.tenant, task_id=retry["task_id"])
        cancelled = self.api("node-a", "POST", path+"/cancelled",
            {**body, "fencing_token":retry["fencing_token"], "execution_id":retry["execution_id"]})
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(self._ledger(retry)["release_reason"], "cancelled")
        self.assertEqual(self._reservation_count(), 0)

    def test_legacy_live_assignment_finishes_without_consuming_managed_slot(self):
        self._enqueue_review()
        self._enqueue_review()
        legacy, tracked = self.claim("node-a"), self.claim("node-a")
        with self.store._connect() as conn:
            conn.execute("DELETE FROM agent_task_reservations WHERE reservation_id=%s", (legacy["reservation_id"],))
            conn.execute("UPDATE agent_tasks SET reservation_id=NULL,execution_id=NULL WHERE task_id=%s", (legacy["task_id"],))
        self.run_workspace_task_on_review("node-a", {**legacy,"execution_id":None})
        self.assertEqual(self._reservation_count(), 1)
        self.assertIsNone(self._ledger(tracked)["released_at"])
        self.run_workspace_task_on_review("node-a", tracked)
        self.assertEqual(self._reservation_count(), 0)

    def test_orphan_held_record_blocks_resume_even_if_counter_and_task_drift(self):
        self._enqueue_review()
        task = self.claim("node-a")
        a = self.nodes["node-a"]["node"]
        with self.store._connect() as conn:
            conn.execute("UPDATE agent_tasks SET status='succeeded' WHERE task_id=%s", (task["task_id"],))
            conn.execute("UPDATE agent_nodes SET current_concurrency=0 WHERE node_id=%s", (a["node_id"],))
        path = f"/api/admin/agent-nodes/{a['node_id']}/maintenance"
        scope = {"tenant_id": self.tenant, "instance_id": a["instance_id"]}
        gate = self.client.post(path, json=scope).json()
        self.assertFalse(gate["drained"])
        self.assertEqual(gate["held_reservations"], 1)
        gen = gate["maintenance_id"]
        report = self.client.get(path+"/reconciliation", params={**scope, "maintenance_id":gen}).json()
        self.assertTrue(report["ledger_mismatch"])
        self.assertEqual(report["decision"], "assignment_inconsistency_manual_review")
        self.assertEqual(self.client.post(path+"/resume",json={**scope,"maintenance_id":gen}).status_code,409)
        with self.assertRaises(ValueError):
            self.registry.end_maintenance(**scope, node_id=a["node_id"], maintenance_id=gen,
                                          resumed_by="test-admin")

    def _resolution_body(self, task, *, key="node-a", expire=True, begin=True):
        node = self.nodes[key]["node"]
        path = f"/api/admin/agent-nodes/{node['node_id']}/maintenance"
        scope = dict(tenant_id=self.tenant,instance_id=node["instance_id"])
        if expire:
            with self.store._connect() as conn:
                conn.execute("UPDATE agent_tasks SET lease_until=now()-interval '5 seconds' WHERE task_id=%s",
                             (task["task_id"],))
        if begin:
            response = self.client.post(path,json=scope)
            self.assertEqual(response.status_code,200,response.text)
            generation = response.json()["maintenance_id"]
            report = self.client.get(path+"/reconciliation",params={**scope,"maintenance_id":generation})
            self.assertEqual(report.status_code,200,report.text)
            observed = next(t for t in report.json()["tasks"] if t["task_id"] == task["task_id"])
        else:
            generation = uuid.uuid4().hex
            observed = self.queue.get_task(tenant_id=self.tenant,task_id=task["task_id"])
            observed["lease_until"] = observed["lease_until"].isoformat()
        return path+f"/reconciliation/tasks/{task['task_id']}/resolve", dict(
            **scope, maintenance_id=generation, operation_id=uuid.uuid4().hex,
            reservation_id=task["reservation_id"], fencing_token=task["fencing_token"],
            expected_status=observed["status"],expected_lease_until=observed["lease_until"],
            evidence_ref="INC-RECOVERY-001",confirm_service_disabled_and_stopped=True,
            confirm_all_execution_processes_quiesced=True,confirm_side_effects_reviewed=True)

    def _recovery_audits(self, task):
        with self.store._connect() as conn:
            return conn.execute("SELECT * FROM agent_task_recovery_decisions WHERE task_id=%s",
                                (task["task_id"],)).fetchall()

    def test_operator_resolution_terminal_only_exact_reservation_and_audit_replay(self):
        self._enqueue_review()
        self._enqueue_review()
        task, other = self.claim("node-a"), self.claim("node-a")
        path, body = self._resolution_body(task)
        response = self.client.post(path,json=body)
        self.assertEqual(response.status_code,200,response.text)
        receipt = response.json()
        self.assertEqual(receipt["outcome"],"dead_letter")
        self.assertTrue(receipt["operator_attested"])
        for key in ("replayed","requeued","process_exit_verified","maintenance_resumed"):
            self.assertFalse(receipt[key],key)
        current = self.queue.get_task(tenant_id=self.tenant,task_id=task["task_id"])
        self.assertEqual(current["status"],"dead_letter")
        self.assertEqual(current["fencing_token"],task["fencing_token"])
        self.assertEqual(current["assigned_node_id"],task["assigned_node_id"])
        self.assertIsNone(current["lease_owner_id"])
        self.assertEqual(self._ledger(task)["release_reason"],"operator_resolved_expired_lease")
        self.assertIsNone(self._ledger(other)["released_at"])
        self.assertEqual(self._reservation_count(),1)
        audits = self._recovery_audits(task)
        self.assertEqual(len(audits),1)
        self.assertEqual(audits[0]["actor"],"test-admin")
        self.assertEqual(audits[0]["evidence_ref"],body["evidence_ref"])
        self.assertTrue(audits[0]["processes_quiesced_attested"])
        self.assertEqual(self.client.post(path,json=body).json(),{**receipt,"replayed":True})
        for patch in ({"operation_id":uuid.uuid4().hex},{"evidence_ref":"INC-CHANGED"}):
            self.assertEqual(self.client.post(path,json={**body,**patch}).status_code,409)
        self.assertEqual(self._reservation_count(),1)
        self.assertIsNone(self.claim("node-a"))
        self.assertEqual(self.queue.recover_expired_leases(tenant_id=self.tenant),[])
        self.assertEqual(self.api("node-a","POST",f"/agent-nodes/tasks/{task['task_id']}/complete",
            {"instance_id":body["instance_id"],"fencing_token":body["fencing_token"],"result":{}}).status_code,403)
        # A distinct administrator cannot replay another actor's receipt.
        other_app = FastAPI()
        install_agent_node_api(other_app, registry=self.registry, task_queue=self.queue,
            admin_authorizer=lambda: {"sub":"different-admin","tenant_ids":[self.tenant]})
        self.assertEqual(TestClient(other_app).post(path,json=body).status_code,409)
        # The second attempt remains independently quarantined and needs its
        # own observed snapshot and attestation. Neither operation resumes.
        other_path,other_body = self._resolution_body(other)
        self.assertEqual(self.client.post(other_path,json=other_body).status_code,200)
        gate_path = path.split("/reconciliation/")[0]
        scope = {k:body[k] for k in ("tenant_id","instance_id","maintenance_id")}
        self.assertTrue(self.client.get(gate_path,params=scope).json()["drained"])
        self.assertEqual(self.client.post(gate_path+"/resume",json=scope).status_code,200)
        self.assertTrue(self.client.post(path,json=body).json()["replayed"])
        self.assertEqual(self._reservation_count(),0)
        self.assertEqual(len(self._recovery_audits(task)),1)

    def test_operator_resolution_rejects_stale_identity_live_lease_and_unattested_requests(self):
        self._enqueue_review()
        task = self.claim("node-a")
        path, body = self._resolution_body(task,expire=False,begin=False)
        self.assertEqual(self.client.post(path,json=body).status_code,409)
        path, body = self._resolution_body(task,expire=False)
        self.assertEqual(self.client.post(path,json=body).status_code,409)
        path, body = self._resolution_body(task)
        wrong = (
            {"tenant_id":"other"}, {"instance_id":"stale"}, {"maintenance_id":uuid.uuid4().hex},
            {"reservation_id":uuid.uuid4().hex}, {"fencing_token":task["fencing_token"]+1},
            {"expected_status":"running"}, {"expected_lease_until":"2001-01-01T00:00:00Z"},
            {"confirm_service_disabled_and_stopped":False}, {"confirm_all_execution_processes_quiesced":False},
            {"confirm_side_effects_reviewed":False})
        for patch in wrong:
            response = self.client.post(path,json={**body,**patch})
            self.assertIn(response.status_code,(403,409,422),response.text)
        self.assertEqual(self._reservation_count(),1)
        self.assertIsNone(self._ledger(task)["released_at"])
        self.assertEqual(self._recovery_audits(task),[])
        # Cancellation changes the observed status; a stale decision cannot win.
        self.queue.request_cancel(tenant_id=self.tenant,task_id=task["task_id"])
        self.assertEqual(self.client.post(path,json=body).status_code,409)
        fresh_path,fresh_body = self._resolution_body(task,expire=False)
        response = self.client.post(fresh_path,json=fresh_body)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()["outcome"],"cancelled")

    def test_operator_resolution_failure_rolls_back_terminal_release_and_audit(self):
        from unittest.mock import patch
        self._enqueue_review()
        task = self.claim("node-a")
        path,body = self._resolution_body(task)
        original = self.queue._recovery_receipt
        def injected(decision,*,replayed):
            self.assertFalse(replayed)
            self.assertEqual(decision["outcome"],"dead_letter")
            raise RuntimeError("injected after audit insert")
        with patch.object(self.queue,"_recovery_receipt",side_effect=injected):
            with self.assertRaisesRegex(RuntimeError,"after audit insert"):
                self.client.post(path,json=body)
        self.assertEqual(self.queue.get_task(tenant_id=self.tenant,task_id=task["task_id"])["status"],"claimed")
        self.assertEqual(self._reservation_count(),1)
        self.assertIsNone(self._ledger(task)["released_at"])
        self.assertEqual(self._recovery_audits(task),[])
        self.assertEqual(self.client.post(path,json=body).status_code,200)
        self.assertEqual(len(self._recovery_audits(task)),1)

    def test_concurrent_operator_resolution_replays_once_and_conflicting_id_rejected(self):
        from concurrent.futures import ThreadPoolExecutor
        self._enqueue_review()
        task = self.claim("node-a")
        path,body = self._resolution_body(task)
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _:self.client.post(path,json=body),range(4)))
        self.assertTrue(all(r.status_code==200 for r in responses),[r.text for r in responses])
        self.assertEqual(sum(not r.json()["replayed"] for r in responses),1)
        self.assertEqual(len(self._recovery_audits(task)),1)
        self.assertEqual(self._reservation_count(),0)
        self.assertEqual(self.client.post(path,json={**body,"operation_id":uuid.uuid4().hex}).status_code,409)

    def test_operator_resolution_preserves_drift_and_untracked_legacy_assignments(self):
        self._enqueue_review()
        task = self.claim("node-a")
        path,body = self._resolution_body(task)
        a = self.nodes["node-a"]["node"]
        with self.store._connect() as conn:
            conn.execute("UPDATE agent_nodes SET current_concurrency=2 WHERE node_id=%s",(a["node_id"],))
        self.assertEqual(self.client.post(path,json=body).status_code,409)
        self.assertEqual(self._reservation_count(),2)
        self.assertIsNone(self._ledger(task)["released_at"])
        with self.store._connect() as conn:
            conn.execute("UPDATE agent_nodes SET current_concurrency=1 WHERE node_id=%s",(a["node_id"],))
            conn.execute("UPDATE agent_tasks SET reservation_id=NULL,lease_instance_id=NULL,execution_id=NULL WHERE task_id=%s",
                         (task["task_id"],))
            conn.execute("DELETE FROM agent_task_reservations WHERE task_id=%s",(task["task_id"],))
        self.assertEqual(self.client.post(path,json=body).status_code,409)
        self.assertEqual(self._reservation_count(),1)
        self.assertEqual(self._recovery_audits(task),[])

    def test_same_instance_restart_refused_until_active_reservation_is_resolved(self):
        self._enqueue_review()
        task=self.claim("node-a")
        a=self.nodes["node-a"]["node"]
        response=self.api("node-a","POST","/agent-nodes/instance/activate",
                          {"instance_id":a["instance_id"]})
        self.assertEqual(response.status_code,403,response.text)
        self.assertEqual(self._reservation_count(),1)
        self.run_workspace_task_on_review("node-a",task)
        response=self.api("node-a","POST","/agent-nodes/instance/activate",
                          {"instance_id":a["instance_id"]})
        self.assertEqual(response.status_code,200,response.text)

    def test_execution_binding_claim_start_events_and_retry_fencing(self):
        self._enqueue_review()
        first = self.claim("node-a")
        first_id = first["execution_id"]
        self.assertEqual(len(first_id),32)
        ledger = self._ledger(first)
        self.assertEqual(ledger["execution_id"],first_id)
        self.assertIsNone(ledger["execution_started_at"])
        a = self.nodes["node-a"]["node"]
        path = f"/agent-nodes/tasks/{first['task_id']}"
        scope = {"instance_id":a["instance_id"],"fencing_token":first["fencing_token"]}
        good = {**scope,"execution_id":first_id}
        for action,extra in (("start",{}),("renew",{}),("workspace",{"workspace_id":"wrong-ws"}),
                             ("complete",{"result":{}}),("fail",{"error_code":"WRONG"}),("cancelled",{})):
            for token in (None,uuid.uuid4().hex):
                response = self.api("node-a","POST",path+"/"+action,{**scope,"execution_id":token,**extra})
                self.assertEqual(response.status_code,403,response.text)
        self.assertEqual(self.api("node-a","GET",path,params=scope).status_code,403)
        self.assertEqual(self.api("node-a","GET",path,params=good).status_code,200)
        self.assertEqual(self.api("node-a","POST",path+"/start",good).status_code,200)
        self.assertIsNotNone(self._ledger(first)["execution_started_at"])
        event = {**good,"sequence":1,"event_type":"process_root_spawned","payload":{"kind":"coding_agent","pid":123}}
        self.assertEqual(self.api("node-a","POST",path+"/events",{**event,"execution_id":uuid.uuid4().hex}).status_code,403)
        seen = self.api("node-a","POST",path+"/events",event)
        self.assertEqual(seen.status_code,200,seen.text)
        self.assertNotIn("lease_owner_id",seen.json())
        self.assertEqual(self.api("node-a","POST",path+"/events",{**event,"fencing_token":99}).status_code,403)
        self.assertEqual(self.api("node-a","POST",path+"/fail",
            {**good,"error_code":"FIXTURE","retry_delay_seconds":0}).status_code,200)
        second = self.claim("node-a")
        self.assertNotEqual(second["execution_id"],first_id)
        self.assertNotEqual(second["reservation_id"],first["reservation_id"])
        self.assertEqual(self._ledger(first)["execution_id"],first_id)
        newer = {"instance_id":a["instance_id"],"fencing_token":second["fencing_token"],
                 "execution_id":second["execution_id"]}
        self.assertEqual(self.api("node-a","POST",path+"/events",
            {**event,"fencing_token":newer["fencing_token"]}).status_code,403)
        self.assertEqual(self.api("node-a","POST",path+"/events",event).json()["event_id"],seen.json()["event_id"])
        self.assertEqual(self.api("node-a","POST",path+"/complete",
            {**newer,"execution_id":first_id,"result":{}}).status_code,403)
        self.assertEqual(self.api("node-a","POST",path+"/complete",{**newer,"result":{}}).status_code,200)
        self.assertEqual(self._reservation_count(),0)

    def test_execution_binding_drift_blocks_mutation_and_reconciliation(self):
        self._enqueue_review()
        task = self.claim("node-a")
        a = self.nodes["node-a"]["node"]
        with self.store._connect() as conn:
            conn.execute("UPDATE agent_task_reservations SET execution_id=%s WHERE reservation_id=%s",
                (uuid.uuid4().hex,task["reservation_id"]))
        path = f"/agent-nodes/tasks/{task['task_id']}"
        scope = {"instance_id":a["instance_id"],"fencing_token":task["fencing_token"],
                 "execution_id":task["execution_id"]}
        self.assertEqual(self.api("node-a","POST",path+"/renew",scope).status_code,409)
        gate_path = f"/api/admin/agent-nodes/{a['node_id']}/maintenance"
        scope = {"instance_id":a["instance_id"],"tenant_id":self.tenant}
        gate = self.client.post(gate_path,json=scope).json()
        report = self.client.get(gate_path+"/reconciliation",
            params={**scope,"maintenance_id":gate["maintenance_id"]}).json()
        self.assertTrue(report["ledger_mismatch"])
        self.assertEqual(report["tasks"][0]["execution_id"],task["execution_id"])
        self.assertFalse(report["release_authorized"])
        self.assertFalse(report["process_exit_verified"])
        self.assertEqual(self._reservation_count(),1)

    def run_workspace_task_on_review(self, key, task):
        node = self.nodes[key]["node"]
        body = {"instance_id": node["instance_id"], "fencing_token": task["fencing_token"], "execution_id": task["execution_id"]}
        path = f"/agent-nodes/tasks/{task['task_id']}"
        started = self.api(key, "POST", path + "/start", body)
        self.assertEqual(started.status_code, 200, started.text)
        done = self.api(key, "POST", path + "/complete", {**body, "result": {"quality": "passed"}})
        self.assertEqual(done.status_code, 200, done.text)



if __name__ == "__main__":
    unittest.main()


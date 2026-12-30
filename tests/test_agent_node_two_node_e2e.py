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


class RepoRegistry:
    def __init__(self, project_id):
        self.project_id = project_id

    def inspect_repository(self, repository_id, *, tenant_id):
        return {"repository_id": repository_id, "project_id": self.project_id}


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
        install_agent_node_api(self.app, registry=self.registry, task_queue=self.queue)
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
            "wait_seconds": 0,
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
                task_id=task["task_id"], base_ref=task["payload"]["target_branch"])
            workspace_id = workspace["workspace_id"]
            assigned = self.api(node_key, "POST",
                f"/agent-nodes/tasks/{task['task_id']}/workspace", {
                    "instance_id": node["node"]["instance_id"],
                    "fencing_token": task["fencing_token"],
                    "workspace_id": workspace_id,
                })
            self.assertEqual(assigned.status_code, 200, assigned.text)
        started = self.api(node_key, "POST",
            f"/agent-nodes/tasks/{task['task_id']}/start", {
                "instance_id": node["node"]["instance_id"],
                "fencing_token": task["fencing_token"],
            })
        self.assertEqual(started.status_code, 200, started.text)
        event = self.api(node_key, "POST",
            f"/agent-nodes/tasks/{task['task_id']}/events", {
                "instance_id": node["node"]["instance_id"],
                "fencing_token": task["fencing_token"],
                "execution_id": "exec-" + uuid.uuid4().hex,
                "sequence": 1, "event_type": "progress",
                "payload": {"stage": task["task_type"], "node": node_key},
            })
        self.assertEqual(event.status_code, 200, event.text)
        completed = self.api(node_key, "POST",
            f"/agent-nodes/tasks/{task['task_id']}/complete", {
                "instance_id": node["node"]["instance_id"],
                "fencing_token": task["fencing_token"],
                "result": {"status": "passed", "workspace_id": workspace_id},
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
        scheduled = self.planner.schedule_approved_run(
            tenant_id=self.tenant, run_id=run["run_id"],
            repository_id="repo-pilot",
            workspace_manager=RepoRegistry(self.project))
        self.assertEqual(scheduled["status"], "queued")

        coding_a = self.claim("node-a")
        coding_b = self.claim("node-b")
        self.assertNotEqual(coding_a["task_id"], coding_b["task_id"])

        # Node B must not read Node A's active task, even within the same tenant.
        denied = self.api("node-b", "GET",
            f"/agent-nodes/tasks/{coding_a['task_id']}",
            params={"instance_id": self.nodes["node-b"]["node"]["instance_id"],
                    "fencing_token": coding_a["fencing_token"]})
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
                "fencing_token": review["fencing_token"],
            })
        self.assertEqual(review_started.status_code, 200, review_started.text)
        review_done = self.api("node-a", "POST",
            f"/agent-nodes/tasks/{review['task_id']}/complete", {
                "instance_id": self.nodes["node-a"]["node"]["instance_id"],
                "fencing_token": review["fencing_token"],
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


if __name__ == "__main__":
    unittest.main()

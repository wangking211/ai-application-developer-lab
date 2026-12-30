"""FastAPI contract tests for LAB-005I-01C Agent Node API."""
import unittest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lab_app.agent.agent_node_api import install_agent_node_api


class FakeRegistry:
    def __init__(self):
        self.node = {
            "node_id": "node-1", "tenant_id": "tenant-a",
            "instance_id": "instance-1", "status": "online",
            "max_concurrency": 2,
        }
        self.reserved = 0
        self.released = 0
        self.approved = [{
            "runtime_id": "codex", "version": "1.2",
            "approved_version": "1.2",
            "approved_capabilities": ["coding", "python"],
        }]

    def create_enrollment(self, **kwargs):
        return {"enrollment_id": "enroll-1", "enrollment_code": "one-time-code",
                "tenant_id": kwargs["tenant_id"]}

    def consume_enrollment(self, **kwargs):
        return {"node": dict(self.node), "node_secret": "new-secret"}

    def authenticate_node(self, *, node_id, node_secret):
        if node_id != self.node["node_id"] or node_secret != "secret-1":
            raise PermissionError("invalid node credential")
        return dict(self.node)

    def activate_instance(self, **kwargs):
        self.node["instance_id"] = kwargs["instance_id"]
        return dict(self.node)

    def heartbeat(self, **kwargs):
        return {"status": "online", "tenant_id": "tenant-a"}

    def report_runtime(self, **kwargs):
        return {"approved": False, "runtime_id": kwargs["runtime_id"]}

    def list_approved_runtimes(self, **kwargs):
        return list(self.approved)

    def reserve_slot(self, **kwargs):
        if self.reserved >= 2:
            return False
        self.reserved += 1
        return True

    def release_slot(self, **kwargs):
        self.reserved = max(0, self.reserved - 1)
        self.released += 1
        return self.reserved


class FakeQueue:
    def __init__(self):
        self.claim_args = None
        self.task = {
            "task_id": "task-1", "tenant_id": "tenant-a",
            "assigned_node_id": "node-1", "lease_owner_id": "node-1:instance-1",
            "fencing_token": 4, "status": "claimed", "payload": {"instruction": "test"},
        }

    def claim_next(self, **kwargs):
        self.claim_args = kwargs
        return dict(self.task)

    def assign_claimed_workspace(self, **kwargs):
        return {"workspace_id": kwargs["workspace_id"], "status": "claimed"}

    def start(self, **kwargs):
        return {"status": "running"}

    def renew_lease(self, **kwargs):
        return {"status": "running"}

    def get_task(self, **kwargs):
        return dict(self.task)

    def append_event(self, **kwargs):
        return {"event_id": "event-1", **kwargs}

    def complete(self, **kwargs):
        return {"status": "succeeded"}

    def fail(self, **kwargs):
        return {"status": "retry_wait"}

    def acknowledge_cancel(self, **kwargs):
        return {"status": "cancelled"}


class AgentNodeApiTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.registry = FakeRegistry()
        self.queue = FakeQueue()
        install_agent_node_api(self.app, registry=self.registry, task_queue=self.queue)
        self.client = TestClient(self.app)
        self.headers = {
            "X-Agent-Node-ID": "node-1",
            "Authorization": "Bearer secret-1",
        }

    def test_enrollment_consumes_one_time_code(self):
        response = self.client.post("/api/agent-nodes/enroll", json={
            "enrollment_code": "x" * 32, "instance_id": "boot-1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["node_secret"], "new-secret")

    def test_node_identity_is_derived_from_bearer_and_header(self):
        ok = self.client.post("/api/agent-nodes/heartbeat", headers=self.headers, json={
            "instance_id": "instance-1"})
        denied = self.client.post("/api/agent-nodes/heartbeat", headers={
            "X-Agent-Node-ID": "node-1", "Authorization": "Bearer wrong"}, json={
            "instance_id": "instance-1"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(denied.status_code, 403)

    def test_claim_uses_registry_tenant_and_approved_capabilities(self):
        response = self.client.post("/api/agent-nodes/tasks/claim",
            headers=self.headers, json={
                "instance_id": "instance-1", "runtime_id": "codex", "wait_seconds": 0})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.queue.claim_args["tenant_id"], "tenant-a")
        self.assertEqual(self.queue.claim_args["node_id"], "node-1")
        self.assertEqual(self.queue.claim_args["capabilities"], ["coding", "python"])
        self.assertEqual(self.queue.claim_args["lease_owner_id"], "node-1:instance-1")
        self.assertEqual(self.registry.reserved, 1)

    def test_unapproved_runtime_cannot_claim(self):
        self.registry.approved = []
        response = self.client.post("/api/agent-nodes/tasks/claim",
            headers=self.headers, json={
                "instance_id": "instance-1", "runtime_id": "codex"})
        self.assertEqual(response.status_code, 403)
        self.assertIsNone(self.queue.claim_args)

    def test_empty_poll_releases_reserved_slot(self):
        self.queue.claim_next = lambda **kwargs: None
        response = self.client.post("/api/agent-nodes/tasks/claim",
            headers=self.headers, json={
                "instance_id": "instance-1", "runtime_id": "codex"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.registry.reserved, 0)
        self.assertEqual(self.registry.released, 1)

    def test_node_assigns_local_workspace_before_start(self):
        response = self.client.post("/api/agent-nodes/tasks/task-1/workspace",
            headers=self.headers, json={
                "instance_id": "instance-1", "fencing_token": 4,
                "workspace_id": "node-local-ws-1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["workspace_id"], "node-local-ws-1")

    def test_complete_releases_concurrency_slot(self):
        response = self.client.post("/api/agent-nodes/tasks/task-1/complete",
            headers=self.headers, json={
                "instance_id": "instance-1", "fencing_token": 4, "result": {"ok": True}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.registry.released, 1)

    def test_admin_enrollment_requires_tenant_scope(self):
        app = FastAPI()
        install_agent_node_api(
            app, registry=self.registry, task_queue=self.queue,
            admin_authorizer=lambda: {"sub": "tenant-admin", "tenant_ids": ["tenant-a"]})
        client = TestClient(app)
        allowed = client.post("/api/admin/agent-nodes/enrollments", json={
            "tenant_id": "tenant-a", "display_name": "Node A"})
        denied = client.post("/api/admin/agent-nodes/enrollments", json={
            "tenant_id": "tenant-b", "display_name": "Node B"})
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(denied.status_code, 403)


if __name__ == "__main__":
    unittest.main()

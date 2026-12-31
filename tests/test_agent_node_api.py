"""FastAPI contract tests for LAB-005I-01C Agent Node API."""
import unittest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lab_app.agent.agent_node_api import install_agent_node_api
from lab_app.agent.postgres_agent_task_queue import NodeCapacityError, ReservationConflictError


class FakeRegistry:
    def __init__(self):
        self.node = {
            "node_id": "node-1", "tenant_id": "tenant-a",
            "instance_id": "instance-1", "status": "online",
            "max_concurrency": 2, "maintenance_id": None,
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
        if self.node["maintenance_id"] or self.reserved >= 2:
            return False
        self.reserved += 1
        return True

    def release_slot(self, **kwargs):
        self.reserved = max(0, self.reserved - 1)
        self.released += 1
        return self.reserved

    def maintenance_status(self, *, tenant_id, node_id, instance_id):
        if (tenant_id, node_id, instance_id) != (self.node["tenant_id"], self.node["node_id"], self.node["instance_id"]):
            raise KeyError("active Node instance not found")
        return {"node_id": node_id, "instance_id": instance_id,
                "maintenance_id": self.node["maintenance_id"],
                "maintenance_active": bool(self.node["maintenance_id"]),
                "reserved_slots": self.reserved}

    def node_maintenance_status(self, *, node_id, node_secret, instance_id):
        node = self.authenticate_node(node_id=node_id, node_secret=node_secret)
        return self.maintenance_status(tenant_id=node["tenant_id"], node_id=node_id, instance_id=instance_id)

    def begin_maintenance(self, *, tenant_id, node_id, instance_id, requested_by):
        self.maintenance_status(tenant_id=tenant_id, node_id=node_id, instance_id=instance_id)
        self.node["maintenance_id"] = self.node["maintenance_id"] or "a" * 32
        return self.maintenance_status(tenant_id=tenant_id, node_id=node_id, instance_id=instance_id)

    def end_maintenance(self, *, tenant_id, node_id, instance_id, maintenance_id, resumed_by):
        self.maintenance_status(tenant_id=tenant_id, node_id=node_id, instance_id=instance_id)
        if self.node["maintenance_id"] != maintenance_id or self.reserved:
            raise ValueError("not drained")
        self.node["maintenance_id"] = None
        return self.maintenance_status(tenant_id=tenant_id, node_id=node_id, instance_id=instance_id)


class FakeQueue:
    def __init__(self, registry):
        self.registry = registry
        self.terminal_calls = 0
        self.claim_args = None
        self.active_count = 0
        self.task = {
            "task_id": "task-1", "tenant_id": "tenant-a",
            "assigned_node_id": "node-1", "lease_owner_id": "node-1:instance-1",
            "fencing_token": 4, "status": "claimed", "payload": {"instruction": "test"},
        }

    def count_active_node_tasks(self, **kwargs):
        return self.active_count

    def inspect_node_reconciliation(self, **kwargs):
        self.inspect_args = kwargs
        raw = self.registry.maintenance_status(tenant_id=kwargs["tenant_id"],
            node_id=kwargs["node_id"], instance_id=kwargs["instance_id"])
        return {**raw, "read_only": True, "release_authorized": False,
                "active_tasks": self.active_count, "held_reservations": self.active_count,
                "drained": raw["maintenance_active"] and raw["reserved_slots"] == 0 and self.active_count == 0}

    def claim_next(self, **kwargs):
        self.claim_args = kwargs
        if self.registry.node["maintenance_id"]:
            return None
        if self.registry.reserved >= 2:
            raise NodeCapacityError("Agent Node concurrency limit reached")
        self.registry.reserved += 1
        self.active_count += 1
        return {**self.task, "reservation_id": "reservation-1"}

    def assign_claimed_workspace(self, **kwargs):
        return {"workspace_id": kwargs["workspace_id"], "status": "claimed"}

    def start(self, **kwargs):
        return {"status": "running"}

    def renew_lease(self, **kwargs):
        return {"status": "running"}

    def get_task(self, **kwargs):
        return dict(self.task)

    def get_owned_task(self, **kwargs):
        return dict(self.task)

    def append_event(self, **kwargs):
        return {"event_id": "event-1", **kwargs}

    def _terminal(self, status):
        self.terminal_calls += 1
        self.active_count = max(0, self.active_count - 1)
        self.registry.reserved = max(0, self.registry.reserved - 1)
        return {"status": status}

    def complete(self, **kwargs):
        return self._terminal("succeeded")

    def fail(self, **kwargs):
        return self._terminal("retry_wait")

    def acknowledge_cancel(self, **kwargs):
        return self._terminal("cancelled")


class AgentNodeApiTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.registry = FakeRegistry()
        self.queue = FakeQueue(self.registry)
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
                "instance_id": "instance-1", "runtime_id": "codex", "execution_protocol": 1, "wait_seconds": 0})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.queue.claim_args["tenant_id"], "tenant-a")
        self.assertEqual(self.queue.claim_args["node_id"], "node-1")
        self.assertEqual(self.queue.claim_args["capabilities"], ["coding", "python"])
        self.assertEqual(self.queue.claim_args["lease_owner_id"], "node-1:instance-1")
        self.assertEqual(self.queue.claim_args["admitted_instance_id"], "instance-1")
        self.assertEqual(self.queue.claim_args["execution_protocol"], 1)
        self.assertEqual(self.registry.reserved, 1)

    def test_protocol_two_passes_through_admission(self):
        response = self.client.post("/api/agent-nodes/tasks/claim", headers=self.headers,
            json={"instance_id":"instance-1","runtime_id":"codex","execution_protocol":2})
        self.assertEqual(response.status_code,200)
        self.assertEqual(self.queue.claim_args["execution_protocol"], 2)

    def test_old_claim_protocol_rejected_before_reservation(self):
        response = self.client.post("/api/agent-nodes/tasks/claim",headers=self.headers,
            json={"instance_id":"instance-1","runtime_id":"codex"})
        self.assertEqual(response.status_code,422)
        self.assertIsNone(self.queue.claim_args)
        self.assertEqual(self.registry.reserved,0)

    def test_unapproved_runtime_cannot_claim(self):
        self.registry.approved = []
        response = self.client.post("/api/agent-nodes/tasks/claim",
            headers=self.headers, json={
                "instance_id": "instance-1", "runtime_id": "codex", "execution_protocol": 1})
        self.assertEqual(response.status_code, 403)
        self.assertIsNone(self.queue.claim_args)

    def test_empty_poll_never_reserves_slot(self):
        self.queue.claim_next = lambda **kwargs: None
        response = self.client.post("/api/agent-nodes/tasks/claim",
            headers=self.headers, json={
                "instance_id": "instance-1", "runtime_id": "codex", "execution_protocol": 1})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.registry.reserved, 0)
        self.assertEqual(self.registry.released, 0)

    def test_node_assigns_local_workspace_before_start(self):
        response = self.client.post("/api/agent-nodes/tasks/task-1/workspace",
            headers=self.headers, json={
                "instance_id": "instance-1", "fencing_token": 4,
                "workspace_id": "node-local-ws-1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["workspace_id"], "node-local-ws-1")

    def test_complete_delegates_atomic_slot_release_to_queue(self):
        self.registry.reserved = 1
        self.queue.active_count = 1
        response = self.client.post("/api/agent-nodes/tasks/task-1/complete",
            headers=self.headers, json={
                "instance_id": "instance-1", "fencing_token": 4, "result": {"ok": True}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.registry.released, 0)
        self.assertEqual(self.queue.terminal_calls, 1)
        self.assertEqual(self.registry.reserved, 0)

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

    def test_maintenance_blocks_new_claim_but_lease_completion_remains_allowed(self):
        self.registry.node["maintenance_id"] = "a" * 32
        self.registry.reserved = 1
        self.queue.active_count = 1
        result = self.client.post("/api/agent-nodes/tasks/claim", headers=self.headers,
            json={"instance_id": "instance-1", "runtime_id": "codex", "execution_protocol": 1})
        self.assertEqual(result.status_code, 200)
        self.assertIsNone(result.json()["task"])
        self.assertTrue(result.json()["maintenance"])
        self.assertIsNone(self.queue.claim_args)
        response = self.client.get("/api/agent-nodes/maintenance", headers=self.headers,
            params={"instance_id": "instance-1"})
        self.assertFalse(response.json()["drained"])
        for action in ("renew", "complete"):
            r = self.client.post(f"/api/agent-nodes/tasks/task-1/{action}",
                headers=self.headers, json={"instance_id": "instance-1", "fencing_token": 4})
            self.assertEqual(r.status_code, 200, r.text)
        self.queue.active_count = 0
        r = self.client.get("/api/agent-nodes/maintenance", headers=self.headers,
            params={"instance_id": "instance-1"})
        self.assertTrue(r.json()["drained"])

    def test_stale_node_maintenance_status_is_denied(self):
        r = self.client.get("/api/agent-nodes/maintenance", headers=self.headers,
            params={"instance_id": "previous"})
        self.assertEqual(r.status_code, 403)

    def test_existing_poll_does_not_reserve_when_gate_closes(self):
        def gate_during_claim(**kwargs):
            self.registry.node["maintenance_id"] = "a" * 32
            return None
        self.queue.claim_next = gate_during_claim
        r = self.client.post("/api/agent-nodes/tasks/claim", headers=self.headers,
            json={"instance_id": "instance-1", "runtime_id": "codex", "execution_protocol": 1, "wait_seconds": 10})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["maintenance"])
        self.assertEqual(self.registry.reserved, 0)
        self.assertEqual(self.registry.released, 0)

    def test_capacity_and_reservation_conflict_return_explicit_http_errors(self):
        self.registry.reserved = 2
        path = "/api/agent-nodes/tasks/claim"
        body = {"instance_id": "instance-1", "runtime_id": "codex", "execution_protocol": 1}
        self.assertEqual(self.client.post(path, headers=self.headers, json=body).status_code, 429)
        def conflict(**kwargs):
            raise ReservationConflictError("ledger mismatch")
        self.queue.claim_next = conflict
        self.assertEqual(self.client.post(path, headers=self.headers, json=body).status_code, 409)
        self.assertEqual(self.registry.reserved, 2)
        self.assertEqual(self.registry.released, 0)

    def test_reconciliation_admin_scope_and_generation(self):
        self.registry.node["maintenance_id"] = "a"*32
        app = FastAPI()
        install_agent_node_api(app, registry=self.registry, task_queue=self.queue,
            admin_authorizer=lambda: {"sub": "tenant-admin", "tenant_ids": ["tenant-a"]})
        client = TestClient(app)
        path = "/api/admin/agent-nodes/node-1/maintenance/reconciliation"
        params = {"tenant_id": "tenant-a", "instance_id": "instance-1",
                  "maintenance_id": "a"*32, "limit": 1}
        self.assertEqual(self.client.get(path, params=params).status_code, 404)
        self.assertEqual(client.get(path, params={**params, "tenant_id": "other"}).status_code, 403)
        self.assertEqual(client.get(path, params={**params, "maintenance_id": "b"*32}).status_code, 409)
        self.assertEqual(client.get(path, params={**params, "limit": 201}).status_code, 422)
        response = client.get(path, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["read_only"])
        self.assertFalse(response.json()["release_authorized"])
        self.assertEqual(self.queue.inspect_args, {"tenant_id": "tenant-a",
            "node_id": "node-1", "instance_id": "instance-1", "limit": 1})

    def test_expired_resolution_route_requires_trusted_admin_and_strict_request(self):
        from unittest.mock import Mock
        self.queue.resolve_expired_remote_task = Mock(return_value={"outcome": "dead_letter"})
        app = FastAPI()
        install_agent_node_api(app, registry=self.registry, task_queue=self.queue,
            admin_authorizer=lambda: {"sub": "trusted-admin", "tenant_ids": ["tenant-a"]})
        client = TestClient(app)
        path = "/api/admin/agent-nodes/node-1/maintenance/reconciliation/tasks/task-1/resolve"
        body = dict(tenant_id="tenant-a", instance_id="instance-1", maintenance_id="a"*32,
                    operation_id="b"*32, reservation_id="c"*32, fencing_token=4,
                    expected_status="claimed", expected_lease_until="2026-01-01T00:00:00Z",
                    evidence_ref="INC-001", confirm_service_disabled_and_stopped=True,
                    confirm_all_execution_processes_quiesced=True, confirm_side_effects_reviewed=True)
        self.assertEqual(self.client.post(path, headers=self.headers, json=body).status_code,404)
        self.assertEqual(client.post(path,json={**body,"tenant_id":"other"}).status_code,403)
        for patch in ({"actor":"forged"}, {"requeue":True}, {"fencing_token":True},
                      {"expected_lease_until":"2026-01-01T00:00:00"},
                      {"confirm_all_execution_processes_quiesced":"true"},
                      {"evidence_ref":"https://example.com/secret"}):
            self.assertEqual(client.post(path,json={**body,**patch}).status_code,422,patch)
        self.queue.resolve_expired_remote_task.assert_not_called()
        response = client.post(path,json=body)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.queue.resolve_expired_remote_task.call_args.kwargs["actor"],"trusted-admin")
        self.assertEqual(self.queue.resolve_expired_remote_task.call_args.kwargs["task_id"],"task-1")

    def test_admin_maintenance_is_tenant_scoped_and_resume_requires_drained_generation(self):
        app = FastAPI()
        install_agent_node_api(app, registry=self.registry, task_queue=self.queue,
            admin_authorizer=lambda: {"sub": "tenant-admin", "tenant_ids": ["tenant-a"]})
        client = TestClient(app)
        path = "/api/admin/agent-nodes/node-1/maintenance"
        params = {"tenant_id": "tenant-a", "instance_id": "instance-1"}
        self.assertEqual(client.post(path, json={**params, "tenant_id": "other"}).status_code, 403)
        self.assertEqual(client.post(path, json={**params, "instance_id": "stale"}).status_code, 404)
        begun = client.post(path, json=params)
        self.assertEqual(begun.status_code, 200, begun.text)
        generation = begun.json()["maintenance_id"]
        self.assertEqual(client.post(path, json=params).json()["maintenance_id"], generation)
        self.queue.active_count = 1
        self.assertEqual(client.post(path + "/resume", json={**params, "maintenance_id": generation}).status_code, 409)
        self.queue.active_count = 0
        self.assertEqual(client.post(path + "/resume", json={**params, "maintenance_id": "b" * 32}).status_code, 409)
        ready = client.get(path, params=params)
        self.assertTrue(ready.json()["drained"])
        resumed = client.post(path + "/resume", json={**params, "maintenance_id": generation})
        self.assertEqual(resumed.status_code, 200, resumed.text)
        self.assertFalse(resumed.json()["maintenance_active"])
        self.assertFalse(resumed.json()["drained"])



if __name__ == "__main__":
    unittest.main()


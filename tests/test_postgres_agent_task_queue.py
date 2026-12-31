"""PostgreSQL integration tests for LAB-005I-01A Agent Task Queue."""
import os
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor

from lab_app.agent.postgres_state_store import PostgresStateStore
from lab_app.agent.postgres_agent_task_queue import PostgresAgentTaskQueue


DSN = os.getenv("LAB_TEST_POSTGRES_DSN")


@unittest.skipUnless(DSN, "LAB_TEST_POSTGRES_DSN is not configured")
class PostgresAgentTaskQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStateStore(DSN)
        cls.queue = PostgresAgentTaskQueue(cls.store)

    def setUp(self):
        self.tenant = "agent-task-test-" + uuid.uuid4().hex
        self.project = "project-" + uuid.uuid4().hex[:8]
        self.run = "run-" + uuid.uuid4().hex[:8]

    def enqueue(self, **kwargs):
        defaults = dict(
            tenant_id=self.tenant, project_id=self.project, run_id=self.run,
            task_type="coding", payload={"instruction": "implement unit"},
            required_capabilities=["coding"], agent_runtime_id="codex",
        )
        defaults.update(kwargs)
        return self.queue.enqueue(**defaults)

    def claim(self, node="node-a", owner=None, capabilities=None, runtimes=None):
        return self.queue.claim_next(
            tenant_id=self.tenant, node_id=node,
            lease_owner_id=owner or ("owner-" + uuid.uuid4().hex),
            capabilities=capabilities or ["coding", "python"],
            agent_runtime_ids=runtimes or ["codex"], lease_seconds=30)

    def test_enqueue_batch_is_atomic_and_respects_dag_dependencies(self):
        batch = self.queue.enqueue_batch(
            tenant_id=self.tenant, project_id=self.project, run_id=self.run,
            tasks=[
                {"task_key": "code-1", "task_type": "coding",
                 "payload": {"instruction": "implement feature"},
                 "required_capabilities": ["coding"], "agent_runtime_id": "codex"},
                {"task_key": "test-1", "task_type": "test",
                 "payload": {"instruction": "test feature"},
                 "required_capabilities": ["test"], "agent_runtime_id": "codex",
                 "depends_on": ["code-1"]},
            ])
        self.assertEqual(len(batch), 2)
        code_task = next(x for x in batch if x["task_key"] == "code-1")
        test_task = next(x for x in batch if x["task_key"] == "test-1")
        claimed = self.queue.claim_next(
            tenant_id=self.tenant, node_id="node-a", lease_owner_id="owner-a",
            capabilities=["coding", "test"], agent_runtime_ids=["codex"])
        self.assertEqual(claimed["task_id"], code_task["task_id"])
        completed = self.queue.complete(
            tenant_id=self.tenant, task_id=claimed["task_id"], node_id="node-a",
            lease_owner_id="owner-a", fencing_token=claimed["fencing_token"],
            result={"ok": True})
        self.assertEqual(completed["status"], "succeeded")
        next_task = self.queue.claim_next(
            tenant_id=self.tenant, node_id="node-b", lease_owner_id="owner-b",
            capabilities=["coding", "test"], agent_runtime_ids=["codex"])
        self.assertEqual(next_task["task_id"], test_task["task_id"])

    def test_workspace_fan_in_override_and_cross_run_are_rejected(self):
        a = self.enqueue(payload={"instruction": "one"})
        b = self.enqueue(payload={"instruction": "two"})
        with self.assertRaises(ValueError):
            self.enqueue(depends_on=[a["task_id"], b["task_id"]])
        with self.assertRaises(ValueError):
            self.enqueue(depends_on=[a["task_id"]], workspace_id="wrong-worktree")
        with self.assertRaises(ValueError):
            self.enqueue(run_id="another-run", depends_on=[a["task_id"]])
        review = self.enqueue(task_type="review", depends_on=[a["task_id"], b["task_id"]],
                              required_capabilities=["review"])
        self.assertEqual(review["status"], "queued")
        with self.assertRaises(ValueError):
            self.queue.enqueue_batch(tenant_id=self.tenant, project_id=self.project, run_id="batch",
                tasks=[{"task_key": "a", "task_type": "coding", "payload": {}},
                       {"task_key": "b", "task_type": "coding", "payload": {}},
                       {"task_key": "c", "task_type": "test", "payload": {}, "depends_on": ["a", "b"]}])

    def test_late_child_inherits_completed_parent_and_cannot_be_stolen(self):
        parent = self.enqueue()
        claimed = self.claim(node="node-a", owner="owner-a")
        self.queue.assign_claimed_workspace(tenant_id=self.tenant, task_id=parent["task_id"],
            node_id="node-a", lease_owner_id="owner-a", fencing_token=claimed["fencing_token"],
            workspace_id="late-worktree")
        self.queue.complete(tenant_id=self.tenant, task_id=parent["task_id"],
            node_id="node-a", lease_owner_id="owner-a", fencing_token=claimed["fencing_token"],
            result={"ok": True})
        child = self.enqueue(depends_on=[parent["task_id"]])
        self.assertEqual(child["workspace_id"], "late-worktree")
        self.assertEqual(child["affinity_node_id"], "node-a")
        self.assertIsNone(self.claim(node="node-b"))
        next_child = self.claim(node="node-a")
        self.assertEqual(next_child["task_id"], child["task_id"])

    def test_historical_conflicting_workspace_never_claimed(self):
        parent = self.enqueue()
        child = self.enqueue(depends_on=[parent["task_id"]])
        c = self.claim(node="node-a", owner="owner-a")
        self.queue.assign_claimed_workspace(tenant_id=self.tenant, task_id=parent["task_id"],
            node_id="node-a", lease_owner_id="owner-a", fencing_token=c["fencing_token"],
            workspace_id="correct-worktree")
        # Reproduce a pre-upgrade inconsistent row bypassing the new API.
        with self.store._connect() as conn:
            conn.execute("UPDATE agent_tasks SET workspace_id='wrong-worktree' WHERE task_id=%s",
                         (child["task_id"],))
        self.queue.complete(tenant_id=self.tenant, task_id=parent["task_id"], node_id="node-a",
            lease_owner_id="owner-a", fencing_token=c["fencing_token"], result={"ok": True})
        self.assertIsNone(self.claim(node="node-a"))
        self.assertIsNone(self.claim(node="node-b"))

    def test_protocol_and_terminal_baseline_evidence(self):
        base = "a" * 40
        payload = {"baseline_required": True, "base_commit": base, "repository_id": "repo"}
        task = self.enqueue(payload=payload)
        claim = dict(tenant_id=self.tenant, node_id="node-a", lease_owner_id="owner-a",
                     capabilities=["coding"], agent_runtime_ids=["codex"])
        self.assertIsNone(self.queue.claim_next(**claim, execution_protocol=1))
        c = self.queue.claim_next(**claim, execution_protocol=2)
        self.assertEqual(c["task_id"], task["task_id"])
        scope = dict(tenant_id=self.tenant, task_id=task["task_id"], node_id="node-a",
                     lease_owner_id="owner-a", fencing_token=c["fencing_token"])
        self.queue.assign_claimed_workspace(**scope, workspace_id="pinned-ws")
        with self.assertRaises(ValueError):
            self.queue.complete(**scope, result={"workspace_id": "pinned-ws", "base_commit_verified": "b"*40})
        self.assertEqual(self.queue.get_task(tenant_id=self.tenant, task_id=task["task_id"])["status"], "claimed")
        self.queue.complete(**scope, result={"workspace_id": "pinned-ws", "base_commit_verified": base})
        with self.assertRaises(ValueError):
            self.enqueue(payload={**payload, "base_commit": "b"*40}, depends_on=[task["task_id"]])
        child = self.enqueue(payload=payload, depends_on=[task["task_id"]])
        self.assertEqual(child["workspace_id"], "pinned-ws")

    def test_change_package_atomic_terminal_and_scope_binding(self):
        import hashlib
        import json
        from unittest.mock import patch
        from lab_app.agent.postgres_agent_node_registry import PostgresAgentNodeRegistry
        registry = PostgresAgentNodeRegistry(self.store)
        enrollment = registry.create_enrollment(tenant_id=self.tenant,
                        display_name="exchange", created_by="admin")
        registered = registry.consume_enrollment(enrollment_code=enrollment["enrollment_code"],
                                                instance_id="exchange-instance")
        node = registered["node"]
        registry.heartbeat(node_id=node["node_id"], node_secret=registered["node_secret"],
                           instance_id=node["instance_id"])
        base = "a" * 40
        task = self.enqueue(payload={"baseline_required": True, "base_commit": base,
                                     "repository_id": "repo", "change_package_required": True})
        claim = dict(tenant_id=self.tenant, node_id=node["node_id"],
                     lease_owner_id=f'{node["node_id"]}:{node["instance_id"]}',
                     capabilities=["coding"], agent_runtime_ids=["codex"],
                     admitted_instance_id=node["instance_id"])
        self.assertIsNone(self.queue.claim_next(**claim, execution_protocol=2))
        c = self.queue.claim_next(**claim, execution_protocol=3)
        self.assertEqual(c["task_id"], task["task_id"])
        bind = {k: claim[k] for k in ("tenant_id", "node_id", "lease_owner_id")}
        bind.update(task_id=task["task_id"], fencing_token=c["fencing_token"],
                    execution_id=c["execution_id"])
        self.queue.assign_claimed_workspace(**bind, workspace_id="exchange-worktree")
        self.queue.start(**bind)
        result = {"status": "succeeded", "workspace_id": "exchange-worktree", "base_commit_verified": base,
                  "root_exit_observed": True, "contained_scope_empty_observed": True,
                  "output_stream_closed": True, "scope_had_residual_processes": False}
        manifest = {"schema_version": 1, "changes": [], "identity": {
            "tenant_id": self.tenant, "project_id": self.project, "run_id": self.run,
            "repository_id": "repo", "base_commit": base, "task_id": task["task_id"],
            "node_id": node["node_id"], "instance_id": node["instance_id"],
            "workspace_id": "exchange-worktree", "execution_id": c["execution_id"],
            "fencing_token": c["fencing_token"]}}
        def seal(body):
            return {**body, "package_id": hashlib.sha256(json.dumps(body, ensure_ascii=True,
                sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()}
        package = seal(manifest)
        with self.assertRaises(ValueError):
            self.queue.complete(**bind, result=result)
        with self.assertRaises(PermissionError):
            self.queue.complete(**bind, result=result, change_package=seal({
                **manifest, "identity": {**manifest["identity"], "run_id": "wrong"}}))
        with patch.object(self.queue, "_release_terminal_reservation", side_effect=RuntimeError("forced rollback")):
            with self.assertRaises(RuntimeError):
                self.queue.complete(**bind, result=result, change_package=package)
        self.assertEqual(self.queue.get_task(tenant_id=self.tenant, task_id=task["task_id"])["status"], "running")
        lookup = dict(tenant_id=self.tenant, project_id=self.project, run_id=self.run, task_id=task["task_id"])
        with self.assertRaises(KeyError):
            self.queue.get_change_package(**lookup)
        with self.store._connect() as conn:
            self.assertIsNone(conn.execute("SELECT package_id FROM agent_change_packages WHERE task_id=%s",
                                           (task["task_id"],)).fetchone())
        completed = self.queue.complete(**bind, result=result, change_package=package)
        self.assertEqual(completed["result"]["change_package_id"], package["package_id"])
        self.assertEqual(self.queue.get_change_package(**lookup), package)
        with self.assertRaises(KeyError):
            self.queue.get_change_package(**{**lookup, "tenant_id": "wrong"})

    def test_enqueue_batch_rejects_cycles_without_partial_rows(self):
        with self.assertRaises(ValueError):
            self.queue.enqueue_batch(
                tenant_id=self.tenant, project_id=self.project, run_id=self.run,
                tasks=[
                    {"task_key": "a", "task_type": "coding", "payload": {},
                     "depends_on": ["b"]},
                    {"task_key": "b", "task_type": "test", "payload": {},
                     "depends_on": ["a"]},
                ])
        self.assertEqual(self.queue.list_tasks(
            tenant_id=self.tenant, run_id=self.run), [])

    def test_dependent_test_task_is_pinned_to_coding_node_and_worktree(self):
        tasks = self.queue.enqueue_batch(
            tenant_id=self.tenant, project_id=self.project, run_id=self.run,
            tasks=[
                {"task_key": "code", "task_type": "coding",
                 "payload": {"instruction": "code"}, "required_capabilities": ["coding"]},
                {"task_key": "test", "task_type": "test",
                 "payload": {"instruction": "test"}, "required_capabilities": ["test"],
                 "depends_on": ["code"]},
            ])
        coding = self.claim(node="node-a", owner="owner-a")
        self.queue.assign_claimed_workspace(
            tenant_id=self.tenant, task_id=coding["task_id"], node_id="node-a",
            lease_owner_id=coding["lease_owner_id"],
            fencing_token=coding["fencing_token"], workspace_id="local-ws-a")
        self.queue.complete(
            tenant_id=self.tenant, task_id=coding["task_id"], node_id="node-a",
            lease_owner_id=coding["lease_owner_id"],
            fencing_token=coding["fencing_token"], result={"ok": True})
        self.assertIsNone(self.queue.claim_next(
            tenant_id=self.tenant, node_id="node-b", lease_owner_id="owner-b",
            capabilities=["test"], agent_runtime_ids=["codex"]))
        test_task = self.queue.claim_next(
            tenant_id=self.tenant, node_id="node-a", lease_owner_id="owner-a-test",
            capabilities=["test"], agent_runtime_ids=["codex"])
        self.assertEqual(test_task["task_id"], tasks[1]["task_id"])
        self.assertEqual(test_task["workspace_id"], "local-ws-a")
        self.assertEqual(test_task["affinity_node_id"], "node-a")

    def test_retry_keeps_node_affinity_for_existing_local_workspace(self):
        task = self.enqueue()
        claimed = self.claim(node="node-a", owner="owner-a")
        self.queue.assign_claimed_workspace(
            tenant_id=self.tenant, task_id=task["task_id"], node_id="node-a",
            lease_owner_id=claimed["lease_owner_id"],
            fencing_token=claimed["fencing_token"], workspace_id="node-a-worktree")
        self.queue.fail(
            tenant_id=self.tenant, task_id=task["task_id"], node_id="node-a",
            lease_owner_id=claimed["lease_owner_id"],
            fencing_token=claimed["fencing_token"],
            error_code="TEMPORARY", error="retry same local workspace",
            retry_delay_seconds=0)
        self.assertIsNone(self.queue.claim_next(
            tenant_id=self.tenant, node_id="node-b", lease_owner_id="owner-b",
            capabilities=["coding"], agent_runtime_ids=["codex"]))
        retry = self.claim(node="node-a", owner="owner-a-retry")
        self.assertEqual(retry["workspace_id"], "node-a-worktree")
        self.assertEqual(retry["affinity_node_id"], "node-a")

    def test_expired_lease_preserves_local_workspace_node_affinity(self):
        task = self.enqueue()
        claimed = self.claim(node="node-a", owner="owner-a")
        self.queue.assign_claimed_workspace(
            tenant_id=self.tenant, task_id=task["task_id"], node_id="node-a",
            lease_owner_id=claimed["lease_owner_id"],
            fencing_token=claimed["fencing_token"], workspace_id="node-a-worktree")
        with self.store._connect() as conn:
            conn.execute("""
                UPDATE agent_tasks SET lease_until=now()-interval '1 second'
                WHERE tenant_id=%s AND task_id=%s
            """, (self.tenant, task["task_id"]))
        recovered = self.queue.recover_expired_leases(tenant_id=self.tenant)
        self.assertEqual(recovered[0]["status"], "retry_wait")
        self.assertEqual(recovered[0]["affinity_node_id"], "node-a")
        with self.store._connect() as conn:
            conn.execute("""
                UPDATE agent_tasks SET available_at=now()-interval '1 second'
                WHERE tenant_id=%s AND task_id=%s
            """, (self.tenant, task["task_id"]))
        self.assertIsNone(self.queue.claim_next(
            tenant_id=self.tenant, node_id="node-b", lease_owner_id="owner-b",
            capabilities=["coding"], agent_runtime_ids=["codex"]))
        retry = self.claim(node="node-a", owner="owner-a-restart")
        self.assertEqual(retry["workspace_id"], "node-a-worktree")
        self.assertEqual(retry["affinity_node_id"], "node-a")

    def test_two_nodes_cannot_claim_same_task(self):
        task = self.enqueue()
        def claim(node):
            return self.queue.claim_next(
                tenant_id=self.tenant, node_id=node, lease_owner_id="owner-" + node,
                capabilities=["coding"], agent_runtime_ids=["codex"], lease_seconds=30)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(claim, ["node-a", "node-b"]))
        claimed = [item for item in results if item is not None]
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["task_id"], task["task_id"])
        self.assertEqual(claimed[0]["status"], "claimed")
        self.assertEqual(claimed[0]["attempts"], 1)
        self.assertEqual(claimed[0]["fencing_token"], 1)

    def test_capability_and_runtime_must_match(self):
        self.enqueue()
        self.assertIsNone(self.queue.claim_next(
            tenant_id=self.tenant, node_id="node-a", lease_owner_id="owner-a",
            capabilities=["documentation"], agent_runtime_ids=["opencode"]))
        task = self.claim()
        self.assertIsNotNone(task)

    def test_dependencies_block_claim_until_parent_succeeds(self):
        parent = self.enqueue(payload={"instruction": "parent"})
        child = self.enqueue(payload={"instruction": "child"},
                             depends_on=[parent["task_id"]])
        self.assertIsNotNone(self.claim())
        self.assertIsNone(self.claim(node="node-b"))
        claimed_parent = self.queue.list_tasks(tenant_id=self.tenant, run_id=self.run)[0]
        # Find the currently claimed parent independent of query ordering.
        claimed_parent = next(x for x in self.queue.list_tasks(
            tenant_id=self.tenant, run_id=self.run) if x["status"] == "claimed")
        done = self.queue.complete(
            tenant_id=self.tenant, task_id=claimed_parent["task_id"],
            node_id="node-a", lease_owner_id=claimed_parent["lease_owner_id"],
            fencing_token=claimed_parent["fencing_token"], result={"ok": True})
        self.assertEqual(done["status"], "succeeded")
        next_task = self.claim(node="node-b")
        self.assertEqual(next_task["task_id"], child["task_id"])

    def test_stale_owner_is_rejected_after_lease_recovery_and_reclaim(self):
        task = self.enqueue()
        first = self.claim()
        with self.store._connect() as conn:
            conn.execute("""
                UPDATE agent_tasks SET lease_until=now()-interval '1 second'
                WHERE tenant_id=%s AND task_id=%s
            """, (self.tenant, task["task_id"]))
        recovered = self.queue.recover_expired_leases(tenant_id=self.tenant)
        self.assertEqual(recovered[0]["status"], "retry_wait")
        # Make retry immediately eligible for deterministic test.
        with self.store._connect() as conn:
            conn.execute("""
                UPDATE agent_tasks SET available_at=now()
                WHERE tenant_id=%s AND task_id=%s
            """, (self.tenant, task["task_id"]))
        second = self.claim(node="node-b", owner="owner-node-b")
        self.assertEqual(second["fencing_token"], first["fencing_token"] + 1)
        with self.assertRaises(PermissionError):
            self.queue.renew_lease(
                tenant_id=self.tenant, task_id=task["task_id"], node_id="node-a",
                lease_owner_id=first["lease_owner_id"],
                fencing_token=first["fencing_token"], lease_seconds=30)

    def test_coding_task_requires_node_local_workspace_before_start(self):
        task = self.enqueue()
        claimed = self.claim(node="node-a", owner="workspace-owner")
        with self.assertRaises(ValueError):
            self.queue.start(
                tenant_id=self.tenant, task_id=task["task_id"],
                node_id="node-a", lease_owner_id=claimed["lease_owner_id"],
                fencing_token=claimed["fencing_token"])
        assigned = self.queue.assign_claimed_workspace(
            tenant_id=self.tenant, task_id=task["task_id"], node_id="node-a",
            lease_owner_id=claimed["lease_owner_id"],
            fencing_token=claimed["fencing_token"],
            workspace_id="node-a-local-worktree")
        self.assertEqual(assigned["workspace_id"], "node-a-local-worktree")
        started = self.queue.start(
            tenant_id=self.tenant, task_id=task["task_id"], node_id="node-a",
            lease_owner_id=claimed["lease_owner_id"],
            fencing_token=claimed["fencing_token"])
        self.assertEqual(started["status"], "running")

    def test_start_complete_and_result_persistence(self):
        task = self.enqueue(workspace_id="node-local-workspace-1")
        claimed = self.claim()
        running = self.queue.start(
            tenant_id=self.tenant, task_id=task["task_id"], node_id="node-a",
            lease_owner_id=claimed["lease_owner_id"],
            fencing_token=claimed["fencing_token"])
        self.assertEqual(running["status"], "running")
        done = self.queue.complete(
            tenant_id=self.tenant, task_id=task["task_id"], node_id="node-a",
            lease_owner_id=claimed["lease_owner_id"],
            fencing_token=claimed["fencing_token"], result={"artifact_id": "a-1"})
        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["result"]["artifact_id"], "a-1")

    def test_retry_then_dead_letter_after_attempt_budget(self):
        task = self.enqueue(max_attempts=1)
        claimed = self.claim()
        failed = self.queue.fail(
            tenant_id=self.tenant, task_id=task["task_id"], node_id="node-a",
            lease_owner_id=claimed["lease_owner_id"],
            fencing_token=claimed["fencing_token"],
            error_code="AGENT_EXIT_NONZERO", error="process exited with status 1")
        self.assertEqual(failed["status"], "dead_letter")
        self.assertEqual(failed["last_error_code"], "AGENT_EXIT_NONZERO")

    def test_cancel_queued_and_running_tasks(self):
        queued = self.enqueue(payload={"instruction": "cancel queued"})
        cancelled = self.queue.request_cancel(
            tenant_id=self.tenant, task_id=queued["task_id"])
        self.assertEqual(cancelled["status"], "cancelled")
        running_task = self.enqueue(payload={"instruction": "cancel running"})
        claimed = self.claim()
        requested = self.queue.request_cancel(
            tenant_id=self.tenant, task_id=running_task["task_id"])
        self.assertEqual(requested["status"], "cancel_requested")
        with self.assertRaises(PermissionError):
            self.queue.complete(
                tenant_id=self.tenant, task_id=running_task["task_id"],
                node_id="node-a", lease_owner_id=claimed["lease_owner_id"],
                fencing_token=claimed["fencing_token"], result={"ok": True})
        confirmed = self.queue.acknowledge_cancel(
            tenant_id=self.tenant, task_id=running_task["task_id"],
            node_id="node-a", lease_owner_id=claimed["lease_owner_id"],
            fencing_token=claimed["fencing_token"])
        self.assertEqual(confirmed["status"], "cancelled")

    def test_execution_events_are_idempotent_and_conflicts_rejected(self):
        task = self.enqueue()
        claimed = self.claim(node="node-a", owner="event-owner")
        event = dict(
            tenant_id=self.tenant, task_id=task["task_id"],
            execution_id="exec-1", node_id="node-a",
            lease_owner_id=claimed["lease_owner_id"],
            fencing_token=claimed["fencing_token"], sequence=1,
            event_type="stdout", payload={"text": "hello"})
        first = self.queue.append_event(**event)
        duplicate = self.queue.append_event(**event)
        self.assertEqual(first["event_id"], duplicate["event_id"])
        changed = dict(event, payload={"text": "tampered"})
        with self.assertRaises(ValueError):
            self.queue.append_event(**changed)

    def test_idempotent_enqueue_returns_existing_task(self):
        key = "request-" + uuid.uuid4().hex
        first = self.enqueue(idempotency_key=key)
        second = self.enqueue(idempotency_key=key)
        self.assertEqual(first["task_id"], second["task_id"])

    def test_tenant_isolation_for_claim_and_listing(self):
        task = self.enqueue()
        other = "other-tenant-" + uuid.uuid4().hex
        self.assertIsNone(self.queue.claim_next(
            tenant_id=other, node_id="node-x", lease_owner_id="owner-x",
            capabilities=["coding"], agent_runtime_ids=["codex"]))
        self.assertEqual(self.queue.list_tasks(tenant_id=other), [])
        self.assertEqual(self.queue.list_tasks(tenant_id=self.tenant)[0]["task_id"],
                         task["task_id"])


if __name__ == "__main__":
    unittest.main()


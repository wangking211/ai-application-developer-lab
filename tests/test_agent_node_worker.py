"""Unit tests for LAB-005I-02 Agent Node worker."""
import threading
import unittest

from lab_app.agent.agent_node_worker import AgentNodeApiClient, AgentNodeWorker


class FakeApi:
    def __init__(self, task):
        self.task = task
        self.calls = []
        self.events = []

    def claim(self, **kwargs):
        self.calls.append(("claim", kwargs))
        task, self.task = self.task, None
        return task

    def assign_workspace(self, **kwargs):
        self.calls.append(("assign_workspace", kwargs))

    def start(self, **kwargs):
        self.calls.append(("start", kwargs))

    def renew(self, **kwargs):
        self.calls.append(("renew", kwargs))
        return {"status": "claimed"}

    def get_task(self, **kwargs):
        return {"status": "running"}

    def event(self, **kwargs):
        self.events.append(kwargs)

    def complete(self, **kwargs):
        self.calls.append(("complete", kwargs))
        return {"status": "succeeded"}

    def fail(self, **kwargs):
        self.calls.append(("fail", kwargs))
        return {"status": "retry_wait"}

    def acknowledge_cancel(self, **kwargs):
        self.calls.append(("cancelled", kwargs))
        return {"status": "cancelled"}

    def heartbeat(self, **kwargs):
        self.calls.append(("heartbeat", kwargs))

    def activate(self, instance_id):
        self.calls.append(("activate", instance_id))

    def report_runtime(self, **kwargs):
        self.calls.append(("report_runtime", kwargs))


class FakeWorkspaceManager:
    def __init__(self):
        self.created = []
        self.known = set()

    def create_worktree(self, **kwargs):
        workspace_id = "local-" + kwargs["task_id"]
        self.created.append(kwargs)
        self.known.add(workspace_id)
        return {"workspace_id": workspace_id}

    def _workspace(self, workspace_id, tenant_id):
        if workspace_id not in self.known:
            raise PermissionError("workspace is not local to this Node")
        return {"workspace_id": workspace_id, "tenant_id": tenant_id, "status": "active"}


class FakeCodingRunner:
    def __init__(self, status="succeeded"):
        self.status = status
        self.calls = []

    def run(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("on_output"):
            kwargs["on_output"]("generated code output")
        return {"status": self.status, "exit_code": 0 if self.status == "succeeded" else 1, "root_exit_observed":True, "contained_scope_empty_observed":True, "scope_had_residual_processes":False, "output_stream_closed":True}


class FakeSandboxRunner:
    def __init__(self):
        self.calls = []

    def run(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("on_output"):
            kwargs["on_output"]("test output")
        return {"status": "passed", "exit_code": 0, "container_exit_verified":True, "container_removed_verified":True, "container_normal_exit_verified":True, "root_exit_observed":True, "contained_scope_empty_observed":True, "scope_had_residual_processes":False, "output_stream_closed":True}


class AgentNodeWorkerTests(unittest.TestCase):
    def setUp(self):
        self.workspace_manager = FakeWorkspaceManager()
        self.coding_runner = FakeCodingRunner()
        self.api = FakeApi({
            "task_id": "task-1", "task_type": "coding", "project_id": "project-a",
            "fencing_token": 3, "execution_id":"a"*32, "reservation_id":"b"*32, "workspace_id": None,
            "payload": {
                "repository_id": "repo-a", "target_branch": "main",
                "work_item": {"title": "Implement endpoint",
                              "description": "Return JSON", "completion_evidence": ["unit test"]},
            },
        })
        self.worker = AgentNodeWorker(
            api_client=self.api, node_id="node-a", instance_id="instance-a",
            tenant_id="tenant-a", runtime_id="codex", runtime_version="1.0",
            capabilities=["coding", "test"], workspace_manager=self.workspace_manager,
            coding_runner=self.coding_runner, sandbox_runner=FakeSandboxRunner(),
            test_profile_id="python-unit", lease_seconds=30, poll_wait_seconds=0)

    def test_coding_task_creates_local_worktree_streams_and_completes(self):
        result = self.worker.run_once()
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(len(self.workspace_manager.created), 1)
        self.assertEqual(self.api.calls[1][0], "renew")
        self.assertEqual(self.api.calls[2][0], "assign_workspace")
        self.assertEqual(self.api.calls[3][0], "start")
        self.assertEqual(self.api.calls[-1][0], "complete")
        self.assertTrue(self.api.events)
        self.assertEqual(self.api.events[0]["execution_id"],"a"*32)
        for name,args in self.api.calls[1:]:
            self.assertEqual(args["execution_id"],"a"*32,name)
        call = self.coding_runner.calls[0]
        self.assertEqual(call["workspace_id"], "local-task-1")
        self.assertIn("Implement endpoint", call["prompt"])
        self.assertIsNotNone(call["cancel_event"])
        self.assertEqual(call["execution_id"],"a"*32)

    def test_pinned_task_uses_sha_and_verifies_before_and_after(self):
        base = "a" * 40
        self.api.task["payload"].update(base_commit=base, baseline_required=True)
        observed = []
        def verify(workspace_id, **scope):
            observed.append((workspace_id, scope))
            return scope["expected_base_commit"]
        self.workspace_manager.verify_workspace_baseline = verify
        result = self.worker.run_once()
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(self.workspace_manager.created[0]["base_ref"], base)
        self.assertEqual(self.workspace_manager.created[0]["expected_base_commit"], base)
        self.assertEqual(len(observed), 2)
        self.assertEqual(result["result"]["base_commit_verified"], base)

    def test_legacy_planner_task_without_base_does_not_start(self):
        self.api.task["payload"]["artifact_refs"] = ["old-plan"]
        self.assertEqual(self.worker.run_once()["status"], "execution_uncertain")
        self.assertEqual(self.workspace_manager.created, [])
        self.assertEqual(self.coding_runner.calls, [])
        self.assertNotIn("start", [name for name, _ in self.api.calls])

    def test_reused_workspace_base_mismatch_does_not_start(self):
        self.api.task["payload"].update(base_commit="a"*40, baseline_required=True)
        self.api.task["workspace_id"] = "existing"
        def reject(*args, **kwargs):
            raise PermissionError("HEAD mismatch")
        self.workspace_manager.verify_workspace_baseline = reject
        self.assertEqual(self.worker.run_once()["status"], "execution_uncertain")
        self.assertEqual(self.coding_runner.calls, [])
        self.assertNotIn("start", [name for name, _ in self.api.calls])

    def test_post_execution_base_mismatch_never_completes(self):
        self.api.task["payload"].update(base_commit="a"*40, baseline_required=True)
        attempt = [0]
        def verify(*args, **kwargs):
            attempt[0] += 1
            if attempt[0] > 1:
                raise PermissionError("HEAD diverged")
            return "a"*40
        self.workspace_manager.verify_workspace_baseline = verify
        self.assertEqual(self.worker.run_once()["status"], "execution_uncertain")
        self.assertEqual(len(self.coding_runner.calls), 1)
        self.assertFalse(any(name in ("complete", "fail") for name, _ in self.api.calls))

    def test_dependent_test_task_reuses_existing_local_workspace(self):
        self.workspace_manager.known.add("local-parent-workspace")
        self.api.task = {
            "task_id": "test-1", "task_type": "test", "project_id": "project-a",
            "fencing_token": 8, "execution_id":"a"*32, "reservation_id":"b"*32, "workspace_id": "local-parent-workspace",
            "payload": {"repository_id": "repo-a"},
        }
        result = self.worker.run_once()
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(self.workspace_manager.created, [])
        self.assertEqual(len(self.worker.sandbox_runner.calls), 1)
        self.assertEqual(self.worker.sandbox_runner.calls[0]["workspace_id"],
                         "local-parent-workspace")
        self.assertEqual(self.api.calls[-1][0], "complete")

    def test_test_cli_success_without_container_evidence_never_completes(self):
        self.workspace_manager.known.add("local-parent-workspace")
        self.api.task.update(task_type="test",workspace_id="local-parent-workspace")
        self.worker.sandbox_runner.run=lambda **kwargs: {
            "status":"passed","root_exit_observed":True,"contained_scope_empty_observed":True,
            "scope_had_residual_processes":False,"output_stream_closed":True}
        self.assertEqual(self.worker.run_once()["status"],"execution_uncertain")
        self.assertFalse(any(name in ("complete","fail") for name,_ in self.api.calls))

    def test_failed_coding_agent_reports_failure(self):
        self.worker.coding_runner = FakeCodingRunner(status="failed")
        result = self.worker.run_once()
        self.assertEqual(result["status"], "retry_wait")
        self.assertEqual(self.api.calls[-1][0], "fail")

    def test_review_task_uses_injected_review_handler(self):
        self.api.task = {
            "task_id": "review-1", "task_type": "review", "project_id": "project-a",
            "fencing_token": 2, "execution_id":"a"*32, "reservation_id":"b"*32, "workspace_id": None, "payload": {"artifact_refs": ["a1"]},
        }
        self.worker.review_handler = lambda task: {"status": "approved", "checked": 1}
        result = self.worker.run_once()
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(self.api.calls[-1][0], "complete")

    def test_missing_binding_or_failed_preflight_never_mutates_workspace(self):
        self.api.task.pop("execution_id")
        self.assertEqual(self.worker.run_once()["status"],"execution_binding_missing")
        self.assertEqual(self.workspace_manager.created,[])
        self.assertEqual(self.coding_runner.calls,[])

    def test_uncertain_terminal_response_never_fails_or_retries_task(self):
        def rejected(**kwargs):
            raise RuntimeError("lost completion response")
        self.api.complete = rejected
        result = self.worker.run_once()
        self.assertEqual(result["status"],"execution_uncertain")
        self.assertNotIn("fail",[call[0] for call in self.api.calls])

    def test_abnormal_process_result_leaves_reservation_for_quarantine(self):
        self.worker.coding_runner = FakeCodingRunner(status="timed_out")
        self.assertEqual(self.worker.run_once()["status"],"execution_uncertain")
        self.assertNotIn("fail",[call[0] for call in self.api.calls])

    def _journal_worker(self):
        import tempfile
        from pathlib import Path
        from lab_app.agent.execution_journal import ExecutionJournal
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        journal = ExecutionJournal(Path(temp.name)/"execution.sqlite3",
            tenant_id="tenant-a",node_id="node-a",instance_id="instance-a")
        self.worker.execution_journal = journal
        self.api.task.update(tenant_id="tenant-a",assigned_node_id="node-a",
            lease_instance_id="instance-a",lease_owner_id="node-a:instance-a",status="claimed")
        return journal

    def test_journal_persists_intent_before_claim_and_blocks_restart_after_lost_response(self):
        from lab_app.agent.execution_journal import ExecutionJournalBlocked
        journal = self._journal_worker()
        def lost_claim(**kwargs):
            self.assertEqual(journal.status()["pending"][0]["phase"],"claim_pending")
            raise RuntimeError("claim response lost")
        self.api.claim = lost_claim
        with journal.worker_session():
            self.assertEqual(self.worker.run_once()["status"],"claim_uncertain")
        self.assertEqual(self.workspace_manager.created,[])
        self.assertEqual(journal.status()["pending_count"],1)
        self.api.calls.clear()
        with self.assertRaises(ExecutionJournalBlocked):
            self.worker.run_forever(threading.Event())
        self.assertEqual(self.api.calls,[])

    def test_journal_normal_execution_settles_only_after_matching_terminal_receipt(self):
        journal = self._journal_worker()
        def run(**kwargs):
            self.assertEqual(journal.status()["pending"][0]["phase"],"runner_intent")
            observe=kwargs["process_observer"]
            observe("process_root_spawned",{"kind":"coding_agent","pid":123})
            observe("process_root_exited",{"kind":"coding_agent","pid":123,"exit_code":0,
                                           "process_tree_verified":False,"containment_kind":"posix_process_group",
                                           "contained_scope_empty_observed":True,"scope_had_residual_processes":False,"output_stream_closed":True})
            return {"status":"succeeded","root_exit_observed":True, "contained_scope_empty_observed":True, "scope_had_residual_processes":False, "output_stream_closed":True}
        self.worker.coding_runner.run=run
        def complete(**kwargs):
            pending=journal.status()["pending"][0]
            self.assertEqual(pending["phase"],"terminal_pending")
            self.assertEqual(pending["root_exit_observed"],1)
            return {"status":"succeeded","task_id":"task-1","reservation_id":"b"*32,
                    "execution_id":"a"*32,"fencing_token":3}
        self.api.complete=complete
        with journal.worker_session():
            self.assertEqual(self.worker.run_once()["status"],"succeeded")
        self.assertEqual(journal.status()["pending_count"],0)

    def test_journal_terminal_response_failure_preserves_attempt_and_no_compensation(self):
        journal = self._journal_worker()
        def run(**kwargs):
            observe=kwargs["process_observer"]
            observe("process_root_spawned",{"kind":"coding_agent","pid":123})
            observe("process_root_exited",{"kind":"coding_agent","pid":123,"exit_code":0,
                                           "process_tree_verified":False,"containment_kind":"posix_process_group",
                                           "contained_scope_empty_observed":True,"scope_had_residual_processes":False,"output_stream_closed":True})
            return {"status":"succeeded","root_exit_observed":True, "contained_scope_empty_observed":True, "scope_had_residual_processes":False, "output_stream_closed":True}
        self.worker.coding_runner.run=run
        self.api.complete=lambda **kwargs:{"status":"succeeded","execution_id":"wrong"}
        with journal.worker_session():
            self.assertEqual(self.worker.run_once()["status"],"execution_uncertain")
        pending=journal.status()["pending"][0]
        self.assertEqual(pending["phase"],"terminal_pending")
        self.assertNotIn("fail",[x[0] for x in self.api.calls])

    def test_client_rejects_missing_claim_response_instead_of_clearing_intent(self):
        from unittest.mock import patch
        from lab_app.agent.agent_node_worker import NodeApiError
        client=AgentNodeApiClient(base_url="https://example.invalid",node_id="node-a",node_secret="secret")
        with patch.object(client,"_request",return_value={}):
            with self.assertRaises(NodeApiError):
                client.claim(instance_id="instance-a",runtime_id="codex")

    def test_api_client_rejects_non_tls_remote_endpoint(self):
        for url in ("http://example.com", "http://localhost.evil.test",
                    "https://user:pass@example.com", "https://example.com/path?token=x"):
            with self.assertRaises(ValueError):
                AgentNodeApiClient(
                    base_url=url, node_id="node-a", node_secret="secret")


if __name__ == "__main__":
    unittest.main()


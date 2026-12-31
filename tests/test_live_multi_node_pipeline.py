"""LAB-005I 03B-03B1: process-isolated Agent Node pipeline integration.

The CLI fixtures are deterministic local programs, NOT Codex/OpenCode models.
Only the CI test credential store is replaced (ephemeral enrollment secret via
stdin). HTTP, PG, AgentNodeWorker, journals, Git, process scope and Docker are real.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue as thread_queue
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from unittest.mock import patch

from lab_app.agent import node_cli
from lab_app.agent.agent_node_api import install_agent_node_api
from lab_app.agent.agent_node_worker import AgentNodeApiClient, NodeApiError
from lab_app.agent.execution_journal import ExecutionJournal, journal_path
from lab_app.agent.state_store import SQLiteStateStore
from lab_app.agent.workspace import WorkspaceManager


DSN = os.getenv("LAB_TEST_POSTGRES_DSN")
IMAGE = os.getenv("LAB_MULTI_NODE_TEST_IMAGE")
REQUIRED = os.getenv("LAB_MULTI_NODE_REQUIRED") == "1"
ROOT = Path(__file__).resolve().parents[1]
CAPS = ["coding", "test"]


def git(path, *args):
    proc = subprocess.run(["git", "-C", str(path), *args], check=True,
                          capture_output=True, text=True, timeout=20)
    return proc.stdout.strip()


def write_runtime(path, runtime):
    """Trusted local CLI fixture; never contacts a provider."""
    command = {"codex": "exec", "opencode": "run"}[runtime]
    source = f"""#!{sys.executable}
import sys
from pathlib import Path
args=sys.argv[1:]
if args == ["--version"]:
    print("{runtime} 0.0.1-fixture")
    sys.exit(0)
if args[0] != "{command}" or args[-2] != "--" or "Implement the approved work item:" not in args[-1]:
    sys.exit(9)
assert Path("base.txt").read_text().strip() == "shared-baseline"
assert not Path("foreign-marker").exists()
if "{runtime}" == "opencode" and not Path("retry-marker").exists():
    Path("retry-marker").write_text("first-attempt")
    print("fixture retryable failure", flush=True)
    sys.exit(7)
Path("generated-{runtime}.txt").write_text("{runtime} generated value\\n")
print("fixture {runtime} generated value", flush=True)
"""
    path.write_text(source, encoding="utf-8")
    path.chmod(0o700)


def worker_entry(config_path):
    """Test-only control protocol for one actual production Worker process."""
    config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    initial = json.loads(sys.stdin.readline())
    secret = initial["node_secret"]

    class PipeSecretStore:
        def get(self, account):
            if account != config["node_id"]:
                raise RuntimeError("fixture Node cannot access another account")
            return secret

    # Do not provide any plaintext fallback to the production CLI.
    with patch.object(node_cli, "OSSecretStore", PipeSecretStore):
        worker, _, _ = node_cli.build_worker(config_path)
    with worker.execution_journal.worker_session():
        worker.initialize()
        print(json.dumps({"kind": "ready", "pid": os.getpid(),
                          "runtime": worker.runtime_id}), flush=True)
        for line in sys.stdin:
            action = json.loads(line)["action"]
            if action == "stop":
                print(json.dumps({"kind": "stopped",
                                  "pending": worker.execution_journal.status()["pending_count"]}),
                      flush=True)
                return
            if action != "step":
                raise RuntimeError("unsupported fixture command")
            result = worker.run_once()
            # Return no paths, secrets or raw task results through the control pipe.
            safe = None if result is None else {k: result[k] for k in ("task_id", "status")}
            print(json.dumps({"kind": "step", "result": safe}), flush=True)


class Child:
    def __init__(self, config_path, secret):
        env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONUNBUFFERED": "1"}
        # The database credential belongs exclusively to the parent HTTP server.
        env.pop("LAB_TEST_POSTGRES_DSN", None)
        self.process = subprocess.Popen(
            [sys.executable, "-u", str(Path(__file__).resolve()), "--worker", str(config_path)],
            cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=None, text=True, bufsize=1)
        self.messages = thread_queue.Queue()
        def drain():
            for line in self.process.stdout:
                self.messages.put(line)
            self.messages.put(None)
        self.reader = threading.Thread(target=drain, daemon=True)
        self.reader.start()
        self.send({"node_secret": secret})

    def send(self, item):
        self.process.stdin.write(json.dumps(item) + "\n")
        self.process.stdin.flush()

    def receive(self, kind, timeout=90):
        try:
            line = self.messages.get(timeout=timeout)
        except thread_queue.Empty:
            raise AssertionError(f"Worker did not respond to {kind} within deadline") from None
        if line is None:
            raise AssertionError(f"Worker exited before {kind} (code={self.process.poll()})")
        try:
            response = json.loads(line)
        except ValueError:
            raise AssertionError("Worker produced an invalid control message") from None
        if response.get("kind") != kind:
            raise AssertionError(f"Worker control protocol expected {kind}")
        return response

    def step(self):
        self.send({"action": "step"})
        return self.receive("step")["result"]

    def close(self):
        if self.process.poll() is None:
            try:
                self.send({"action": "stop"})
                self.process.wait(timeout=5)
            except (BrokenPipeError, subprocess.TimeoutExpired):
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=5)
        self.process.stdin.close()
        self.reader.join(timeout=2)
        self.process.stdout.close()

    def stop_clean(self):
        self.send({"action": "stop"})
        response = self.receive("stopped")
        self.process.wait(timeout=10)
        if self.process.returncode != 0 or response["pending"] != 0:
            raise AssertionError("Worker did not stop with a settled journal")


@unittest.skipUnless(os.name == "posix" and shutil.which("git"),
                         "local fixture requires POSIX and Git")
class FixtureRuntimeContractTests(unittest.TestCase):
    def test_fixture_cli_changes_real_worktree_and_fails_then_recovers(self):
        from lab_app.agent.coding_agent import AgentCommandConfig, CodingAgentRunner
        with tempfile.TemporaryDirectory(prefix="lab005-fixture-contract-") as raw:
            root = Path(raw)
            origin = root / "origin"
            origin.mkdir()
            git(origin, "init", "--initial-branch=main")
            git(origin, "config", "user.name", "LAB fixture")
            git(origin, "config", "user.email", "fixture@example.invalid")
            (origin / "base.txt").write_text("shared-baseline\n")
            git(origin, "add", "base.txt")
            git(origin, "commit", "-m", "base")
            manager = WorkspaceManager(root / "worktrees")
            manager.register_repository(repository_id="r", tenant_id="t", project_id="p",
                                        local_path=origin)
            workspace = manager.create_worktree(repository_id="r", tenant_id="t",
                project_id="p", task_id="task", base_ref="main")
            fixture = root / "opencode-fixture"
            write_runtime(fixture, "opencode")
            runner = CodingAgentRunner(manager, [AgentCommandConfig("opencode", str(fixture),
                ("run", "--format", "json", "--", "{prompt}"), expected_version="0.0.1-fixture")])
            def run():
                return runner.run(agent_id="opencode", workspace_id=workspace["workspace_id"],
                    tenant_id="t", prompt="Implement the approved work item: local fixture")
            first = run()
            self.assertEqual(first["status"], "failed")
            self.assertTrue(first["contained_scope_empty_observed"])
            second = run()
            self.assertEqual(second["status"], "succeeded")
            self.assertEqual(second["runtime_version_verified"], "0.0.1-fixture")
            path = Path(workspace["worktree_path"])
            self.assertEqual((path / "generated-opencode.txt").read_text(), "opencode generated value\n")
            self.assertEqual(git(origin, "status", "--porcelain"), "")


@unittest.skipUnless(REQUIRED or (DSN and IMAGE), "requires real PostgreSQL and pinned Docker image")
class LiveMultiNodePipelineTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(DSN and IMAGE, "required integration inputs missing")
        self.assertRegex(IMAGE, r"@sha256:[a-f0-9]{64}$")
        self.assertIsNotNone(shutil.which("docker"), "required Docker engine missing")
        self.assertIsNotNone(shutil.which("git"), "required Git missing")
        from fastapi import FastAPI
        import uvicorn
        from lab_app.agent.postgres_state_store import PostgresStateStore
        from lab_app.agent.postgres_agent_task_queue import PostgresAgentTaskQueue
        from lab_app.agent.postgres_agent_node_registry import PostgresAgentNodeRegistry
        from lab_app.agent.postgres_software_run_planner import PostgresSoftwareRunPlanner

        temp = tempfile.TemporaryDirectory(prefix="lab005-live-two-node-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.tenant = "live-dual-" + uuid.uuid4().hex
        self.project = "fixture-project"
        self.repo_id = "fixture-repo"
        self.store = PostgresStateStore(DSN)
        self.queue = PostgresAgentTaskQueue(self.store)
        self.registry = PostgresAgentNodeRegistry(self.store)
        self.planner = PostgresSoftwareRunPlanner(self.store, self.queue)
        app = FastAPI()
        install_agent_node_api(app, registry=self.registry, task_queue=self.queue,
                               admin_authorizer=lambda: {"sub": "fixture-admin",
                                                         "tenant_ids": [self.tenant]})
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        self.addCleanup(sock.close)
        self.url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False,
                                               lifespan="off", timeout_graceful_shutdown=5))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        def stop_server():
            server.should_exit = True
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive(), "loopback API did not stop")
        self.addCleanup(stop_server)
        self.wait_until(lambda: server.started, timeout=15, what="loopback HTTP server")

        self.origin = self.root / "origin"
        self.origin.mkdir()
        git(self.origin, "init", "--initial-branch=main")
        git(self.origin, "config", "user.name", "LAB fixture")
        git(self.origin, "config", "user.email", "fixture@example.invalid")
        (self.origin / "base.txt").write_text("shared-baseline\n", encoding="utf-8")
        git(self.origin, "add", "base.txt")
        git(self.origin, "commit", "-m", "fixture baseline")
        self.base = git(self.origin, "rev-parse", "HEAD")
        self.server_manager = WorkspaceManager(self.root / "server-worktrees")
        self.server_manager.register_repository(repository_id=self.repo_id, tenant_id=self.tenant,
                                                project_id=self.project, local_path=self.origin)
        self.nodes = {}

    def wait_until(self, condition, *, timeout, what):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            result = condition()
            if result:
                return result
            time.sleep(0.1)
        self.fail(f"timed out waiting for {what}")

    def make_node(self, runtime):
        directory = self.root / runtime
        directory.mkdir()
        checkout = directory / "checkout"
        git(directory, "clone", "--no-hardlinks", str(self.origin), str(checkout))
        runtime_path = directory / (runtime + "-fixture")
        write_runtime(runtime_path, runtime)
        enrollment = self.registry.create_enrollment(tenant_id=self.tenant,
            display_name=runtime, created_by="fixture-admin", max_concurrency=1)
        instance = "fixture-" + uuid.uuid4().hex
        registered = AgentNodeApiClient.enroll(base_url=self.url,
            enrollment_code=enrollment["enrollment_code"], instance_id=instance,
            os_arch="linux-ci")
        node_id, secret = registered["node"]["node_id"], registered["node_secret"]
        api = AgentNodeApiClient(base_url=self.url, node_id=node_id, node_secret=secret)
        config = {
            "server_url": self.url, "tenant_id": self.tenant, "node_id": node_id,
            "instance_id": instance, "runtime_id": runtime, "runtime_version": "0.0.1-fixture",
            "capabilities": CAPS, "workspace_root": str(directory / "worktrees"),
            "state_db": str(directory / "state.db"), "lease_seconds": 30,
            "poll_wait_seconds": 0, "api_timeout_seconds": 15,
            "repositories": [{"repository_id": self.repo_id, "project_id": self.project,
                              "local_path": str(checkout), "default_branch": "main"}],
            "coding_agent": {"executable": str(runtime_path), "timeout_seconds": 20,
                             "max_output_bytes": 8192},
            "sandbox": {"profile_id": "fixture-check", "image": IMAGE,
                        "argv": ["sh", "-ec", f'test "$(cat generated-{runtime}.txt)" = "{runtime} generated value"; '
                                 'test "$(cat base.txt)" = "shared-baseline"; echo fixture-docker-pass'],
                        "timeout_seconds": 45}
        }
        path = directory / "node.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        node = {"config": config, "path": path, "secret": secret, "api": api,
                "checkout": checkout, "id": node_id, "instance": instance}
        self.nodes[runtime] = node
        self.start_node(runtime)
        return node

    def start_node(self, runtime):
        node = self.nodes[runtime]
        child = Child(node["path"], node["secret"])
        self.addCleanup(child.close)
        ready = child.receive("ready", timeout=30)
        self.assertEqual(ready["runtime"], runtime)
        self.assertNotEqual(ready["pid"], os.getpid())
        node.update(child=child, pid=ready["pid"])

    def approve(self, runtime):
        node = self.nodes[runtime]
        self.registry.approve_runtime(tenant_id=self.tenant, node_id=node["id"],
            runtime_id=runtime, approved_capabilities=CAPS, approved_by="fixture-admin")

    def row(self, task_id):
        return self.queue.get_task(tenant_id=self.tenant, task_id=task_id)

    def workspace(self, node, workspace_id):
        config = node["config"]
        store = SQLiteStateStore(config["state_db"])
        record = store.get(tenant_id=self.tenant, namespace="workspace_records",
                           record_id=workspace_id)
        path = Path(record["worktree_path"])
        self.assertTrue(path.is_relative_to(Path(config["workspace_root"])))
        self.assertEqual(record["base_commit"], self.base)
        self.assertEqual(git(path, "rev-parse", "HEAD"), self.base)
        return path

    def journal_pending(self, node):
        cfg = node["config"]
        journal = ExecutionJournal(journal_path(cfg["state_db"]), tenant_id=self.tenant,
                                   node_id=node["id"], instance_id=node["instance"])
        return journal.status()["pending_count"]

    def test_actual_workers_retry_resume_and_test_affinity(self):
        a, b = self.make_node("codex"), self.make_node("opencode")
        self.assertNotEqual(a["pid"], b["pid"])
        run = self.planner.create_run({
            "project_id": self.project, "tenant_id": self.tenant,
            "requester_id": "fixture-requester", "title": "Two independent fixture edits",
            "goal": "Validate independent coding work and sandbox verification",
            "scope_in": ["First independent behavior", "Second independent behavior"],
            "acceptance_criteria": ["First behavior passes", "Second behavior passes"],
            "repository_url": "https://example.invalid/fixture", "target_branch": "main",
        })
        self.planner.approve_plan(tenant_id=self.tenant, run_id=run["run_id"],
            reviewer={"user_id": "fixture-reviewer", "tenant_id": self.tenant,
                      "roles": ["engineering_lead"]}, approved=True, comment="Approved CI fixture")
        self.planner.approve_execution_baseline(tenant_id=self.tenant, run_id=run["run_id"],
            repository_id=self.repo_id, expected_base_commit=self.base,
            reviewer={"user_id": "fixture-reviewer", "tenant_id": self.tenant,
                      "roles": ["engineering_lead"]}, workspace_manager=self.server_manager, allow_change_exchange=True)
        # Both checkout branches drift away from the approved baseline, in
        # different directions; real Workers must ignore their mutable main.
        for runtime, node in (("codex", a), ("opencode", b)):
            checkout = node["checkout"]
            git(checkout, "config", "user.name", "LAB fixture")
            git(checkout, "config", "user.email", "fixture@example.invalid")
            (checkout / "base.txt").write_text(runtime + " branch drift\n")
            git(checkout, "commit", "-am", runtime + " branch drift")
            node["checkout_head"] = git(checkout, "rev-parse", "HEAD")
            self.assertNotEqual(node["checkout_head"], self.base)
        self.assertNotEqual(a["checkout_head"], b["checkout_head"])
        scheduled = self.planner.schedule_approved_run(tenant_id=self.tenant, run_id=run["run_id"],
            repository_id=self.repo_id, workspace_manager=self.server_manager)
        plan = scheduled["plan_json"]
        coding_ids = {plan["tasks"][key] for key in plan["coding_task_keys"]}
        test_ids = {plan["tasks"][key] for key in plan["test_task_keys"]}
        self.assertEqual(len(coding_ids), 2)
        self.assertEqual(len(test_ids), 2)
        # Unapproved reported runtime must not reserve any actual task.
        with self.assertRaises(NodeApiError) as denied:
            a["api"].claim(instance_id=a["instance"], runtime_id="codex", wait_seconds=0)
        self.assertEqual(denied.exception.status_code, 403)
        self.approve("codex")
        self.approve("opencode")
        old = a["api"]._request("POST", "/api/agent-nodes/tasks/claim", body={
            "instance_id": a["instance"], "runtime_id": "codex", "wait_seconds": 0,
            "execution_protocol": 1})
        self.assertIsNone(old["task"])
        old_v2 = a["api"]._request("POST", "/api/agent-nodes/tasks/claim", body={
            "instance_id": a["instance"], "runtime_id": "codex", "wait_seconds": 0,
            "execution_protocol": 2})
        self.assertIsNone(old_v2["task"])
        self.assertEqual(plan["baseline"]["base_commit"], self.base)
        # Dispatch concurrent independent claims; each process executes exactly
        # one iteration, so scheduling order cannot turn this into one-worker CI.
        for node in (a, b):
            node["child"].send({"action": "step"})
        first_a = a["child"].receive("step")["result"]
        first_b = b["child"].receive("step")["result"]
        self.assertEqual(first_a["status"], "succeeded")
        self.assertEqual(first_b["status"], "retry_wait")
        self.assertEqual({first_a["task_id"], first_b["task_id"]}, coding_ids)
        done_a, failed_b = self.row(first_a["task_id"]), self.row(first_b["task_id"])
        self.assertEqual(done_a["assigned_node_id"], a["id"])
        self.assertEqual(failed_b["affinity_node_id"], b["id"])
        self.assertEqual(failed_b["attempts"], 1)
        wa = self.workspace(a, done_a["workspace_id"])
        wb = self.workspace(b, failed_b["workspace_id"])
        self.assertNotEqual(wa, wb)
        self.assertEqual((wa / "generated-codex.txt").read_text(), "codex generated value\n")
        self.assertTrue((wb / "retry-marker").is_file())
        self.assertFalse((wa / "retry-marker").exists())
        self.assertFalse((wb / "generated-opencode.txt").exists())
        self.assertEqual(self.journal_pending(a), 0)
        self.assertEqual(self.journal_pending(b), 0)
        first_execution = failed_b["execution_id"]
        first_reservation = failed_b["reservation_id"]
        old_pid = b["pid"]
        b["child"].stop_clean()
        self.assertEqual(self.journal_pending(b), 0)

        # A can run only its pinned test while B's coding attempt awaits retry.
        test_a = a["child"].step()
        self.assertEqual(test_a["status"], "succeeded")
        self.assertIn(test_a["task_id"], test_ids)
        test_a_row = self.row(test_a["task_id"])
        self.assertEqual(test_a_row["workspace_id"], done_a["workspace_id"])
        self.assertEqual(test_a_row["affinity_node_id"], a["id"])
        self.assertTrue(test_a_row["result"]["container_removed_verified"])
        self.wait_until(lambda: self.row(failed_b["task_id"])["available_at"].timestamp() <= time.time(),
                        timeout=10, what="scheduled retry")
        # A may not steal B's retry or examine its local workspace.
        self.assertIsNone(a["child"].step())
        with self.assertRaises(PermissionError):
            WorkspaceManager(a["config"]["workspace_root"],
                state_store=SQLiteStateStore(a["config"]["state_db"]))._workspace(
                    failed_b["workspace_id"], self.tenant)
        self.start_node("opencode")
        self.assertNotEqual(b["pid"], old_pid)
        recovered = b["child"].step()
        self.assertEqual(recovered, {"task_id": failed_b["task_id"], "status": "succeeded"})
        done_b = self.row(recovered["task_id"])
        self.assertEqual(done_b["assigned_node_id"], b["id"])
        self.assertEqual(done_b["workspace_id"], failed_b["workspace_id"])
        self.assertEqual(done_b["attempts"], 2)
        self.assertGreater(done_b["fencing_token"], failed_b["fencing_token"])
        self.assertNotEqual(done_b["execution_id"], first_execution)
        self.assertNotEqual(done_b["reservation_id"], first_reservation)
        self.assertEqual((wb / "generated-opencode.txt").read_text(), "opencode generated value\n")
        self.assertTrue((wb / "retry-marker").is_file())

        # Server-side trusted integration reads only committed terminal packages.
        from lab_app.agent.change_package import integrate_packages
        from lab_app.agent.sandbox import ContainerTestRunner, TestProfile
        scope = {"tenant_id": self.tenant, "project_id": self.project, "run_id": run["run_id"],
                 "repository_id": self.repo_id, "base_commit": self.base}
        def read(row, project=None):
            return self.queue.get_change_package(tenant_id=self.tenant, project_id=project or self.project,
                run_id=run["run_id"], task_id=row["task_id"])
        with self.assertRaises(KeyError):
            read(done_a, project="other-project")
        packages = [read(done_a), read(done_b)]
        self.assertEqual([p["package_id"] for p in packages],
                         [r["result"]["change_package_id"] for r in (done_a, done_b)])
        self.assertEqual(packages[1]["identity"]["execution_id"], done_b["execution_id"])
        integrated = integrate_packages(self.server_manager, scope=scope, packages=packages,
                                        task_id="fixture-integration")
        self.assertEqual(integrated["status"], "ready_for_test")
        merged = integrated["workspace"]
        self.assertEqual(git(Path(merged["worktree_path"]), "rev-parse", "HEAD"), self.base)
        self.assertFalse((wa / "generated-opencode.txt").exists())
        self.assertFalse((wb / "generated-codex.txt").exists())
        try:
            profile = TestProfile("integrated-fixture", IMAGE,
                ("sh", "-ec", 'test "$(cat generated-codex.txt)" = "codex generated value"; '
                 'test "$(cat generated-opencode.txt)" = "opencode generated value"; '
                 'test "$(cat base.txt)" = "shared-baseline"; echo integrated-docker-pass'),
                timeout_seconds=45)
            result = ContainerTestRunner(self.server_manager, [profile]).run(
                profile_id=profile.profile_id, workspace_id=merged["workspace_id"], tenant_id=self.tenant)
            self.assertEqual(result["status"], "passed")
            self.assertTrue(result["container_removed_verified"])
            self.assertIn("integrated-docker-pass", result["output"])
        finally:
            self.server_manager.remove_worktree(workspace_id=merged["workspace_id"], tenant_id=self.tenant)

        test_b = b["child"].step()
        self.assertEqual(test_b["status"], "succeeded")
        self.assertEqual({test_a["task_id"], test_b["task_id"]}, test_ids)
        test_b_row = self.row(test_b["task_id"])
        self.assertEqual(test_b_row["workspace_id"], done_b["workspace_id"])
        self.assertEqual(test_b_row["affinity_node_id"], b["id"])
        for row in (done_a, done_b, test_a_row, test_b_row):
            result = row["result"]
            self.assertTrue(result["root_exit_observed"])
            self.assertTrue(result["contained_scope_empty_observed"])
            self.assertTrue(result["output_stream_closed"])
            self.assertFalse(result["scope_had_residual_processes"])
            self.assertEqual(result["workspace_id"], row["workspace_id"])
            self.assertEqual(result["base_commit_verified"], self.base)
            if row["task_type"] == "coding":
                self.assertEqual(result["runtime_version_verified"], "0.0.1-fixture")
                self.assertIn("generated value", result["output"])
            else:
                self.assertTrue(result["container_normal_exit_verified"])
                self.assertTrue(result["container_exit_verified"])
                self.assertTrue(result["container_removed_verified"])
                self.assertIn("fixture-docker-pass", result["output"])

        # Human review is not an Agent Task. All worker tasks are complete,
        # so the SoftwareRun is ready for server-side integration and review.
        self.assertEqual(plan["review_gate"], "independent_human_review")
        self.assertNotIn("review_task_key", plan)
        self.assertIsNone(a["child"].step())
        self.assertIsNone(b["child"].step())
        final = self.planner.refresh_run_status(tenant_id=self.tenant, run_id=run["run_id"])
        self.assertEqual(final["status"], "awaiting_change_review")
        for node, work in ((a, wa), (b, wb)):
            self.assertEqual(self.journal_pending(node), 0)
            self.assertEqual(git(node["checkout"], "rev-parse", "HEAD"), node["checkout_head"])
            self.assertEqual(git(node["checkout"], "status", "--porcelain"), "")
            self.assertIn("generated-", git(work, "status", "--porcelain"))
            node["child"].stop_clean()
        self.assertEqual(git(self.origin, "rev-parse", "HEAD"), self.base)
        self.assertEqual(git(self.origin, "status", "--porcelain"), "")

        # Verify server-side evidence independently of the Worker return values.
        with self.store._connect() as conn:
            reservations = conn.execute("""
                SELECT task_id,execution_id,fencing_token,released_at,release_reason
                FROM agent_task_reservations WHERE tenant_id=%s
            """, (self.tenant,)).fetchall()
            events = conn.execute("""
                SELECT task_id,execution_id,node_id,sequence,event_type,payload
                FROM agent_execution_events WHERE tenant_id=%s
                ORDER BY execution_id,sequence
            """, (self.tenant,)).fetchall()
        self.assertEqual(len(reservations), 5)
        self.assertTrue(all(r["released_at"] for r in reservations))
        self.assertEqual(sum(r["release_reason"] == "retry_wait" for r in reservations), 1)
        for reservation in reservations:
            ev = [e for e in events if e["execution_id"] == reservation["execution_id"]]
            self.assertEqual([e["sequence"] for e in ev], list(range(1, len(ev)+1)))
            for kind in ("process_root_spawned", "process_root_exited", "output"):
                self.assertIn(kind, [e["event_type"] for e in ev])
        by_id = {n["node_id"]: n for n in self.registry.list_nodes(tenant_id=self.tenant)}
        self.assertEqual(by_id[a["id"]]["current_concurrency"], 0)
        self.assertEqual(by_id[b["id"]]["current_concurrency"], 0)
        print("LIVE_TWO_NODE_EVIDENCE workers=2 coding_attempts=3 docker_passed=2 "
              "retry_recovered=1 reservations_released=5 review_pending=1 model_calls=0 "
              "divergent_branches=2 approved_base_verified=4 protocol1_blocked=1 protocol2_blocked=1 packages_verified=2 integration_docker_passed=1")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        worker_entry(sys.argv[2])
    else:
        unittest.main()

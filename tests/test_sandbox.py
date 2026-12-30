import json
import tempfile
import unittest
import threading
from pathlib import Path

from lab_app.agent.sandbox import (
    ContainerTestRunner, TestProfile, build_sandbox_test_tool_router,
)
from lab_app.agent.tool_router import ActorContext
from lab_app.agent.workspace import WorkspaceManager


IMAGE = "registry.invalid/lab-test@sha256:" + "a" * 64


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        import subprocess
        def git(*args):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
        git("init", "-b", "main")
        git("config", "user.name", "LAB Test")
        git("config", "user.email", "lab@example.invalid")
        (self.repo / "README.md").write_text("demo\n", encoding="utf-8")
        git("add", "README.md")
        git("commit", "-m", "initial")
        self.manager = WorkspaceManager(self.root / "workspaces")
        self.manager.register_repository(
            repository_id="repo-a", tenant_id="tenant-a",
            project_id="project-a", local_path=self.repo,
        )
        self.workspace = self.manager.create_worktree(
            repository_id="repo-a", tenant_id="tenant-a",
            project_id="project-a", task_id="sandbox-test",
        )
        self.registry = {self.workspace["workspace_id"]: self.workspace}
        self.fake_engine = self.root / "fake-container-engine"
        self.args_file = self.root / "engine-args.json"
        self.fake_engine.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys, time\n"
            f"open({str(self.args_file)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
            "if os.getenv('FAKE_ENGINE_SLEEP'): time.sleep(10)\n"
            "print('sandbox test output')\n"
            "sys.exit(int(os.getenv('FAKE_ENGINE_EXIT', '0')))\n",
            encoding="utf-8",
        )
        self.fake_engine.chmod(0o755)
        self.slow_engine = self.root / "slow-container-engine"
        self.slow_engine.write_text(
            "#!/usr/bin/env python3\nimport time\ntime.sleep(10)\n",
            encoding="utf-8",
        )
        self.slow_engine.chmod(0o755)

    def tearDown(self):
        self.temp.cleanup()

    def profile(self, timeout=5):
        return TestProfile(
            profile_id="python-unit",
            image=IMAGE,
            argv=("python", "-m", "unittest", "discover", "-s", "tests"),
            timeout_seconds=timeout,
        )

    def runner(self, profile=None):
        return ContainerTestRunner(
            self.manager, [profile or self.profile()],
            engine=str(self.fake_engine),
        )

    def test_container_command_has_security_constraints_and_pinned_image(self):
        runner = self.runner()
        command = runner.build_command(self.workspace["worktree_path"], self.profile())
        self.assertIn("--network=none", command)
        self.assertIn("--read-only", command)
        self.assertIn("--cap-drop=ALL", command)
        self.assertIn("--security-opt=no-new-privileges", command)
        self.assertIn("--pull=never", command)
        self.assertIn("--pids-limit=128", command)
        self.assertIn(IMAGE, command)
        self.assertEqual(command[-6:], ["python", "-m", "unittest", "discover", "-s", "tests"])

    def test_profile_requires_digest_pinned_image_and_fixed_argv(self):
        with self.assertRaises(ValueError):
            TestProfile("bad", "python:latest", ("pytest",)).validate()
        with self.assertRaises(ValueError):
            TestProfile("bad", IMAGE, ()).validate()

    def test_runner_executes_only_registered_profile_and_records_output(self):
        runner = self.runner()
        result = runner.run(
            profile_id="python-unit", workspace_id=self.workspace["workspace_id"],
            tenant_id="tenant-a",
        )
        self.assertEqual(result["status"], "passed")
        self.assertIn("sandbox test output", result["output"])
        args = json.loads(self.args_file.read_text(encoding="utf-8"))
        self.assertIn("--network=none", args)
        self.assertIn("--read-only", args)
        self.assertIn("--pull=never", args)

    def test_cancel_event_terminates_container_engine(self):
        runner = ContainerTestRunner(
            self.manager, [self.profile(timeout=5)], engine=str(self.slow_engine))
        cancel = threading.Event()
        cancel.set()
        result = runner.run(
            profile_id="python-unit", workspace_id=self.workspace["workspace_id"],
            tenant_id="tenant-a", cancel_event=cancel)
        self.assertEqual(result["status"], "cancelled")

    def test_unregistered_profile_and_cross_tenant_workspace_are_rejected(self):
        runner = self.runner()
        with self.assertRaises(PermissionError):
            runner.run(profile_id="unknown", workspace_id=self.workspace["workspace_id"],
                       tenant_id="tenant-a")
        with self.assertRaises(PermissionError):
            runner.run(profile_id="python-unit", workspace_id=self.workspace["workspace_id"],
                       tenant_id="tenant-b")

    def test_timeout_stops_container_engine_process(self):
        runner = ContainerTestRunner(
            self.manager, [self.profile(timeout=1)], engine=str(self.slow_engine))
        result = runner.run(
            profile_id="python-unit", workspace_id=self.workspace["workspace_id"],
            tenant_id="tenant-a",
        )
        self.assertEqual(result["status"], "timed_out")

    def test_tool_router_requires_independent_approval(self):
        runner = self.runner()
        router = build_sandbox_test_tool_router(runner, self.registry)
        lead = ActorContext("lead-a", "tenant-a", ("engineering_lead",))
        approver = ActorContext("approver-a", "tenant-a", ("approver",))
        pending = router.submit("sandbox_run_test_profile", {
            "profile_id": "python-unit",
            "workspace_id": self.workspace["workspace_id"],
        }, lead)
        self.assertEqual(pending["status"], "awaiting_approval")
        self.assertFalse(self.args_file.exists())
        done = router.decide(pending["approval_id"], approver, approved=True)
        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["result"]["status"], "passed")

    def test_cross_tenant_request_cannot_enter_approval_queue(self):
        runner = self.runner()
        router = build_sandbox_test_tool_router(runner, self.registry)
        outsider = ActorContext("lead-b", "tenant-b", ("engineering_lead",))
        with self.assertRaises(PermissionError):
            router.submit("sandbox_run_test_profile", {
                "profile_id": "python-unit",
                "workspace_id": self.workspace["workspace_id"],
            }, outsider)
        self.assertEqual(len(router.approvals), 0)


if __name__ == "__main__":
    unittest.main()

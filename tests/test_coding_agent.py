import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from lab_app.agent.coding_agent import (
    AgentCommandConfig, CodingAgentRunner, build_coding_agent_tool_router,
)
from lab_app.agent.tool_router import ActorContext
from lab_app.agent.workspace import WorkspaceManager


def git(repo, *args):
    import subprocess
    subprocess.run(["git", "-C", str(repo), *args], check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)


class CodingAgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.name", "LAB Test")
        git(self.repo, "config", "user.email", "lab@example.invalid")
        (self.repo / "README.md").write_text("demo\n", encoding="utf-8")
        git(self.repo, "add", "README.md")
        git(self.repo, "commit", "-m", "initial")
        self.manager = WorkspaceManager(self.root / "workspaces")
        self.manager.register_repository(
            repository_id="repo-a", tenant_id="tenant-a",
            project_id="project-a", local_path=self.repo,
        )
        self.workspace = self.manager.create_worktree(
            repository_id="repo-a", tenant_id="tenant-a",
            project_id="project-a", task_id="agent-task",
        )
        self.registry = {self.workspace["workspace_id"]: self.workspace}

    def tearDown(self):
        self.temp.cleanup()

    def config(self, *args, timeout=5, max_output=4096):
        return AgentCommandConfig(
            agent_id="python-test",
            executable=sys.executable,
            argv_template=tuple(args),
            timeout_seconds=timeout,
            max_output_bytes=max_output,
        )

    def test_runs_only_in_assigned_worktree_and_streams_output(self):
        script = "import os,sys; print(os.getcwd()); print(sys.argv[1])"
        runner = CodingAgentRunner(self.manager, [
            self.config("-c", script, "{prompt}")
        ])
        streamed = []
        result = runner.run(
            agent_id="python-test", workspace_id=self.workspace["workspace_id"],
            tenant_id="tenant-a", prompt="hello agent",
            on_output=streamed.append,
        )
        self.assertEqual(result["status"], "succeeded")
        self.assertIn(self.workspace["worktree_path"], result["output"])
        self.assertIn("hello agent", result["output"])
        self.assertTrue(streamed)

    def test_prompt_cannot_choose_executable_or_workspace(self):
        runner = CodingAgentRunner(self.manager, [
            self.config("-c", "print('ok')", "{prompt}")
        ])
        with self.assertRaises(PermissionError):
            runner.run(agent_id="unknown", workspace_id=self.workspace["workspace_id"],
                       tenant_id="tenant-a", prompt="run anything")
        with self.assertRaises(PermissionError):
            runner.run(agent_id="python-test", workspace_id=self.workspace["workspace_id"],
                       tenant_id="tenant-b", prompt="hello")

    def test_timeout_is_enforced_even_when_process_emits_no_output(self):
        runner = CodingAgentRunner(self.manager, [
            self.config("-c", "import time; time.sleep(10)", "{prompt}", timeout=1)
        ])
        started = time.monotonic()
        result = runner.run(
            agent_id="python-test", workspace_id=self.workspace["workspace_id"],
            tenant_id="tenant-a", prompt="wait",
        )
        self.assertEqual(result["status"], "timed_out")
        self.assertLess(time.monotonic() - started, 5)

    def test_output_limit_terminates_process(self):
        runner = CodingAgentRunner(self.manager, [
            self.config("-c", "print('x' * 5000)", "{prompt}", max_output=1024)
        ])
        result = runner.run(
            agent_id="python-test", workspace_id=self.workspace["workspace_id"],
            tenant_id="tenant-a", prompt="emit",
        )
        self.assertEqual(result["status"], "output_limited")

    def test_tool_router_requires_independent_approval_before_execution(self):
        script = "import sys; print(sys.argv[1])"
        runner = CodingAgentRunner(self.manager, [
            self.config("-c", script, "{prompt}")
        ])
        router = build_coding_agent_tool_router(runner, self.registry)
        lead = ActorContext("lead-1", "tenant-a", ("engineering_lead",))
        approver = ActorContext("approver-1", "tenant-a", ("approver",))
        pending = router.submit("coding_agent_execute", {
            "agent_id": "python-test",
            "workspace_id": self.workspace["workspace_id"],
            "prompt": "approved task",
        }, lead)
        self.assertEqual(pending["status"], "awaiting_approval")
        self.assertEqual(len(runner.records), 0)
        done = router.decide(pending["approval_id"], approver, approved=True)
        self.assertEqual(done["status"], "succeeded")
        self.assertIn("approved task", done["result"]["output"])

    def test_cross_tenant_tool_access_is_denied(self):
        runner = CodingAgentRunner(self.manager, [
            self.config("-c", "print('ok')", "{prompt}")
        ])
        router = build_coding_agent_tool_router(runner, self.registry)
        outsider = ActorContext("lead-2", "tenant-b", ("engineering_lead",))
        denied = router.submit("coding_agent_execute", {
            "agent_id": "python-test",
            "workspace_id": self.workspace["workspace_id"],
            "prompt": "do not run",
        }, outsider)
        self.assertEqual(denied["status"], "failed")
        self.assertEqual(denied["error"], "PermissionError")
        self.assertIsNone(denied["approval_id"])
        self.assertEqual(len(runner.records), 0)


if __name__ == "__main__":
    unittest.main()

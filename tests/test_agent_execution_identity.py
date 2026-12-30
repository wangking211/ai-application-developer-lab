"""Local subprocess observations are bound to the attempt, not tree proof."""
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lab_app.agent.coding_agent import AgentCommandConfig, CodingAgentRunner
from lab_app.agent.sandbox import ContainerTestRunner, TestProfile


class WorkspaceFixture:
    def __init__(self, root):
        self.root = Path(root).resolve()

    def _workspace(self, workspace_id, tenant_id):
        return SimpleNamespace(worktree_path=str(self.root), status="active")


class ExecutionIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.manager = WorkspaceFixture(self.temp.name)

    def test_coding_root_process_observations_and_duplicate_execution_rejection(self):
        runner = CodingAgentRunner(self.manager, [AgentCommandConfig(
            "fixture", sys.executable, ("-c", "print('fixture')", "{prompt}"))])
        evidence = []
        args = dict(agent_id="fixture",workspace_id="ws",tenant_id="tenant",prompt="test",
                    execution_id="a"*32,process_observer=lambda kind,payload:evidence.append((kind,payload)))
        result = runner.run(**args)
        self.assertEqual(result["execution_id"],"a"*32)
        self.assertTrue(result["root_exit_observed"])
        self.assertEqual(result["status"],"succeeded")
        self.assertEqual([e[0] for e in evidence],["process_root_spawned","process_root_exited"])
        self.assertGreater(evidence[0][1]["pid"],0)
        self.assertEqual(evidence[0][1]["pid"],evidence[1][1]["pid"])
        self.assertEqual(evidence[1][1]["exit_code"],0)
        self.assertFalse(evidence[1][1]["process_tree_verified"])
        with self.assertRaises(PermissionError):
            runner.run(**args)
        self.assertEqual(len(evidence),2)

    def test_coding_cancelled_before_spawn_has_no_false_exit_observation(self):
        runner = CodingAgentRunner(self.manager,[AgentCommandConfig(
            "fixture",sys.executable,("-c","print('unexpected')","{prompt}"))])
        stop = threading.Event()
        stop.set()
        evidence = []
        with patch("lab_app.agent.coding_agent.subprocess.Popen") as spawn:
            result = runner.run(agent_id="fixture",workspace_id="ws",tenant_id="tenant",prompt="test",
                       execution_id="b"*32,cancel_event=stop,
                       process_observer=lambda *args:evidence.append(args))
            spawn.assert_not_called()
        self.assertEqual(result["status"],"cancelled")
        self.assertFalse(result["root_exit_observed"])
        self.assertEqual(evidence,[])

    def test_container_cancelled_before_spawn_preserves_cancelled_contract(self):
        runner = ContainerTestRunner(self.manager,[TestProfile(
            "fixture","example.invalid/test@sha256:"+"a"*64,("check",))],engine=sys.executable)
        stop = threading.Event()
        stop.set()
        evidence = []
        with patch("lab_app.agent.sandbox.subprocess.Popen") as spawn:
            result = runner.run(profile_id="fixture",workspace_id="ws",tenant_id="tenant",
                execution_id="d"*32,cancel_event=stop,
                process_observer=lambda *args:evidence.append(args))
            spawn.assert_not_called()
        self.assertEqual(result["status"],"cancelled")
        self.assertFalse(result["root_exit_observed"])
        self.assertEqual(evidence,[])

    def test_container_cli_observation_does_not_claim_container_exit(self):
        runner = ContainerTestRunner(self.manager,[TestProfile(
            "fixture","example.invalid/test@sha256:"+"a"*64,("check",))],engine=sys.executable)
        evidence = []
        # Execute a real Python subprocess as a CLI fixture, not a real container.
        with patch.object(runner,"build_command",return_value=[sys.executable,"-c","print('fixture')"]):
            result = runner.run(profile_id="fixture",workspace_id="ws",tenant_id="tenant",
                execution_id="c"*32,process_observer=lambda kind,payload:evidence.append((kind,payload)))
        self.assertEqual(result["test_id"],"c"*32)
        self.assertTrue(result["root_exit_observed"])
        self.assertEqual(result["status"],"passed")
        self.assertEqual([e[0] for e in evidence],["process_root_spawned","process_root_exited"])
        self.assertEqual(evidence[1][1]["kind"],"container_cli")
        self.assertFalse(evidence[1][1]["process_tree_verified"])


if __name__ == "__main__":
    unittest.main()

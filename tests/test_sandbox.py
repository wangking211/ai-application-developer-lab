import json
import os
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
        state_file = self.root / "engine-state.json"
        engine_script = """#!/usr/bin/env python3
import json,sys,time,pathlib
state_file=pathlib.Path(%r)
args_file=pathlib.Path(%r)
cid='a'*64
args=sys.argv[1:]
cmd=args[0]
def save(data): state_file.write_text(json.dumps(data))
def load(): return json.loads(state_file.read_text())
def state(status,code=0):
    return dict(Status=status,Running=status=='running',Paused=False,Restarting=False,
                Dead=False,OOMKilled=False,ExitCode=code,Error='')
if cmd=='info': print('fixture-daemon-01')
elif cmd=='ps':
    if state_file.exists(): print(cid)
elif cmd=='create':
    args_file.write_text(json.dumps(args))
    labels=dict(a.split('=',1) for i,a in enumerate(args) if i and args[i-1]=='--label')
    save(dict(id=cid,name='/'+args[args.index('--name')+1],labels=labels,state=state('created')))
    print(cid)
elif cmd=='inspect': print(json.dumps(load()))
elif cmd=='start':
    data=load(); data['state']=state('running'); save(data)
    if 'slow' in sys.argv[0]: time.sleep(10)
    data['state']=state('exited'); save(data)
    print('sandbox test output')
elif cmd=='stop':
    data=load(); data['state']=state('exited',143); save(data); print(cid)
elif cmd=='rm': state_file.unlink(); print(cid)
else: sys.exit(2)
""" % (str(state_file),str(self.args_file))
        self.fake_engine.write_text(engine_script,encoding="utf-8")
        self.fake_engine.chmod(0o755)
        self.slow_engine = self.root / "slow-container-engine"
        self.slow_engine.write_text(engine_script,encoding="utf-8")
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
        self.assertEqual(command[command.index("--user")+1],f"{os.geteuid()}:{os.getegid()}")
        self.assertEqual(command[command.index("--mount")+1],
                         f"type=bind,src={Path(self.workspace['worktree_path']).resolve()},dst=/workspace")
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
        self.assertTrue(result["container_exit_verified"])
        self.assertTrue(result["container_removed_verified"])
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
        self.assertTrue(result["container_removed_verified"])
        self.assertFalse(result["container_normal_exit_verified"])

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


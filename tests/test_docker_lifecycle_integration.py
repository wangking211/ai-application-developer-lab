"""Opt-in real Linux Docker daemon tests; never substitute a fake CLI."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from types import SimpleNamespace

from lab_app.agent.container_lifecycle import DockerLifecycle, container_identity
from lab_app.agent.sandbox import ContainerTestRunner, TestProfile

IMAGE=os.getenv("LAB_DOCKER_TEST_IMAGE")


@unittest.skipUnless(IMAGE,"real Docker requires an explicitly prepared digest-pinned image")
class RealDockerLifecycleTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(prefix="lab005-docker-fixture-",dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        (self.root/"fixture-input").write_text("lab005\n",encoding="utf-8")
        self.manager=SimpleNamespace(root=self.root,_workspace=lambda *_:SimpleNamespace(
            worktree_path=str(self.root),status="active"))

    def execute(self, shell, timeout=10):
        execution=uuid.uuid4().hex
        # Cleanup failures must never cause a test to delete unrelated containers.
        self.addCleanup(self.remove_fixture,execution)
        runner=ContainerTestRunner(self.manager,[TestProfile("fixture",IMAGE,("sh","-c",shell),
                                    timeout_seconds=timeout)],command_timeout=20)
        result=runner.run(profile_id="fixture",workspace_id="ws",tenant_id="integration",
                          execution_id=execution)
        return result

    def remove_fixture(self, execution):
        # Test harness only: explicit exact-label/ID lookup then forced cleanup
        # on this disposable CI daemon, even if a test assertion failed.
        with DockerLifecycle("docker",tenant_id="integration",execution_id=execution) as life:
            life.connect()
            ids=life.by_name()
            if ids:
                self.assertEqual(len(ids),1)
                life.inspect(ids[0])
                subprocess.run(["docker","rm","--force","--volumes",ids[0]],
                               check=True,capture_output=True,timeout=15)

    def test_real_hardened_create_command_contract(self):
        # Test fixture only: diagnostic stderr is safe here because the args,
        # image and workspace are generated entirely by the disposable CI test.
        execution=uuid.uuid4().hex
        self.addCleanup(self.remove_fixture,execution)
        profile=TestProfile("fixture",IMAGE,("sh","-c","true"))
        runner=ContainerTestRunner(self.manager,[profile])
        with DockerLifecycle("docker",tenant_id="integration",execution_id=execution) as life:
            command=runner.build_command(str(self.root),profile)
            options=["--name",life.name]
            for key,value in life.labels.items():
                options.extend(["--label",key+"="+value])
            check=subprocess.run([*command[:2],*options,*command[2:]],env=life.env,
                capture_output=True,text=True,timeout=20)
            self.assertEqual(check.returncode,0,
                f"fixed test fixture create rejected: {check.stderr[:2048]}")
            cid=check.stdout.strip()
            self.assertEqual(len(cid),64)
            life.connect()
            self.assertEqual(life.inspect(cid)["Status"],"created")

    def test_real_zero_and_nonzero_exit(self):
        for code in (0,7):
            with self.subTest(code=code):
                result=self.execute("set -eu; test \"$(cat /workspace/fixture-input)\" = lab005; "
                                    f"echo real-docker; echo {code} > /workspace/fixture-output; "
                                    f"cat /workspace/fixture-output; exit {code}")
                self.assertEqual(result["status"],"passed" if code==0 else "failed",result)
                self.assertEqual(result["container_exit_code"],code)
                self.assertTrue(result["container_normal_exit_verified"])
                self.assertTrue(result["container_removed_verified"])
                self.assertIn("real-docker",result["output"])
                self.assertEqual((self.root/"fixture-output").read_text().strip(),str(code))

    def test_real_timeout_stops_and_removes_but_never_normal(self):
        result=self.execute("echo ready; sleep 30",timeout=2)
        self.assertEqual(result["status"],"timed_out",result)
        self.assertTrue(result["container_exit_verified"])
        self.assertTrue(result["container_removed_verified"])
        self.assertFalse(result["container_normal_exit_verified"])

    def test_real_orphan_after_owner_crash_is_observed_not_removed(self):
        execution=uuid.uuid4().hex
        self.addCleanup(self.remove_fixture,execution)
        ready=self.root/"owner-ready.json"
        script="""import json,pathlib,subprocess,sys,time
from lab_app.agent.container_lifecycle import DockerLifecycle
image,execution,path=sys.argv[1:]
with DockerLifecycle('docker',tenant_id='integration',execution_id=execution) as life:
    cid=life.create(['--network=none','--pull=never','--restart=no',image,'sh','-c','sleep 60'],lambda *_:None,lambda:False)
    life.check_daemon()
    life._control(['start',cid])
    pathlib.Path(path).write_text(json.dumps({'daemon':life.daemon,'container_id':cid}))
    time.sleep(60)
"""
        owner=subprocess.Popen([sys.executable,"-c",script,IMAGE,execution,str(ready)],
                               stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            limit=time.monotonic()+25
            while not ready.exists() and time.monotonic()<limit:
                self.assertIsNone(owner.poll())
                time.sleep(.1)
            self.assertTrue(ready.exists())
            binding=json.loads(ready.read_text())
            owner.kill()
            owner.wait(timeout=5)
            with DockerLifecycle("docker",tenant_id="integration",execution_id=execution) as life:
                status=life.orphan_status(daemon=binding["daemon"],known_id=binding["container_id"])
                self.assertEqual(status["status"],"container_observed")
                self.assertTrue(status["running"])
                self.assertEqual(status["container_id"],binding["container_id"])
                self.assertTrue(life.inspect(binding["container_id"])["Running"])
        finally:
            if owner.poll() is None:
                owner.kill()
                owner.wait(timeout=5)


if __name__=="__main__":unittest.main()

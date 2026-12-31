"""Actual child processes on Linux, macOS and Windows; no Docker daemon claim."""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from lab_app.agent.process_scope import spawn_scope, execute_scope
from lab_app.agent.coding_agent import CodingAgentRunner, AgentCommandConfig
from lab_app.agent.sandbox import ContainerTestRunner, TestProfile
from types import SimpleNamespace
from unittest.mock import patch


CHILD = """import pathlib,sys,time
pathlib.Path(sys.argv[1]).touch()
time.sleep(3)
pathlib.Path(sys.argv[2]).touch()
"""
PARENT = """import subprocess,sys,time,pathlib
subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2],sys.argv[3]],
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
deadline=time.monotonic()+5
while not pathlib.Path(sys.argv[2]).exists():
    if time.monotonic()>deadline: raise RuntimeError('child not ready')
    time.sleep(.02)
print('child ready',flush=True)
if sys.argv[4]=='wait': time.sleep(30)
"""


class ScopeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ready = self.root/"ready"
        self.late = self.root/"late"

    def command(self, mode):
        return [sys.executable,"-c",PARENT,CHILD,str(self.ready),str(self.late),mode]

    def run_scope(self, mode, *, timeout=10, cancel=False):
        evidence=[]
        result=execute_scope(spawn_scope(self.command(mode)), kind="coding_agent",
            timeout=timeout,max_output=4096,success_status="succeeded",
            cancelled=lambda: cancel and self.ready.exists(),
            process_observer=lambda event,payload:evidence.append((event,payload)))
        self.assertTrue(self.ready.exists())
        self.assertTrue(result["root_exit_observed"])
        self.assertTrue(result["contained_scope_empty_observed"])
        self.assertTrue(result["scope_had_residual_processes"])
        self.assertEqual(evidence[-1][1]["process_tree_verified"],False)
        self.assertEqual(evidence[-1][1]["containment_kind"],
                         "windows_job_object" if os.name=="nt" else "posix_process_group")
        # Wait past the child's intended delayed side effect.
        time.sleep(3.2)
        self.assertFalse(self.late.exists())
        return result

    def test_control_stdout_does_not_mix_stderr(self):
        scope=spawn_scope([sys.executable,"-c","import sys;print('identity');print('warning',file=sys.stderr)"],
                          merge_stderr=False)
        result=execute_scope(scope,kind="container_control",timeout=5,max_output=4096,
            success_status="succeeded",cancelled=lambda:False)
        self.assertEqual(result["status"],"succeeded")
        self.assertEqual(result["output"].strip(),"identity")

    def test_root_exit_with_residual_child_is_quarantined(self):
        self.assertEqual(self.run_scope("exit")["status"],"execution_uncertain")

    def test_cancellation_stops_real_child(self):
        self.assertEqual(self.run_scope("wait",cancel=True)["status"],"cancelled")

    def test_timeout_stops_real_child(self):
        self.assertEqual(self.run_scope("wait",timeout=1.5)["status"],"timed_out")

    def test_container_cli_residual_is_uncertain_not_container_exit(self):
        result=execute_scope(spawn_scope(self.command("exit")),kind="container_cli",
            timeout=10,max_output=4096,success_status="passed",cancelled=lambda:False)
        self.assertEqual(result["status"],"execution_uncertain")
        self.assertNotIn("container_exit_verified",result)
        self.assertTrue(result["contained_scope_empty_observed"])
        self.assertTrue(result["scope_had_residual_processes"])

    @unittest.skipUnless(os.name=="nt","Windows Job Object close semantics")
    def test_windows_worker_crash_closes_job_and_stops_payload(self):
        # A separate owner terminates abruptly without calling finish/close.
        script="""import sys,time,pathlib
from lab_app.agent.process_scope import spawn_scope
scope=spawn_scope(sys.argv[1:])
time.sleep(30)
"""
        owner=subprocess.Popen([sys.executable,"-c",script,*self.command("wait")],
                               stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            deadline=time.monotonic()+10
            while not self.ready.exists() and time.monotonic()<deadline:
                self.assertIsNone(owner.poll())
                time.sleep(.05)
            self.assertTrue(self.ready.exists())
            owner.kill()
            owner.wait(timeout=5)
        finally:
            if owner.poll() is None:
                owner.kill()
                owner.wait(timeout=5)
        time.sleep(3.2)
        self.assertFalse(self.late.exists())


if __name__=="__main__":
    unittest.main()

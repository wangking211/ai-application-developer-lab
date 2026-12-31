"""Fault-injected Docker control plane and real local attach process fixtures."""
import hashlib
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lab_app.agent.container_lifecycle import DockerLifecycle, ContainerEvidenceError, container_identity
from lab_app.agent.process_scope import spawn_scope
from lab_app.agent.sandbox import ContainerTestRunner, TestProfile

CID="a"*64
IMAGE="example.invalid/test@sha256:"+"b"*64


class FakeDaemon:
    def __init__(self, *, mode="normal"):
        self.mode=mode
        self.calls=[]
        self.data=None
        self.daemon="fixture-daemon-01"
        self.initial_daemon=self.daemon

    def state(self,status,code=0):
        return {"Status":status,"Running":status=="running","Paused":False,
                "Restarting":False,"Dead":False,"OOMKilled":False,"ExitCode":code,"Error":""}

    def control(self, _, args):
        import json
        self.calls.append(args[:])
        cmd=args[0]
        if cmd=="info": return self.daemon
        if cmd=="ps":
            if self.data is None:return ""
            if args[4].startswith("id="): return self.data["id"] if args[4]=="id="+self.data["id"] else ""
            return self.data["id"] if args[4]=="name=^"+self.data["name"]+"$" else ""
        if cmd=="create":
            labels=dict(a.split("=",1) for i,a in enumerate(args) if i and args[i-1]=="--label")
            self.data={"id":CID,"name":"/"+args[args.index("--name")+1],"labels":labels,"state":self.state("created")}
            if self.mode=="lost_create":raise ContainerEvidenceError("create response lost")
            if self.mode=="wrong_label": self.data["labels"]["io.mizhike.lab005.execution"]="f"*32
            return CID
        if cmd=="inspect":
            if self.data is None or args[-1]!=self.data["id"]:raise ContainerEvidenceError("not found")
            return json.dumps(self.data)
        if cmd=="stop":
            self.data["state"]=self.state("exited",143)
            return CID
        if cmd=="rm":
            if self.mode=="remove_lost":
                raise ContainerEvidenceError("remove response lost")
            self.data=None
            return CID
        raise AssertionError(args)

    def attach(self, life, cancelled):
        life.inspect(life.container_id)
        if cancelled():raise ContainerEvidenceError("cancelled")
        if self.mode=="changed_daemon": self.daemon="fixture-daemon-02"
        if self.mode in ("running","timeout"):
            self.data["state"]=self.state("running")
        else:
            self.data["state"]=self.state("exited",7 if self.mode=="nonzero" else 0)
        code="import time;time.sleep(20)" if self.mode=="timeout" else (
            "import sys;print('fixture');sys.exit(7)" if self.mode=="nonzero" else "print('fixture')")
        return spawn_scope([sys.executable,"-c",code])


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name).resolve()
        self.manager=SimpleNamespace(root=root,_workspace=lambda *_:SimpleNamespace(
            worktree_path=str(root), status="active"))

    def run_mode(self,mode,observer=None):
        daemon=FakeDaemon(mode=mode)
        runner=ContainerTestRunner(self.manager,[TestProfile("fixture",IMAGE,("check",),timeout_seconds=1)],
                                   engine=sys.executable)
        events=[]
        def observed(event,payload):
            events.append((event,payload))
            if observer:observer(event,payload)
        with patch.object(DockerLifecycle,"_control",lambda life,args:daemon.control(life,args)), patch.object(
                DockerLifecycle,"attach",lambda life,cancelled:daemon.attach(life,cancelled)):
            result=runner.run(profile_id="fixture",workspace_id="ws",tenant_id="tenant",
                              execution_id="c"*32,process_observer=observed)
        return result,daemon,events

    def test_normal_and_nonzero_exit_verified_independently(self):
        for mode,status,code in (("normal","passed",0),("nonzero","failed",7)):
            with self.subTest(mode=mode):
                result,daemon,events=self.run_mode(mode)
                self.assertEqual(result["status"],status)
                self.assertTrue(result["container_exit_verified"])
                self.assertTrue(result["container_removed_verified"])
                self.assertTrue(result["container_normal_exit_verified"])
                self.assertEqual(result["container_exit_code"],code)
                self.assertIsNone(daemon.data)
                self.assertEqual([e for e,_ in events],["container_create_intent","container_created",
                    "process_root_spawned","process_root_exited","container_inactive_observed","container_removed"])
                create=next(c for c in daemon.calls if c[0]=="create")
                self.assertNotIn("--rm",create)
                self.assertIn("--network=none",create)
                self.assertIn(["rm","--volumes",CID],daemon.calls)

    def test_cli_zero_but_daemon_running_is_uncertain_and_stopped_exactly(self):
        result,daemon,_=self.run_mode("running")
        self.assertEqual(result["status"],"execution_uncertain")
        self.assertTrue(result["container_removed_verified"])
        self.assertFalse(result["container_normal_exit_verified"])
        self.assertIn(["stop","--time","2",CID],daemon.calls)

    def test_timeout_removes_stopped_container_but_never_normal(self):
        result,daemon,_=self.run_mode("timeout")
        self.assertEqual(result["status"],"timed_out")
        self.assertTrue(result["container_removed_verified"])
        self.assertFalse(result["container_normal_exit_verified"])
        self.assertIsNone(daemon.data)

    def test_lost_create_response_remains_orphan_read_only(self):
        result,daemon,events=self.run_mode("lost_create")
        self.assertEqual(result["status"],"execution_uncertain")
        self.assertEqual([e for e,_ in events],["container_create_intent"])
        self.assertFalse(any(c[0] in ("rm","stop") for c in daemon.calls))
        with DockerLifecycle(sys.executable,tenant_id="tenant",execution_id="c"*32) as life, patch.object(
                DockerLifecycle,"_control",lambda obj,args:daemon.control(obj,args)):
            status=life.orphan_status(daemon=events[0][1]["daemon"])
            self.assertEqual(status["container_id"],CID)
            self.assertEqual(status["daemon_state"],"created")
        self.assertNotIn(["rm","--volumes",CID],daemon.calls)

    def test_wrong_label_daemon_change_and_remove_response_loss_block(self):
        for mode in ("wrong_label","changed_daemon","remove_lost"):
            with self.subTest(mode=mode):
                result,daemon,_=self.run_mode(mode)
                self.assertEqual(result["status"],"execution_uncertain")
                self.assertFalse(result["container_removed_verified"])
                if mode!="remove_lost":
                    self.assertFalse(any(c[0] in ("rm","stop") for c in daemon.calls))

    def test_cancel_after_intent_never_creates(self):
        stop=threading.Event()
        runner=ContainerTestRunner(self.manager,[TestProfile("fixture",IMAGE,("check",))],engine=sys.executable)
        daemon=FakeDaemon()
        with patch.object(DockerLifecycle,"_control",lambda life,args:daemon.control(life,args)):
            result=runner.run(profile_id="fixture",workspace_id="ws",tenant_id="tenant",
                execution_id="c"*32,cancel_event=stop,process_observer=lambda event,payload:stop.set())
        self.assertEqual(result["status"],"cancelled")
        self.assertFalse(any(c[0]=="create" for c in daemon.calls))

    def test_wrong_daemon_read_only_probe_refuses(self):
        with DockerLifecycle(sys.executable,tenant_id="tenant",execution_id="c"*32) as life:
            daemon=FakeDaemon()
            with patch.object(DockerLifecycle,"_control",lambda obj,args:daemon.control(obj,args)):
                with self.assertRaises(ContainerEvidenceError):
                    life.orphan_status(daemon="0"*64)
            self.assertEqual([c[0] for c in daemon.calls],["info"])


if __name__=="__main__":unittest.main()

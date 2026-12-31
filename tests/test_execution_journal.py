"""Real SQLite durability and cross-process local worker admission tests."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from lab_app.agent.execution_journal import ExecutionJournal, ExecutionJournalBlocked, journal_path


def task_identity():
    return {"tenant_id":"tenant-a","assigned_node_id":"node-a","lease_instance_id":"instance-a",
            "lease_owner_id":"node-a:instance-a","status":"claimed","task_id":"task-1",
            "reservation_id":"a"*32,"execution_id":"b"*32,"fencing_token":3,
            "task_type":"coding","payload":{"secret":"must-not-persist"},
            "workspace_id":"private-workspace-path"}


def drained():
    return {"maintenance_active":True,"maintenance_id":"c"*32,"drained":True,
            "active_tasks":0,"reserved_slots":0,"held_reservations":0}


class ExecutionJournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = journal_path(Path(self.temp.name)/"state.sqlite3")
        self.journal = self.make()

    def make(self, **kwargs):
        return ExecutionJournal(self.path,**{"tenant_id":"tenant-a","node_id":"node-a",
            "instance_id":"instance-a",**kwargs})

    def test_read_only_absent_and_normal_lifecycle_receipt(self):
        self.assertFalse(self.journal.status()["initialized"])
        self.assertFalse(self.path.exists())
        with self.journal.worker_session():
            op = self.journal.begin_claim()
            self.journal.bind_claim(op,task_identity())
            self.journal.advance(op,"workspace_intent")
            self.journal.advance(op,"start_intent")
            self.journal.advance(op,"runner_intent")
            self.journal.observe(op,"process_root_spawned",{"kind":"coding_agent","pid":123})
            with self.assertRaises(ExecutionJournalBlocked):
                self.journal.advance(op,"terminal_pending",terminal_action="complete")
            self.journal.observe(op,"process_root_exited",{"kind":"coding_agent","pid":123,
                "exit_code":0,"process_tree_verified":False,"containment_kind":"posix_process_group",
                "contained_scope_empty_observed":True,"scope_had_residual_processes":False,"output_stream_closed":True})
            self.journal.advance(op,"terminal_pending",terminal_action="complete")
            receipt = {**task_identity(),"status":"succeeded"}
            with self.assertRaises(ExecutionJournalBlocked):
                self.journal.settle(op,{**receipt,"execution_id":"d"*32})
            self.journal.settle(op,receipt)
            empty = self.journal.begin_claim()
            self.journal.no_task(empty)
        self.assertEqual(self.make().status()["pending_count"],0)
        detail = self.make().status(operation_id=op)["operation"]
        self.assertEqual(detail["phase"],"settled")
        self.assertEqual(detail["root_exit_observed"],1)
        self.assertEqual(detail["terminal_status"],"succeeded")
        self.assertEqual([x["event"] for x in detail["history"]],
            ["claim_pending","claimed","workspace_intent","start_intent","runner_intent",
             "process_root_spawned","process_root_exited","posix_process_group:clean_scope_observed","terminal_pending","settled"])
        self.assertNotIn("must-not-persist",json.dumps(detail))
        self.assertNotIn("private-workspace-path",json.dumps(detail))
        self.assertNotIn(b"must-not-persist",self.path.read_bytes())
        with self.make().worker_session():
            pass

    def test_root_exit_with_residual_scope_never_allows_normal_terminal(self):
        with self.journal.worker_session():
            op = self.journal.begin_claim()
            self.journal.bind_claim(op,task_identity())
            for phase in ("workspace_intent","start_intent","runner_intent"):
                self.journal.advance(op,phase)
            self.journal.observe(op,"process_root_spawned",{"kind":"coding_agent","pid":123})
            self.journal.observe(op,"process_root_exited",{"kind":"coding_agent","pid":123,
                "exit_code":0,"process_tree_verified":False,"containment_kind":"windows_job_object",
                "contained_scope_empty_observed":True,"scope_had_residual_processes":True,
                "output_stream_closed":True})
            for action in ("complete","fail"):
                with self.assertRaises(ExecutionJournalBlocked):
                    self.journal.advance(op,"terminal_pending",terminal_action=action)
        detail = self.make().status(operation_id=op)["operation"]
        self.assertEqual(detail["phase"],"runner_intent")
        self.assertIn("windows_job_object:residual_processes_observed",
                      [entry["event"] for entry in detail["history"]])

    def test_test_task_requires_bound_container_and_verified_removal(self):
        from lab_app.agent.container_lifecycle import container_identity
        with self.journal.worker_session():
            op=self.journal.begin_claim()
            self.journal.bind_claim(op,{**task_identity(),"task_type":"test"})
            for phase in ("workspace_intent","start_intent","runner_intent"):
                self.journal.advance(op,phase)
            event={"kind":"container_cli","pid":123}
            with self.assertRaises(ExecutionJournalBlocked):
                self.journal.observe(op,"process_root_spawned",event)
            name,_=container_identity("tenant-a","b"*32)
            intent={"name":name,"daemon":"d"*64}
            self.journal.observe(op,"container_create_intent",intent)
            with self.assertRaises(ExecutionJournalBlocked):
                self.journal.observe(op,"container_created",{**intent,"container_id":"bad"})
            cid={"container_id":"e"*64,"daemon":"d"*64}
            self.journal.observe(op,"container_created",{**intent,**cid})
            self.journal.observe(op,"process_root_spawned",event)
            self.journal.observe(op,"process_root_exited",{**event,"exit_code":0,
                "process_tree_verified":False,"containment_kind":"posix_process_group",
                "contained_scope_empty_observed":True,"scope_had_residual_processes":False,"output_stream_closed":True})
            with self.assertRaises(ExecutionJournalBlocked):
                self.journal.advance(op,"terminal_pending",terminal_action="complete")
            with self.assertRaises(ExecutionJournalBlocked):
                self.journal.observe(op,"container_inactive_observed",{**cid,"exited":True,"exit_code":1,"normal":True})
            self.journal.observe(op,"container_inactive_observed",{**cid,"exited":True,"exit_code":0,"normal":True})
            with self.assertRaises(ExecutionJournalBlocked):
                self.journal.advance(op,"terminal_pending",terminal_action="complete")
            with self.assertRaises(ExecutionJournalBlocked):
                self.journal.observe(op,"container_removed",{**cid,"normal":False})
            self.journal.observe(op,"container_removed",{**cid,"normal":True})
            self.journal.advance(op,"terminal_pending",terminal_action="complete")
            self.journal.settle(op,{**task_identity(),"status":"succeeded"})
        detail=self.journal.status(operation_id=op)["operation"]
        self.assertTrue(detail["container"]["removed"])
        self.assertTrue(detail["container"]["normal"])
        self.assertEqual(detail["container"]["container_id"],"e"*64)

    def test_operator_close_test_requires_same_daemon_absence(self):
        from lab_app.agent.container_lifecycle import container_identity
        with self.journal.worker_session():
            op=self.journal.begin_claim()
            self.journal.bind_claim(op,{**task_identity(),"task_type":"test"})
            for phase in ("workspace_intent","start_intent","runner_intent"):
                self.journal.advance(op,phase)
            name,_=container_identity("tenant-a","b"*32)
            self.journal.observe(op,"container_create_intent",{"name":name,"daemon":"d"*64})
        kwargs=dict(operation_id=op,maintenance_id="c"*32,evidence_ref="INC-42",
            confirm_service_disabled_and_stopped=True,confirm_all_processes_quiesced=True,
            confirm_side_effects_reviewed=True,read_server_status=drained)
        with self.assertRaises(ExecutionJournalBlocked):
            self.journal.operator_close(**kwargs)
        for status,daemon in (("container_observed","d"*64),("absent_observed","f"*64)):
            with self.assertRaises(ExecutionJournalBlocked):
                self.journal.operator_close(**kwargs,read_container_status=lambda *_:
                    {"status":status,"daemon":daemon,"container_id":None})
        result=self.journal.operator_close(**kwargs,read_container_status=lambda *_:
            {"status":"absent_observed","daemon":"d"*64,"container_id":None})
        self.assertEqual(result["phase"],"operator_closed")

    def test_process_crash_preserves_claim_and_lock_is_exclusive(self):
        ready = Path(self.temp.name)/"ready"
        script = """
import pathlib,sys,time
from lab_app.agent.execution_journal import ExecutionJournal
j=ExecutionJournal(sys.argv[1],tenant_id='tenant-a',node_id='node-a',instance_id='instance-a')
with j.worker_session():
    op=j.begin_claim()
    pathlib.Path(sys.argv[2]).write_text(op)
    time.sleep(60)
"""
        process = subprocess.Popen([sys.executable,"-c",script,str(self.path),str(ready)])
        try:
            deadline = time.monotonic()+10
            while not ready.exists() or not ready.read_text().strip():
                if process.poll() is not None or time.monotonic()>deadline:
                    self.fail("child did not establish durable claim intent")
                time.sleep(.02)
            with self.assertRaises(ExecutionJournalBlocked):
                with self.journal.worker_session():
                    self.fail("second worker entered")
            # Abrupt OS process death releases lock but does not clear SQLite.
            process.kill()
            process.wait(timeout=10)
            pending = self.make().status()["pending"]
            self.assertEqual(len(pending),1)
            self.assertEqual(pending[0]["phase"],"claim_pending")
            self.assertEqual(pending[0]["operation_id"],ready.read_text())
            with self.assertRaisesRegex(ExecutionJournalBlocked,"unsettled"):
                with self.make().worker_session():
                    self.fail("restart admitted")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)

    def test_operator_close_requires_exact_drained_generation_and_attestation(self):
        with self.journal.worker_session():
            op = self.journal.begin_claim()
            self.journal.bind_claim(op,task_identity())
        args = {"operation_id":op,"maintenance_id":"c"*32,"evidence_ref":"INC-001",
                "confirm_service_disabled_and_stopped":True,"confirm_all_processes_quiesced":True,
                "confirm_side_effects_reviewed":True}
        for raw in ({**drained(),"maintenance_id":"f"*32}, {**drained(),"held_reservations":1},
                    {k:v for k,v in drained().items() if k!="held_reservations"}):
            with self.assertRaises(ExecutionJournalBlocked):
                self.make().operator_close(**args,read_server_status=lambda:raw)
        with self.assertRaises(ValueError):
            self.make().operator_close(**{**args,"confirm_all_processes_quiesced":False},
                                       read_server_status=drained)
        with self.assertRaises(ExecutionJournalBlocked):
            self.make(instance_id="different").operator_close(**args,read_server_status=drained)
        self.assertEqual(self.make().status()["pending_count"],1)
        receipt = self.make().operator_close(**args,read_server_status=drained)
        self.assertFalse(receipt["server_mutated"])
        self.assertFalse(receipt["maintenance_resumed"])
        self.assertFalse(receipt["process_tree_verified"])
        self.assertTrue(receipt["operator_attested"])
        self.assertEqual(self.make().status()["pending_count"],0)
        detail = self.make().status(operation_id=op)["operation"]
        self.assertEqual(detail["evidence_ref"],"INC-001")
        self.assertEqual(detail["maintenance_id"],"c"*32)
        replay = self.make().operator_close(**args,
            read_server_status=lambda:self.fail("history replay must not call server"))
        self.assertTrue(replay["replayed"])
        with self.assertRaises(ExecutionJournalBlocked):
            self.make().operator_close(**{**args,"evidence_ref":"changed"},read_server_status=drained)
        with self.make().worker_session():
            pass

    def test_scope_change_and_corrupt_file_never_reinitialize(self):
        with self.journal.worker_session():
            op = self.journal.begin_claim()
        with self.assertRaises(ExecutionJournalBlocked):
            self.make(tenant_id="different").status()
        # Changing instance cannot skip pending operations.
        with self.assertRaises(ExecutionJournalBlocked):
            with self.make(instance_id="different").worker_session():
                pass
        self.assertEqual(self.make().status()["pending"][0]["operation_id"],op)
        other = self.path.with_name("corrupt.sqlite3")
        other.write_bytes(b"corrupt")
        bad = ExecutionJournal(other,tenant_id="tenant-a",node_id="node-a",instance_id="instance-a")
        with self.assertRaises(Exception):
            with bad.worker_session():
                pass
        self.assertEqual(other.read_bytes(),b"corrupt")

    def test_session_required_and_duplicate_claim_id_cannot_rebind(self):
        with self.assertRaises(ExecutionJournalBlocked):
            self.journal.begin_claim()
        with self.journal.worker_session():
            op = self.journal.begin_claim()
            with self.assertRaises(ExecutionJournalBlocked):
                self.journal.bind_claim(op,{**task_identity(),"tenant_id":"foreign"})
            self.journal.bind_claim(op,task_identity())
            with self.assertRaises(ExecutionJournalBlocked):
                self.journal.begin_claim()
            with self.assertRaises(ExecutionJournalBlocked):
                self.journal.no_task(op)
        self.assertEqual(self.journal.status()["pending"][0]["execution_id"],"b"*32)


if __name__ == "__main__":
    unittest.main()

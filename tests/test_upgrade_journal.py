"""Persistent journal contract, crash-gap snapshots and deny-by-default validation."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

PATH = Path(__file__).resolve().parents[1] / "deploy/agent-node/upgrade_journal.py"
spec = importlib.util.spec_from_file_location("upgrade_journal", PATH)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class JournalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.old = "a"*12
        self.new = "b"*12
        self.other = "c"*12
        for release in (self.old, self.new, self.other):
            p = self.root / "releases" / release
            p.mkdir(parents=True)
            (p / ".install-complete").touch()
        self.home = self.root / "instances" / "a"
        self.home.mkdir(parents=True)
        self.link("current", self.old)
        self.j = mod.Journal(self.root, "a")

    def link(self, name, release):
        path = self.home / name
        target = self.root / "releases" / release
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(path), str(target)],
                           check=True, capture_output=True)
        else:
            path.symlink_to(target, target_is_directory=True)

    def unlink(self, name):
        path = self.home / name
        if os.name == "nt":
            path.rmdir()
        else:
            path.unlink()

    def begin(self):
        return self.j.begin(self.new, True, "a"*32)

    def until_switch_intent(self, tid):
        for phase in ("stop_intent", "stopped", "switch_intent"):
            self.j.stage(tid, phase)

    def test_prepare_is_scoped_and_blocks_new_transaction(self):
        tid = self.begin()
        before = self.j.pending.read_bytes()
        with self.assertRaises(mod.JournalError):
            self.begin()
        with self.assertRaises(mod.JournalError):
            self.j.stage("0"*32, "stop_intent")
        with self.assertRaises(mod.JournalError):
            self.j.stage(tid, "switched")
        self.assertEqual(self.j.pending.read_bytes(), before)
        self.assertEqual(self.j.repair_plan()["decision"], "verify_old_service_and_review_cleanup")

    def test_missing_current_after_first_windows_rename_is_recoverable_snapshot(self):
        tid = self.begin()
        self.until_switch_intent(tid)
        (self.home/"current").rename(self.home/"current.rollback")
        self.link("current.next", self.new)
        before = self.j.pending.read_bytes()
        plan = self.j.repair_plan()
        self.assertEqual(plan["decision"], "rollback_candidate_after_verified_stop")
        self.assertIsNone(plan["bindings"]["current"])
        self.assertFalse(plan["automatic_apply"])
        self.assertEqual(self.j.pending.read_bytes(), before)
        self.assertFalse((self.home/"current").exists())

    def test_terminal_commit_remains_pending_until_cleanup(self):
        tid = self.begin()
        self.until_switch_intent(tid)
        (self.home/"current").rename(self.home/"current.rollback")
        self.link("current", self.new)
        for phase in ("switched", "start_intent", "verified", "committed"):
            self.j.stage(tid, phase)
        self.assertEqual(self.j.repair_plan()["decision"], "terminal_cleanup_review")
        with self.assertRaises(mod.JournalError):
            self.j.archive(tid)
        self.unlink("current.rollback")
        self.j.archive(tid)
        self.assertFalse(self.j.pending.exists())
        history = json.loads((self.home/"upgrade-history"/(tid+".json")).read_text())
        self.assertEqual(history["phase"], "committed")
        self.assertEqual(self.j.repair_plan()["decision"], "no_pending_journal")
        # A second transaction retains the first history record.
        second = self.j.begin(self.other, False, None)
        self.assertNotEqual(second, tid)
        self.assertEqual(len(list((self.home/"upgrade-history").glob("*.json"))), 1)

    def test_repair_rejects_unrelated_binding_without_mutation(self):
        self.begin()
        self.link("current.rollback", self.other)
        before = self.j.pending.read_bytes()
        self.assertEqual(self.j.repair_plan()["decision"], "binding_mismatch_manual_review")
        self.assertEqual(self.j.pending.read_bytes(), before)

    def test_invalid_metadata_fails_closed(self):
        self.begin()
        d = self.j.load()
        d["instance"] = "b"
        self.j.pending.write_text(json.dumps(d))
        with self.assertRaises(mod.JournalError):
            self.j.repair_plan()
        d["instance"] = "a"
        d["old_release"] = "../../outside"
        self.j.pending.write_text(json.dumps(d))
        with self.assertRaises(mod.JournalError):
            self.j.repair_plan()
        self.assertTrue(self.j.pending.exists())

    def test_legacy_evidence_is_not_inferred_as_transaction(self):
        self.link("current.rollback", self.old)
        self.assertEqual(self.j.repair_plan()["decision"], "legacy_artifacts_manual_review")
        with self.assertRaises(mod.JournalError):
            self.begin()

    def test_running_requires_maintenance_generation_and_complete_candidate(self):
        with self.assertRaises(mod.JournalError):
            self.j.begin(self.new, True, None)
        (self.root/"releases"/self.new/".install-complete").unlink()
        with self.assertRaises(mod.JournalError):
            self.j.begin(self.new, False, None)
        self.assertFalse(self.j.pending.exists())

    def test_journal_write_failure_before_next_step_preserves_previous_phase(self):
        from unittest.mock import patch
        tid = self.begin()
        before = self.j.pending.read_bytes()
        with patch.object(mod.os, "replace", side_effect=OSError("injected")):
            with self.assertRaises(OSError):
                self.j.stage(tid, "stop_intent")
        self.assertEqual(self.j.pending.read_bytes(), before)
        self.assertEqual(self.j.load()["phase"], "prepared")
        self.assertEqual(list(self.home.glob(".upgrade-journal-*")), [])


if __name__ == "__main__":
    unittest.main()

"""Real link/junction operations with mocked manager checks; no live services touched."""
import plistlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

DIR = Path(__file__).resolve().parents[1] / "deploy/agent-node"
sys.path.insert(0, str(DIR))
import repair_upgrade as r
import upgrade_journal as j


class RepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.old = "a"*12
        self.new = "b"*12
        self.other = "c"*12
        self.mid = "0"*32
        self.home = self.root / "instances/a"
        self.home.mkdir(parents=True)
        for release in (self.old, self.new, self.other):
            p = self.root / "releases" / release
            p.mkdir(parents=True)
            (p / ".install-complete").touch()
            (p / "payload").write_text(release)
        self.link(self.home, "current", self.old)
        self.b = self.home.parent / "b"
        self.b.mkdir()
        self.link(self.b, "current", self.old)
        (self.home / "state.db").write_bytes(b"untouched")
        (self.b / "state.db").write_bytes(b"other")
        self.j = j.Journal(self.root, "a")
        self.tid = self.j.begin(self.new, True, self.mid)

    def link(self, home, name, release):
        path = home / name
        target = self.root / "releases" / release
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(path), str(target)],
                           check=True, capture_output=True)
        else:
            path.symlink_to(target, target_is_directory=True)

    def apply(self, *, probe=lambda _: True, tid=None, mid=None):
        return r.repair_locked(self.j, tid or self.tid, self.mid if mid is None else mid, probe)

    def switch(self, *, missing=False, phase="switched"):
        for name in ("stop_intent", "stopped", "switch_intent"):
            self.j.stage(self.tid, name)
        (self.home / "current").rename(self.home / "current.rollback")
        if missing:
            self.link(self.home, "current.next", self.new)
            return
        self.link(self.home, "current", self.new)
        for name in ("switched", "start_intent", "verified", "committed"):
            self.j.stage(self.tid, name)
            if name == phase:
                break

    def assert_preserved(self):
        self.assertEqual((self.b / "current").resolve(), self.root / "releases" / self.old)
        self.assertEqual((self.home / "state.db").read_bytes(), b"untouched")
        self.assertEqual((self.b / "state.db").read_bytes(), b"other")
        for release in (self.old, self.new, self.other):
            self.assertEqual((self.root / "releases" / release / "payload").read_text(), release)

    def assert_finished(self, expected, phase):
        self.assertEqual(self.j.binding("current"), expected)
        self.assertFalse(self.j.pending.exists())
        self.assertTrue(all(self.j.binding(name) is None for name in j.BINDINGS[1:]))
        archived = self.j.load(self.home / "upgrade-history" / (self.tid + ".json"))
        self.assertEqual(archived["phase"], phase)
        self.assert_preserved()

    def test_before_stop_discards_only_validated_temporary_binding(self):
        self.link(self.home, "current.next", self.new)
        result = self.apply()
        self.assertFalse(result["already_archived"])
        self.assert_finished(self.old, "repair_binding_restored")
        self.assertTrue(self.apply()["already_archived"])

    def test_rollback_candidate_and_retry(self):
        self.switch()
        self.apply()
        self.assert_finished(self.old, "repair_binding_restored")
        self.assertTrue(self.apply()["already_archived"])

    def test_missing_current_between_windows_renames(self):
        self.switch(missing=True)
        self.apply()
        self.assert_finished(self.old, "repair_binding_restored")

    def test_committed_keeps_candidate(self):
        self.switch(phase="committed")
        self.apply()
        self.assert_finished(self.new, "committed")

    def test_rolled_back_terminal_cleans_failed_link(self):
        self.switch()
        self.j.stage(self.tid, "rollback_intent")
        (self.home / "current").rename(self.home / "current.failed")
        (self.home / "current.rollback").rename(self.home / "current")
        self.j.stage(self.tid, "rolled_back")
        self.apply()
        self.assert_finished(self.old, "rolled_back")

    def test_archived_windows_rollback_cleans_only_exact_failed_link(self):
        self.switch()
        self.j.stage(self.tid, "rollback_intent")
        (self.home / "current").rename(self.home / "current.failed")
        (self.home / "current.rollback").rename(self.home / "current")
        self.j.stage(self.tid, "rolled_back")
        self.j.archive(self.tid)
        result = self.apply()
        self.assertTrue(result["already_archived"])
        self.assertTrue(result["cleaned_archived_failure"])
        self.assert_finished(self.old, "rolled_back")
        self.assertFalse(self.apply()["cleaned_archived_failure"])

    def test_wrong_generation_wrong_tid_and_running_fail_closed(self):
        self.switch()
        before = self.j.pending.read_bytes()
        for kwargs in ({"mid": "1"*32}, {"tid": "f"*32}, {"probe": lambda _: False}):
            with self.assertRaises(j.JournalError):
                self.apply(**kwargs)
            self.assertEqual(self.j.pending.read_bytes(), before)
            self.assertEqual(self.j.binding("current"), self.new)
        self.assert_preserved()

    def test_unrelated_recovery_binding_never_removed(self):
        self.link(self.home, "current.rollback", self.other)
        before = self.j.pending.read_bytes()
        with self.assertRaises(j.JournalError):
            self.apply()
        self.assertEqual(self.j.binding("current.rollback"), self.other)
        self.assertEqual(self.j.pending.read_bytes(), before)

    def test_interrupted_after_first_rename_and_lost_service_fence(self):
        self.switch()
        # A probe passes for initial intent and candidate rename, then fails
        # before old binding restoration. The next invocation can recover.
        answers = iter((True, True, False))
        with self.assertRaises(j.JournalError):
            self.apply(probe=lambda _: next(answers))
        self.assertIsNone(self.j.binding("current"))
        self.assertEqual(self.j.binding("current.failed"), self.new)
        self.assertEqual(self.j.binding("current.rollback"), self.old)
        self.assertEqual(self.j.load()["phase"], "repair_intent")
        self.apply()
        self.assert_finished(self.old, "repair_binding_restored")

    def test_interrupted_after_terminal_journal_before_cleanup(self):
        self.switch()
        with patch.object(r, "remove_binding", side_effect=OSError("injected")):
            with self.assertRaises(OSError):
                self.apply()
        self.assertEqual(self.j.load()["phase"], "repair_binding_restored")
        self.assertEqual(self.j.binding("current"), self.old)
        self.assertEqual(self.j.binding("current.failed"), self.new)
        self.apply()
        self.assert_finished(self.old, "repair_binding_restored")

    def test_archive_failure_retry(self):
        self.switch()
        with patch.object(self.j, "archive", side_effect=OSError("injected")):
            with self.assertRaises(OSError):
                self.apply()
        self.assertEqual(self.j.load()["phase"], "repair_binding_restored")
        self.apply()
        self.assert_finished(self.old, "repair_binding_restored")

    def test_no_current_no_rollback_is_ambiguous(self):
        r.remove_binding(self.j, "current", self.old)
        with self.assertRaises(j.JournalError):
            self.apply()

    def test_regular_directory_never_deleted(self):
        (self.home / "current.next").mkdir()
        (self.home / "current.next" / "keep").write_text("data")
        with self.assertRaises(j.JournalError):
            self.apply()
        self.assertEqual((self.home / "current.next" / "keep").read_text(), "data")

    def test_cli_requires_operator_confirmation(self):
        result = subprocess.run([sys.executable, str(DIR/"repair_upgrade.py"),
                                 "--root", str(self.root), "--instance", "a",
                                 "--transaction-id", self.tid, "--maintenance-id", self.mid],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertIn("repair_refused", result.stderr)
        self.assertEqual(self.j.load()["phase"], "prepared")

    def test_macos_probe_requires_positive_disabled_and_exact_absence(self):
        plists = self.root / "plists"
        plists.mkdir()
        label = "com.mizhike.mindos-agent-node.a"
        (plists / (label + ".plist")).write_bytes(plistlib.dumps({
            "Label": label, "WorkingDirectory": str(self.home / "current"),
            "ProgramArguments": [str(self.home / "current/venv/bin/python")],
        }))
        answers = [(0, f'disabled services = {{\n "{label}" => disabled\n}}', ""),
                   (0, "domain snapshot", ""),
                   (113, "", f'Could not find service "{label}" in domain for system')]
        def check(responses):
            with patch.object(r, "regular", return_value=SimpleNamespace(st_uid=0, st_mode=0o644)):
                it = iter(responses)
                return r.mac_disabled_and_unloaded(self.j, query=lambda _: next(it), plist_dir=plists)
        self.assertTrue(check(answers))
        for failed in (
            [(0, f'"{label}" => enabled', "")],
            [answers[0], (1, "", "unavailable")],
            answers[:2] + [(1, "", "permission denied")],
            answers[:2] + [(0, "state = running", "")],
            answers[:2] + [(113, "", 'Could not find service "another" in domain for system')],
        ):
            with self.assertRaises(j.JournalError):
                check(failed)

    @unittest.skipUnless(os.name == "nt", "Windows native SCM verification")
    def test_windows_probe_rejects_unregistered_disposable_instance(self):
        # No fixture registration, service control, or mutation. The actual
        # Windows probe must fail even if paths look like an installed service.
        import uuid
        name = "test-" + uuid.uuid4().hex
        (self.root / "instances" / name).mkdir()
        (self.root / "service").mkdir()
        fixture = j.Journal(self.root, name)
        with self.assertRaises(j.JournalError):
            r.windows_disabled_and_stopped(fixture)

    @unittest.skipUnless(os.name == "nt", "Windows FileShare.None lock")
    def test_native_windows_lock_and_powershell_conflict(self):
        # Actual native lock interop, not a mock.
        lock = self.root / "lifecycle.lock"
        ps = """try{$f=[IO.File]::Open($env:TEST_LOCK,'OpenOrCreate','ReadWrite','None');$f.Dispose();exit 0}catch{exit 2}"""
        env = dict(os.environ, TEST_LOCK=str(lock))
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps]
        with r.windows_lock(lock):
            with self.assertRaises((j.JournalError, OSError)):
                with r.windows_lock(lock):
                    self.fail("second exclusive lock acquired")
            self.assertEqual(subprocess.run(command, env=env, timeout=20).returncode, 2)
        self.assertEqual(subprocess.run(command, env=env, timeout=20).returncode, 0)

    @unittest.skipIf(os.name == "nt", "POSIX mkdir lifecycle lock")
    def test_macos_lock_refuses_stale_or_held_lock(self):
        lock = self.root / "lock"
        with r.mac_lock(lock):
            with self.assertRaises(FileExistsError):
                with r.mac_lock(lock):
                    self.fail("second lock acquired")
            self.assertTrue(lock.is_dir())
        self.assertFalse(lock.exists())


if __name__ == "__main__":
    unittest.main()

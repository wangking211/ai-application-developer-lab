"""Real filesystem tests of read-only status; no actual launchd calls."""
import importlib.util
import os
from pathlib import Path
import plistlib
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

if os.name != "nt":
    spec = importlib.util.spec_from_file_location(
        "macos_status", ROOT / "deploy/agent-node/macos/status.py")
    status = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(status)


@unittest.skipIf(os.name == "nt", "POSIX symlink and plist inspection")
class InstallationStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()  # macOS /var aliases /private/var
        self.prefix = self.root / "opt"
        self.support = self.root / "support"
        self.plists = self.root / "plists"
        self.lock = self.root / "lock"
        self.release = self.prefix / "releases" / "abcdef123456"
        (self.release / "venv/bin").mkdir(parents=True)
        (self.release / "venv/bin/python").write_text("placeholder")
        (self.release / ".install-complete").touch()
        self.current = self.prefix / "instances/a/current"
        self.current.parent.mkdir(parents=True)
        self.current.symlink_to(self.release, target_is_directory=True)
        self.support.mkdir()
        self.plists.mkdir()
        (self.support / "a.json").write_text('{"password":"never-print"}')
        self.plist = self.plists / "com.mizhike.mindos-agent-node.a.plist"
        self.registration = {
            "Label": "com.mizhike.mindos-agent-node.a",
            "UserName": "dedicated",
            "WorkingDirectory": str(self.current),
            "ProgramArguments": [str(self.current / "venv/bin/python"), "-m",
                                 "lab_app.agent.node_cli", "run", "--config",
                                 str(self.support / "a.json")],
        }
        self.plist.write_bytes(plistlib.dumps(self.registration))

    def inspect(self, expected_user="dedicated"):
        report = status.inspect_instance(
            "a", prefix=self.prefix, support=self.support, plist_dir=self.plists,
            lock_path=self.lock, expected_user=expected_user,
            service_probe=lambda label: {"status": "running", "pid": 42},
            user_lookup=lambda name: {"dedicated": 501, "other": 502, "root": 0}[name])
        self.assertEqual((self.support / "a.json").read_text(), '{"password":"never-print"}')
        self.assertNotIn("never-print", repr(report))
        return report

    def test_binding_and_registration_and_identity(self):
        r = self.inspect()
        self.assertTrue(r["plist_valid"])
        self.assertTrue(r["identity_non_root"])
        self.assertEqual(r["identity_match"], "match")
        self.assertEqual(r["current"]["release_id"], "abcdef123456")
        self.assertTrue(r["current"]["install_complete"])
        self.assertEqual(r["registered_uid"], 501)
        self.assertEqual(r["credential_probe"], "not_checked")

    def test_dangling_recovery_link_and_lock_detected_without_modification(self):
        pending = self.current.with_name("current.rollback")
        pending.symlink_to(self.root / "missing")
        self.lock.mkdir()
        r = self.inspect()
        self.assertTrue(r["recovery_required"])
        self.assertTrue(r["lifecycle_lock_present"])
        self.assertEqual(r["recovery_artifacts"]["rollback"]["status"], "unresolved")
        self.assertTrue(pending.is_symlink())
        self.assertFalse(r["installation_checks_passed"])

    def test_pending_journal_without_recovery_links_blocks_status(self):
        pending = self.current.with_name("upgrade.pending.json")
        pending.write_text("untrusted journal contents")
        r = self.inspect()
        self.assertTrue(r["upgrade_journal_pending"])
        self.assertTrue(r["recovery_required"])
        self.assertFalse(r["installation_checks_passed"])
        self.assertEqual(pending.read_text(), "untrusted journal contents")
        self.assertNotIn("untrusted journal contents", repr(r))

    def test_out_of_root_link_is_not_accepted(self):
        self.current.unlink()
        self.current.symlink_to(self.root, target_is_directory=True)
        r = self.inspect()
        self.assertEqual(r["current"]["status"], "outside_release_root_or_invalid")
        self.assertFalse(r["installation_checks_passed"])

    def test_wrong_identity_or_root_is_not_accepted(self):
        self.assertEqual(self.inspect("other")["identity_match"], "mismatch")
        self.registration["UserName"] = "root"
        self.plist.write_bytes(plistlib.dumps(self.registration))
        r = self.inspect()
        self.assertFalse(r["identity_non_root"])
        self.assertFalse(r["installation_checks_passed"])

    def test_plist_wrong_arguments_are_not_accepted(self):
        self.registration["ProgramArguments"][-1] = "/wrong/config.json"
        self.plist.write_bytes(plistlib.dumps(self.registration))
        self.assertFalse(self.inspect()["plist_valid"])


if __name__ == "__main__":
    unittest.main()

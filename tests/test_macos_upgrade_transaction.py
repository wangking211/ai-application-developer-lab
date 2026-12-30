"""Filesystem-level transaction tests. Service control is a simulated callback."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "deploy/agent-node/macos/upgrade-transaction.sh"

HARNESS = r"""
set -Eeuo pipefail
source "$1"
current="$2"; target="$3"; mode="$4"; state="$5"; orig="$6"
stop_selected(){
  if [[ "$mode" == rollback-stop-fail && "$(readlink "$current")" == "$target" ]]; then return 1; fi
  printf stopped > "$state"
  if [[ "$mode" == stop-fail && "$(readlink "$current")" == "$orig" ]]; then return 1; fi
}
start_selected(){
  if [[ "$mode" == start-fail && "$(readlink "$current")" == "$target" ]]; then return 1; fi
  printf running > "$state"
}
wait_running(){
  if [[ "$mode" == health-fail || "$mode" == rollback-stop-fail ]]; then
    [[ "$(readlink "$current")" != "$target" ]] || return 1
  fi
  [[ "$(cat "$state")" == running ]]
}
switch_release "$current" "$target" "$7" stop_selected start_selected wait_running
"""


@unittest.skipIf(os.name == "nt", "POSIX symlink transaction")
class MacOSUpgradeTransactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()  # macOS /var aliases /private/var
        self.old = self.root / "old"
        self.new = self.root / "new"
        for p, version in [(self.old, "old"), (self.new, "new")]:
            p.mkdir()
            (p / "version").write_text(version)
        self.a = self.root / "a"
        self.b = self.root / "b"
        for p in [self.a, self.b]:
            p.mkdir()
            (p / "current").symlink_to(self.old, target_is_directory=True)
            (p / "state.db").write_bytes(b"preserve")
        self.current = self.a / "current"
        self.state = self.a / "service"
        self.state.write_text("running")

    def invoke(self, mode="success", was_loaded=1):
        if not was_loaded:
            self.state.write_text("stopped")
        result = subprocess.run(
            ["bash", "-c", HARNESS, "harness", str(HELPER), str(self.current),
             str(self.new), mode, str(self.state), str(self.old), str(was_loaded)],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual((self.b / "current").resolve(), self.old)
        self.assertEqual((self.b / "state.db").read_bytes(), b"preserve")
        self.assertEqual((self.a / "state.db").read_bytes(), b"preserve")
        self.assertEqual((self.old / "version").read_text(), "old")
        self.assertEqual((self.new / "version").read_text(), "new")
        return result

    def test_running_instance_switches_only_its_own_binding(self):
        r = self.invoke()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.current.resolve(), self.new)
        self.assertEqual(self.state.read_text(), "running")
        self.assertFalse((self.a / "current.rollback").is_symlink())

    def test_stopped_instance_stays_stopped(self):
        r = self.invoke(was_loaded=0)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.current.resolve(), self.new)
        self.assertEqual(self.state.read_text(), "stopped")

    def test_stop_failure_after_service_stops_recovers_old_service(self):
        r = self.invoke("stop-fail")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.current.resolve(), self.old)
        self.assertEqual(self.state.read_text(), "running")

    def test_start_failure_restores_old_release(self):
        r = self.invoke("start-fail")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.current.resolve(), self.old)
        self.assertEqual(self.state.read_text(), "running")

    def test_health_failure_restores_old_release(self):
        r = self.invoke("health-fail")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.current.resolve(), self.old)
        self.assertEqual(self.state.read_text(), "running")

    def test_failed_rollback_preserves_recovery_link(self):
        r = self.invoke("rollback-stop-fail")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("ROLLBACK INCOMPLETE", r.stderr)
        self.assertEqual(self.current.resolve(), self.new)
        self.assertEqual((self.a / "current.rollback").resolve(), self.old)

    def test_dangling_recovery_link_is_not_overwritten(self):
        backup = self.a / "current.rollback"
        backup.symlink_to(self.root / "missing")
        r = self.invoke()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertTrue(backup.is_symlink())
        self.assertEqual(self.current.resolve(), self.old)


if __name__ == "__main__":
    unittest.main()

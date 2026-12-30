"""Filesystem-level transaction tests. Service control is a simulated callback."""
import os
import subprocess
import json
import signal
import time
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "deploy/agent-node/macos/upgrade-transaction.sh"
JOURNAL = ROOT / "deploy/agent-node/upgrade_journal.py"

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
journal="$8"; root="$9"
jid="$(python3 "$journal" --root "$root" --instance a begin --candidate "$(basename "$target")" --was-running "$7" --maintenance-id aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa)"
journal_step(){
  python3 "$journal" --root "$root" --instance a stage "$jid" "$1"
  if [[ "$mode" == kill-after-switch && "$1" == switched ]]; then
    printf ready > "$root/kill-ready"
    sleep 30
  fi
}
journal_archive(){ python3 "$journal" --root "$root" --instance a archive "$jid"; }
switch_release "$current" "$target" "$7" stop_selected start_selected wait_running journal_step journal_archive
"""


@unittest.skipIf(os.name == "nt", "POSIX symlink transaction")
class MacOSUpgradeTransactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()  # macOS /var aliases /private/var
        self.old = self.root / "releases" / ("a" * 12)
        self.new = self.root / "releases" / ("b" * 40 + "-upgrade.12345678")
        for p, version in [(self.old, "old"), (self.new, "new")]:
            p.mkdir(parents=True)
            (p / ".install-complete").touch()
            (p / "version").write_text(version)
        self.a = self.root / "instances/a"
        self.b = self.root / "instances/b"
        for p in [self.a, self.b]:
            p.mkdir(parents=True)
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
             str(self.new), mode, str(self.state), str(self.old), str(was_loaded), str(JOURNAL), str(self.root)],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual((self.b / "current").resolve(), self.old)
        self.assertEqual((self.b / "state.db").read_bytes(), b"preserve")
        self.assertEqual((self.a / "state.db").read_bytes(), b"preserve")
        self.assertEqual((self.old / "version").read_text(), "old")
        self.assertEqual((self.new / "version").read_text(), "new")
        return result

    def history_phase(self):
        files = list((self.a / "upgrade-history").glob("*.json"))
        self.assertEqual(len(files), 1)
        self.assertFalse((self.a / "upgrade.pending.json").exists())
        return json.loads(files[0].read_text())["phase"]

    def test_running_instance_switches_only_its_own_binding(self):
        r = self.invoke()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.current.resolve(), self.new)
        self.assertEqual(self.state.read_text(), "running")
        self.assertFalse((self.a / "current.rollback").is_symlink())
        self.assertEqual(self.history_phase(), "committed")

    def test_stopped_instance_stays_stopped(self):
        r = self.invoke(was_loaded=0)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.current.resolve(), self.new)
        self.assertEqual(self.state.read_text(), "stopped")
        self.assertEqual(self.history_phase(), "committed")

    def test_stop_failure_after_service_stops_recovers_old_service(self):
        r = self.invoke("stop-fail")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.current.resolve(), self.old)
        self.assertEqual(self.state.read_text(), "running")
        self.assertEqual(self.history_phase(), "rolled_back")

    def test_start_failure_restores_old_release(self):
        r = self.invoke("start-fail")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.current.resolve(), self.old)
        self.assertEqual(self.state.read_text(), "running")
        self.assertEqual(self.history_phase(), "rolled_back")

    def test_health_failure_restores_old_release(self):
        r = self.invoke("health-fail")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.current.resolve(), self.old)
        self.assertEqual(self.state.read_text(), "running")
        self.assertEqual(self.history_phase(), "rolled_back")

    def test_failed_rollback_preserves_recovery_link(self):
        r = self.invoke("rollback-stop-fail")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("ROLLBACK INCOMPLETE", r.stderr)
        self.assertEqual(self.current.resolve(), self.new)
        self.assertEqual((self.a / "current.rollback").resolve(), self.old)
        self.assertEqual(json.loads((self.a / "upgrade.pending.json").read_text())["phase"], "rollback_intent")

    def test_sigkill_after_switch_leaves_read_only_recovery_plan(self):
        p = subprocess.Popen(
            ["bash", "-c", HARNESS, "harness", str(HELPER), str(self.current),
             str(self.new), "kill-after-switch", str(self.state), str(self.old), "1",
             str(JOURNAL), str(self.root)], stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            deadline = time.monotonic() + 10
            while not (self.root / "kill-ready").exists() and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertTrue((self.root / "kill-ready").exists())
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
            p.wait(timeout=5)
        pending = self.a / "upgrade.pending.json"
        data = pending.read_bytes()
        result = subprocess.run(
            ["python3", str(JOURNAL), "--root", str(self.root), "--instance", "a", "repair"],
            capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 2)
        plan = json.loads(result.stdout)
        self.assertEqual(plan["journal"]["phase"], "switched")
        self.assertEqual(plan["decision"], "rollback_candidate_after_verified_stop")
        self.assertFalse(plan["automatic_apply"])
        self.assertEqual(pending.read_bytes(), data)
        self.assertEqual(self.current.resolve(), self.new)
        self.assertEqual((self.a / "current.rollback").resolve(), self.old)
        self.assertEqual((self.b / "current").resolve(), self.old)
        self.assertEqual(self.state.read_text(), "stopped")
        self.assertNotEqual(self.invoke().returncode, 0)
        self.assertEqual(pending.read_bytes(), data)

    def test_dangling_recovery_link_is_not_overwritten(self):
        backup = self.a / "current.rollback"
        backup.symlink_to(self.root / "missing")
        r = self.invoke()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertTrue(backup.is_symlink())
        self.assertEqual(self.current.resolve(), self.old)


if __name__ == "__main__":
    unittest.main()

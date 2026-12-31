"""Discovery compatibility and strict probe behavior through the scoped launcher."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from lab_app.agent.runtime_discovery import discover_all, discover_runtime


class RuntimeDiscoveryTests(unittest.TestCase):
    @patch("lab_app.agent.runtime_launch.shutil.which", return_value=None)
    def test_missing_runtime_is_reported_without_error(self, _which):
        result = discover_runtime("codex")
        self.assertFalse(result.available)
        self.assertEqual(result.status, "not_found")
        self.assertIsNone(result.executable)

    @patch("lab_app.agent.runtime_launch.execute_scope",
           return_value={"status": "succeeded", "output": "codex-cli 0.77.0\n"})
    @patch("lab_app.agent.runtime_launch.spawn_scope")
    def test_existing_executable_is_probed_for_version(self, spawn, execute):
        result = discover_runtime("codex", executable=sys.executable)
        self.assertTrue(result.available)
        self.assertEqual(result.status, "detected")
        self.assertEqual(result.executable, str(Path(sys.executable).resolve()))
        self.assertEqual(result.version, "0.77.0")
        spawn.assert_called_once()
        self.assertEqual(spawn.call_args.args[0],
                         [str(Path(sys.executable).resolve()), "--version"])
        execute.assert_called_once()
        self.assertEqual(execute.call_args.kwargs["kind"], "runtime_probe")

    def test_unrelated_executable_cannot_claim_runtime_version(self):
        # Real scoped Python --version must not be accepted as Codex.
        result = discover_runtime("codex", executable=sys.executable)
        self.assertTrue(result.available)
        self.assertEqual(result.status, "version_unrecognized")
        self.assertIsNone(result.version)

    @patch("lab_app.agent.runtime_launch.execute_scope",
           return_value={"status": "timed_out", "output": ""})
    @patch("lab_app.agent.runtime_launch.spawn_scope")
    def test_probe_timeout_is_nonfatal(self, spawn, execute):
        result = discover_runtime("opencode", executable=sys.executable, timeout_seconds=5)
        self.assertTrue(result.available)
        self.assertEqual(result.status, "probe_timeout")
        self.assertIsNone(result.version)
        execute.assert_called_once()
        self.assertEqual(execute.call_args.kwargs["timeout"], 5)
        spawn.assert_called_once()

    def test_unknown_runtime_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unsupported Runtime"):
            discover_runtime("arbitrary-shell")

    def test_probe_timeout_is_bounded(self):
        with self.assertRaisesRegex(ValueError, "timeout"):
            discover_runtime("codex", timeout_seconds=99)

    @patch("lab_app.agent.runtime_launch.shutil.which", return_value=None)
    def test_discover_all_returns_only_supported_runtime_ids(self, _which):
        results = discover_all()
        self.assertEqual([item["runtime_id"] for item in results], ["codex", "opencode"])
        self.assertTrue(all(item["status"] == "not_found" for item in results))


if __name__ == "__main__":
    unittest.main()
